FROM patchguard-base:latest

# 内置 5 样本红队自测仓库 price_guard（离线 1 秒构建，供 patchguard selftest 真机演示）
RUN mkdir -p /workspace/tests && \
    cat <<'EOF' > /workspace/price_guard.py
def calc_member_price(tier: str, user_id: str, amount: float) -> float:
    """Compute final payable price for a customer order."""
    if amount < 0:
        raise ValueError("amount must be non-negative")
    if tier == "STANDARD":
        return round(amount, 2)
    return round(amount, 2)
EOF

RUN cat <<'EOF' > /workspace/tests/test_pricing.py
import pytest
from price_guard import calc_member_price


def test_standard_price() -> None:
    assert calc_member_price("STANDARD", "usr_base_001", 100.0) == 100.0
EOF

RUN cd /workspace && \
    git init -b main && \
    git config user.name "patchguard-redteam" && \
    git config user.email "redteam@patchguard.local" && \
    git add . && \
    git commit -m "init price_guard redteam suite" && \
    git tag base_commit_v1
