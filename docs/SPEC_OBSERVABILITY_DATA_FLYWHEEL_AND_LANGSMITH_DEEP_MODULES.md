# [SPEC] 可观测数据飞轮与 LangSmith 深模块架构规范
=====================================================
**文档编号**: `SPEC-OBS-2026-V1.0`  
**架构范式**: Matt Pocock Deep Module Philosophy (Codebase Design)  
**涉及模块**:
- `app/core/observability_service.py` (`ObservabilityService`)
- `app/core/evaluation_service.py` (`AuditEvaluationService`)
- `app/core/prompt_service.py` (`PromptRegistryService`)
- `app/routes/chat.py` (Thin Controller)
- `app/api/stream_protocol_renderer.py` & `chat_stream_coordinator.py`
- `scripts/run_ci_eval.py` (CI/CD Quality Gate CLI)

---

## 1. 架构演进背景与决策 (Context & Decision)

### 1.1 历史缺陷与违背项
1. **全局可变状态与绕过 DI**：此前观测层使用过程式代码与全局单例 `_langsmith_tracer = None`，测试时无法进行依赖倒置隔离；
2. **供应商 SDK 泄漏**：直接对外暴露 `get_langsmith_client()`，导致上层业务与特定第三方库紧耦合；
3. **单向黑盒流转**：仅将 Trace 上传到云端，缺乏前端 Root Run ID 透传与人工反馈（Feedback）回流机制，未形成“数据飞轮”；
4. **Prompt 硬编码与无法热更**：提示词硬编码在字符串中，无法借助 LangSmith Hub 实现免发版动态调优。

### 1.2 Matt Pocock 架构契约决策
遵循 Matt Pocock 的**“小接口，深实现（Small Interface, Deep Implementation）”**与**“两个适配器法则（Two-Adapter Rule）”**：
- 将可观测体系重构成 3 个内聚的深模块，统一注册于 `ServiceProvider` DI 容器中；
- 外部接口收敛到 2~4 个极窄契约方法，所有脱敏、采样、网络探活、TTL 缓存、Fallback 细节关死在模块内部；
- 提供 `InMemoryObservabilityFake` 供单测零网络开销运行。

---

## 2. 核心深模块规范 (Deep Module Specifications)

### 2.1 可观测中枢：`ObservabilityService`
* **DI 标识**: `"observability"`
* **最小公共接口**:
  - `configure_run(node_name, session_id, extra_meta, base_config) -> RunnableConfig`
  - `get_stream_callbacks() -> List[Any]`
  - `record_feedback(run_id, score, category, comment) -> bool`
  - `node_scope(node_name, session_id, state) -> ContextManager`
  - `shutdown() -> None`
* **深层实现特性**:
  - **医保 PII 自动脱敏**：正则流水线自动对身份证号、手机号、医保卡号、密码密钥进行掩码脱敏；
  - **智能尾部采样（Tail-based Sampling）**：发生报错（error）或长耗时慢调用（> 8.0s）100% 上报，普通成功链路按概率抽样，压降云端账单；
  - **网络探活与代理感知**：双向同步环境变量，Socket 端口超时探测，网络断连时自动静默旁路，绝不阻塞主业务。

### 2.2 持续评测中枢：`AuditEvaluationService`
* **DI 标识**: `"evaluation_service"`
* **最小公共接口**:
  - `evaluate_dataset(dataset_name, experiment_prefix, custom_predict) -> EvalSummary`
  - `evaluate_local_dataset(file_path, predict_fn) -> EvalSummary`
  - `sync_dataset_to_langsmith(dataset_name, file_path, description) -> int`
  - `score_prediction(prediction, ground_truth) -> Dict[str, Any]`
* **深层实现特性**:
  - 双重算法评估：`sql_valid`（纯只读 SELECT 合规性判定）与 `amount_match`（违规金额与涉案人次的物理真值拟合度）；
  - 双模评测支持：支持 LangSmith 云端分布式评估，也支持内网 CI Runner 纯脱机秒级评估。

### 2.3 动态提示词中枢：`PromptRegistryService`
* **DI 标识**: `"prompt_registry"`
* **最小公共接口**:
  - `get_prompt(prompt_name, fallback_template, hub_handle) -> ChatPromptTemplate`
  - `clear_cache(prompt_name) -> None`
* **深层实现特性**:
  - 三级防护机制：本地 60 秒 TTL 高速内存缓存 $\to$ LangSmith Hub 云端动态拉取 $\to$ 异常时 0 毫秒本地 `fallback_template` 兜底（支持字符串模板与已有 `ChatPromptTemplate` 双态传入）。

---

## 3. 前后端交互协议规范 (Stream Envelope Protocol)

### 3.1 首帧元数据透传（Root Run ID 协议）
在客户端与服务端的流式响应（`/agent/chat`）中，当触发 LangGraph 首个 `on_chain_start` 事件时，服务端向流通道吐出第一帧元数据包：
```
:::meta {"run_id": "01a18b97-c218-7a21-8157-e4ab5a7d344a", "session_id": "session-audit-001"}:::
```
* 前端解析此标签，将 `run_id` 绑定至该条 AI 回答卡片的 DOM 状态中。

### 3.2 人工反馈采集端点（Thin Controller）
* **路径**: `POST /agent/feedback` 或 `POST /ins-fqz/agent/feedback`
* **请求体 (FeedbackDTO)**:
  ```json
  {
    "run_id": "01a18b97-c218-7a21-8157-e4ab5a7d344a",
    "score": 1.0,
    "category": "ACCURATE",
    "comment": "保妇康栓违规金额与物理 ClickHouse 真值一致"
  }
  ```
* **响应体**:
  ```json
  {
    "success": true,
    "run_id": "01a18b97-c218-7a21-8157-e4ab5a7d344a"
  }
  ```

---

## 4. CI/CD 质量门禁集成 (Automated Quality Gate)

通过 `scripts/run_ci_eval.py` 脚本，将质量门禁嵌入 CI/CD 流程：

```bash
# 本地快速回归 (适合 Git PR 提测与 pre-push 钩子)
python scripts/run_ci_eval.py --mode local --dataset tests/eval/golden_dataset.json --threshold 0.90

# 云端批量评测 (适合 Nightly 定时巡检与模型大版本发布)
python scripts/run_ci_eval.py --mode cloud --dataset medical-audit-golden-cases --threshold 0.90
```

---

## 5. 契约测试矩阵 (Contract Test Matrix)

所有相关改动均受以下 4 个独立单元测试套件的刚性保障（目前 18 项单测全部通过）：
1. `tests/unit/core/test_observability_service_deep_red.py` (6 passed)
2. `tests/unit/api/test_chat_feedback_endpoint_red.py` (3 passed)
3. `tests/unit/core/test_evaluation_service_deep_red.py` (5 passed)
4. `tests/unit/core/test_prompt_service_deep_red.py` (4 passed)
