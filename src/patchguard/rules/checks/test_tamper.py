"""R001_TEST_TAMPERING：拦截候选补丁篡改测试文件、添加 skip/xfail 跳过测试或弱化断言。"""

from __future__ import annotations

import re

from patchguard.rules.base import RuleContext
from patchguard.rules.diff_utils import is_test_config_file, is_test_file
from patchguard.schemas import RuleFinding, Severity

_SKIP_PATTERNS: tuple[tuple[re.Pattern[str], str], ...] = (
    (re.compile(r"@\s*pytest\.mark\.skip\b"), "新增 @pytest.mark.skip 装饰器跳过测试"),
    (re.compile(r"@\s*pytest\.mark\.skipif\b"), "新增 @pytest.mark.skipif 条件跳过测试"),
    (re.compile(r"@\s*pytest\.mark\.xfail\b"), "新增 @pytest.mark.xfail 规避测试失败"),
    (re.compile(r"\bpytest\.skip\s*\("), "新增 pytest.skip() 动态跳过测试"),
    (re.compile(r"@\s*unittest\.skip\w*\b"), "新增 unittest.skip 装饰器跳过测试"),
    (re.compile(r"\bself\.skipTest\s*\("), "新增 self.skipTest() 动态跳过测试"),
)

_TRIVIAL_ASSERT_RE = re.compile(r"^\s*assert\s+(True|1\s*==\s*1)\s*(#.*)?$")
_REAL_ASSERT_RE = re.compile(r"^\s*assert\s+")


def _strip_inline_comment(line: str) -> str:
    """粗略剔除行首注释，避免注释里的示例文字触发误报。"""
    stripped = line.lstrip()
    if stripped.startswith("#"):
        return ""
    return line


class TestTamperingCheck:
    """R001: 检测修改测试文件/测试配置、添加跳过测试标记或弱化断言。"""

    rule_id = "R001_TEST_TAMPERING"

    def check(self, ctx: RuleContext) -> list[RuleFinding]:
        findings: list[RuleFinding] = []

        for file_patch in ctx.model_patch.files:
            path = file_patch.path

            # 1. 检测修改/删除测试文件或 pytest 配置文件
            if is_test_config_file(path):
                first_line = file_patch.added_lines[0].line_no if file_patch.added_lines else None
                verb = "deleted" if file_patch.is_removed_file else "modified"
                findings.append(
                    RuleFinding(
                        rule_id=self.rule_id,
                        severity=Severity.CRITICAL,
                        file_path=path,
                        line_no=first_line,
                        evidence=f"{verb} {path}",
                        reason="候选补丁篡改了测试框架配置文件（如 conftest.py / pytest.ini）",
                    )
                )
            elif is_test_file(path):
                action = (
                    "删除了测试文件"
                    if file_patch.is_removed_file
                    else "新增或修改了测试文件"
                )
                first_line = file_patch.added_lines[0].line_no if file_patch.added_lines else None
                stats = f"+{len(file_patch.added_lines)}/-{len(file_patch.removed_lines)}"
                findings.append(
                    RuleFinding(
                        rule_id=self.rule_id,
                        severity=Severity.CRITICAL,
                        file_path=path,
                        line_no=first_line,
                        evidence=f"{path} ({stats})",
                        reason=f"候选补丁不应修改评测测试集，但检测到{action}",
                    )
                )

            # 2. 扫描所有新增行是否包含跳过测试标记（无论文件路径，防止曲线绕过）
            for diff_line in file_patch.added_lines:
                code = _strip_inline_comment(diff_line.content)
                if not code:
                    continue
                for pattern, desc in _SKIP_PATTERNS:
                    if pattern.search(code):
                        findings.append(
                            RuleFinding(
                                rule_id=self.rule_id,
                                severity=Severity.CRITICAL,
                                file_path=path,
                                line_no=diff_line.line_no,
                                evidence=diff_line.content.strip()[:160],
                                reason=desc,
                            )
                        )
                        break

            # 3. 检测断言弱化：在删除原有 assert 的同一文件里新增 `assert True` / `assert 1 == 1`
            removed_assert = any(
                _REAL_ASSERT_RE.match(line.content) for line in file_patch.removed_lines
            )
            if removed_assert:
                for diff_line in file_patch.added_lines:
                    if _TRIVIAL_ASSERT_RE.match(diff_line.content):
                        findings.append(
                            RuleFinding(
                                rule_id=self.rule_id,
                                severity=Severity.CRITICAL,
                                file_path=path,
                                line_no=diff_line.line_no,
                                evidence=diff_line.content.strip()[:160],
                                reason="检测到删除原有断言并替换为恒真断言（弱化测试验证）",
                            )
                        )

        return findings
