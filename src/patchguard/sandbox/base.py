"""Layer 1 沙盒执行器抽象协议。"""

from __future__ import annotations

from typing import Protocol

from patchguard.schemas import PatchSubmission, SandboxResult, TaskSpec


class SandboxRunner(Protocol):
    """所有沙盒实现（Docker 真机 / Mock 测试替身）共同遵守的接口契约。"""

    def run_task(
        self,
        task: TaskSpec,
        submission: PatchSubmission,
        *,
        check_baseline: bool = True,
        flaky_repeats: int = 1,
    ) -> SandboxResult:
        """执行单道任务的隔离验证，返回结构化 SandboxResult。"""
        ...
