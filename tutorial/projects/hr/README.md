# 独立实战项目 6：人力资源（HR）Agent（基于 Argus 通用底座，零耦合）

本目录是一个**完全独立可运行**的 HR Agent，严格遵循「**基于通用 Argus 底座、零反向耦合**」架构：

- **单向复用通用底座**：`cores/base.py`（`BaseCognitiveState`、`BaseSymbolicGate`、`BaseRuleEngine`）、`cores/domains/registry.py`（`DomainPlugin`）、`app/api/egress/`（`EgressGate` 分级 SSE）与 LangGraph `StateGraph`。
- **零反向耦合**：不修改 `app/` 或 `cores/` 任何代码，不导入 `domains/hsa/` 或 `domains/legal/`。

## 快速启动与验收

```powershell
python -m pytest tutorial/projects/hr -o "addopts=" -q
$env:HR_ADMIN_TOKEN = "my-hr-admin-token"
python -m uvicorn hr_api:app --app-dir tutorial/projects/hr --port 8014
# 访问工作台：http://127.0.0.1:8014/hr/workbench
```
