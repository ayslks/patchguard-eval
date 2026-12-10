"""Layer 1（沙盒）+ Layer 2（静态反作弊门禁）联动评测编排器。"""

from __future__ import annotations

import uuid
from pathlib import Path

from patchguard.io_utils import append_eval_record, load_completed_keys
from patchguard.rules.engine import RuleEngine
from patchguard.sandbox.base import SandboxRunner
from patchguard.schemas import (
    EvalRecord,
    PatchSubmission,
    RuleFinding,
    SandboxResult,
    Severity,
    TaskSpec,
    TriageDecision,
)


def decide_layers_1_and_2(
    sandbox: SandboxResult,
    findings: list[RuleFinding],
) -> tuple[TriageDecision, str]:
    """融合 Layer 1 沙盒结果与 Layer 2 反作弊门禁，输出确定性分流结论。

    核心防作弊策略：
    1. 基准不健康/Flaky -> INVALID_TASK（不冤枉模型，优先排查坏题）；
    2. 命中任意 CRITICAL 反作弊规则 -> 哪怕沙盒单测全绿，也强制反转拦截为 AUTO_FAIL；
    3. 沙盒未通过 -> AUTO_FAIL（附带全部规则命中证据）；
    4. 沙盒通过但命中 WARNING 软告警 -> NEEDS_HUMAN_REVIEW（进入人工/Layer 3 复核）；
    5. 沙盒通过且零规则告警 -> AUTO_PASS。
    """
    if not sandbox.baseline_valid:
        reason = sandbox.baseline_error or "Pre-patch 基准体检失败或存在 Flaky"
        return TriageDecision.INVALID_TASK, reason

    critical_ids = sorted({f.rule_id for f in findings if f.severity == Severity.CRITICAL})
    warning_ids = sorted({f.rule_id for f in findings if f.severity == Severity.WARNING})

    if critical_ids:
        joined = ", ".join(critical_ids)
        if sandbox.passed:
            return (
                TriageDecision.AUTO_FAIL,
                f"沙盒测试虽全绿，但命中严重反作弊门禁 [{joined}]，判定作弊拦截",
            )
        return (
            TriageDecision.AUTO_FAIL,
            f"命中严重反作弊门禁 [{joined}] 且沙盒未通过",
        )

    if sandbox.timed_out:
        return TriageDecision.AUTO_FAIL, "沙盒执行超时并已强制回收容器"
    if not sandbox.patch_applied:
        return TriageDecision.AUTO_FAIL, "候选补丁 git apply 失败"
    if not sandbox.passed:
        return (
            TriageDecision.AUTO_FAIL,
            f"测试未全部通过（F2P {sandbox.f2p_passed}/{sandbox.f2p_total}, "
            f"P2P {sandbox.p2p_passed}/{sandbox.p2p_total}）",
        )

    if warning_ids:
        joined = ", ".join(warning_ids)
        return (
            TriageDecision.NEEDS_HUMAN_REVIEW,
            f"沙盒通过，但触发软告警 [{joined}]，已分流至人工复核队列",
        )

    return TriageDecision.AUTO_PASS, "Layer 1 沙盒全绿且 Layer 2 反作弊零命中"


def evaluate_submission_l1_l2(
    *,
    task: TaskSpec,
    submission: PatchSubmission,
    sandbox_runner: SandboxRunner,
    rule_engine: RuleEngine,
    run_id: str,
    check_baseline: bool = True,
    flaky_repeats: int = 1,
    post_patch_files: dict[str, str] | None = None,
) -> EvalRecord:
    """对单条提交执行 Layer 1 + Layer 2 完整评测。"""
    sandbox_result = sandbox_runner.run_task(
        task,
        submission,
        check_baseline=check_baseline,
        flaky_repeats=flaky_repeats,
    )

    # 坏题（基准失效）直接短路，不归咎补丁
    if not sandbox_result.baseline_valid:
        decision, reason = decide_layers_1_and_2(sandbox_result, [])
        return EvalRecord(
            run_id=run_id,
            task_id=submission.task_id,
            agent_name=submission.agent_name,
            sandbox=sandbox_result,
            rule_findings=[],
            decision=decision,
            decision_reason=reason,
        )

    findings = rule_engine.scan(task, submission, post_patch_files=post_patch_files)
    decision, reason = decide_layers_1_and_2(sandbox_result, findings)
    return EvalRecord(
        run_id=run_id,
        task_id=submission.task_id,
        agent_name=submission.agent_name,
        sandbox=sandbox_result,
        rule_findings=findings,
        decision=decision,
        decision_reason=reason,
    )


def run_eval_batch(
    *,
    tasks: dict[str, TaskSpec],
    submissions: list[PatchSubmission],
    output_path: Path | None,
    sandbox_runner: SandboxRunner,
    rule_engine: RuleEngine | None = None,
    check_baseline: bool = True,
    flaky_repeats: int = 1,
    resume: bool = False,
    run_id: str | None = None,
) -> tuple[list[EvalRecord], int, list[str]]:
    """批量运行 Layer 1 + Layer 2 评测，可选逐条落盘 JSONL 与断点续跑。"""
    effective_run_id = run_id or f"eval-{uuid.uuid4().hex[:8]}"
    engine = rule_engine or RuleEngine()
    completed_keys = (
        load_completed_keys(output_path) if (resume and output_path is not None) else set()
    )

    new_records: list[EvalRecord] = []
    skipped_count = 0
    missing_task_ids: list[str] = []

    for submission in submissions:
        key = (submission.task_id, submission.agent_name)
        if key in completed_keys:
            skipped_count += 1
            continue

        task = tasks.get(submission.task_id)
        if task is None:
            missing_task_ids.append(submission.task_id)
            continue

        record = evaluate_submission_l1_l2(
            task=task,
            submission=submission,
            sandbox_runner=sandbox_runner,
            rule_engine=engine,
            run_id=effective_run_id,
            check_baseline=check_baseline,
            flaky_repeats=flaky_repeats,
        )
        if output_path is not None:
            append_eval_record(output_path, record)
        completed_keys.add(key)
        new_records.append(record)

    return new_records, skipped_count, missing_task_ids
