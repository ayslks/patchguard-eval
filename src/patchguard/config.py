"""运行时配置与环境变量读取。"""

from __future__ import annotations

import os
from dataclasses import dataclass


@dataclass(frozen=True)
class SandboxConfig:
    timeout_sec: int = 120
    memory_limit: str = "2g"
    cpus: str = "2"
    pids_limit: int = 128

    @classmethod
    def from_env(cls) -> SandboxConfig:
        return cls(
            timeout_sec=int(os.getenv("PATCHGUARD_SANDBOX_TIMEOUT_SEC", "120")),
            memory_limit=os.getenv("PATCHGUARD_SANDBOX_MEMORY_LIMIT", "2g"),
            cpus=os.getenv("PATCHGUARD_SANDBOX_CPUS", "2"),
            pids_limit=int(os.getenv("PATCHGUARD_SANDBOX_PIDS_LIMIT", "128")),
        )
