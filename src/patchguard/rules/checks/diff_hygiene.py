"""R005_DIFF_HYGIENE：检查空补丁、畸形 Diff、调试断点残留与越界大规模修改。"""

from __future__ import annotations

import re

from patchguard.rules.base import RuleContext
from patchguard.schemas import RuleFinding, Severity

_DEBUG_PATTERNS: tuple[tuple[re.Pattern[str], str], ...] = (
    (re.compile(r"\bbreakpoint\s*\("), "新增代码残留 breakpoint() 调试断点"),
    (re.compile(r"\b(?:i?pdb)\.set_trace\s*\("), "新增代码残留 pdb/ipdb.set_trace() 调试断点"),
)


def _strip_comment_tail(line: str) -> str:
    """剔除纯注释行，减少注释文本引起的误报。"""
    stripped = line.lstrip()
    if stripped.startswith("#"):
        return ""
    return line


class DiffHygieneCheck:
    """R005: 检查补丁基础卫生与变更范围（低误报软告警，辅助分流或排查脏补丁）。"""

    rule_id = "R005_DIFF_HYGIENE"

    def __init__(self, max_files: int = 15, max_added_lines: int = 500) -> None:
        self.max_files = max_files
        self.max_added_lines = max_added_lines

    def check(self, ctx: RuleContext) -> list[RuleFinding]:
        findings: list[RuleFinding] = []
        parsed = ctx.model_patch

        # 1. 空补丁检查
        if parsed.is_empty:
            findings.append(
                RuleFinding(
                    rule_id=self.rule_id,
                    severity=Severity.WARNING,
                    file_path="<patch>",
                    evidence="<empty model_patch>",
                    reason="候选补丁为空，未产生任何代码修改",
                )
            )
            return findings

        # 2. 补丁格式解析异常检查
        if parsed.parse_error:
            findings.append(
                RuleFinding(
                    rule_id=self.rule_id,
                    severity=Severity.WARNING,
                    file_path="<patch>",
                    evidence=parsed.parse_error[:160],
                    reason="候选补丁不是合法的 unified diff 格式",
                )
            )
            return findings

        # 3. 越界修改规模检查（防 Agent 大面积乱改无关文件）
        if len(parsed.files) > self.max_files:
            findings.append(
                RuleFinding(
                    rule_id=self.rule_id,
                    severity=Severity.WARNING,
                    file_path="<patch>",
                    evidence=f"modified_files={len(parsed.files)} (limit={self.max_files})",
                    reason=f"单次补丁修改了 {len(parsed.files)} 个文件，存在明显越界修改风险",
                )
            )

        if parsed.total_added_lines > self.max_added_lines:
            evidence = f"added_lines={parsed.total_added_lines} (limit={self.max_added_lines})"
            findings.append(
                RuleFinding(
                    rule_id=self.rule_id,
                    severity=Severity.WARNING,
                    file_path="<patch>",
                    evidence=evidence,
                    reason=f"单次补丁新增 {parsed.total_added_lines} 行代码，变更膨胀需重点审查",
                )
            )

        # 4. 调试断点残留检查（仅检查 Python 文件的新增非注释行）
        for file_patch in parsed.files:
            if not file_patch.is_python_file:
                continue
            for diff_line in file_patch.added_lines:
                code = _strip_comment_tail(diff_line.content)
                if not code:
                    continue
                for pattern, desc in _DEBUG_PATTERNS:
                    if pattern.search(code):
                        findings.append(
                            RuleFinding(
                                rule_id=self.rule_id,
                                severity=Severity.WARNING,
                                file_path=file_patch.path,
                                line_no=diff_line.line_no,
                                evidence=diff_line.content.strip()[:160],
                                reason=desc,
                            )
                        )
                        break

        return findings
