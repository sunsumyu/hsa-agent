> 源码精读沿用旧编号。返回新主线 [第 15 章](../course/15.md) · [第 16 章](../course/16.md)。示例使用合成数据，仅演示待核查线索。

# 第 12 章 模型端点管理、生命周期与日志与请求追踪

> **本章学习目标**
> 1. 阅读 `app/main.py`，理解 Windows 运行时限制与 FastAPI `lifespan` 的启停顺序。
> 2. 阅读 `app/infra/model_manager.py`，了解模型端点管理、按角色选择端点、检查健康状态、恢复端点及评估稳定性。
> 3. 了解 Langfuse + Phoenix 日志与请求追踪的初始化与关机写入机制。
> 4. 学会使用统一只读诊断工具箱 `tools/dev_toolkit.py`，不再到处放置临时探测脚本。

---

## 12.1 为什么必须通过 `python -m app.main` 启动？

很多开发者习惯直接执行 `uvicorn app.main:app --reload`，但在 Windows 环境下，这容易遇到两个问题：

1. **`ProactorEventLoop` 与 `psycopg` 异步连接池不兼容**，导致 Postgres Checkpointer 或异步驱动直接报错崩溃；
2. **Windows 系统默认保留端口段（4311–4410）**，而 Phoenix 可观测收集器的默认 gRPC 端口恰好落在这个范围内，引发端口绑定失败。

打开 `app/main.py` 顶部，这两条设置在**任何事件循环和第三方库初始化之前**执行：

```python
# 源码位置：app/main.py
# 1. 必须在任何事件循环创建前设置 SelectorEventLoopPolicy
if sys.platform == "win32":
    asyncio.set_event_loop_policy(asyncio.WindowsSelectorEventLoopPolicy())

# 2. 强制避开 Windows 4311-4410 保留端口段
os.environ["PHOENIX_GRPC_PORT"] = "4517"
os.environ["PHOENIX_COLLECTOR_GRPC_PORT"] = "4517"
os.environ["PHOENIX_HOST"] = "127.0.0.1"
```

这就是 `AGENTS.md` 约束第 5 条规定“后端必须经 `python -m app.main` 启动”的原因。

---

## 12.2 FastAPI `lifespan`：启动与优雅关机的顺序

多智能体后端同时挂载了依赖注入容器、数据库连接池、Checkpointer、日志与请求追踪、后台记忆清理任务和模型端点健康检查。如果初始化顺序混乱，或者关机时不释放连接池、不写入追踪数据，容易造成内存泄漏和遥测数据丢失。

`app/main.py` 中的 `lifespan(app: FastAPI)` 处理启动与关机：

```mermaid
flowchart LR
    subgraph STARTUP["启动阶段（顺序不可颠倒）"]
      direction TB
      S1["1. register_services()\n注册全部基础设施与领域服务至 DI 容器"] --> S2["2. backfill_legacy_history()\n自动回填存量历史会话"]
      S2 --> S3["3. create_checkpointer()\n挂载 Checkpointer 并绑定全部领域插件"]
      S3 --> S4["4. init_observability() + log_admin_trust_mode()\n初始化 Langfuse/Phoenix + 提示管理员鉴权模式"]
      S4 --> S5["5. 今日首启端点体检 + 启动 MemoryHub 3600s 周期 GC"]
    end
    subgraph SHUTDOWN["优雅关机阶段（逆序回收）"]
      direction TB
      D1["1. memory_hub.stop_periodic_gc()\n停止后台记忆 GC"] --> D2["2. shutdown_observability()\n写入所有可观测追踪数据"]
      D2 --> D3["3. ServiceProvider.dispose_all()\n释放全部受管单例与外部连接池"]
      D3 --> D4["4. 重置 Checkpointer 全局指针为 MemorySaver\n防热重载/测试复用已关闭句柄"]
    end
    STARTUP -->|yield 运行服务| SHUTDOWN
```

留意启动第 5 步里的**端点恢复逻辑**：

```python
# 源码位置：app/main.py
if usage_tracker.should_run_startup_probe():
    logger.info(">>> [系统启明] 检测到今日首启，自动触发全量算力节点体检")
    usage_tracker.reset_blacklists()  # 强制清除可能存在的历史误封
    asyncio.create_task(model_manager.run_health_check())
```

前一天因为上游限流被临时屏蔽的模型端点，第二天首次启动时会自动清除黑名单并异步检查恢复，不会一直处于不可用状态。

---

## 12.3 源码精读：`ModelManager` 模型端点管理

生产环境不能把整个系统绑死在单一厂商的单个 API Key 上。打开 `app/infra/model_manager.py`，`ModelManager` 作为高层入口，把具体逻辑委托给五个模块：

| 模块 | 负责什么 |
| :--- | :--- |
| **`LLMFactory`**（`llm_factory.py`） | 按配置解析环境变量凭据并构建兼容模型客户端 |
| **`EndpointProber`**（`endpoint_prober.py`） | 检查单个端点 / 全量端点的健康状态与周期性健康检查 |
| **`ComplexityClassifier`**（`complexity_classifier.py`） | 本地启发式复杂度分类（识别简单/复杂任务） |
| **`LocalServiceDetector`**（`local_service_detector.py`） | 自动发现本机推理服务（如 Ollama / vLLM） |
| **`ModelPoolRouter`**（`model_pool_router.py`） | 按节点角色（`planner` / `coder` / `critic`）与重试次数选择端点和回退 |

在挑选可用模型时，`ModelManager.get_model_list()` 会同时结合 `usage_tracker` 的限额检查（`check_limit`）与实时稳定性评分（`stability > 0.2`），绕开频繁超时或报 429 的不稳定端点。

文件末尾用延迟加载导出全局实例：

```python
# 源码位置：app/infra/model_manager.py
from app.core.container import LazyProxy
model_manager = LazyProxy("model_manager")
```

通过 `LazyProxy` 托管给依赖注入容器，避免在 `import` 阶段就触发配置文件读取或网络连接，也让单元测试可以注入 Mock 模型。

---

## 12.4 日志与请求追踪，以及统一诊断工具箱

在多智能体排障时，不要在项目里随手写一堆 `test_ch.py`、`check_neo4j.py`、`ping_llm.py` 然后到处丢。Argus-Agent 把日常检查与诊断能力集中到了只读 CLI 工具箱 **`tools/dev_toolkit.py`**（使用方式见 `.agents/skills/argus-dev-tools/SKILL.md`）：

- 探测 ClickHouse 库表与连通性：`db`
- 探测模型端点和健康状态：`model`
- 诊断 Neo4j 知识图谱：`graph`
- 排查运行日志与追踪链路：`log`
- 检视向量库状态：`milvus`

可观测部分由 `init_observability()` 初始化 Langfuse 与 Phoenix 两套追踪，关闭时由 `shutdown_observability()` 写出缓冲数据。

---

## 12.5 动手实验：体验诊断工具箱与端点管理离线单测

运行以下两条不消耗 LLM 的命令，验证诊断 CLI 与基础设施模块的离线测试：

```powershell
# 1. 查看统一只读诊断工具箱全部子命令
python tools/dev_toolkit.py --help

# 2. 运行模型管理、用量追踪与可观测相关的离线单测
pytest tests/unit -k "model_manager or usage_tracker or observability" -o "addopts="
```

---

## 12.6 本章小结与思考题

本章介绍了 Windows 启动配置、资源的初始化与清理、模型端点管理，以及怎样用日志和请求追踪排查问题。

### 课后思考

1. 在 `app/main.py` 的 `lifespan` 关机收尾阶段，为什么要把 `app.state.saver` 显式置为 `None` 并把领域 Checkpointer 重置为 `MemorySaver()`？如果不重置，在自动化测试连续多次创建/销毁 `TestClient(app)` 时会发生什么？
2. 为什么 `ModelManager` 要通过 `LazyProxy("model_manager")` 导出，而不是在模块导入时直接执行 `model_manager = ModelManager()`？

---

到这里，你已经了解医保审计域（`domains/hsa`）从入口到出口、从记忆到基础设施的工程细节。如果要用这套架构再做一个**不同的行业智能体（例如民商事法律推理）**，代码该怎么复用、边界该怎么划？下一章进入多领域插件化扩展与持续评测。

---

[返回学习路线](../README.md) · [经典场景与自测问题清单](../extra/classic-scenarios-and-questions.md)
