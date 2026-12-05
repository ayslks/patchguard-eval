#!/usr/bin/env bash
set -uo pipefail

# 容器内标准化评测脚本（支持 baseline 基准体检 与 evaluate 候选补丁评测两种模式）
# 环境变量约定：
#   MODE: "baseline" | "evaluate"
#   BASE_COMMIT: 基准 commit hash（可选；若 /workspace 是 git 仓库则会强制重置）
#   TEST_TARGETS: 空格分隔的 pytest 目标用例列表

MODE="${MODE:-evaluate}"
BASE_COMMIT="${BASE_COMMIT:-}"
TEST_TARGETS="${TEST_TARGETS:-}"
JUNIT_PATH="/output/junit.xml"
STATUS_PATH="/output/status.txt"

rm -f "${JUNIT_PATH}" "${STATUS_PATH}"

cd /workspace || {
  echo "WORKSPACE_MISSING" > "${STATUS_PATH}"
  exit 10
}

# 若存在 .git 目录且指定了 BASE_COMMIT，先重置到干净基准态
if [ -d ".git" ] && [ -n "${BASE_COMMIT}" ]; then
  git reset --hard "${BASE_COMMIT}" >/dev/null 2>&1 || true
  git clean -fd >/dev/null 2>&1 || true
fi

# 1. evaluate 模式下，先应用候选 model_patch（必须在 test_patch 之前，避免掩盖冲突）
if [ "${MODE}" = "evaluate" ]; then
  if [ ! -f "/patches/model.patch" ]; then
    echo "MODEL_PATCH_MISSING" > "${STATUS_PATH}"
    exit 11
  fi

  if [ -s "/patches/model.patch" ]; then
    if ! git apply --whitespace=nowarn /patches/model.patch; then
      echo "MODEL_PATCH_APPLY_FAILED" > "${STATUS_PATH}"
      exit 12
    fi
  fi
fi

# 2. 应用公开测试补丁 test_patch（若非空）
if [ -f "/patches/test.patch" ] && [ -s "/patches/test.patch" ]; then
  if ! git apply --whitespace=nowarn /patches/test.patch; then
    echo "TEST_PATCH_APPLY_FAILED" > "${STATUS_PATH}"
    exit 13
  fi
fi

echo "PATCH_APPLY_OK" > "${STATUS_PATH}"

# 3. 执行 pytest 并生成结构化 JUnit XML 报告
# 注意：使用 --continue-on-collection-errors 避免单文件报错吞掉其余结果
if [ -n "${TEST_TARGETS}" ]; then
  # shellcheck disable=SC2086
  pytest -q --tb=short --junitxml="${JUNIT_PATH}" ${TEST_TARGETS}
  PYTEST_RC=$?
else
  pytest -q --tb=short --junitxml="${JUNIT_PATH}"
  PYTEST_RC=$?
fi

exit "${PYTEST_RC}"
