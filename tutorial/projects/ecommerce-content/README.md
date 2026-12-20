# 独立实战项目 9：电商与内容运营 Agent（基于 Argus 通用底座，零耦合）

本目录是一个**完全独立可运行**的电商与内容运营 Agent，严格遵循「**基于通用 Argus 底座、零反向耦合**」架构：

- **单向复用通用底座**：`cores/base.py`（`BaseCognitiveState`、`BaseSymbolicGate`、`BaseRuleEngine`）、`cores/domains/registry.py`（`DomainPlugin`）、`app/api/egress/`（`EgressGate` 分级 SSE）与 LangGraph `StateGraph`。
- **零反向耦合**：不修改 `app/` 或 `cores/` 任何代码，不导入 `domains/hsa/` 或 `domains/legal/`。

## 快速启动与验收

```powershell
python -m pytest tutorial/projects/ecommerce-content -o "addopts=" -q
$env:ECOM_ADMIN_TOKEN = "my-ecom-admin-token"
python -m uvicorn ecom_api:app --app-dir tutorial/projects/ecommerce-content --port 8016
# 访问工作台：http://127.0.0.1:8016/ecom/workbench
```
