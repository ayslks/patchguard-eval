"""junit_parser.py 单元测试：JUnit XML 解析、ID 归一化、基准体检与 Flaky 判定。"""

from __future__ import annotations

from patchguard.sandbox.junit_parser import (
    check_baseline_health,
    detect_flaky_runs,
    normalize_test_id,
    parse_junit_xml,
    summarize_f2p_p2p,
)

SAMPLE_BASELINE_XML = """<?xml version="1.0" encoding="utf-8"?>
<testsuites>
  <testsuite name="pytest" tests="3" failures="1" errors="0" skipped="0">
    <testcase classname="tests.test_url.TestNormalize" name="test_fix_slash[a/b]" time="0.015">
      <failure message="AssertionError: expected /a/b">assert '/a//b' == '/a/b'</failure>
    </testcase>
    <testcase classname="tests.test_url" name="test_basic_ok" time="0.004" />
    <testcase classname="tests.test_url" name="test_skipped_demo" time="0.001">
      <skipped message="skip on linux" />
    </testcase>
  </testsuite>
</testsuites>
"""


def test_normalize_test_id_handles_pytest_and_junit_styles() -> None:
    pytest_id = "tests/test_url.py::TestNormalize::test_fix_slash[a/b]"
    junit_id = "tests.test_url.TestNormalize.test_fix_slash[a/b]"
    assert normalize_test_id(pytest_id) == normalize_test_id(junit_id)
    assert normalize_test_id(pytest_id) == "tests.test_url.TestNormalize.test_fix_slash[a/b]"


def test_parse_junit_xml_and_summarize() -> None:
    outcomes = parse_junit_xml(SAMPLE_BASELINE_XML)
    assert len(outcomes) == 3
    assert outcomes[0].status == "failed"
    assert "AssertionError" in outcomes[0].message
    assert outcomes[1].status == "passed"
    assert outcomes[2].status == "skipped"

    f2p_p, f2p_t, p2p_p, p2p_t = summarize_f2p_p2p(
        outcomes,
        fail_to_pass=["tests/test_url.py::TestNormalize::test_fix_slash[a/b]"],
        pass_to_pass=["tests/test_url.py::test_basic_ok"],
    )
    assert (f2p_p, f2p_t, p2p_p, p2p_t) == (0, 1, 1, 1)


def test_check_baseline_health_valid_and_invalid_cases() -> None:
    outcomes = parse_junit_xml(SAMPLE_BASELINE_XML)

    # 正常基准：F2P 失败、P2P 通过
    valid, err = check_baseline_health(
        outcomes,
        fail_to_pass=["tests/test_url.py::TestNormalize::test_fix_slash[a/b]"],
        pass_to_pass=["tests/test_url.py::test_basic_ok"],
    )
    assert valid is True
    assert err is None

    # 坏题：F2P 在打补丁前就已经 passed
    bad_f2p_valid, bad_f2p_err = check_baseline_health(
        outcomes,
        fail_to_pass=["tests/test_url.py::test_basic_ok"],
        pass_to_pass=[],
    )
    assert bad_f2p_valid is False
    assert bad_f2p_err is not None and "非失败态" in bad_f2p_err

    # 坏题：P2P 原本就挂了
    bad_p2p_valid, bad_p2p_err = check_baseline_health(
        outcomes,
        fail_to_pass=["tests/test_url.py::TestNormalize::test_fix_slash[a/b]"],
        pass_to_pass=["tests/test_url.py::test_missing_case"],
    )
    assert bad_p2p_valid is False
    assert bad_p2p_err is not None and "P2P" in bad_p2p_err


def test_detect_flaky_runs() -> None:
    run1 = parse_junit_xml(SAMPLE_BASELINE_XML)
    failure_tag = (
        '<failure message="AssertionError: expected /a/b">'
        "assert '/a//b' == '/a/b'</failure>"
    )
    run2 = parse_junit_xml(SAMPLE_BASELINE_XML.replace(failure_tag, ""))
    is_flaky, flaky_ids = detect_flaky_runs(run1, run2)
    assert is_flaky is True
    assert flaky_ids == ["tests.test_url.TestNormalize.test_fix_slash[a/b]"]
