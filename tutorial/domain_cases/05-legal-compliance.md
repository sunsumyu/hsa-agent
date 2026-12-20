# 05 法务与合规 Agent

> 目标：拦截对已废止旧法的引用，核验引文确实出现在本轮检索材料中，并隐藏案件私有归属。

## 核心风险

法务场景最怕两类错误：
1. 模型训练语料里有大量《合同法》《担保法》《侵权责任法》等旧法，回答时容易误引；
2. 看似像样的法条引用，其实不在本轮检索到的原文里（甚至压根不存在）。
3. 同一系统服务多个客户时，必须隔离案件归属信息（伦理墙）。

## 插件如何接入共用内核

对应代码：`tutorial/domain_cases/cases_part1.py`（插件键名 `legal-compliance`）。

- **输入检查 `_legal_check`**：检查是否包含已废止旧法名，并核验 `quote` 是否确实存在于 `sources[doc_id]`。
- **业务执行 `_legal_exec`**：通过校验后生成核验结果。
- **输出过滤 `_legal_filter`**：隐藏 `case_owner` 私有归属字段。

## 动手运行

```powershell
python -m tutorial.domain_cases legal-compliance
```

## 对应 Argus-Agent 源码

- 废止法拦截与引文守卫：`app/core/rag/law_metadata_guard.py`、`domains/legal/registry/temporal_guard.py`
- 案件隔离（伦理墙）：`domains/legal/security/case_isolation.py`
- 插件入口：`domains/legal/plugin.py`

[上一篇：财务与审计](04-finance-audit.md) · [返回总览](README.md) · [下一篇：人力资源](06-hr.md)
