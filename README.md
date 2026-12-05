# PatchGuard-Eval

> 面向 Coding Agent 基准测试的三层漏斗自动化评测与防作弊（Anti-Reward-Hacking）质检框架 Demo。

## 核心架构（3-Layer Funnel）

1. **Layer 1 · 确定性 Docker 沙盒层**：无网隔离执行 + Pre-patch 基准体检（F2P 必挂 / P2P 必过 / Flaky 检测）+ `pytest` JUnit 解析与超时强杀。
2. **Layer 2 · 静态 Diff + AST 反作弊门禁**：零 LLM 成本拦截篡改测试、面向用例硬编码、异常静默吞没、生产代码 mock 绕过与越界修改。
3. **Layer 3 · 双异构 Judge 交叉评审与人工分流**：证据引用式结构化评审 + 一致率统计（Cohen's Kappa）+ 仅对分歧/软告警样本输出单文件 HTML 人工复核台。

## 快速开始（Week 1 进度）

```bash
# 安装依赖
uv sync

# 检查本地运行环境（Python / Git / Docker）
uv run patchguard check-env

# 预检示例任务与补丁 JSONL（无需 Docker）
uv run patchguard run-sandbox --tasks benchmarks/sample_tasks.jsonl --patches benchmarks/sample_patches.jsonl --dry-run

# 运行单元测试
uv run pytest
```

## 合规声明

本项目所有任务样本、红队毒样本与分类方法论均 100% 基于公开开源仓库与通用工程实践构建。
