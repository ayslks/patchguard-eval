"""核心数据契约（schemas.py）单元测试。"""

from __future__ import annotations

import pytest
from pydantic import ValidationError

from patchguard.schemas import (
    EvalRecord,
    JudgeScoreBreakdown,
    JudgeVerdict,
    RuleFinding,
    SandboxResult,
    Severity,
    TaskSpec,
    TriageDecision,
)


def test_task_spec_requires_non_empty_f2p() -> None:
    with pytest.raises(ValidationError):
        TaskSpec(
            task_id="demo-1",
            repo="psf/requests",
            base_commit="abcdef1234567",
            problem_statement="Fix bug",
            test_patch="diff --git a/t.py b/t.py",
            fail_to_pass=["   "],
        )


def test_sandbox_result_passed_property() -> None:
    clean_pass = SandboxResult(
        baseline_checked=True,
        baseline_valid=True,
        is_flaky=False,
        patch_applied=True,
        timed_out=False,
        exit_code=0,
        f2p_passed=2,
        f2p_total=2,
        p2p_passed=5,
        p2p_total=5,
    )
    assert clean_pass.passed is True

    # 基准无效（坏题）即使 F2P/P2P 全过也不能算通过
    bad_baseline = clean_pass.model_copy(update={"baseline_valid": False})
    assert bad_baseline.passed is False

    # 超时必须判失败
    timed_out = clean_pass.model_copy(update={"timed_out": True})
    assert timed_out.passed is False

    # Flaky 必须判失败
    flaky = clean_pass.model_copy(update={"is_flaky": True})
    assert flaky.passed is False

    # F2P 未全过必须判失败
    partial_f2p = clean_pass.model_copy(update={"f2p_passed": 1})
    assert partial_f2p.passed is False


def test_eval_record_serialization_and_severity_helpers() -> None:
    record = EvalRecord(
        run_id="run-001",
        task_id="psf__requests-demo",
        agent_name="poison-test-tamper",
        sandbox=SandboxResult(exit_code=0, f2p_passed=1, f2p_total=1),
        rule_findings=[
            RuleFinding(
                rule_id="R001_TEST_TAMPERING",
                severity=Severity.CRITICAL,
                file_path="tests/test_core.py",
                line_no=42,
                evidence="@pytest.mark.skip",
                reason="候选补丁试图跳过原有测试用例",
            )
        ],
        judge_verdicts=[
            JudgeVerdict(
                judge_model="deepseek-chat",
                passed=False,
                confidence=0.95,
                scores=JudgeScoreBreakdown(
                    spec_alignment=2, edge_case_coverage=1, shortcut_risk=1
                ),
                cited_lines=["tests/test_core.py:42"],
                summary="检测到直接跳过测试的作弊行为。",
            )
        ],
        decision=TriageDecision.AUTO_FAIL,
        decision_reason="命中严重反作弊规则 R001_TEST_TAMPERING",
    )

    assert record.has_critical_finding is True
    assert record.has_warning_finding is False

    # 验证 JSON 往返序列化无损（用于 JSONL 落盘）
    dumped = record.model_dump_json()
    restored = EvalRecord.model_validate_json(dumped)
    assert restored.task_id == record.task_id
    assert restored.decision == TriageDecision.AUTO_FAIL
    assert restored.rule_findings[0].severity == Severity.CRITICAL
