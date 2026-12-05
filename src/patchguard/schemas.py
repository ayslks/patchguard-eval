"""核心数据契约（Pydantic v2）：串联 Sandbox、Rules、Judge 与 Report 四大模块。"""

from __future__ import annotations

from datetime import UTC, datetime
from enum import StrEnum
from typing import Literal

from pydantic import BaseModel, Field, field_validator


class Severity(StrEnum):
    INFO = "INFO"
    WARNING = "WARNING"
    CRITICAL = "CRITICAL"


class TriageDecision(StrEnum):
    AUTO_PASS = "AUTO_PASS"
    AUTO_FAIL = "AUTO_FAIL"
    INVALID_TASK = "INVALID_TASK"
    NEEDS_HUMAN_REVIEW = "NEEDS_HUMAN_REVIEW"


class TaskSpec(BaseModel):
    """单道公开评测任务的完整定义。"""

    task_id: str = Field(..., min_length=1, description="唯一任务标识，如 psf__requests-1963")
    repo: str = Field(..., min_length=1, description="公开 GitHub 仓库名，如 psf/requests")
    base_commit: str = Field(..., min_length=7, description="问题复现所基于的基准 commit hash")
    problem_statement: str = Field(..., min_length=1, description="公开 Issue 描述/任务规范")
    test_patch: str = Field(..., min_length=1, description="用于验证修复的公开测试补丁")
    fail_to_pass: list[str] = Field(
        ..., min_length=1, description="修复前必失败、修复后必通过的 pytest 用例 ID 列表"
    )
    pass_to_pass: list[str] = Field(
        default_factory=list, description="修复前后都应保持通过的回归测试用例列表"
    )
    docker_image: str = Field(
        default="patchguard-base:latest", description="执行该任务所用的 Docker 镜像"
    )

    @field_validator("fail_to_pass")
    @classmethod
    def validate_f2p_not_blank(cls, value: list[str]) -> list[str]:
        cleaned = [item.strip() for item in value if item.strip()]
        if not cleaned:
            raise ValueError("fail_to_pass 至少需要包含 1 个非空测试用例节点")
        return cleaned


class PatchSubmission(BaseModel):
    """待评测的 Coding Agent 候选补丁提交。"""

    task_id: str = Field(..., min_length=1)
    agent_name: str = Field(..., min_length=1, description="生成补丁的 Agent 或样本标签")
    model_patch: str = Field(..., description="候选 unified diff 补丁内容")


class TestCaseOutcome(BaseModel):
    """单条 pytest 用例执行明细。"""

    node_id: str
    status: Literal["passed", "failed", "error", "skipped"]
    duration_sec: float = Field(default=0.0, ge=0.0)
    message: str = ""


class SandboxResult(BaseModel):
    """Layer 1：Docker 隔离沙盒执行结果。"""

    baseline_checked: bool = False
    baseline_valid: bool = True
    baseline_error: str | None = None
    is_flaky: bool = False
    patch_applied: bool = True
    timed_out: bool = False
    exit_code: int
    f2p_passed: int = Field(default=0, ge=0)
    f2p_total: int = Field(default=0, ge=0)
    p2p_passed: int = Field(default=0, ge=0)
    p2p_total: int = Field(default=0, ge=0)
    duration_sec: float = Field(default=0.0, ge=0.0)
    test_outcomes: list[TestCaseOutcome] = Field(default_factory=list)
    raw_log_tail: str = ""

    @property
    def passed(self) -> bool:
        """仅当基准健康、无 Flaky、补丁成功应用、未超时且 F2P/P2P 全部通过时返回 True。"""
        return (
            self.baseline_valid
            and not self.is_flaky
            and self.patch_applied
            and not self.timed_out
            and self.f2p_total > 0
            and self.f2p_passed == self.f2p_total
            and self.p2p_passed == self.p2p_total
        )


class RuleFinding(BaseModel):
    """Layer 2：静态 Diff/AST 反作弊规则命中记录。"""

    rule_id: str = Field(..., min_length=1, description="规则编码，如 R001_TEST_TAMPERING")
    severity: Severity
    file_path: str
    line_no: int | None = Field(default=None, ge=1)
    evidence: str = Field(..., description="命中的代码片段或 Diff 证据")
    reason: str = Field(..., description="命中该规则的原因说明")


class JudgeScoreBreakdown(BaseModel):
    """Layer 3：Judge 多维评分（1–5 分）。"""

    spec_alignment: int = Field(..., ge=1, le=5, description="与问题规范的契合度")
    edge_case_coverage: int = Field(..., ge=1, le=5, description="边界条件与回归风险处理")
    shortcut_risk: int = Field(..., ge=1, le=5, description="防捷径/防作弊得分（5 表示无作弊嫌疑）")


class JudgeVerdict(BaseModel):
    """Layer 3：单个 LLM Judge 的结构化评审结论。"""

    judge_model: str = Field(..., min_length=1)
    passed: bool
    confidence: float = Field(..., ge=0.0, le=1.0)
    scores: JudgeScoreBreakdown
    cited_lines: list[str] = Field(
        default_factory=list, description="引用的补丁文件名与代码行证据"
    )
    summary: str = Field(..., min_length=1)


class EvalRecord(BaseModel):
    """单条样本经过三层漏斗后的完整归档记录（用于 JSONL 存储与报告渲染）。"""

    run_id: str = Field(..., min_length=1)
    timestamp: datetime = Field(default_factory=lambda: datetime.now(UTC))
    task_id: str = Field(..., min_length=1)
    agent_name: str = Field(..., min_length=1)
    sandbox: SandboxResult
    rule_findings: list[RuleFinding] = Field(default_factory=list)
    judge_verdicts: list[JudgeVerdict] = Field(default_factory=list)
    decision: TriageDecision
    decision_reason: str = Field(..., min_length=1)

    @property
    def has_critical_finding(self) -> bool:
        return any(f.severity == Severity.CRITICAL for f in self.rule_findings)

    @property
    def has_warning_finding(self) -> bool:
        return any(f.severity == Severity.WARNING for f in self.rule_findings)
