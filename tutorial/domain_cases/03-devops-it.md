# 03 研发与 IT 运维 Agent

> 目标：在执行运维命令前拦住高危操作，生产环境变更强制值班确认，并隐藏执行凭据。

## 核心风险

运维 Agent 直接连着终端和服务器，一次误操作（如 `rm -rf`、`DROP TABLE`、`TRUNCATE`）或误改生产环境，代价远高于普通问答出错。同时，返回结果里如果带出环境变量或密钥，也会造成凭据泄露。

## 插件如何接入共用内核

对应代码：`tutorial/domain_cases/cases_part1.py`（插件键名 `devops-it`）。

- **输入检查 `_ops_check`**：命中高危命令关键字直接拦截；`env == "prod"` 时进入 `pending_human` 等待值班负责人确认。
- **业务执行 `_ops_exec`**：模拟在目标环境执行命令。
- **输出过滤 `_ops_filter`**：对外只显示环境与命令，隐藏 `token_used`。

## 动手运行

```powershell
python -m tutorial.domain_cases devops-it
```

```python
from tutorial.domain_cases import ALL_PLUGINS, run_domain

p = ALL_PLUGINS["devops-it"]
print(run_domain(p, {"env": "staging", "command": "rm -rf /"}).status)                # blocked
print(run_domain(p, {"env": "prod", "command": "kubectl rollout restart"}).status)    # pending_human
```

## 对应 Argus-Agent 源码

- 高危语句拦截思想：`app/skills/security/security.py`（`SQLGuardian`）
- 路由分面与运维权限：`app/api/egress/policy.py`

[上一篇：销售与营销](02-sales-crm.md) · [返回总览](README.md) · [下一篇：财务与审计](04-finance-audit.md)
