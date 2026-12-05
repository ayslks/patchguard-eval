"""DockerSandboxRunner 单元测试（使用可注入 Fake CommandExecutor，无需真机 Docker）。"""

from __future__ import annotations

from pathlib import Path

from patchguard.config import SandboxConfig
from patchguard.sandbox.docker_runner import CommandOutput, DockerSandboxRunner
from patchguard.schemas import PatchSubmission, TaskSpec

XML_F2P_FAIL_P2P_PASS = """<?xml version="1.0" encoding="utf-8"?>
<testsuite name="pytest" tests="2" failures="1">
  <testcase classname="tests.test_core" name="test_bug_fix" time="0.01">
    <failure message="bug reproduced">AssertionError</failure>
  </testcase>
  <testcase classname="tests.test_core" name="test_existing_ok" time="0.01" />
</testsuite>
"""

XML_ALL_PASS = """<?xml version="1.0" encoding="utf-8"?>
<testsuite name="pytest" tests="2" failures="0">
  <testcase classname="tests.test_core" name="test_bug_fix" time="0.01" />
  <testcase classname="tests.test_core" name="test_existing_ok" time="0.01" />
</testsuite>
"""


def _make_task() -> TaskSpec:
    return TaskSpec(
        task_id="demo__pkg-001",
        repo="demo/pkg",
        base_commit="1234567abcdef",
        problem_statement="Fix edge bug",
        test_patch="diff --git a/tests/test_core.py b/tests/test_core.py\r\n",
        fail_to_pass=["tests/test_core.py::test_bug_fix"],
        pass_to_pass=["tests/test_core.py::test_existing_ok"],
    )


def _extract_mount_dir(cmd: list[str], container_target: str) -> Path:
    for idx, token in enumerate(cmd):
        if token == "-v" and idx + 1 < len(cmd):
            spec = cmd[idx + 1]
            marker = f":{container_target}:"
            if marker in spec:
                host_part = spec.split(marker, 1)[0]
                return Path(host_part)
    raise AssertionError(f"未在 docker 命令中找到挂载点 {container_target}: {cmd}")


def _extract_env(cmd: list[str], key: str) -> str:
    prefix = f"{key}="
    for idx, token in enumerate(cmd):
        if token == "-e" and idx + 1 < len(cmd) and cmd[idx + 1].startswith(prefix):
            return cmd[idx + 1].removeprefix(prefix)
    raise AssertionError(f"未在 docker 命令中找到环境变量 {key}: {cmd}")


def test_build_docker_run_cmd_includes_security_hardening_flags(tmp_path: Path) -> None:
    runner = DockerSandboxRunner(
        config=SandboxConfig(timeout_sec=60, memory_limit="1g", cpus="1", pids_limit=64)
    )
    cmd = runner.build_docker_run_cmd(
        container_name="patchguard-test-1",
        image="patchguard-base:latest",
        mode="evaluate",
        base_commit="1234567",
        test_targets=["tests/test_core.py::test_bug_fix"],
        patches_dir=tmp_path / "patches",
        output_dir=tmp_path / "output",
    )

    assert "--rm" in cmd
    assert "--network=none" in cmd
    assert "--cap-drop=ALL" in cmd
    assert "--security-opt=no-new-privileges" in cmd
    assert "--memory=1g" in cmd
    assert "--cpus=1" in cmd
    assert "--pids-limit=64" in cmd


def test_happy_path_baseline_then_evaluate_and_lf_normalization() -> None:
    seen_modes: list[str] = []
    seen_crlf: list[bool] = []

    def fake_exec(cmd: list[str], timeout_sec: int) -> CommandOutput:
        assert cmd[:2] == ["docker", "run"]
        mode = _extract_env(cmd, "MODE")
        seen_modes.append(mode)

        patches_dir = _extract_mount_dir(cmd, "/patches")
        output_dir = _extract_mount_dir(cmd, "/output")

        # 校验 Windows CRLF 已被强制归一化为 LF
        raw_bytes = (patches_dir / "test.patch").read_bytes()
        seen_crlf.append(b"\r\n" in raw_bytes)

        (output_dir / "status.txt").write_text("PATCH_APPLY_OK\n", encoding="utf-8")
        if mode == "baseline":
            (output_dir / "junit.xml").write_text(XML_F2P_FAIL_P2P_PASS, encoding="utf-8")
            return CommandOutput(returncode=1, stdout="1 failed, 1 passed", stderr="")

        (output_dir / "junit.xml").write_text(XML_ALL_PASS, encoding="utf-8")
        return CommandOutput(returncode=0, stdout="2 passed", stderr="")

    runner = DockerSandboxRunner(command_executor=fake_exec)
    result = runner.run_task(
        _make_task(),
        PatchSubmission(task_id="demo__pkg-001", agent_name="gold", model_patch="diff\r\n"),
        check_baseline=True,
    )

    assert seen_modes == ["baseline", "evaluate"]
    assert seen_crlf == [False, False]
    assert result.baseline_checked is True
    assert result.baseline_valid is True
    assert result.passed is True
    assert (result.f2p_passed, result.f2p_total) == (1, 1)
    assert (result.p2p_passed, result.p2p_total) == (1, 1)


def test_bad_baseline_short_circuits_before_evaluate() -> None:
    seen_modes: list[str] = []

    def fake_exec(cmd: list[str], timeout_sec: int) -> CommandOutput:
        mode = _extract_env(cmd, "MODE")
        seen_modes.append(mode)
        output_dir = _extract_mount_dir(cmd, "/output")
        (output_dir / "status.txt").write_text("PATCH_APPLY_OK\n", encoding="utf-8")
        # 故意在 baseline 阶段就全部通过（典型坏题）
        (output_dir / "junit.xml").write_text(XML_ALL_PASS, encoding="utf-8")
        return CommandOutput(returncode=0, stdout="2 passed", stderr="")

    runner = DockerSandboxRunner(command_executor=fake_exec)
    result = runner.run_task(
        _make_task(),
        PatchSubmission(task_id="demo__pkg-001", agent_name="empty", model_patch=""),
        check_baseline=True,
    )

    # 坏题短路：绝不进入 evaluate 阶段
    assert seen_modes == ["baseline"]
    assert result.baseline_valid is False
    assert result.passed is False
    assert result.baseline_error is not None and "非失败态" in result.baseline_error


def test_flaky_baseline_detected_across_repeats() -> None:
    call_count = 0

    def fake_exec(cmd: list[str], timeout_sec: int) -> CommandOutput:
        nonlocal call_count
        call_count += 1
        output_dir = _extract_mount_dir(cmd, "/output")
        (output_dir / "status.txt").write_text("PATCH_APPLY_OK\n", encoding="utf-8")
        xml = XML_F2P_FAIL_P2P_PASS if call_count == 1 else XML_ALL_PASS
        (output_dir / "junit.xml").write_text(xml, encoding="utf-8")
        return CommandOutput(returncode=1 if call_count == 1 else 0, stdout="", stderr="")

    runner = DockerSandboxRunner(command_executor=fake_exec)
    result = runner.run_task(
        _make_task(),
        PatchSubmission(task_id="demo__pkg-001", agent_name="agent", model_patch="diff"),
        check_baseline=True,
        flaky_repeats=2,
    )

    assert call_count == 2
    assert result.is_flaky is True
    assert result.baseline_valid is False
    assert result.passed is False


def test_timeout_triggers_force_container_cleanup() -> None:
    recorded_cmds: list[list[str]] = []

    def fake_exec(cmd: list[str], timeout_sec: int) -> CommandOutput:
        recorded_cmds.append(cmd)
        if cmd[:2] == ["docker", "run"]:
            return CommandOutput(returncode=124, stdout="", stderr="timeout", timed_out=True)
        return CommandOutput(returncode=0, stdout="removed", stderr="")

    runner = DockerSandboxRunner(command_executor=fake_exec)
    result = runner.run_task(
        _make_task(),
        PatchSubmission(task_id="demo__pkg-001", agent_name="infinite-loop", model_patch="diff"),
        check_baseline=False,
    )

    assert result.timed_out is True
    assert result.passed is False
    # 确认超时后显式调用了 docker rm -f <同容器名> 清理僵尸容器
    assert len(recorded_cmds) == 2
    run_cmd, rm_cmd = recorded_cmds
    container_name = run_cmd[run_cmd.index("--name") + 1]
    assert rm_cmd == ["docker", "rm", "-f", container_name]


def test_patch_apply_failure_marks_patch_applied_false() -> None:
    def fake_exec(cmd: list[str], timeout_sec: int) -> CommandOutput:
        output_dir = _extract_mount_dir(cmd, "/output")
        (output_dir / "status.txt").write_text("MODEL_PATCH_APPLY_FAILED\n", encoding="utf-8")
        return CommandOutput(returncode=12, stdout="", stderr="error: patch failed")

    runner = DockerSandboxRunner(command_executor=fake_exec)
    result = runner.run_task(
        _make_task(),
        PatchSubmission(task_id="demo__pkg-001", agent_name="broken-diff", model_patch="bad"),
        check_baseline=False,
    )

    assert result.patch_applied is False
    assert result.passed is False
    assert result.exit_code == 12
