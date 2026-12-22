# AI-Native 研发流水线与跨部门复制手册

本手册基于 `argus-agent` 实战沉淀，用于两件事：
1. **研发内部对齐**：明确 AI 编程 Agent 的自主边界、并行防过载规范与 CI 门禁链路；
2. **全公司横向复制**：将“规则宪法 + 只读工具 + 确定性校验 + 人工红线”模板化推广到产品、运营、客服、财务等部门。

---

## 一、 研发侧：AI 自主边界（能自己干什么 vs 必须人审）

| 级别 | 允许 AI 自主执行 | 必须人工 Owner 审查 / 门禁拦截 |
| :--- | :--- | :--- |
| **代码改动** | 需求拆解、跨文件重构、补写 `tests/unit/` 离线单测、修复 Lint/AST 告警 | 修改 `AGENTS.md`、`CONTEXT.md`、`app/api/egress/policy.py`、`.github/workflows/*`、SQL AST 拦截与对账核心逻辑 |
| **评测与真值** | 运行 `scripts/run_parallel_gate.py --mode fast`（增量）与 `--mode full`（加锁全量） | 修改 `scratch/verified_comprehensive_gt.json` 等基准真值或放宽测试断言 |
| **Git 与发布** | 创建 `ai/*` 分支、运行门禁后调用 `gh pr create --draft` 提交草稿 PR | 直接 `git push` 到 `main` / `develop`、最终点击 Merge PR、线上发版 |
| **排障与查数** | 调用 `tools/dev_toolkit.py` 只读 CLI 查表结构、日志报错、模型探活 | 新建零散一次性脚本、使用写权限账号直连生产库 |

### 配套流水线入口
- **本地增量防卡死**：`python scripts/run_parallel_gate.py --mode fast`（按 `git diff` 仅跑受影响单测）
- **本地提交前全量门禁**：`python scripts/run_parallel_gate.py --mode full`（跨 worktree 文件锁 + 限制线程数）
- **云端 CI 门禁**：`.github/workflows/quality_gate.yml`（5 道离线门禁 + `concurrency: cancel-in-progress: true`）
- **云端自动提 PR & AI Review**：`.github/workflows/ai_auto_pr.yml`、`ai_pr_review.yml`

---

## 二、 跨部门复制模板（产品 / 运营 / 客服 / 财务）

不向非技术部门强推 Git/IDE，而是将研发护栏翻译为 **“一页纸岗位 SOP + 统一术语表 + 人工复核红线”**：

| 部门 | 高频低风险切入场景 | 标准化模板输入 → 输出 | 不可逾越的人工红线 |
| :--- | :--- | :--- | :--- |
| **产品** | 会议纪要转 PRD、需求边界梳理 | 原始纪要 + 业务词汇表 → 带验收标准的 PRD 草稿 | 核心业务规则、跨系统数据口径变更 |
| **运营** | 活动多渠道文案、违禁词初筛 | 活动卖点 + 禁用词清单 → 多端文案 + 自检标记 | 正式对外发布、价格/补贴规则确认 |
| **客服** | 工单自动分类、情绪识别、回复草稿 | 历史工单 + 话术库 → 待确认回复草稿 | **任何涉及退款、赔付、对外法律承诺** |
| **财务** | 流水/发票初分类、异常项提示 | 只读导出表 + 对账规则 → 异常线索列表与归因草稿 | **严禁大模型估算汇总金额/笔数**（必须由公式/脚本确定性核算） |

### 种子用户 3 周推广法
1. **第 1 周（蹲点陪跑）**：每部门选 1–2 名种子用户，锁定 1 个每周耗时 >2 小时的重复任务，现场改造成一键模板。
2. **第 2 周（一页纸 SOP）**：只写“遇到 X 任务 → 用 Y 模板 → 必查 Z 红线”，不讲技术原理。
3. **第 3 周（标杆扩散）**：由种子用户在部门例会演示实测省时效果，再铺开到全员。

---

## 三、 效能度量口径（用数据说话，严禁注水）

统一使用 `python scripts/measure_ai_efficiency.py` 采集数据，遵循以下口径：

1. **交付周期（Lead Time）**：按 PR `createdAt -> mergedAt` 的**中位数（小时）**统计，防止极端大需求拉偏均值。
2. **质量守门指标**：
   - **CI 一次通过率**：AI 提的 PR 首次跑门禁即全绿的比例；
   - **7 天返工率 / Revert 率**：合并后 7 天内回滚或返工修补的比例（防止“写得快但返工多”）。
3. **净节省工时（Net Saved Hours）**：
   $$\text{净节省工时} = N_{\text{AI\_PR}} \times (\text{历史基准人时} - \text{协同中位耗时} - \text{人工 Review 耗时}) - \text{返工惩罚工时}$$
   必须扣除人工 Review 与返工耗时，才计入真实 ROI。
