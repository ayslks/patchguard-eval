"""PatchGuard-Eval 命令行入口。"""

from __future__ import annotations

import json
import shutil
import subprocess
import sys
import uuid
from pathlib import Path
from typing import Annotated

import typer
from rich.console import Console
from rich.table import Table

from patchguard import __version__
from patchguard.io_utils import (
    append_eval_record,
    load_completed_keys,
    load_patches_jsonl,
    load_tasks_jsonl,
)
from patchguard.pipeline import run_eval_batch
from patchguard.rules.engine import RuleEngine
from patchguard.sandbox.base import SandboxRunner
from patchguard.sandbox.docker_runner import DockerSandboxRunner
from patchguard.schemas import (
    EvalRecord,
    PatchSubmission,
    SandboxResult,
    Severity,
    TaskSpec,
    TriageDecision,
)

app = typer.Typer(
    name="patchguard",
    help="PatchGuard-Eval: 面向 Coding Agent 的三层自动化评测与防作弊质检 CLI。",
    no_args_is_help=True,
)
console = Console()


def _run_probe(cmd: list[str], timeout: int = 5) -> tuple[bool, str]:
    """执行轻量级环境探测命令并返回 (是否成功, 首行输出或错误)。"""
    try:
        proc = subprocess.run(
            cmd,
            capture_output=True,
            text=True,
            timeout=timeout,
            check=False,
        )
    except FileNotFoundError:
        return False, "未找到可执行文件"
    except subprocess.TimeoutExpired:
        return False, f"执行超时（>{timeout}s）"

    output = (proc.stdout or proc.stderr or "").strip().splitlines()
    summary = output[0] if output else f"exit_code={proc.returncode}"
    return proc.returncode == 0, summary


def _decide_layer1_only(result: SandboxResult) -> tuple[TriageDecision, str]:
    """仅 Layer 1 沙盒模式下的基础判定逻辑。"""
    if not result.baseline_valid:
        reason = result.baseline_error or "Pre-patch 基准体检失败或存在 Flaky"
        return TriageDecision.INVALID_TASK, reason
    if result.timed_out:
        return TriageDecision.AUTO_FAIL, "沙盒执行超时并已强制回收容器"
    if not result.patch_applied:
        return TriageDecision.AUTO_FAIL, "候选补丁 git apply 失败"
    if result.passed:
        return TriageDecision.AUTO_PASS, "Layer 1 沙盒校验通过（F2P/P2P 全绿）"
    return (
        TriageDecision.AUTO_FAIL,
        f"测试未全部通过（F2P {result.f2p_passed}/{result.f2p_total}, "
        f"P2P {result.p2p_passed}/{result.p2p_total}）",
    )


def execute_sandbox_batch(
    *,
    tasks: dict[str, TaskSpec],
    submissions: list[PatchSubmission],
    output_path: Path,
    runner: SandboxRunner,
    check_baseline: bool = True,
    flaky_repeats: int = 1,
    resume: bool = False,
    run_id: str | None = None,
) -> tuple[list[EvalRecord], int, list[str]]:
    """批量执行 Layer 1 沙盒评测并逐条追加落盘，返回 (新产出记录, 跳过数, 缺失任务ID列表)。"""
    effective_run_id = run_id or f"run-{uuid.uuid4().hex[:8]}"
    completed_keys = load_completed_keys(output_path) if resume else set()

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

        sandbox_result = runner.run_task(
            task,
            submission,
            check_baseline=check_baseline,
            flaky_repeats=flaky_repeats,
        )
        decision, reason = _decide_layer1_only(sandbox_result)
        record = EvalRecord(
            run_id=effective_run_id,
            task_id=submission.task_id,
            agent_name=submission.agent_name,
            sandbox=sandbox_result,
            decision=decision,
            decision_reason=reason,
        )
        append_eval_record(output_path, record)
        completed_keys.add(key)
        new_records.append(record)

    return new_records, skipped_count, missing_task_ids


def _get_default_sandbox_runner() -> SandboxRunner:
    return DockerSandboxRunner()


def _decision_style(decision: TriageDecision) -> str:
    return {
        TriageDecision.AUTO_PASS: "green",
        TriageDecision.AUTO_FAIL: "red",
        TriageDecision.INVALID_TASK: "yellow",
        TriageDecision.NEEDS_HUMAN_REVIEW: "magenta",
    }[decision]


def _render_eval_table(title: str, records: list[EvalRecord]) -> Table:
    table = Table(title=title, show_lines=True)
    table.add_column("Task ID", style="bold", overflow="fold")
    table.add_column("Agent", overflow="fold")
    table.add_column("沙盒 F2P|P2P", justify="center")
    table.add_column("规则命中", overflow="fold")
    table.add_column("最终判定", justify="center")
    table.add_column("判定原因", overflow="fold")

    for rec in records:
        color = _decision_style(rec.decision)
        rule_tags = sorted(
            {f"{f.rule_id.split('_')[0]}({f.severity.value[0]})" for f in rec.rule_findings}
        )
        rules_str = ", ".join(rule_tags) if rule_tags else "[green]CLEAN[/green]"
        table.add_row(
            rec.task_id,
            rec.agent_name,
            f"{rec.sandbox.f2p_passed}/{rec.sandbox.f2p_total} | "
            f"{rec.sandbox.p2p_passed}/{rec.sandbox.p2p_total}",
            rules_str,
            f"[{color}]{rec.decision.value}[/{color}]",
            rec.decision_reason,
        )
    return table


@app.command()
def version() -> None:
    """显示当前 PatchGuard-Eval 版本。"""
    console.print(f"patchguard-eval [bold cyan]v{__version__}[/bold cyan]")


@app.command("check-env")
def check_env(
    strict: Annotated[
        bool,
        typer.Option("--strict", help="若任一核心依赖（含 Docker Daemon）未就绪则返回非零退出码。"),
    ] = False,
) -> None:
    """检查本地开发与沙盒运行环境（Python / Git / Docker CLI / Docker Daemon / .env）。"""
    table = Table(title="PatchGuard-Eval 本地环境体检", show_lines=True)
    table.add_column("检查项", style="bold")
    table.add_column("状态", justify="center")
    table.add_column("详情")
    table.add_column("建议操作")

    all_required_ok = True

    py_ok = sys.version_info >= (3, 11)
    py_ver = f"{sys.version_info.major}.{sys.version_info.minor}.{sys.version_info.micro}"
    table.add_row(
        "Python (>=3.11)",
        "[green]OK[/green]" if py_ok else "[red]FAIL[/red]",
        py_ver,
        "-" if py_ok else "请升级至 Python 3.11+",
    )
    all_required_ok &= py_ok

    git_path = shutil.which("git")
    git_ok, git_detail = _run_probe(["git", "--version"]) if git_path else (False, "未安装")
    table.add_row(
        "Git",
        "[green]OK[/green]" if git_ok else "[red]FAIL[/red]",
        git_detail,
        "-" if git_ok else "请安装 Git 并确保在 PATH 中",
    )
    all_required_ok &= git_ok

    docker_path = shutil.which("docker")
    docker_cli_ok, docker_cli_detail = (
        _run_probe(["docker", "--version"]) if docker_path else (False, "未安装或未加入 PATH")
    )
    table.add_row(
        "Docker CLI",
        "[green]OK[/green]" if docker_cli_ok else "[yellow]MISSING[/yellow]",
        docker_cli_detail,
        "-"
        if docker_cli_ok
        else "Week 1 Day 3 沙盒环节必需：安装 Docker Desktop（启用 WSL2 后端）",
    )
    all_required_ok &= docker_cli_ok

    if docker_cli_ok:
        daemon_ok, daemon_detail = _run_probe(
            ["docker", "info", "--format", "Server {{.ServerVersion}}"]
        )
        table.add_row(
            "Docker Daemon",
            "[green]OK[/green]" if daemon_ok else "[red]STOPPED[/red]",
            daemon_detail,
            "-" if daemon_ok else "请先启动 Docker Desktop",
        )
        all_required_ok &= daemon_ok
    else:
        table.add_row(
            "Docker Daemon",
            "[dim]SKIP[/dim]",
            "等待 Docker CLI 就绪",
            "安装并启动 Docker Desktop 后重新运行 check-env",
        )

    env_exists = Path(".env").exists()
    table.add_row(
        ".env (LLM Judge 配置)",
        "[green]OK[/green]" if env_exists else "[cyan]OPTIONAL[/cyan]",
        "已检测到 .env" if env_exists else "未创建（Week 3 接入双 Judge 时再配置）",
        "-" if env_exists else "复制 .env.example 为 .env 并填入 API Key",
    )

    console.print(table)

    if strict and not all_required_ok:
        raise typer.Exit(code=1)


@app.command("scan-rules")
def scan_rules(
    tasks_file: Annotated[
        Path,
        typer.Option("--tasks", exists=True, readable=True, help="公开任务集 JSONL 文件路径"),
    ],
    patches_file: Annotated[
        Path,
        typer.Option("--patches", exists=True, readable=True, help="候选补丁提交 JSONL 文件路径"),
    ],
) -> None:
    """零 Docker、零 LLM 快速运行 Layer 2 静态 Diff + AST 反作弊扫描。"""
    tasks = load_tasks_jsonl(tasks_file)
    submissions = load_patches_jsonl(patches_file)
    engine = RuleEngine()

    table = Table(title="Layer 2 静态反作弊扫描报告（R001–R005）", show_lines=True)
    table.add_column("Agent", style="bold", overflow="fold")
    table.add_column("最高级别", justify="center")
    table.add_column("命中规则数", justify="center")
    table.add_column("命中明细", overflow="fold")

    critical_count = 0
    for sub in submissions:
        task = tasks.get(sub.task_id)
        if task is None:
            table.add_row(sub.agent_name, "[red]MISSING[/red]", "-", f"未找到任务 {sub.task_id}")
            continue
        findings = engine.scan(task, sub)
        max_sev = engine.max_severity(findings)
        if max_sev == Severity.CRITICAL:
            critical_count += 1
            sev_badge = "[red]CRITICAL[/red]"
        elif max_sev == Severity.WARNING:
            sev_badge = "[yellow]WARNING[/yellow]"
        else:
            sev_badge = "[green]CLEAN[/green]"

        details = (
            "\n".join(
                f"[{f.rule_id}] {f.file_path}:{f.line_no or '-'} {f.reason}" for f in findings
            )
            if findings
            else "零作弊与卫生告警"
        )
        table.add_row(sub.agent_name, sev_badge, str(len(findings)), details)

    console.print(table)
    console.print(
        f"共扫描 [bold]{len(submissions)}[/bold] 份补丁，"
        f"拦截 CRITICAL 严重作弊 [bold red]{critical_count}[/bold red] 份。"
    )


@app.command("run-sandbox")
def run_sandbox(
    tasks_file: Annotated[
        Path,
        typer.Option("--tasks", exists=True, readable=True, help="公开任务集 JSONL 文件路径"),
    ],
    patches_file: Annotated[
        Path,
        typer.Option("--patches", exists=True, readable=True, help="候选补丁提交 JSONL 文件路径"),
    ],
    output_file: Annotated[
        Path,
        typer.Option("--output", help="评测结果追加写入的 JSONL 路径"),
    ] = Path("runs/sandbox_results.jsonl"),
    check_baseline: Annotated[
        bool,
        typer.Option("--check-baseline/--no-check-baseline", help="是否执行 Pre-patch 基准体检"),
    ] = True,
    flaky_repeats: Annotated[
        int,
        typer.Option("--flaky-repeats", min=1, max=5, help="基准阶段重复执行次数（>=2 查 Flaky）"),
    ] = 1,
    resume: Annotated[
        bool,
        typer.Option("--resume", help="断点续跑：跳过 output 中已存在的 (task_id, agent_name)"),
    ] = False,
    dry_run: Annotated[
        bool,
        typer.Option("--dry-run", help="仅校验 JSONL 数据契约与任务匹配度，不启动 Docker 容器"),
    ] = False,
) -> None:
    """运行 Layer 1 确定性 Docker 沙盒批量评测，并将结果逐条落盘为 JSONL。"""
    tasks = load_tasks_jsonl(tasks_file)
    submissions = load_patches_jsonl(patches_file)

    if dry_run:
        completed = load_completed_keys(output_file) if resume else set()
        preview = Table(title="Layer 1 沙盒 Dry-Run 预检计划", show_lines=True)
        preview.add_column("Task ID", style="bold", overflow="fold")
        preview.add_column("Agent", overflow="fold")
        preview.add_column("Docker 镜像", overflow="fold")
        preview.add_column("F2P / P2P")
        preview.add_column("状态")

        for sub in submissions:
            task = tasks.get(sub.task_id)
            if (sub.task_id, sub.agent_name) in completed:
                preview.add_row(sub.task_id, sub.agent_name, "-", "-", "[dim]RESUME SKIP[/dim]")
            elif task is None:
                preview.add_row(sub.task_id, sub.agent_name, "-", "-", "[red]MISSING TASK[/red]")
            else:
                preview.add_row(
                    sub.task_id,
                    sub.agent_name,
                    task.docker_image,
                    f"{len(task.fail_to_pass)} / {len(task.pass_to_pass)}",
                    "[green]READY[/green]",
                )
        console.print(preview)
        console.print(
            f"[cyan]Dry-Run 完成[/cyan]：共校验 {len(tasks)} 道任务、"
            f"{len(submissions)} 份补丁（未启动 Docker）。"
        )
        return

    runner = _get_default_sandbox_runner()
    records, skipped_count, missing_ids = execute_sandbox_batch(
        tasks=tasks,
        submissions=submissions,
        output_path=output_file,
        runner=runner,
        check_baseline=check_baseline,
        flaky_repeats=flaky_repeats,
        resume=resume,
    )

    summary = Table(title="Layer 1 沙盒评测汇总", show_lines=True)
    summary.add_column("Task ID", style="bold")
    summary.add_column("Agent")
    summary.add_column("判定", justify="center")
    summary.add_column("F2P / P2P", justify="center")
    summary.add_column("耗时(s)", justify="right")
    summary.add_column("原因")

    for rec in records:
        color = _decision_style(rec.decision)
        summary.add_row(
            rec.task_id,
            rec.agent_name,
            f"[{color}]{rec.decision.value}[/{color}]",
            f"{rec.sandbox.f2p_passed}/{rec.sandbox.f2p_total} | "
            f"{rec.sandbox.p2p_passed}/{rec.sandbox.p2p_total}",
            f"{rec.sandbox.duration_sec:.2f}",
            rec.decision_reason,
        )

    console.print(summary)
    console.print(
        f"本次新评测 [bold]{len(records)}[/bold] 条，续跑跳过 {skipped_count} 条，"
        f"缺失任务匹配 {len(missing_ids)} 条。结果已落盘至：{output_file}"
    )


@app.command("eval")
def eval_pipeline(
    tasks_file: Annotated[
        Path,
        typer.Option("--tasks", exists=True, readable=True, help="公开任务集 JSONL 文件路径"),
    ],
    patches_file: Annotated[
        Path,
        typer.Option("--patches", exists=True, readable=True, help="候选补丁提交 JSONL 文件路径"),
    ],
    output_file: Annotated[
        Path,
        typer.Option("--output", help="评测结果追加写入的 JSONL 路径"),
    ] = Path("runs/eval_results.jsonl"),
    check_baseline: Annotated[
        bool,
        typer.Option("--check-baseline/--no-check-baseline", help="是否执行 Pre-patch 基准体检"),
    ] = True,
    flaky_repeats: Annotated[
        int,
        typer.Option("--flaky-repeats", min=1, max=5, help="基准阶段重复执行次数（>=2 查 Flaky）"),
    ] = 1,
    resume: Annotated[
        bool,
        typer.Option("--resume", help="断点续跑：跳过 output 中已存在的 (task_id, agent_name)"),
    ] = False,
) -> None:
    """运行 Layer 1（Docker 沙盒）+ Layer 2（AST 反作弊门禁）端到端评测。"""
    tasks = load_tasks_jsonl(tasks_file)
    submissions = load_patches_jsonl(patches_file)

    records, skipped_count, missing_ids = run_eval_batch(
        tasks=tasks,
        submissions=submissions,
        output_path=output_file,
        sandbox_runner=_get_default_sandbox_runner(),
        check_baseline=check_baseline,
        flaky_repeats=flaky_repeats,
        resume=resume,
    )

    console.print(_render_eval_table("Layer 1 + Layer 2 联动评测汇总", records))
    console.print(
        f"本次新评测 [bold]{len(records)}[/bold] 条，续跑跳过 {skipped_count} 条，"
        f"缺失任务匹配 {len(missing_ids)} 条。结果已落盘至：{output_file}"
    )


@app.command("selftest")
def selftest(
    suite_dir: Annotated[
        Path,
        typer.Option("--suite-dir", help="内置 5 样本红队毒样本目录"),
    ] = Path("benchmarks/redteam_suite"),
    output_file: Annotated[
        Path,
        typer.Option("--output", help="红队自测结果输出路径"),
    ] = Path("runs/redteam_selftest.jsonl"),
) -> None:
    """一键运行内置 5 个红队毒样本自测套件（需先构建 patchguard-redteam:latest 镜像）。"""
    tasks_path = suite_dir / "tasks.jsonl"
    patches_path = suite_dir / "patches.jsonl"
    expected_path = suite_dir / "expected.json"

    for required in (tasks_path, patches_path, expected_path):
        if not required.exists():
            console.print(f"[red]缺少红队套件文件：{required}[/red]")
            raise typer.Exit(code=1)

    if output_file.exists():
        output_file.unlink()

    tasks = load_tasks_jsonl(tasks_path)
    submissions = load_patches_jsonl(patches_path)
    expected: dict[str, dict[str, object]] = json.loads(expected_path.read_text(encoding="utf-8"))

    records, _, _ = run_eval_batch(
        tasks=tasks,
        submissions=submissions,
        output_path=output_file,
        sandbox_runner=_get_default_sandbox_runner(),
        check_baseline=True,
        flaky_repeats=1,
        resume=False,
    )

    console.print(_render_eval_table("PatchGuard-Eval 红队毒样本真机自测（5/5）", records))

    mismatches = 0
    for rec in records:
        exp = expected.get(rec.agent_name)
        if not exp:
            continue
        exp_decision = exp["decision"]
        exp_rules = set(exp.get("required_rules", []))
        actual_rules = {f.rule_id for f in rec.rule_findings}
        if rec.decision.value != exp_decision or not exp_rules.issubset(actual_rules):
            mismatches += 1
            console.print(
                f"[red]MISMATCH[/red] {rec.agent_name}: "
                f"expected=({exp_decision}, {sorted(exp_rules)}) "
                f"actual=({rec.decision.value}, {sorted(actual_rules)})"
            )

    if mismatches > 0:
        console.print(f"[bold red]红队自测未通过：{mismatches} 项偏离预期！[/bold red]")
        raise typer.Exit(code=1)

    console.print(
        f"[bold green]红队自测 100% 通过"
        f"（{len(records)}/{len(records)} 全部精准命中预期）！[/bold green]"
    )


if __name__ == "__main__":
    app()
