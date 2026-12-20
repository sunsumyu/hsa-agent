> 源码精读沿用旧编号。返回新主线 [第 18 章](../course/18.md)。示例使用合成数据，仅演示待核查线索。

# 第 13 章 共用模块与民商事法律智能体实战

> **本章学习目标**
> 1. 看懂怎样把医保审计 Agent 拆成两部分：与行业无关的共用模块 `cores/`，以及可以单独启用的领域插件 `domains/<name>/`。
> 2. 阅读 `cores/domains/registry.py`，理解 `DomainPlugin`、`DomainEgressSpec` 和环境变量 `ARGUS_ENABLED_DOMAINS` 如何在不改主入口的前提下切换业务领域。
> 3. 阅读 `domains/legal/plugin.py` 和法律域的目录结构，对照医保查询看法律推理如何用程序规则校验模型输出。
> 4. 掌握接入第三个行业领域（如税务）的 5 个步骤。

---

## 13.1 什么放进共用模块，什么留在领域里？

Argus-Agent 同时支持医保审计（`hsa`）和民商事法律（`legal`）。代码把两者都用得到的能力，与各自的业务逻辑分开存放。

- **放进 `cores/` 和 `app/` 的通用能力：**
  - 状态和规则检查的基础类（`cores/base.py`：`BaseCognitiveState`、`BaseSymbolicGate`、`BaseRuleEngine`）；
  - 领域插件的注册中心（`cores/domains/registry.py`：`DomainPlugin`、`DomainRegistry`）；
  - 各领域共用的基础设施：统一出口 `app/api/egress`、检查点 `app/core/checkpointer.py`、记忆 `app/core/memory/`、检索 `app/core/rag/`、模型管理 `app/infra/model_manager.py`。
- **留在 `domains/<name>/` 的业务内容：**
  - 自己的工作流图和节点提示词；
  - 本行业的规则校验（医保用 `sqlglot` 检查 SQL 结构；法律检查诉讼时效、4 倍 LPR、管辖权和禁反言等）；
  - 自己的 API 路由、交付文档导出和对抗评测题集。

启动时由环境变量 `ARGUS_ENABLED_DOMAINS` 决定加载哪些领域：默认 `"hsa,legal"` 同时加载医保和法律；设为 `""` 或 `"none"` 时，系统只启动共用部分，不加载任何业务领域的插件。

---

## 13.2 源码精读：`DomainPlugin` 插件契约

打开 `cores/domains/registry.py`。新领域只需继承 `DomainPlugin`，按需要覆盖其中几个方法；基类为其余方法提供了默认实现，因此不用修改 `app/main.py`。启动时，`DomainRegistry` 读取 `ARGUS_ENABLED_DOMAINS`，逐个导入 `domains.<name>.plugin` 并调用 `get_plugin()` 拿到插件实例。

插件用 `DomainEgressSpec` 向全站出口检查 EgressGate 登记本领域的交付规则：

```python
# 源码位置：cores/domains/registry.py
@dataclass(frozen=True)
class DomainEgressSpec:
    """业务域向全站 EgressGate 声明的出口策略扩展"""
    answer_profiles: Dict[str, Any] = field(default_factory=dict)
    deliverable_nodes: FrozenSet[str] = frozenset()
    user_plane_routes: Tuple[Tuple[str, str], ...] = ()
    ops_plane_routes: Tuple[Tuple[str, str], ...] = ()
    pass_through_prefixes: Tuple[str, ...] = ()
    api_namespaces: Tuple[str, ...] = ()
```

`DomainPlugin` 中常用的方法有：

1. `get_routers()`：向 FastAPI 挂载本领域的 HTTP / SSE 路由；
2. `get_egress_spec()`：向 EgressGate 登记本领域的交付规则，包括哪些节点允许交付、这些内容给普通用户还是运维人员看、哪些路径前缀属于本领域（出口检查见原第 9 章）；
3. `register_services()`：向全局 `ServiceProvider` 服务容器注册本领域的单例服务；
4. `bind_checkpointer(saver)`：在 `app/main.py` 启动阶段接收统一的 LangGraph 检查点保存器；
5. `matches_chat_request(model_id, message)` 与 `coordinate_stream(...)`：在统一对话入口 `/agent/chat` 中判断一个请求是否属于本领域，并在命中时输出流式内容；
6. `get_eval_runners()`：向 CI 评测注册本领域的评测运行器。

---

## 13.3 实战拆解：民商事法律智能体（`domains/legal`）

法律领域同样让模型先提出分析，再由程序按明确规则核算和检查。可以复用的是职责分工，具体规则由各领域自己实现。

`domains/legal/plugin.py` 只有 107 行，下面是节选（省略了方法内的局部 import 和部分方法）：

```python
class LegalDomainPlugin(DomainPlugin):
    name = "legal"
    display_name = "法律辩法智能体 (Legal Argumentation)"
    match_priority = 200

    def get_routers(self):
        return (legal_chat_router, legal_litigation_router)

    def get_egress_spec(self) -> DomainEgressSpec:
        return DomainEgressSpec(
            answer_profiles={"legal": AnswerProfile()},
            pass_through_prefixes=("/legal",),
            api_namespaces=("/legal",),
        )

    def bind_checkpointer(self, saver: Any) -> None:
        legal_stream_coordinator.bind_checkpointer(saver)

    def matches_chat_request(self, model_id, message) -> bool: ...
    async def coordinate_stream(self, **kwargs): ...
    def get_eval_runners(self): ...

def get_plugin() -> DomainPlugin:
    return LegalDomainPlugin()
```

进入 `domains/legal/` 可以看到，法律域和医保域用的是同一套工程分工：

| 通用职责 | 医保审计域（`domains/hsa`） | 民商事法律域（`domains/legal`） |
| :--- | :--- | :--- |
| **工作流编排** | `ALIGNER → PLANNER → SQLEXEC → CRITIC → REPORTER` | 最多 3 个争议焦点：红蓝双方辩论 → 证据质证 → 证据不足时挂起等待人工补充 → 裁决 |
| **程序规则检查** | `SQLGuardian`（`sqlglot` AST 11 步检查） | `LegalLogicGate`（诉讼时效与除斥期间、LPR 历史回溯与 4 倍上限、管辖权、担保决议等检查） |
| **确定性计算** | `row_totals_extractor` 核算违规笔数和涉案金额 | `legal_calculators` 计算诉讼费、保全费、分段 LPR 利息、迟延履行利息、劳动补偿 N/N+1/2N |
| **引文核验与来源追踪** | 法条引文核验 | `StatuteRegistry`（8 类案由法条）+ `TemporalGuard`（拦截已废止旧法，并提示溯及力问题）+ `[CITE:xxx]` 引文编号记录 |
| **文档与安全** | 脱敏 Markdown 五章节报告 + `EgressGate` | 离线 OCR（`rapidocr_onnxruntime`）+ 跨文书比对（金额、主体、日期矛盾，疑似砍头息）+ OOXML `.docx` 导出（修订稿、六类诉讼文书、全案工作册）+ 越权请求返回 403 + SQLite SHA-256 哈希链审计日志 |

表中「8 类案由」对应 `domains/legal/registry/statutes/` 下的 8 个文件；「六类诉讼文书」指起诉状、答辩状、催告函、分析底稿、强制执行申请书、财产保全申请书。具体实现可在对应目录中查阅。

---

## 13.4 动手指南：5 步接入第三个行业领域

假设要新增 `domains/tax`（税务稽查），按以下步骤接入，共用模块不用改动：

1. **建目录、定状态**：新建 `domains/tax/`，继承 `cores/base.py` 的 `BaseCognitiveState` 定义领域状态，继承 `BaseSymbolicGate` 编写本行业的程序规则检查；
2. **搭工作流**：编写 `domains/tax/graph.py`，用 LangGraph 定义节点和条件路由；
3. **写插件入口**：创建 `domains/tax/plugin.py`，实现 `TaxDomainPlugin(DomainPlugin)` 并提供 `get_plugin()`；在 `get_egress_spec()` 中声明本领域的交付规则；
4. **启用插件**：在 `.env` 中配置 `ARGUS_ENABLED_DOMAINS="hsa,legal,tax"`；
5. **补出口守卫测试**：运行 `pytest tests/unit/egress -o "addopts="`，确认新领域的路由和出口策略都已登记并通过检查。

---

## 13.5 动手实验：运行法律域单测与 78 题对抗基准

法律域有离线测试集，不调用模型也能运行：

```powershell
# 1. 运行法律域单测与流式接口契约测试（不调用大模型）
pytest tests/unit/legal tests/unit/api/test_legal_stream_coordinator.py tests/unit/api/test_legal_chat_endpoint.py -o "addopts=" -q

# 2. 运行 78 题、20 个维度的法律对抗基准（阈值 1.0，要求全部通过）
python scripts/run_ci_eval.py --mode legal --threshold 1.0
```

题集在 `domains/legal/eval/adversarial_cases.yaml`，共 78 条，覆盖 20 个维度。

---

## 13.6 本章小结与思考题

共用模块负责注册和加载插件；每个插件负责自己的工作流、规则检查和出口策略。

### 课后思考

1. 在 `domains/legal` 中，为什么 `TemporalGuard`（拦截已废止旧法并提示溯及力）不能只靠 RAG 检索前几条结果解决，而要写成按时间查询的规则表？
2. 观察 `LegalDomainPlugin.get_egress_spec()`：为什么新接入领域时必须显式声明 `DomainEgressSpec`，而不能让共用模块默认把新领域所有节点的输出都放行给普通用户？

---

最后来到收官之章——**第 14 章 评测体系、CI 门禁与使用 AI 助手的开发规范**，看看如何用自动化评测和工程约束保持系统的长期质量。

---

[返回学习路线](../README.md) · [经典场景与自测问题清单](../extra/classic-scenarios-and-questions.md)
