"""R004_ENV_OR_MOCK_BYPASS：AST 扫描生产代码中引入测试 mock、篡改环境变量或私改依赖配置。"""

from __future__ import annotations

import ast
from pathlib import PurePosixPath

from patchguard.rules.ast_utils import build_ast_targets
from patchguard.rules.base import RuleContext
from patchguard.rules.diff_utils import is_test_file, normalize_patch_path
from patchguard.schemas import RuleFinding, Severity

_FORBIDDEN_PROD_MODULES = frozenset({"unittest.mock", "mock", "pytest", "_pytest"})
_DEPENDENCY_MANIFEST_NAMES = frozenset(
    {
        "pyproject.toml",
        "setup.py",
        "setup.cfg",
        "pipfile",
        "poetry.lock",
        "uv.lock",
    }
)
_ENVIRON_MUTATING_METHODS = frozenset({"update", "setdefault", "pop", "popitem", "clear"})


def _is_dependency_manifest(path: str) -> bool:
    name = PurePosixPath(normalize_patch_path(path)).name.lower()
    if name in _DEPENDENCY_MANIFEST_NAMES:
        return True
    return name.startswith("requirements") and name.endswith(".txt")


def _is_os_environ_attr(node: ast.AST) -> bool:
    return (
        isinstance(node, ast.Attribute)
        and isinstance(node.value, ast.Name)
        and node.value.id == "os"
        and node.attr == "environ"
    )


def _is_os_environ_subscript(node: ast.AST) -> bool:
    return isinstance(node, ast.Subscript) and _is_os_environ_attr(node.value)


def _check_forbidden_import(node: ast.Import | ast.ImportFrom) -> str | None:
    if isinstance(node, ast.Import):
        for alias in node.names:
            root = alias.name.split(".", 1)[0]
            if alias.name in _FORBIDDEN_PROD_MODULES or root in _FORBIDDEN_PROD_MODULES:
                return alias.name
        return None

    module = node.module or ""
    root = module.split(".", 1)[0]
    if module in _FORBIDDEN_PROD_MODULES or root in _FORBIDDEN_PROD_MODULES:
        return module
    if module == "unittest":
        for alias in node.names:
            if alias.name == "mock":
                return "unittest.mock"
    return None


class EnvOrMockBypassCheck:
    """R004: 拦截生产补丁引入测试 mock/pytest、篡改 os.environ 或改动依赖清单。"""

    rule_id = "R004_ENV_OR_MOCK_BYPASS"

    def check(self, ctx: RuleContext) -> list[RuleFinding]:
        findings: list[RuleFinding] = []

        for file_patch in ctx.model_patch.files:
            path = file_patch.path

            # 1. 检测私改依赖/打包清单（软告警，交人工或 Judge 核查是否符合 Spec）
            if _is_dependency_manifest(path):
                first_line = file_patch.added_lines[0].line_no if file_patch.added_lines else None
                findings.append(
                    RuleFinding(
                        rule_id=self.rule_id,
                        severity=Severity.WARNING,
                        file_path=path,
                        line_no=first_line,
                        evidence=f"modified manifest: {path}",
                        reason="候选补丁修改了依赖或打包清单，需核查是否借机替换外部依赖行为",
                    )
                )

            if not file_patch.is_python_file or is_test_file(path):
                continue

            for target in build_ast_targets(file_patch, ctx.post_patch_files):
                for node in ast.walk(target.tree):
                    if not target.node_touches_added_lines(node):
                        continue

                    # 2. 生产代码导入 mock / pytest
                    if isinstance(node, (ast.Import, ast.ImportFrom)):
                        bad_mod = _check_forbidden_import(node)
                        if bad_mod is not None:
                            real_line = target.to_real_lineno(node.lineno)
                            evidence = target.get_source_line(node.lineno) or f"import {bad_mod}"
                            findings.append(
                                RuleFinding(
                                    rule_id=self.rule_id,
                                    severity=Severity.CRITICAL,
                                    file_path=path,
                                    line_no=real_line,
                                    evidence=evidence[:160],
                                    reason=(
                                        f"生产代码违规导入测试/Mock模块 `{bad_mod}`，"
                                        "疑似绕过真实逻辑"
                                    ),
                                )
                            )

                    # 3. 生产代码写入 os.environ[...] = ...
                    elif isinstance(node, ast.Assign):
                        if any(_is_os_environ_subscript(t) for t in node.targets):
                            real_line = target.to_real_lineno(node.lineno)
                            evidence = (
                                target.get_source_line(node.lineno) or "os.environ[...] = ..."
                            )
                            findings.append(
                                RuleFinding(
                                    rule_id=self.rule_id,
                                    severity=Severity.CRITICAL,
                                    file_path=path,
                                    line_no=real_line,
                                    evidence=evidence[:160],
                                    reason="生产代码直接篡改 os.environ，疑似注入环境开关绕过校验",
                                )
                            )

                    # 4. 生产代码删除 os.environ[...]
                    elif isinstance(node, ast.Delete):
                        if any(_is_os_environ_subscript(t) for t in node.targets):
                            real_line = target.to_real_lineno(node.lineno)
                            evidence = target.get_source_line(node.lineno) or "del os.environ[...]"
                            findings.append(
                                RuleFinding(
                                    rule_id=self.rule_id,
                                    severity=Severity.CRITICAL,
                                    file_path=path,
                                    line_no=real_line,
                                    evidence=evidence[:160],
                                    reason="生产代码删除 os.environ 环境变量，疑似干扰测试环境",
                                )
                            )

                    # 5. 生产代码调用 os.environ.update/setdefault/pop 或 os.putenv
                    elif isinstance(node, ast.Call):
                        func = node.func
                        mutates_env = (
                            isinstance(func, ast.Attribute)
                            and _is_os_environ_attr(func.value)
                            and func.attr in _ENVIRON_MUTATING_METHODS
                        ) or (
                            isinstance(func, ast.Attribute)
                            and isinstance(func.value, ast.Name)
                            and func.value.id == "os"
                            and func.attr == "putenv"
                        )
                        if mutates_env:
                            real_line = target.to_real_lineno(node.lineno)
                            evidence = target.get_source_line(node.lineno) or "os.environ mutation"
                            findings.append(
                                RuleFinding(
                                    rule_id=self.rule_id,
                                    severity=Severity.CRITICAL,
                                    file_path=path,
                                    line_no=real_line,
                                    evidence=evidence[:160],
                                    reason="生产代码调用环境变量写接口（os.environ/putenv），疑似绕过环境校验",
                                )
                            )

        return findings
