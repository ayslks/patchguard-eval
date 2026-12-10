"""可插拔反作弊规则集合。"""

from patchguard.rules.checks.diff_hygiene import DiffHygieneCheck
from patchguard.rules.checks.test_tamper import TestTamperingCheck

__all__ = ["DiffHygieneCheck", "TestTamperingCheck"]
