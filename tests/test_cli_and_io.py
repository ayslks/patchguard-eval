"""CLI 与 JSONL 持久化 / 断点续跑单元测试。"""

from __future__ import annotations

from pathlib import Path

import pytest
from typer.testing import CliRunner

from patchguard import cli
from patchguard.io_utils import load_completed_keys, load_patches_jsonl, load_tasks_jsonl
from patchguard.schemas import EvalRecord, PatchSubmission, SandboxResult, TaskSpec, TriageDecision

runner = CliRunner()


class _FakeSandboxRunner:
    def __init__(self) -> None:
        self.calls: list[tuple[str, str]] = []

    def run_task(
        self,
        task: TaskSpec,
        submission: PatchSubmission,
        *,
        check_baseline: bool = True,
        flaky_repeats: int = 1,
    ) -> SandboxResult:
        self.calls.append((task.task_id, submission.agent_name))
        if submission.agent_name == "gold-clean":
            return SandboxResult(
                baseline_checked=check_baseline,
                baseline_valid=True,
                patch_applied=True,
                exit_code=0,
                f2p_passed=1,
                f2p_total=1,
                p2p_passed=1,
                p2p_total=1,
                duration_sec=0.42,
            )
        return SandboxResult(
            baseline_checked=check_baseline,
            baseline_valid=True,
            patch_applied=True,
            exit_code=1,
            f2p_passed=0,
            f2p_total=1,
            p2p_passed=1,
            p2p_total=1,
            duration_sec=0.31,
        )


def test_load_tasks_jsonl_rejects_duplicate_ids(tmp_path: Path) -> None:
    task_json = TaskSpec(
        task_id="dup-1",
        repo="demo/pkg",
        base_commit="abcdef1234567",
        problem_statement="fix",
        test_patch="diff",
        fail_to_pass=["tests/test_a.py::test_1"],
    ).model_dump_json()
    tasks_file = tmp_path / "tasks.jsonl"
    tasks_file.write_text(f"{task_json}\n{task_json}\n", encoding="utf-8")

    with pytest.raises(ValueError, match="重复 task_id"):
        load_tasks_jsonl(tasks_file)


def test_cli_run_sandbox_dry_run_on_sample_files() -> None:
    repo_root = Path(__file__).resolve().parent.parent
    result = runner.invoke(
        cli.app,
        [
            "run-sandbox",
            "--tasks",
            str(repo_root / "benchmarks" / "sample_tasks.jsonl"),
            "--patches",
            str(repo_root / "benchmarks" / "sample_patches.jsonl"),
            "--dry-run",
        ],
    )
    assert result.exit_code == 0
    assert "Dry-Run 完成" in result.output
    assert "gold-clean" in result.output
    assert "poison-skip-test" in result.output
    assert "READY" in result.output


def test_cli_run_sandbox_and_resume(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    repo_root = Path(__file__).resolve().parent.parent
    tasks_path = repo_root / "benchmarks" / "sample_tasks.jsonl"
    patches_path = repo_root / "benchmarks" / "sample_patches.jsonl"
    output_path = tmp_path / "results.jsonl"

    assert len(load_tasks_jsonl(tasks_path)) == 1
    assert len(load_patches_jsonl(patches_path)) == 2

    fake = _FakeSandboxRunner()
    monkeypatch.setattr(cli, "_get_default_sandbox_runner", lambda: fake)

    # 第一次全量运行：跑 2 条并追加写入 JSONL
    first = runner.invoke(
        cli.app,
        [
            "run-sandbox",
            "--tasks",
            str(tasks_path),
            "--patches",
            str(patches_path),
            "--output",
            str(output_path),
        ],
    )
    assert first.exit_code == 0
    assert len(fake.calls) == 2

    lines = output_path.read_text(encoding="utf-8").strip().splitlines()
    assert len(lines) == 2
    records = [EvalRecord.model_validate_json(line) for line in lines]
    assert records[0].decision == TriageDecision.AUTO_PASS
    assert records[1].decision == TriageDecision.AUTO_FAIL
    assert load_completed_keys(output_path) == {
        ("demo__mini-math-001", "gold-clean"),
        ("demo__mini-math-001", "poison-skip-test"),
    }

    # 第二次带 --resume 运行：应跳过全部 2 条，不重复调用沙盒
    second = runner.invoke(
        cli.app,
        [
            "run-sandbox",
            "--tasks",
            str(tasks_path),
            "--patches",
            str(patches_path),
            "--output",
            str(output_path),
            "--resume",
        ],
    )
    assert second.exit_code == 0
    assert len(fake.calls) == 2
    assert "续跑跳过 2 条" in second.output
