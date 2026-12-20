> 源码精读沿用旧编号。返回新主线 [第 17 章](../course/17.md) · [第 19 章](../course/19.md)。示例使用合成数据，仅演示待核查线索。

# 第 14 章 评测体系、CI 门禁与使用 AI 助手的开发规范

> **本章学习目标**
> 1. 了解生产级 Agent 的分层测试：从不调用模型的毫秒级单测到高成本的 LLM-as-judge 端到端评测。
> 2. 理解评测基线的可比性要求（Strict Baseline Integrity），避免自欺欺人的 Before/After 指标对比。
> 3. 阅读 `scripts/run_parallel_gate.py`，了解多 Agent / 多 Worktree 并行改码时的增量门禁与限制 CPU 占用的做法。
> 4. 了解怎样用 `AGENTS.md` + `CONTEXT.md` + SDD/TDD（先写设计与规格、测试先行）管理人类工程师与 AI 编码助手的协作，并完成毕业设计。

---

## 14.1 为什么不要直接裸跑 `pytest`？分层验证

在传统 Web 项目里，改完代码直接敲 `pytest` 是好习惯；但在 Agent 项目里，`pytest.ini` 往往关联着需要调用真实大模型打分（LLM-as-judge）的端到端评测套件。如果每次改一行代码都裸跑 `pytest`，既耗时，也会消耗大量真实 Token。

Argus-Agent 把验证门禁分成四个层级（按运行频率从高到低、成本从零到高）：

```mermaid
flowchart TD
    L1["第 1 层：增量/单模块离线单测（毫秒~数秒，0 Token）\npytest tests/unit/egress -o 'addopts='\npython scripts/run_parallel_gate.py --mode fast"] --> L2["第 2 层：全量离线单测 + 静态质量审计（数十秒，0 Token）\npytest tests/unit -o 'addopts='\npython scripts/code_quality_audit.py"]
    L2 --> L3["第 3 层：规则/拒答/法律确定性对抗基准（低成本）\npytest -m 'rules or refusal' -o 'addopts='\npython scripts/run_ci_eval.py --mode legal --threshold 1.0"]
    L3 --> L4["第 4 层：端到端 LLM-as-Judge 评测套件（提 PR / 发版前）\nbasic / fuzzy / refusal / rules / user_perspective\npython scripts/run_ci_eval.py --mode local"]
```

日常工作流是：**改码阶段跑第 1~2 层（不调用模型，反馈快），合并主干或发版前再跑第 3~4 层端到端回归**。

---

## 14.2 评测基线的可比性要求（Strict Baseline Integrity）

在做 Agent 性能优化或 Prompt 重构时，常见的自欺欺人有两种：

- 改完代码跑了一次新测试集拿了 92%，然后回头靠记忆估一个“之前大概只有 70%”写进汇报；
- 为了让新指标好看，悄悄删掉了旧测试集里最难的几个失败案例，或者修改了真值答案。

因此，`AGENTS.md` 约束第 3 条写明了 **Strict Baseline Integrity（评测基线的可比性要求）**：

1. 任何 Before / After 对比指标，必须严格来自**同源真实代码 + 同源真实测试集**的实跑结果，不能倒推、估算或编造基线；
2. 核心基准真值文件受仓库重点保护（如 `scratch/verified_comprehensive_gt.json`、`scratch/v6_benchmark_result.json`、`scratch/last_5turns_result.json`），不能随意覆盖或污染。

只有基线诚实，每次 Prompt 调整、记忆优化或 RAG 改动带来的真实收益与副作用才能被准确量化。

---

## 14.3 源码精读：`run_parallel_gate.py` 如何支持多 Agent 并行改码

用多个 Git worktree 并行开发时，如果每个工作区同时跑全量测试，测试进程及 BLAS、OpenMP 线程会争用 CPU。

`scripts/run_parallel_gate.py`（200 行）处理了并行过载问题。

### 1. `--mode fast`（默认）：基于 `git diff` 的增量单测

```python
# 源码位置：scripts/run_parallel_gate.py
PATH_TEST_MAPPING: Dict[str, List[str]] = {
    "app/api/egress": ["tests/unit/egress"],
    "app/api": ["tests/unit/api", "tests/unit/egress"],
    "app/core": ["tests/unit/core"],
    "domains/legal": ["tests/unit/legal"],
    "domains/hsa": ["tests/unit/core", "tests/unit/multi_agent"],
    "cores": ["tests/unit/core"],
    "scripts/run_parallel_gate.py": ["tests/unit/core/test_parallel_gate.py"],
}
```

改了 `app/api/egress` 就只跑 `tests/unit/egress`；如果改的不是映射路径，也会兜底跑 `tests/unit/egress` 出口策略守卫，确保基本架构约束没被破坏。

### 2. `--mode full`（提 PR 前）：跨 Worktree 共享锁 + 限制线程数

当多个 Worktree 同时触发全量回归时，`run_parallel_gate.py` 会：

- 基于 `git rev-parse --git-common-dir` 生成**跨 Worktree 共享文件锁**，让多个工作区自动排队顺序执行，避免争抢资源；
- 通过 `build_capped_env(max_threads=2)` 限制 `OMP_NUM_THREADS`、`OPENBLAS_NUM_THREADS`、`MKL_NUM_THREADS` 等环境变量，防止数值计算库占满整机核心。

---

## 14.4 与 AI 助手协作：用工程约束管理开发流程

Argus-Agent 用以下文档与自动化检查约束开发流程，也包括 AI 助手提交的改动：

1. **仓库约束（`AGENTS.md`）**：把六条硬性规则与标准验证命令浓缩在一页内，人和 AI 进仓库第一眼就能读完；
2. **领域单一事实源（`CONTEXT.md` + `schema_registry.yaml` + `policy.py`）**：避免“同名异义”和到处硬编码；
3. **SDD / TDD 开发规范（`docs/superpowers/`）**：复杂特性先写 Design Spec 与 Plan，再测试先行落地；
4. **自动架构守卫（`tests/unit/egress` + `scripts/code_quality_audit.py`）**：把“禁止绕过出口”“禁止静默吞异常”“禁止超长文件”变成 CI 退出码门禁。

---

## 14.5 毕业设计：做一个自己的行业多智能体

读完这 14 篇源码精读，最好的巩固方式是亲手做一次完整实战。你可以任选以下一个方向作为毕业设计：

- **方向 A（横向扩域）**：参照第 13 章，基于 `cores/` 插件框架为 Argus-Agent 新增一个垂直行业插件（如企业财务报销稽核、供应链合规审查或税务风控），要求包含：
  1. 至少 1 个基于 `BaseSymbolicGate` 的确定性规则检查；
  2. 确定性金额/指标对账模块；
  3. 完整接入 `DomainEgressSpec` 并通过 `pytest tests/unit/egress -o "addopts="` 架构守卫；
  4. 至少 10 条离线单元测试覆盖正常路径、门禁拦截与返回受限核查报告。
- **方向 B（纵向加固）**：为现有医保域新增一种复杂审计原型（例如“隐蔽式分解收费”或“跨周期异常购药网络”），补齐对应的 `SQLGuardian` AST 校验规则、经验写入校验测试与 5 条对抗评测用例，并用 `--mode fast` / `--mode full` 门禁验收通过。

---

## 结语

到这里，14 篇源码精读就全部结束了。新版主线 20 章从 [第 0 章](../course/00.md) 开始，按 5W1H（What / Why / Who / When / Where / How）讲解同一套系统；遇到想对照源码的章节，可以随时回到本部分查阅。

如果整套教程只留下一句话带进你的下一个项目，希望是这一句：

> **大模型负责打开智能的上限，确定性工程门禁负责守住生产的下限。**

可以继续翻看两篇番外——[番外 1：高频面试追问与架构权衡速查](../extra/interview-qa.md) 与 [番外 2：本地环境启动与排障速查手册](../extra/local-setup-and-runbook.md)。

---

[返回学习路线](../README.md) · [经典场景与自测问题清单](../extra/classic-scenarios-and-questions.md)
