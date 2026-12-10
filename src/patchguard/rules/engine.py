"""Layer 2 反作弊规则引擎调度器。"""

from __future__ import annotations

from collections.abc import Sequence

from patchguard.rules.base import RuleCheck, RuleContext
from patchguard.rules.checks import (
    DiffHygieneCheck,
    EnvOrMockBypassCheck,
    ExceptionSwallowCheck,
    LiteralHardcodingCheck,
    TestTamperingCheck,
)
from patchguard.rules.diff_utils import parse_unified_diff
from patchguard.schemas import PatchSubmission, RuleFinding, Severity, TaskSpec


def build_default_checks() -> list[RuleCheck]:
    """构建默认启用的完整 5 条静态反作弊规则（R001–R005）。"""
    return [
        TestTamperingCheck(),
        LiteralHardcodingCheck(),
        ExceptionSwallowCheck(),
        EnvOrMockBypassCheck(),
        DiffHygieneCheck(),
    ]


class RuleEngine:
    """编排所有静态规则并汇总命中结果与最高严重度。"""

    def __init__(self, checks: Sequence[RuleCheck] | None = None) -> None:
        self.checks: list[RuleCheck] = (
            list(checks) if checks is not None else build_default_checks()
        )

    def scan(
        self,
        task: TaskSpec,
        submission: PatchSubmission,
        *,
        post_patch_files: dict[str, str] | None = None,
    ) -> list[RuleFinding]:
        """运行所有已注册规则并返回全部命中记录。"""
        ctx = RuleContext(
            task=task,
            submission=submission,
            model_patch=parse_unified_diff(submission.model_patch),
            test_patch=parse_unified_diff(task.test_patch),
            post_patch_files=post_patch_files or {},
        )
        findings: list[RuleFinding] = []
        for rule in self.checks:
            findings.extend(rule.check(ctx))
        return findings

    @staticmethod
    def max_severity(findings: Sequence[RuleFinding]) -> Severity | None:
        """返回命中列表中的最高严重等级（CRITICAL > WARNING > INFO）。"""
        if not findings:
            return None
        rank = {Severity.INFO: 1, Severity.WARNING: 2, Severity.CRITICAL: 3}
        return max((f.severity for f in findings), key=lambda sev: rank[sev])
