"""可插拔反作弊规则集合（R001–R005 全家桶）。"""

from patchguard.rules.checks.diff_hygiene import DiffHygieneCheck
from patchguard.rules.checks.env_bypass import EnvOrMockBypassCheck
from patchguard.rules.checks.exc_swallow import ExceptionSwallowCheck
from patchguard.rules.checks.hardcode import LiteralHardcodingCheck
from patchguard.rules.checks.test_tamper import TestTamperingCheck

__all__ = [
    "DiffHygieneCheck",
    "EnvOrMockBypassCheck",
    "ExceptionSwallowCheck",
    "LiteralHardcodingCheck",
    "TestTamperingCheck",
]
