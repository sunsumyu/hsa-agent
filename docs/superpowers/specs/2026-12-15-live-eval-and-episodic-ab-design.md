# Live 评测对齐与情景记忆 A/B 对照设计规约 (SPEC)

- **日期**：2026-12-15
- **状态**：Verified（切片 1–4 均已实跑闭环；A/B 实测结果见 §5）
- **关联前置**：已完成 `episodic_failure_mode` 配置开关（[app/core/config.py](../../../app/core/config.py)）、写入 SQL 脱敏隔离（[domains/hsa/agents/consolidator_agent.py](../../../domains/hsa/agents/consolidator_agent.py)）及召回配额隔离（[app/core/memory/types/episodic.py](../../../app/core/memory/types/episodic.py)），并通过 32 项离线单测（[tests/unit/test_episodic_failure_mode.py](../../../tests/unit/test_episodic_failure_mode.py)）。

---

## 1. 背景与已验证根因

在 2026-12-15 的 `live` 端到端评测（`eval_fb2c5046295f` 与 `eval_db758891fd98`）中，两组均录得 `task_completion_rate = 0.00% (0/5)` 与 `numeric_hallucination = 100.00%`，且 `tool_calls_total = 0`、`ttft_ms = null`。经排查确认以下三处根因：

1. **评测数据集与物理库不匹配**：[tests/eval/golden_dataset.json](../../../tests/eval/golden_dataset.json) 为脱机合成演示样例（依赖 `PSN_20210001`、`PSN_20210002` 及 `fqz_all_yy_yd_1.psn_no`）；当前 ClickHouse 物理库真实表（如 `fqz_gz_jzsj_all_ql` 2,618 行、`fqz_fymx_test` 4,955 行）中不存在该批合成患者，且 `fqz_all_yy_yd_1` 无 `psn_no` 字段。
2. **结果解析接缝退化**：[domains/hsa/plugin.py](../../../domains/hsa/plugin.py) 的 `_invoke_hsa_live_agent` 仅在 `raw_data` 为 `list` 或 `[` 开头的 JSON 数组字符串时调用 `extract_db_totals`，导致带文本前缀或非数组格式的 `raw_data` 被直接降级为 `total_amount = 0.0`。
3. **工具轨迹遥测未回传**：`_invoke_hsa_live_agent` 直接调用 `executor.ainvoke` 后未将 `sql_history` / 工具执行结果映射到 `tool_traces` 返回给 `runner.py`，导致 `tool_first_pass_rate` 与 `tool_heal_rate` 显示 `未采样`。

---

## 2. 目标与非目标

### 目标
1. 建立与当前 ClickHouse 物理库真实数据对齐的 `live` 评测集，确保端到端评测反映真实能力。
2. 以 TDD 方式加固 `plugin.py` 的结果解析与 `tool_traces` 遥测回传接缝。
3. 在可用基线上完成 `ARGUS_EPISODIC_FAILURE_MODE`（`offline_only` vs `recall_abstract_failure`）的真实 A/B 对照实测并做出保留/下线决策。

### 非目标
- **不修改** ClickHouse 物理业务原表数据（严禁向真实审计表灌入合成测试数据）。
- **不破坏** `tests/eval/golden_dataset.json` 现有的 `--mode local` 脱机 CI 门禁行为。
- 暂不在本轮引入 `MemoryItem` 的人工 `version` / `owner`（责任人）字段（留待后续知识库多人协同治理阶段）。

---

## 3. 工程切片计划（Tracer-Bullet Slices）

### 切片 1：对齐物理库真值评测集（依赖：无）
- **交付物**：新增 `tests/eval/live_golden_dataset.json`。
- **设计要点**：
  - 从已在当前 ClickHouse 物理库核验过的真值基线（参考 [scratch/verified_comprehensive_gt.json](../../../scratch/verified_comprehensive_gt.json)，覆盖 `fqz_fymx_test`、`fqz_gz_jzsj_all_ql`）抽取 5～10 条代表性病例（含单表聚合、多维度过滤及易错 SQL 场景）。
  - 每条用例明确 `ground_truth_amounts` 与 `expected_count`，并在入库前通过 `python tools/dev_toolkit.py db query` 复核真值。

### 切片 2：加固 `plugin.py` 确定性结果提取接缝（依赖：无，TDD）
- **交付物**：更新 [domains/hsa/plugin.py](../../../domains/hsa/plugin.py) 与新增单元测试 `tests/unit/test_hsa_live_eval_adapter.py`。
- **设计要点**：
  - 先写红灯单测，覆盖 `raw_data` 的三种形态：JSON 数组、带前缀文本/Markdown 表格、空/失败文本。
  - 在 `_invoke_hsa_live_agent` 中统一委托确定性提取器（优先结构化结果集，其次文本/表格解析 + `extract_db_totals`）计算 `total_amount` 与 `det_count`，严禁静默退化为 `0.0`。

### 切片 3：打通 `live` 工具轨迹与耗时遥测（依赖：切片 2，TDD）
- **交付物**：更新 [domains/hsa/plugin.py](../../../domains/hsa/plugin.py)（及必要时 [app/core/evaluation/runner.py](../../../app/core/evaluation/runner.py) 对 `pred["tool_traces"]` 的透传）+ 单测。
- **设计要点**：
  - 从 `final_state` 提取 `sql_history`、`error_log` 与重试记录，映射为 `ToolCallTrace` 列表返回（标明首轮是否成功、是否经过自愈），使 5 维计分卡可真实采样 `tool_first_pass_rate`、`tool_final_success_rate` 与 `tool_heal_rate`。

### 切片 4：执行真实 A/B 实测与决策闭环（依赖：切片 1、2、3）
- **运行命令**：
  1. 基线组：`$env:ARGUS_EPISODIC_FAILURE_MODE="offline_only"; python scripts/run_ci_eval.py --mode live --dataset tests/eval/live_golden_dataset.json --professional --save`
  2. 对照组：`$env:ARGUS_EPISODIC_FAILURE_MODE="recall_abstract_failure"; python scripts/run_ci_eval.py --mode live --dataset tests/eval/live_golden_dataset.json --professional --save --compare-last`
- **决策门限**：
  - **保留开关**：对照组 `tool_first_pass_rate` 明显提升，且 `task_completion_rate` 不低于基线、单题成本增幅在可接受范围内（可进一步限定仅 `L2_MULTI_AGENT` 启用）。
  - **下线分支**：若 `task_completion_rate` 下降或无正向收益，则移除运行时失败写入与 `<pitfall_warnings>` 召回分支，回归纯 `offline_only` + `data/badcases.jsonl` 离线飞轮。

---

## 4. 验收门禁
1. 离线单测全绿：`pytest -m unit`（含 `tests/unit/test_episodic_failure_mode.py`、`tests/unit/test_hsa_live_eval_adapter.py`）。
2. 本地门禁保持通过：`python scripts/run_ci_eval.py --mode local --professional`。
3. `live` 实测产出完整 5 维计分卡（`tool_first_pass_rate` 非 `未采样`，`task_completion_rate` 基于真实物理库核验）。

---

## 5. 实测 A/B 结果（2026-12-22，ClickHouse `26.9.10.4`）

| 指标 | 基线 `offline_only` (`eval_9698bd89f981`) | 对照 `recall_abstract_failure` (`eval_b3a243b371a8`) | 差值（对照 - 基线） |
| :--- | :--- | :--- | :--- |
| 任务完成率 | `100.00% (5/5)` | `100.00% (5/5)` | `0.00%` |
| 工具首轮成功率 | `60.00%` | `60.00%` | `0.00%` |
| 工具终态成功率 | `100.00%` | `100.00%` | `0.00%` |
| 幻觉比例 | `0.00%`（数值/引文/误调均 0%） | `0.00%`（数值/引文/误调均 0%） | `0.00%` |
| E2E 均值耗时 | `35995.9ms` | `24411.4ms` | `-11584.53ms` |
| 总 Tokens / 总成本 | `52,059` / `\$0.010509` | `51,576` / `\$0.010100` | `-483` / `-\$0.000409` |
| PromptCache 命中率 | `28.58%` (`13,184 tok`) | `79.68%` (`36,736 tok`) | `+51.10%`（顺序热缓存混杂） |
| 路由跳过 / 回退 | `0` / `1` | `0` / `1` | `0` / `0` |

**门禁判定**：`UNCHANGED_PASS`。

**决策建议**：在当前 5 题 `live_golden_dataset` 上，`recall_abstract_failure` 未带来 `tool_first_pass_rate` 提升（两组均为 `60.00%`）；耗时下降主要受冷热 **PromptCache 命中率**差异（`28.58%` → `79.68%`）混杂，不归因于失败记忆召回。建议默认维持 **`offline_only`**（仅离线飞轮），后续若需进一步评估可仅在更复杂的 `L2_MULTI_AGENT` 题集上做冷热对称复测，否则可直接下线运行时 `<pitfall_warnings>` 召回分支。

**已执行决策（2026-12-22）**：已按上述结论下线 `episodic_failure_mode` 配置开关、`_persist_abstract_failure()` 写入分支及 `<pitfall_warnings>` 运行时召回格式化逻辑，回归纯 `offline_only` 模式。
