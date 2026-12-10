"""AST 解析与新增行号交集工具（支持完整文件精确解析与 Diff 片段降级解析）。"""

from __future__ import annotations

import ast
import textwrap
from dataclasses import dataclass

from patchguard.rules.diff_utils import DiffLine, FilePatchSummary


@dataclass(frozen=True)
class ParsedPythonTarget:
    """单个可扫描 Python 语法树及其行号映射信息。

    当使用完整打补丁后的源码解析时，`line_map` 为 None（AST 节点 lineno 即真实文件行号），
    并通过 `added_line_numbers` 过滤掉老代码，只报告补丁新增行上的命中。
    当退化为纯 Diff 片段解析时，`line_map` 把片段内行号映射回真实文件行号。
    """

    tree: ast.AST
    source_lines: tuple[str, ...]
    added_line_numbers: frozenset[int]
    line_map: dict[int, int] | None = None

    def to_real_lineno(self, ast_lineno: int | None) -> int | None:
        if ast_lineno is None:
            return None
        if self.line_map is None:
            return ast_lineno
        return self.line_map.get(ast_lineno)

    def node_touches_added_lines(self, node: ast.AST) -> bool:
        """判断 AST 节点是否覆盖了补丁的新增行。"""
        start = getattr(node, "lineno", None)
        if start is None:
            return False
        if self.line_map is not None:
            # Diff 片段本身完全由新增行组成，只要能映射回真实行号即算命中
            return start in self.line_map

        end = getattr(node, "end_lineno", start) or start
        return any(line_no in self.added_line_numbers for line_no in range(start, end + 1))

    def get_source_line(self, ast_lineno: int | None) -> str:
        if ast_lineno is None or ast_lineno < 1 or ast_lineno > len(self.source_lines):
            return ""
        return self.source_lines[ast_lineno - 1].strip()


def _group_contiguous_added_lines(added_lines: tuple[DiffLine, ...]) -> list[list[DiffLine]]:
    """按连续目标行号将新增 DiffLine 分组，减少跨 hunk 拼接带来的语法断裂。"""
    groups: list[list[DiffLine]] = []
    current: list[DiffLine] = []
    prev_no: int | None = None

    for line in added_lines:
        is_non_contiguous = (
            current
            and prev_no is not None
            and line.line_no is not None
            and line.line_no != prev_no + 1
        )
        if is_non_contiguous:
            groups.append(current)
            current = [line]
        else:
            current.append(line)
        prev_no = line.line_no

    if current:
        groups.append(current)
    return groups


def _try_parse_fragment(group: list[DiffLine]) -> ParsedPythonTarget | None:
    """尝试对连续新增行片段做去缩进或桩函数包裹解析，并精确还原原始行号。"""
    raw_lines = [line.content for line in group]
    raw_block = "\n".join(raw_lines)
    if not raw_block.strip():
        return None

    dedented = textwrap.dedent(raw_block)
    added_set = frozenset(line.line_no for line in group if line.line_no is not None)

    # 尝试 1：直接去缩进后解析（适用于完整函数、类、import、顶层语句）
    try:
        tree = ast.parse(dedented)
        line_map = {
            idx: line.line_no
            for idx, line in enumerate(group, start=1)
            if line.line_no is not None
        }
        return ParsedPythonTarget(
            tree=tree,
            source_lines=tuple(dedented.splitlines()),
            added_line_numbers=added_set,
            line_map=line_map,
        )
    except SyntaxError:
        pass

    # 尝试 2：包入虚拟函数体解析（适用于包含 return / yield 等缩进语句块）
    indented_body = "\n".join(
        f"    {line}" if line.strip() else "" for line in dedented.splitlines()
    )
    wrapped = f"def __patchguard_stub__():\n{indented_body}\n"
    try:
        tree = ast.parse(wrapped)
        line_map = {
            idx + 1: line.line_no
            for idx, line in enumerate(group, start=1)
            if line.line_no is not None
        }
        return ParsedPythonTarget(
            tree=tree,
            source_lines=tuple(wrapped.splitlines()),
            added_line_numbers=added_set,
            line_map=line_map,
        )
    except SyntaxError:
        pass

    # 尝试 3：包入 try 占位头（适用于 diff 仅新增了 except/finally 块而 try 在未改上下文中）
    if dedented.lstrip().startswith(("except", "finally")):
        wrapped_try = f"def __patchguard_stub__():\n    try:\n        pass\n{indented_body}\n"
        try:
            tree = ast.parse(wrapped_try)
            line_map = {
                idx + 3: line.line_no
                for idx, line in enumerate(group, start=1)
                if line.line_no is not None
            }
            return ParsedPythonTarget(
                tree=tree,
                source_lines=tuple(wrapped_try.splitlines()),
                added_line_numbers=added_set,
                line_map=line_map,
            )
        except SyntaxError:
            return None

    return None


def build_ast_targets(
    file_patch: FilePatchSummary,
    post_patch_files: dict[str, str],
) -> list[ParsedPythonTarget]:
    """为单个 Python 变更文件构造 AST 扫描目标。

    优先解析 post_patch_files 中的完整源码（100% 语法完整 + 行号交集过滤老代码）；
    当外部仅传入纯 diff 未提供完整文件时，自动降级为连续新增行片段解析。
    """
    if not file_patch.is_python_file or not file_patch.added_lines:
        return []

    full_source = post_patch_files.get(file_patch.path)
    if full_source is not None:
        normalized = full_source.replace("\r\n", "\n").replace("\r", "\n")
        try:
            tree = ast.parse(normalized)
            return [
                ParsedPythonTarget(
                    tree=tree,
                    source_lines=tuple(normalized.splitlines()),
                    added_line_numbers=file_patch.added_line_numbers,
                    line_map=None,
                )
            ]
        except SyntaxError:
            # 极端情况下完整文件本身语法损坏，安全降级到片段解析
            pass

    targets: list[ParsedPythonTarget] = []
    for group in _group_contiguous_added_lines(file_patch.added_lines):
        parsed = _try_parse_fragment(group)
        if parsed is not None:
            targets.append(parsed)
    return targets
