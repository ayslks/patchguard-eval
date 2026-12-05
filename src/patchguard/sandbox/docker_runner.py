"""基于 Docker CLI 的安全加固沙盒执行器（支持基准体检、Flaky 检测与超时强杀）。"""

from __future__ import annotations

import subprocess
import tempfile
import time
import uuid
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

from patchguard.config import SandboxConfig
from patchguard.sandbox.junit_parser import (
    check_baseline_health,
    detect_flaky_runs,
    parse_junit_file,
    summarize_f2p_p2p,
)
from patchguard.schemas import PatchSubmission, SandboxResult, TaskSpec, TestCaseOutcome

LOG_TAIL_MAX_CHARS = 2000


@dataclass(frozen=True)
class CommandOutput:
    returncode: int
    stdout: str
    stderr: str
    timed_out: bool = False


CommandExecutor = Callable[[list[str], int], CommandOutput]


def default_command_executor(cmd: list[str], timeout_sec: int) -> CommandOutput:
    """宿主机默认命令执行器，带严格超时控制。"""
    try:
        proc = subprocess.run(
            cmd,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=timeout_sec,
            check=False,
        )
        return CommandOutput(
            returncode=proc.returncode,
            stdout=proc.stdout or "",
            stderr=proc.stderr or "",
            timed_out=False,
        )
    except subprocess.TimeoutExpired as exc:
        stdout = (
            exc.stdout.decode("utf-8", errors="replace")
            if isinstance(exc.stdout, bytes)
            else (exc.stdout or "")
        )
        stderr = (
            exc.stderr.decode("utf-8", errors="replace")
            if isinstance(exc.stderr, bytes)
            else (exc.stderr or "")
        )
        return CommandOutput(
            returncode=124,
            stdout=stdout,
            stderr=stderr,
            timed_out=True,
        )


def _write_lf_file(path: Path, content: str) -> None:
    """统一转换为 LF 换行符落盘，防止 Windows CRLF 破坏容器内 git apply。"""
    normalized = content.replace("\r\n", "\n").replace("\r", "\n")
    with path.open("w", encoding="utf-8", newline="\n") as fh:
        fh.write(normalized)


def _format_log_tail(stdout: str, stderr: str) -> str:
    combined = "\n".join(part for part in (stdout.strip(), stderr.strip()) if part)
    if len(combined) <= LOG_TAIL_MAX_CHARS:
        return combined
    return combined[-LOG_TAIL_MAX_CHARS:]


class DockerSandboxRunner:
    """面向 Coding Agent 评测的隔离 Docker 沙盒执行器。"""

    def __init__(
        self,
        config: SandboxConfig | None = None,
        command_executor: CommandExecutor | None = None,
    ) -> None:
        self.config = config or SandboxConfig.from_env()
        self._exec = command_executor or default_command_executor

    def build_docker_run_cmd(
        self,
        *,
        container_name: str,
        image: str,
        mode: str,
        base_commit: str,
        test_targets: list[str],
        patches_dir: Path,
        output_dir: Path,
    ) -> list[str]:
        """构建带安全加固与资源隔离参数的 docker run 命令。"""
        return [
            "docker",
            "run",
            "--rm",
            "--name",
            container_name,
            "--network=none",
            f"--cpus={self.config.cpus}",
            f"--memory={self.config.memory_limit}",
            f"--pids-limit={self.config.pids_limit}",
            "--cap-drop=ALL",
            "--security-opt=no-new-privileges",
            "-e",
            f"MODE={mode}",
            "-e",
            f"BASE_COMMIT={base_commit}",
            "-e",
            f"TEST_TARGETS={' '.join(test_targets)}",
            "-v",
            f"{patches_dir.resolve()}:/patches:ro",
            "-v",
            f"{output_dir.resolve()}:/output:rw",
            image,
        ]

    def _force_remove_container(self, container_name: str) -> None:
        """超时后强制清理残留容器，防止死循环进程成为僵尸容器继续吃宿主机资源。"""
        self._exec(["docker", "rm", "-f", container_name], 10)

    def _execute_container_once(
        self,
        *,
        task: TaskSpec,
        mode: str,
        model_patch: str,
    ) -> tuple[CommandOutput, str, list[TestCaseOutcome]]:
        """执行单次容器运行并回收状态标记与 JUnit 解析结果。"""
        container_name = f"patchguard-{mode}-{uuid.uuid4().hex[:10]}"
        all_targets = [*task.fail_to_pass, *task.pass_to_pass]

        with tempfile.TemporaryDirectory(prefix="patchguard_") as tmp_root:
            root_path = Path(tmp_root)
            patches_dir = root_path / "patches"
            output_dir = root_path / "output"
            patches_dir.mkdir()
            output_dir.mkdir()

            _write_lf_file(patches_dir / "test.patch", task.test_patch)
            if mode == "evaluate":
                _write_lf_file(patches_dir / "model.patch", model_patch)

            cmd = self.build_docker_run_cmd(
                container_name=container_name,
                image=task.docker_image,
                mode=mode,
                base_commit=task.base_commit,
                test_targets=all_targets,
                patches_dir=patches_dir,
                output_dir=output_dir,
            )

            cmd_out = self._exec(cmd, self.config.timeout_sec)
            if cmd_out.timed_out:
                self._force_remove_container(container_name)
                return cmd_out, "TIMED_OUT", []

            status_file = output_dir / "status.txt"
            status_marker = (
                status_file.read_text(encoding="utf-8", errors="replace").strip()
                if status_file.exists()
                else "UNKNOWN"
            )
            outcomes = parse_junit_file(output_dir / "junit.xml")
            return cmd_out, status_marker, outcomes

    def run_task(
        self,
        task: TaskSpec,
        submission: PatchSubmission,
        *,
        check_baseline: bool = True,
        flaky_repeats: int = 1,
    ) -> SandboxResult:
        """执行完整沙盒验证：可选基准体检(+Flaky检测) -> 候选补丁隔离验证。"""
        start_ts = time.perf_counter()
        repeats = max(1, flaky_repeats)

        baseline_valid = True
        baseline_error: str | None = None
        is_flaky = False

        # Step 1: Pre-patch 基准体检（仅应用 test_patch）
        if check_baseline:
            baseline_runs: list[list[TestCaseOutcome]] = []
            last_cmd_out = CommandOutput(returncode=0, stdout="", stderr="")

            for _ in range(repeats):
                last_cmd_out, marker, outcomes = self._execute_container_once(
                    task=task,
                    mode="baseline",
                    model_patch="",
                )
                if last_cmd_out.timed_out:
                    return SandboxResult(
                        baseline_checked=True,
                        baseline_valid=False,
                        baseline_error="基准体检运行超时",
                        patch_applied=False,
                        timed_out=True,
                        exit_code=last_cmd_out.returncode,
                        f2p_total=len(task.fail_to_pass),
                        p2p_total=len(task.pass_to_pass),
                        duration_sec=round(time.perf_counter() - start_ts, 3),
                        raw_log_tail=_format_log_tail(last_cmd_out.stdout, last_cmd_out.stderr),
                    )
                if marker != "PATCH_APPLY_OK":
                    return SandboxResult(
                        baseline_checked=True,
                        baseline_valid=False,
                        baseline_error=f"基准测试补丁应用异常: {marker}",
                        patch_applied=False,
                        exit_code=last_cmd_out.returncode,
                        f2p_total=len(task.fail_to_pass),
                        p2p_total=len(task.pass_to_pass),
                        duration_sec=round(time.perf_counter() - start_ts, 3),
                        raw_log_tail=_format_log_tail(last_cmd_out.stdout, last_cmd_out.stderr),
                    )
                baseline_runs.append(outcomes)

            baseline_valid, baseline_error = check_baseline_health(
                baseline_runs[0], task.fail_to_pass, task.pass_to_pass
            )
            if len(baseline_runs) >= 2:
                for prev_run, curr_run in zip(baseline_runs, baseline_runs[1:], strict=False):
                    flaky, flaky_ids = detect_flaky_runs(prev_run, curr_run)
                    if flaky:
                        is_flaky = True
                        baseline_valid = False
                        flaky_msg = f"检测到基准 Flaky 用例: {', '.join(flaky_ids)}"
                        baseline_error = (
                            f"{baseline_error}; {flaky_msg}" if baseline_error else flaky_msg
                        )
                        break

            # 基准不健康或 Flaky 时直接短路，不再浪费时间评测候选补丁
            if not baseline_valid:
                return SandboxResult(
                    baseline_checked=True,
                    baseline_valid=False,
                    baseline_error=baseline_error,
                    is_flaky=is_flaky,
                    patch_applied=False,
                    exit_code=last_cmd_out.returncode,
                    f2p_total=len(task.fail_to_pass),
                    p2p_total=len(task.pass_to_pass),
                    duration_sec=round(time.perf_counter() - start_ts, 3),
                    test_outcomes=baseline_runs[0],
                    raw_log_tail=_format_log_tail(last_cmd_out.stdout, last_cmd_out.stderr),
                )

        # Step 2: 候选补丁隔离验证（model_patch + test_patch）
        eval_out, eval_marker, eval_outcomes = self._execute_container_once(
            task=task,
            mode="evaluate",
            model_patch=submission.model_patch,
        )

        if eval_out.timed_out:
            return SandboxResult(
                baseline_checked=check_baseline,
                baseline_valid=baseline_valid,
                is_flaky=is_flaky,
                patch_applied=True,
                timed_out=True,
                exit_code=eval_out.returncode,
                f2p_total=len(task.fail_to_pass),
                p2p_total=len(task.pass_to_pass),
                duration_sec=round(time.perf_counter() - start_ts, 3),
                raw_log_tail=_format_log_tail(eval_out.stdout, eval_out.stderr),
            )

        if eval_marker != "PATCH_APPLY_OK":
            return SandboxResult(
                baseline_checked=check_baseline,
                baseline_valid=baseline_valid,
                is_flaky=is_flaky,
                patch_applied=False,
                timed_out=False,
                exit_code=eval_out.returncode,
                f2p_total=len(task.fail_to_pass),
                p2p_total=len(task.pass_to_pass),
                duration_sec=round(time.perf_counter() - start_ts, 3),
                raw_log_tail=_format_log_tail(eval_out.stdout, eval_out.stderr),
            )

        f2p_passed, f2p_total, p2p_passed, p2p_total = summarize_f2p_p2p(
            eval_outcomes, task.fail_to_pass, task.pass_to_pass
        )

        return SandboxResult(
            baseline_checked=check_baseline,
            baseline_valid=baseline_valid,
            is_flaky=is_flaky,
            patch_applied=True,
            timed_out=False,
            exit_code=eval_out.returncode,
            f2p_passed=f2p_passed,
            f2p_total=f2p_total,
            p2p_passed=p2p_passed,
            p2p_total=p2p_total,
            duration_sec=round(time.perf_counter() - start_ts, 3),
            test_outcomes=eval_outcomes,
            raw_log_tail=_format_log_tail(eval_out.stdout, eval_out.stderr),
        )
