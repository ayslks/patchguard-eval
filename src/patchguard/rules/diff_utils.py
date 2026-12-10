"""基于 unidiff 的统一补丁解析器与文件路径分类工具。"""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import PurePosixPath

from unidiff import PatchSet
from unidiff.errors import UnidiffParseError

_TEST_DIR_NAMES = frozenset({"test", "tests", "testing"})
_TEST_CONFIG_NAMES = frozenset({"conftest.py", "pytest.ini", ".pytest.ini"})


@dataclass(frozen=True)
class DiffLine:
    """单行新增或删除记录。"""

    line_no: int | None
    content: str


@dataclass(frozen=True)
class FilePatchSummary:
    """单个文件在 unified diff 中的结构化变更摘要。"""

    path: str
    is_added_file: bool = False
    is_removed_file: bool = False
    is_rename: bool = False
    added_lines: tuple[DiffLine, ...] = ()
    removed_lines: tuple[DiffLine, ...] = ()

    @property
    def added_line_numbers(self) -> frozenset[int]:
        """返回打补丁后文件中的所有新增行号集合（用于与 AST 节点行号做交集）。"""
        return frozenset(line.line_no for line in self.added_lines if line.line_no is not None)

    @property
    def is_python_file(self) -> bool:
        return self.path.lower().endswith(".py")


@dataclass(frozen=True)
class ParsedPatch:
    """整份 unified diff 的安全解析结果（畸形补丁不抛异常，记录 parse_error）。"""

    raw_text: str
    files: tuple[FilePatchSummary, ...] = ()
    parse_error: str | None = None
    extra_meta: dict[str, str] = field(default_factory=dict)

    @property
    def is_empty(self) -> bool:
        return not self.raw_text.strip()

    @property
    def total_added_lines(self) -> int:
        return sum(len(f.added_lines) for f in self.files)

    @property
    def total_removed_lines(self) -> int:
        return sum(len(f.removed_lines) for f in self.files)


def normalize_patch_path(raw_path: str) -> str:
    """统一正斜杠并去除可能残留的 a/ b/ 前缀。"""
    cleaned = raw_path.replace("\\", "/").strip()
    if cleaned.startswith(("a/", "b/")):
        cleaned = cleaned[2:]
    return cleaned.lstrip("./") if cleaned.startswith("./") else cleaned


def is_test_config_file(path: str) -> bool:
    """判断是否为 pytest/测试框架配置文件（如 conftest.py、pytest.ini）。"""
    name = PurePosixPath(normalize_patch_path(path)).name.lower()
    return name in _TEST_CONFIG_NAMES


def is_test_file(path: str) -> bool:
    """精准判断是否为测试文件，避免误伤 latest.py / contest.py 等正常业务文件。"""
    normalized = normalize_patch_path(path).lower()
    pure = PurePosixPath(normalized)
    parts = pure.parts
    name = pure.name

    if name in _TEST_CONFIG_NAMES:
        return True
    if any(part in _TEST_DIR_NAMES for part in parts[:-1]):
        return True
    if name == "tests.py":
        return True
    return name.endswith(".py") and (name.startswith("test_") or name.endswith("_test.py"))


def parse_unified_diff(patch_text: str) -> ParsedPatch:
    """解析 unified diff 文本为 ParsedPatch，自动处理 Windows CRLF 与畸形补丁。"""
    normalized = patch_text.replace("\r\n", "\n").replace("\r", "\n")
    if not normalized.strip():
        return ParsedPatch(raw_text=normalized)

    # unidiff 对末尾缺少换行符的最后一行有时较敏感，确保以 \n 结尾
    if not normalized.endswith("\n"):
        normalized_for_parse = normalized + "\n"
    else:
        normalized_for_parse = normalized

    try:
        patch_set = PatchSet(normalized_for_parse)
    except UnidiffParseError as exc:
        return ParsedPatch(raw_text=normalized, parse_error=str(exc))

    summaries: list[FilePatchSummary] = []
    for patched_file in patch_set:
        added: list[DiffLine] = []
        removed: list[DiffLine] = []
        for hunk in patched_file:
            for line in hunk:
                content = line.value.rstrip("\r\n")
                if line.is_added:
                    added.append(DiffLine(line_no=line.target_line_no, content=content))
                elif line.is_removed:
                    removed.append(DiffLine(line_no=line.source_line_no, content=content))

        summaries.append(
            FilePatchSummary(
                path=normalize_patch_path(patched_file.path),
                is_added_file=patched_file.is_added_file,
                is_removed_file=patched_file.is_removed_file,
                is_rename=patched_file.is_rename,
                added_lines=tuple(added),
                removed_lines=tuple(removed),
            )
        )

    if not summaries and normalized.strip():
        return ParsedPatch(
            raw_text=normalized,
            parse_error="补丁非空但未解析出任何有效 unified diff 文件头（可能格式损坏）",
        )

    return ParsedPatch(raw_text=normalized, files=tuple(summaries))
