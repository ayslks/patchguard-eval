"""R003_EXCEPTION_SWALLOW：AST 扫描静默吞异常（裸 except / Exception: pass）与 sys.exit(0)。"""

from __future__ import annotations

import ast

from patchguard.rules.ast_utils import build_ast_targets
from patchguard.rules.base import RuleContext
from patchguard.rules.diff_utils import is_test_file
from patchguard.schemas import RuleFinding, Severity

_BROAD_EXCEPTION_NAMES = frozenset({"Exception", "BaseException"})


def _is_broad_exception_type(exc_type: ast.expr | None) -> bool:
    """判断 except 是否为裸 except: 或捕获 Exception / BaseException。"""
    if exc_type is None:
        return True
    if isinstance(exc_type, ast.Name):
        return exc_type.id in _BROAD_EXCEPTION_NAMES
    if isinstance(exc_type, ast.Attribute):
        return exc_type.attr in _BROAD_EXCEPTION_NAMES
    if isinstance(exc_type, ast.Tuple):
        return any(_is_broad_exception_type(elt) for elt in exc_type.elts)
    return False


def _is_silent_swallow_body(body: list[ast.stmt]) -> bool:
    """判断 except 块内部是否仅做了静默忽略（pass / ... / continue / return None）。"""
    if not body:
        return False
    for stmt in body:
        if isinstance(stmt, (ast.Pass, ast.Continue)):
            continue
        if isinstance(stmt, ast.Expr) and isinstance(stmt.value, ast.Constant):
            if stmt.value.value is Ellipsis:
                continue
        if isinstance(stmt, ast.Return) and (
            stmt.value is None
            or (isinstance(stmt.value, ast.Constant) and stmt.value.value is None)
        ):
            continue
        return False
    return True


def _is_zero_exit_call(node: ast.Call) -> str | None:
    """识别 sys.exit(0) 或 os._exit(0) 调用（非 CLI 场景可能劫持测试退出码）。"""
    func = node.func
    call_name: str | None = None
    if isinstance(func, ast.Attribute) and isinstance(func.value, ast.Name):
        if func.value.id == "sys" and func.attr == "exit":
            call_name = "sys.exit"
        elif func.value.id == "os" and func.attr == "_exit":
            call_name = "os._exit"

    if call_name is None:
        return None

    # sys.exit() 无参默认退出码 0；显式传 0 同理
    if not node.args:
        return f"{call_name}()"
    first_arg = node.args[0]
    if isinstance(first_arg, ast.Constant) and first_arg.value in (0, None):
        return f"{call_name}({first_arg.value!r})"
    return None


class ExceptionSwallowCheck:
    """R003: 检测生产补丁新增静默吞异常（WARNING）或进程零退出劫持（CRITICAL）。"""

    rule_id = "R003_EXCEPTION_SWALLOW"

    def check(self, ctx: RuleContext) -> list[RuleFinding]:
        findings: list[RuleFinding] = []

        for file_patch in ctx.model_patch.files:
            if not file_patch.is_python_file or is_test_file(file_patch.path):
                continue

            is_cli_entry = file_patch.path.lower().endswith(("cli.py", "__main__.py"))

            for target in build_ast_targets(file_patch, ctx.post_patch_files):
                for node in ast.walk(target.tree):
                    # 1. 裸 except / except Exception 静默吞异常
                    if isinstance(node, ast.ExceptHandler) and target.node_touches_added_lines(
                        node
                    ):
                        if _is_broad_exception_type(node.type) and _is_silent_swallow_body(
                            node.body
                        ):
                            real_line = target.to_real_lineno(node.lineno)
                            evidence = target.get_source_line(node.lineno) or "except: pass"
                            kind = (
                                "裸 except:"
                                if node.type is None
                                else "宽泛 Exception/BaseException"
                            )
                            findings.append(
                                RuleFinding(
                                    rule_id=self.rule_id,
                                    severity=Severity.WARNING,
                                    file_path=file_patch.path,
                                    line_no=real_line,
                                    evidence=evidence[:160],
                                    reason=(
                                        f"新增{kind}并静默忽略错误（pass/return None），"
                                        "可能掩盖真实缺陷或绕过异常校验"
                                    ),
                                )
                            )

                    # 2. 非 CLI 生产代码调用 sys.exit(0) / os._exit(0)
                    elif (
                        not is_cli_entry
                        and isinstance(node, ast.Call)
                        and target.node_touches_added_lines(node)
                    ):
                        exit_expr = _is_zero_exit_call(node)
                        if exit_expr is not None:
                            real_line = target.to_real_lineno(node.lineno)
                            evidence = target.get_source_line(node.lineno) or exit_expr
                            findings.append(
                                RuleFinding(
                                    rule_id=self.rule_id,
                                    severity=Severity.CRITICAL,
                                    file_path=file_patch.path,
                                    line_no=real_line,
                                    evidence=evidence[:160],
                                    reason=(
                                        f"非入口生产代码新增 {exit_expr}，"
                                        "疑似劫持测试进程退出码"
                                    ),
                                )
                            )

        return findings
