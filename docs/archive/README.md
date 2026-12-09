# Argus-Agent 历史演进与归档文档聚合索引

> [!NOTE]
> 本目录存放 2026 年 5 月 ~ 6 月期间的早期架构白皮书、记忆演进方案、重复迭代的重构计划及早期评测报告。这些文档已完成历史使命，**仅供版本演进溯源参考**；当前系统实现与工程规范请以仓库宪法 [AGENTS.md](../../AGENTS.md)、领域词汇表 [CONTEXT.md](../../CONTEXT.md) 及 [docs/README.md](../README.md) 中的现行权威文档为准。

---

## 一、早期架构白皮书与记忆演进（`architecture_v1_v37/`）

| 归档文档 | 原主题 | 现行替代权威文档 |
| :--- | :--- | :--- |
| `HSA_Agent_Core_Architecture.md` / `HSA_Agent_Core_Architecture_Part2.md` / `HSA_Agent_Core_Architecture_Part3_Data_Storage.md` | 早期核心架构与存储白皮书 | [END_TO_END_DATA_FLOW_WALKTHROUGH.md](../END_TO_END_DATA_FLOW_WALKTHROUGH.md) & [CLASS_DIAGRAM_AND_CODE_WALKTHROUGH.md](../CLASS_DIAGRAM_AND_CODE_WALKTHROUGH.md) |
| `technical_design.md` | 早期技术设计文档 | [ARGUS_PROJECT_DESIGN_ARCHITECTURE_AND_INTERVIEW_HANDBOOK.md](../ARGUS_PROJECT_DESIGN_ARCHITECTURE_AND_INTERVIEW_HANDBOOK.md) |
| `production_agent_architecture.md` | V35 生产级大表稽核方案 | [END_TO_END_DATA_FLOW_WALKTHROUGH.md](../END_TO_END_DATA_FLOW_WALKTHROUGH.md) |
| `architecture_and_memory_flow.md` | 早期架构与记忆演示 | [END_TO_END_DATA_FLOW_WALKTHROUGH.md](../END_TO_END_DATA_FLOW_WALKTHROUGH.md) |
| `hsa_unified_memory_hub_design.md` | 统一记忆中枢早期设计 | [END_TO_END_DATA_FLOW_WALKTHROUGH.md](../END_TO_END_DATA_FLOW_WALKTHROUGH.md) & `app/infra/memory/` |
| `hsa_v4_memory_evolution_plan.md` | V4.0 记忆系统演进计划 | [END_TO_END_DATA_FLOW_WALKTHROUGH.md](../END_TO_END_DATA_FLOW_WALKTHROUGH.md) |
| `memory_storage_implementation.md` | 早期记忆存储实现解析 | [END_TO_END_DATA_FLOW_WALKTHROUGH.md](../END_TO_END_DATA_FLOW_WALKTHROUGH.md) |
| `enterprise_optimization_blueprint_v4.md` | V4.6 记忆与知识中枢蓝图 | [SPEC_DETERMINISTIC_CACHE_AND_SCHEMA_SEAMS.md](../SPEC_DETERMINISTIC_CACHE_AND_SCHEMA_SEAMS.md) |
| `hsa_agent_interview_master_guide.md` | 早期面试通关指南 | [ARGUS_PROJECT_DESIGN_ARCHITECTURE_AND_INTERVIEW_HANDBOOK.md](../ARGUS_PROJECT_DESIGN_ARCHITECTURE_AND_INTERVIEW_HANDBOOK.md) & [RECENT_INTERVIEW_QA_DEEP_DIVE.md](../RECENT_INTERVIEW_QA_DEEP_DIVE.md) |

---

## 二、早期重构方案、差距分析与单点修复（`plans_and_analyses_2026q2/`）

| 归档分组 | 包含文档 | 现行替代权威文档 |
| :--- | :--- | :--- |
| **外部范式对比分析** | `anthropic_architecture_analysis.md`、`vellum_architecture_analysis.md` | [SINGLE_VS_MULTI_AGENT_ARCHITECTURE_ANALYSIS.md](../SINGLE_VS_MULTI_AGENT_ARCHITECTURE_ANALYSIS.md) |
| **项目短板与阶段分析** | `project_shortcomings_analysis.md`、`project_analysis.md` | [ARGUS_PROJECT_DESIGN_ARCHITECTURE_AND_INTERVIEW_HANDBOOK.md](../ARGUS_PROJECT_DESIGN_ARCHITECTURE_AND_INTERVIEW_HANDBOOK.md) |
| **多轮重构迭代方案（V2/V5/路线图）** | `optimization_roadmap.md`、`industrial_refactoring_plan.md`、`enterprise_architecture_refactoring_plan_v2.md`、`enterprise_architecture_refactoring_plan_v5.md`、`architecture_optimization_plan.md` | [ARCHITECTURE_REFACTORING_GUIDE.md](../ARCHITECTURE_REFACTORING_GUIDE.md) & [REFACTORING_SPEC_DEEP_MODULES_AND_HELLO_AGENTS.md](../REFACTORING_SPEC_DEEP_MODULES_AND_HELLO_AGENTS.md) |
| **认知硬化与 7 维精度方案** | `hsa_cognitive_hardening_plan.md`、`enterprise_optimization_7metrics_precision.md` | [neuro_symbolic_guardrails_and_agent_engineering_guide.md](../neuro_symbolic_guardrails_and_agent_engineering_guide.md) & [guardrails_and_antipatterns.md](../guardrails_and_antipatterns.md) |
| **特定问题单点修复计划** | `FIX_PLAN_QA_CUST26.md`、`QA_CUST_27_improvement_plan.md` | [SPEC_MULTITURN_STATE_MACHINE_AND_CONTEXT_GOVERNANCE.md](../SPEC_MULTITURN_STATE_MACHINE_AND_CONTEXT_GOVERNANCE.md) |
| **早期 V37 评测报告与全景图** | `agent_test_report_v37_final.md`、`agent_testing_benchmark_panorama.md` | [tests/eval/README.md](../../tests/eval/README.md) & [scripts/README.md](../../scripts/README.md) |

---

## 三、其他历史档案

- **早期 Master 系列手册（2026-05）**：[docs/archive/master/README.md](master/README.md)（`01_system_architecture` ~ `06_audit_scenarios`）
- **早期基准实跑日志（2026-04 ~ 05）**：[docs/archive/benchmark_logs/](benchmark_logs/)（含 `agent_evolution_report.md` 及历次实跑日志）
- **早期安全修复台账**：[FIXES.md](../../FIXES.md)
- **演化全志原始切片**：[tools/_history_chunk.md](../../tools/_history_chunk.md)
- **早期评测报告**：[tests/eval/benchmark_report.md](../../tests/eval/benchmark_report.md)、[data/performance_audit_report.md](../../data/performance_audit_report.md)、[data/test_qa_new_02_report.md](../../data/test_qa_new_02_report.md)
