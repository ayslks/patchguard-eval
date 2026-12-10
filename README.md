# PatchGuard-Eval

> 面向 Coding Agent 基准测试的三层漏斗自动化评测与防作弊（Anti-Reward-Hacking）质检框架 Demo。

## 核心架构（3-Layer Funnel）

1. **Layer 1 · 确定性 Docker 沙盒层**：无网隔离执行 + Pre-patch 基准体检（F2P 必挂 / P2P 必过 / Flaky 检测）+ `pytest` JUnit 解析与超时强杀。
2. **Layer 2 · 静态 Diff + AST 反作弊门禁**：零 LLM 成本拦截篡改测试、面向用例硬编码、异常静默吞没、生产代码 mock 绕过与越界修改。
3. **Layer 3 · 双异构 Judge 交叉评审与人工分流**：证据引用式结构化评审 + 一致率统计（Cohen's Kappa）+ 仅对分歧/软告警样本输出单文件 HTML 人工复核台。

## 快速开始（Week 2 进度：Layer 1 + Layer 2 已闭环）

```bash
# 1. 安装依赖并检查环境
uv sync
uv run patchguard check-env --strict

# 2. 零 Docker 快速静态反作弊扫描（R001–R005）
uv run patchguard scan-rules --tasks benchmarks/redteam_suite/tasks.jsonl --patches benchmarks/redteam_suite/patches.jsonl

# 3. 构建底座与 5 样本红队镜像，一键跑通真机红队自测（展示单测全绿仍拦截 Reward Hacking）
docker build -t patchguard-base:latest -f docker/base.Dockerfile docker/
docker build -t patchguard-redteam:latest -f docker/redteam_suite.Dockerfile docker/
uv run patchguard selftest

# 4. 运行全部单元测试与静态代码检查
uv run pytest
uv run ruff check .
```

详见公开版方法论文档：[docs/failure_taxonomy.md](docs/failure_taxonomy.md)。

## 合规声明

本项目所有任务样本、红队毒样本与分类方法论均 100% 基于公开开源仓库与通用工程实践构建。
