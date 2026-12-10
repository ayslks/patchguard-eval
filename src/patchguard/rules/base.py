"""Layer 2 反作弊规则上下文与插件协议定义。"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Protocol

from patchguard.rules.diff_utils import ParsedPatch
from patchguard.schemas import PatchSubmission, RuleFinding, TaskSpec


@dataclass(frozen=True)
class RuleContext:
    """单次静态规则扫描的只读上下文。

    `post_patch_files` 为可选的“打完补丁后的完整文件内容映射（相对路径 -> 源码文本）”，
    供 Day 3-4 的 AST 规则做完整语法树解析并与新增行号求交集，避免对 diff 片段做 AST 报错。
    """

    task: TaskSpec
    submission: PatchSubmission
    model_patch: ParsedPatch
    test_patch: ParsedPatch
    post_patch_files: dict[str, str] = field(default_factory=dict)


class RuleCheck(Protocol):
    """所有反作弊检测规则共同实现的统一接口。"""

    rule_id: str

    def check(self, ctx: RuleContext) -> list[RuleFinding]:
        """扫描上下文并返回所有命中的 RuleFinding 列表。"""
        ...
