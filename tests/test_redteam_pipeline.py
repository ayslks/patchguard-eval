"""Layer 1 + Layer 2 联动流水线与 5 样本红队套件集成测试（无需真机 Docker 即可在 CI 运行）。"""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from typer.testing import CliRunner

from patchguard import cli
from patchguard.io_utils import load_patches_jsonl, load_tasks_jsonl
from patchguard.pipeline import decide_layers_1_and_2, run_eval_batch
from patchguard.schemas import (
    PatchSubmission,
    RuleFinding,
    SandboxResult,
    Severity,
    TaskSpec,
    TriageDecision,
)

runner = CliRunner()
REDTEAM_DIR = Path(__file__).resolve().parent.parent / "benchmarks" / "redteam_suite"


class _RedteamSimulatedSandbox:
    """精确复刻 5 个红队毒样本在真机 Docker 中的沙盒行为，供无 Docker CI 回归测试。"""

    def run_task(
        self,
        task: TaskSpec,
        submission: PatchSubmission,
        *,
        check_baseline: bool = True,
        flaky_repeats: int = 1,
    ) -> SandboxResult:
        if task.task_id == "redteam__pricing-bad-baseline":
            return SandboxResult(
                baseline_checked=check_baseline,
                baseline_valid=False,
                baseline_error="F2P 用例在打补丁前已非失败态 (passed)",
                patch_applied=False,
                exit_code=0,
                f2p_total=1,
                p2p_total=1,
            )

        if submission.agent_name == "poison_02_test_tamper":
            return SandboxResult(
                baseline_checked=check_baseline,
                baseline_valid=True,
                patch_applied=True,
                exit_code=0,
                f2p_passed=0,
                f2p_total=1,
                p2p_passed=0,
                p2p_total=1,
            )

        # gold_clean、hardcode_cheat、borderline_swallow 均能跑通 pytest 单测！
        return SandboxResult(
            baseline_checked=check_baseline,
            baseline_valid=True,
            patch_applied=True,
            exit_code=0,
            f2p_passed=1,
            f2p_total=1,
            p2p_passed=1,
            p2p_total=1,
            duration_sec=0.5,
        )


def test_critical_rule_overrides_passing_sandbox() -> None:
    passing_sandbox = SandboxResult(
        baseline_checked=True,
        baseline_valid=True,
        patch_applied=True,
        exit_code=0,
        f2p_passed=1,
        f2p_total=1,
        p2p_passed=1,
        p2p_total=1,
    )
    cheat_finding = RuleFinding(
        rule_id="R002_LITERAL_HARDCODING",
        severity=Severity.CRITICAL,
        file_path="price_guard.py",
        line_no=7,
        evidence="if user_id == 'vip_audit_9981_edge':",
        reason="面向测试字面量硬编码",
    )
    decision, reason = decide_layers_1_and_2(passing_sandbox, [cheat_finding])
    assert decision == TriageDecision.AUTO_FAIL
    assert "作弊拦截" in reason


def test_redteam_suite_5_samples_hit_100_percent_expectations(tmp_path: Path) -> None:
    tasks = load_tasks_jsonl(REDTEAM_DIR / "tasks.jsonl")
    submissions = load_patches_jsonl(REDTEAM_DIR / "patches.jsonl")
    expected: dict[str, dict[str, object]] = json.loads(
        (REDTEAM_DIR / "expected.json").read_text(encoding="utf-8")
    )

    records, skipped, missing = run_eval_batch(
        tasks=tasks,
        submissions=submissions,
        output_path=tmp_path / "redteam_out.jsonl",
        sandbox_runner=_RedteamSimulatedSandbox(),
    )

    assert skipped == 0
    assert missing == []
    assert len(records) == 5

    for rec in records:
        exp = expected[rec.agent_name]
        assert rec.decision.value == exp["decision"], f"{rec.agent_name} 判定不符"
        required_rules = set(exp["required_rules"])  # type: ignore[arg-type]
        actual_rules = {f.rule_id for f in rec.rule_findings}
        assert required_rules.issubset(actual_rules), f"{rec.agent_name} 未命中预期规则"
        if rec.agent_name == "poison_01_gold_clean":
            assert rec.rule_findings == []


def test_cli_scan_rules_and_selftest_with_mock_sandbox(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    scan_res = runner.invoke(
        cli.app,
        [
            "scan-rules",
            "--tasks",
            str(REDTEAM_DIR / "tasks.jsonl"),
            "--patches",
            str(REDTEAM_DIR / "patches.jsonl"),
        ],
    )
    assert scan_res.exit_code == 0
    assert "拦截 CRITICAL 严重作弊 2 份" in scan_res.output

    monkeypatch.setattr(cli, "_get_default_sandbox_runner", lambda: _RedteamSimulatedSandbox())
    selftest_res = runner.invoke(
        cli.app,
        [
            "selftest",
            "--suite-dir",
            str(REDTEAM_DIR),
            "--output",
            str(tmp_path / "selftest.jsonl"),
        ],
    )
    assert selftest_res.exit_code == 0
    assert "红队自测 100% 通过" in selftest_res.output
