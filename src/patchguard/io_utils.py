"""JSONL 读写与断点续跑（append-only）辅助工具。"""

from __future__ import annotations

from pathlib import Path

from patchguard.schemas import EvalRecord, PatchSubmission, TaskSpec


def load_tasks_jsonl(path: Path) -> dict[str, TaskSpec]:
    """从 JSONL 加载任务定义，按 task_id 索引并检测重复 ID。"""
    tasks: dict[str, TaskSpec] = {}
    with path.open("r", encoding="utf-8") as fh:
        for line_no, raw_line in enumerate(fh, start=1):
            line = raw_line.strip()
            if not line:
                continue
            task = TaskSpec.model_validate_json(line)
            if task.task_id in tasks:
                raise ValueError(f"{path}:{line_no} 存在重复 task_id: {task.task_id}")
            tasks[task.task_id] = task
    return tasks


def load_patches_jsonl(path: Path) -> list[PatchSubmission]:
    """从 JSONL 加载候选补丁提交列表。"""
    submissions: list[PatchSubmission] = []
    with path.open("r", encoding="utf-8") as fh:
        for raw_line in fh:
            line = raw_line.strip()
            if not line:
                continue
            submissions.append(PatchSubmission.model_validate_json(line))
    return submissions


def append_eval_record(path: Path, record: EvalRecord) -> None:
    """将单条评测结果以单行 JSON 追加落盘（崩溃不毁历史记录）。"""
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a", encoding="utf-8", newline="\n") as fh:
        fh.write(record.model_dump_json() + "\n")


def load_completed_keys(path: Path) -> set[tuple[str, str]]:
    """读取已有结果 JSONL，提取已完成的 (task_id, agent_name) 键用于 --resume 续跑。"""
    if not path.exists():
        return set()

    completed: set[tuple[str, str]] = set()
    with path.open("r", encoding="utf-8") as fh:
        for raw_line in fh:
            line = raw_line.strip()
            if not line:
                continue
            record = EvalRecord.model_validate_json(line)
            completed.add((record.task_id, record.agent_name))
    return completed
