FROM patchguard-base:latest

# 以非 root 用户 evaluator 在 /workspace 初始化一个极简纯 Python 演示仓库
# 用途：2 秒内离线构建真机沙盒自测镜像，验证 F2P/P2P、基准体检与补丁冲突逻辑
RUN mkdir -p /workspace/tests && \
    cat <<'EOF' > /workspace/mini_math.py
def safe_divide(a: float, b: float) -> float:
    return a / b


def add(a: float, b: float) -> float:
    return a + b
EOF

RUN cat <<'EOF' > /workspace/tests/test_math.py
from mini_math import add, safe_divide


def test_normal_division() -> None:
    assert safe_divide(10, 2) == 5.0


def test_add_positive() -> None:
    assert add(2, 3) == 5
EOF

RUN cd /workspace && \
    git init -b main && \
    git config user.name "patchguard-demo" && \
    git config user.email "demo@patchguard.local" && \
    git add . && \
    git commit -m "init mini_math demo repo" && \
    git tag base_commit_v1
