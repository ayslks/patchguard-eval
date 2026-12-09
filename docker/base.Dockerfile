FROM python:3.11-slim

# 避免交互提示并禁用 Python 输出缓冲，便于实时捕获日志
ENV DEBIAN_FRONTEND=noninteractive \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    PYTHONPATH=/workspace

# 仅安装最小必要工具：git 与基础 CA 证书
RUN apt-get update && apt-get install -y --no-install-recommends \
    git \
    ca-certificates \
    && rm -rf /var/lib/apt/lists/*

# 安装标准测试运行器 pytest
RUN pip install --no-cache-dir pytest

# 创建非 root 评测用户（沙盒安全加固：防止恶意补丁以 root 权限越权）
RUN useradd --create-home --shell /bin/bash evaluator \
    && mkdir -p /workspace /patches /output /opt/patchguard \
    && chown -R evaluator:evaluator /workspace /patches /output /opt/patchguard

COPY run_eval.sh /opt/patchguard/run_eval.sh
RUN chmod +x /opt/patchguard/run_eval.sh

USER evaluator
WORKDIR /workspace

ENTRYPOINT ["/opt/patchguard/run_eval.sh"]
