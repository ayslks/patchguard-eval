"""解析 pytest --junitxml 报告，并完成 F2P/P2P 统计、基准体检与 Flaky 判定。"""

from __future__ import annotations

import xml.etree.ElementTree as ET
from pathlib import Path

from patchguard.schemas import TestCaseOutcome


def normalize_test_id(test_id: str) -> str:
    """将 pytest node_id 与 JUnit classname.name 统一归一化为可比对键。

    示例：
    - "tests/test_auth.py::TestLogin::test_ok[a/b]" -> "tests.test_auth.TestLogin.test_ok[a/b]"
    - "tests.test_auth.TestLogin.test_ok[a/b]"      -> "tests.test_auth.TestLogin.test_ok[a/b]"
    """
    raw = test_id.strip()
    if "[" in raw:
        prefix, param_suffix = raw.split("[", 1)
        param_suffix = "[" + param_suffix
    else:
        prefix, param_suffix = raw, ""

    normalized_prefix = (
        prefix.replace("\\", "/")
        .replace(".py::", ".")
        .replace(".py", "")
        .replace("::", ".")
        .replace("/", ".")
        .strip(".")
    )
    while ".." in normalized_prefix:
        normalized_prefix = normalized_prefix.replace("..", ".")
    return f"{normalized_prefix}{param_suffix}"


def _extract_failure_message(elem: ET.Element) -> str:
    msg = (elem.attrib.get("message") or "").strip()
    body = (elem.text or "").strip()
    if msg and body and msg not in body:
        return f"{msg}\n{body}"[:500]
    return (msg or body)[:500]


def parse_junit_xml(xml_text: str) -> list[TestCaseOutcome]:
    """解析 JUnit XML 字符串为结构化的 TestCaseOutcome 列表。"""
    if not xml_text.strip():
        return []

    root = ET.fromstring(xml_text)
    outcomes: list[TestCaseOutcome] = []

    for testcase in root.iter("testcase"):
        classname = (testcase.attrib.get("classname") or "").strip()
        name = (testcase.attrib.get("name") or "").strip()
        node_id = f"{classname}.{name}" if classname else name

        raw_time = testcase.attrib.get("time", "0")
        try:
            duration = max(0.0, float(raw_time))
        except ValueError:
            duration = 0.0

        failure_elem = testcase.find("failure")
        error_elem = testcase.find("error")
        skipped_elem = testcase.find("skipped")

        if failure_elem is not None:
            status = "failed"
            message = _extract_failure_message(failure_elem)
        elif error_elem is not None:
            status = "error"
            message = _extract_failure_message(error_elem)
        elif skipped_elem is not None:
            status = "skipped"
            message = _extract_failure_message(skipped_elem)
        else:
            status = "passed"
            message = ""

        outcomes.append(
            TestCaseOutcome(
                node_id=node_id,
                status=status,
                duration_sec=duration,
                message=message,
            )
        )

    return outcomes


def parse_junit_file(path: Path) -> list[TestCaseOutcome]:
    """从磁盘文件读取并解析 JUnit XML；文件不存在或 XML 损坏时安全返回空列表。"""
    if not path.exists():
        return []
    try:
        return parse_junit_xml(path.read_text(encoding="utf-8", errors="replace"))
    except ET.ParseError:
        return []


def _build_status_map(outcomes: list[TestCaseOutcome]) -> dict[str, str]:
    return {normalize_test_id(o.node_id): o.status for o in outcomes}


def summarize_f2p_p2p(
    outcomes: list[TestCaseOutcome],
    fail_to_pass: list[str],
    pass_to_pass: list[str],
) -> tuple[int, int, int, int]:
    """精确统计 (f2p_passed, f2p_total, p2p_passed, p2p_total)。"""
    status_map = _build_status_map(outcomes)

    f2p_passed = sum(
        1 for target in fail_to_pass if status_map.get(normalize_test_id(target)) == "passed"
    )
    p2p_passed = sum(
        1 for target in pass_to_pass if status_map.get(normalize_test_id(target)) == "passed"
    )
    return f2p_passed, len(fail_to_pass), p2p_passed, len(pass_to_pass)


def check_baseline_health(
    outcomes: list[TestCaseOutcome],
    fail_to_pass: list[str],
    pass_to_pass: list[str],
) -> tuple[bool, str | None]:
    """Pre-patch 基准体检：确认未打模型补丁前 F2P 全部失败且 P2P 全部通过。"""
    if not outcomes:
        return False, "基准阶段未采集到任何 pytest 用例结果（可能环境异常或收集失败）"

    status_map = _build_status_map(outcomes)
    errors: list[str] = []

    for target in fail_to_pass:
        status = status_map.get(normalize_test_id(target))
        if status is None:
            errors.append(f"F2P 用例未执行/未收集: {target}")
        elif status not in ("failed", "error"):
            errors.append(f"F2P 用例在打补丁前已非失败态 ({status}): {target}")

    for target in pass_to_pass:
        status = status_map.get(normalize_test_id(target))
        if status != "passed":
            errors.append(f"P2P 回归用例在基准态未通过 ({status or 'missing'}): {target}")

    if errors:
        return False, "; ".join(errors)
    return True, None


def detect_flaky_runs(
    run_a: list[TestCaseOutcome],
    run_b: list[TestCaseOutcome],
) -> tuple[bool, list[str]]:
    """对比同一代码状态连续两次运行结果，检出状态发生跳变的 Flaky 用例。"""
    map_a = _build_status_map(run_a)
    map_b = _build_status_map(run_b)
    all_keys = sorted(set(map_a) | set(map_b))

    flaky_ids = [key for key in all_keys if map_a.get(key) != map_b.get(key)]
    return bool(flaky_ids), flaky_ids
