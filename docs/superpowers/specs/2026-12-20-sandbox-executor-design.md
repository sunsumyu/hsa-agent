# SandboxExecutor 设计规约（强隔离执行深模块）

> **Status:** Implemented（Phase 1–3 核心与业务接线已落地；真实 Docker 红队测试脚本已就绪，待本机启动 Docker Desktop 后实跑验证）  
> **Date:** 2026-12-20  
> **Scope:** 为 Argus-Agent 即将落地的两大高风险执行场景——**Python 复杂分析（Code Interpreter）**与**不可信用户上传文件解析（PDF/Word/压缩包）**——提供统一的强隔离执行接缝（`SandboxExecutor`）。借鉴 OpenAI Codex Sandbox 的默认拒绝、非对称读写与边界解耦原则，同时遵循 Matt Pocock 深模块准则（`codebase-design`）。

---

## 1. 为什么现在立这个接缝（Matt 准则核验）

仓库此前没有任意 shell 或自由外联工具，因此提前抽象沙盒属于假想接缝。现在已确认存在**两个真实的强隔离场景**（真实多适配器）：

1. **不可信文件解析（`file_parse`）**：法律/审计模块解析外部上传的 PDF、Word、压缩包，防解析库漏洞与 Zip Bomb。
2. **Python 复杂分析（`python_analysis`）**：当 ClickHouse SQL 表达不了复杂时序、聚类、异常检测时，由模型生成受控 `pandas`/`numpy`/`scipy` 脚本分析只读数据快照。

两者共享同一套底线约束：**默认断网、只读输入、禁继承宿主密钥、CPU/内存/超时硬上限、仅回传白名单产物、生产 Fail-Closed**。把它们收口到单一深模块 `app/core/sandbox/`，避免业务层散落 `subprocess` 调用与各自打补丁。

> [!IMPORTANT]
> **范围边界（Non-Goals）**：
> - 不提供通用交互式宿主机 Shell。
> - 不开放直连外网或 HTTP 代理（两个场景均固定 `network=False`）。
> - 不替 `SQLGuardian` 做 SQL 语义校验；Code Interpreter 不直连 ClickHouse，只读取主流程导出的只读快照。
> - 不包含 MCP Client / 外部联网工具出站代理（待真实引入第三方 MCP Client 时另行设计）。

---

## 2. 架构与数据流

```mermaid
flowchart LR
    Caller["业务调用方 (FileParser / CodeInterpreter)"] --> Seam["SandboxExecutor.run(SandboxRequest)"]
    subgraph Core["app/core/sandbox/ (深模块)"]
        Seam --> Validate["1. 输入预检 (路径穿越/大小/魔数/命令白名单)"]
        Validate --> Env["2. 环境变量白名单 (禁继承宿主 os.environ)"]
        Env --> Backend{"3. 运行时适配器 (内部接缝)"}
        Backend --> Docker["DockerSandboxAdapter (首选: 跨 Win/Linux)"]
        Backend -.-> Bwrap["BwrapSeccompAdapter (可选: Linux 高并发低延迟)"]
        Backend -.-> Fake["FakeSandboxAdapter (纯单测)"]
        Docker --> Harvest["4. 输出收集与截断 (/out 白名单 + stdout/stderr 上限)"]
        Harvest --> Audit["5. 审计留痕 (AuditTrail: sandbox_exec)"]
    end
    Audit --> Result["SandboxResult (回主流程)"]
```

### 与现有体系的衔接

- **ClickHouse**：Code Interpreter 拿不到连接串；主流程先经 `SQLGuardian` + 只读账号查出数据，落盘为 CSV/Parquet，以只读方式挂入 `/in`。
- **EgressGate**：沙盒产物（指标 JSON、图表、解析文本）不直发客户端，仍须经业务层确定性核验与 `EgressGate` 放行。
- **AuditTrail**：每次执行记录 `event_type="sandbox_exec"`（含 `kind`、`input_hash`、`exit_code`、`timed_out`、`oom_killed`、`duration_ms`，不含原始敏感文件内容）。

---

## 3. 对外接口契约（`app/core/sandbox/contracts.py`）

接口刻意保持极小；调用方**无需**也不得指定网络开关、环境变量透传、挂载宿主机路径或容器特权参数。

```python
from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
from typing import Dict, Literal, Protocol, Union

SandboxKind = Literal["file_parse", "python_analysis"]


class SandboxUnavailableError(RuntimeError):
    """强隔离后端不可用时抛出（生产环境 Fail-Closed，严禁静默降级）。"""


class SandboxInputRejectedError(ValueError):
    """输入违反静态预检规则（路径穿越、超限、魔数不符等）。"""


@dataclass(frozen=True)
class SandboxRequest:
    kind: SandboxKind
    command: tuple[str, ...]                          # 仅允许固定镜像入口或白名单参数
    input_files: Dict[str, Union[bytes, Path]] = field(default_factory=dict)  # 扁平相对文件名 -> 内容，只读挂载至 /in
    timeout_s: int = 30
    memory_mb: int = 512
    cpus: float = 1.0
    max_output_bytes: int = 10 * 1024 * 1024          # /out 单次产物总上限
    max_log_bytes: int = 256 * 1024                   # stdout / stderr 各自截断上限


@dataclass(frozen=True)
class SandboxResult:
    exit_code: int
    stdout: str
    stderr: str
    artifacts: Dict[str, bytes]                       # 仅收集 /out 下白名单扩展名且未超限的普通文件
    timed_out: bool = False
    oom_killed: bool = False
    duration_ms: float = 0.0
    backend: str = ""


class SandboxExecutor(Protocol):
    async def run(self, request: SandboxRequest) -> SandboxResult: ...
```

---

## 4. 五条不可妥协的安全硬规则

1. **生产环境 Fail-Closed**：未检测到可用强隔离后端（Docker daemon 不可达等）时，抛出 `SandboxUnavailableError`，**严禁**回退到裸 `subprocess.run`。仅在显式单元测试/CI 中使用 `FakeSandboxAdapter`。
2. **默认断网**：Docker 执行固定 `--network=none`；`SandboxRequest` 不暴露 `network` 字段，避免调用方误开。
3. **环境变量白名单**：绝不透传宿主 `os.environ`，仅注入固定最小集合（如 `PYTHONNOUSERSITE=1`、`PYTHONDONTWRITEBYTECODE=1`、`MPLCONFIGDIR=/tmp/mpl`、`HOME=/tmp`），防止模型脚本吐出 LLM API Key、数据库密码或 `ARGUS_ADMIN_TOKEN`。
4. **只读根 + 隔离临时目录 + 非特权**：
   - Docker 参数基线：
     `--rm --network=none --read-only --cap-drop=ALL --security-opt=no-new-privileges --user=65534:65534 --pids-limit=64 --memory=<M>m --memory-swap=<M>m --cpus=<C> --tmpfs /tmp:rw,noexec,nosuid,size=128m`
   - `/in` 以 `:ro` 只读挂载，`/out` 仅作为当次隔离目录写入，执行结束立即清理宿主机临时目录。
   - **禁止**跟随 `/out` 内的符号链接回传文件（防符号链接逃逸读宿主）。
5. **输入输出防炸（反 DoS / Zip Bomb）**：
   - `input_files` key 严禁包含 `/`、`\`、`..` 或绝对路径，防止写入宿主机临时目录外。
   - `file_parse` 额外校验：单文件大小上限、魔数/MIME 与后缀一致、压缩包解压总字节数 / 文件数 / 膨胀比 / 嵌套深度硬上限。
   - `stdout`、`stderr` 与 `/out` 产物总大小均在采集层按字节硬截断。

---

## 5. 适配器与镜像分层

| 适配器 / 镜像 | 定位 | 备注 |
| :--- | :--- | :--- |
| `DockerSandboxAdapter` | **Phase 1 默认首选** | Windows 本地开发与 Linux 生产行为一致，避开跨三套 OS 内核原语的维护成本 |
| `BwrapSeccompAdapter` | 可选演进（暂不实现） | 仅当 Linux 生产压测证明容器冷启动成为瓶颈且不依赖 Docker daemon 时再新增 |
| `FakeSandboxAdapter` | 单元测试专用 | 零外部依赖，支持模拟超时、OOM 与产物返回 |
| `argus-sandbox-parser` 镜像 | 供 `file_parse` 使用 | 最小化解析依赖（不含 LLM SDK、ClickHouse 驱动、Neo4j 驱动） |
| `argus-sandbox-pyanalysis` 镜像 | 供 `python_analysis` 使用 | 预装 `pandas`/`numpy`/`scipy`/`matplotlib`（运行期禁 `pip`） |

---

## 6. 分阶段实施顺序（推荐）

1. **Phase 1 — 契约与假适配器**：实现 `app/core/sandbox/contracts.py`、`input_guard.py`（路径/大小/魔数/截断校验）、`FakeSandboxAdapter` 与 Fail-Closed 工厂函数。
2. **Phase 2 — `DockerSandboxAdapter` + `file_parse` 接入**：以不可信文件解析作为第一个真实业务接入点，验证镜像构建、只读挂载、资源限制与审计留痕。
3. **Phase 3 — `python_analysis`（Code Interpreter）接入**：主流程 `SQLGuardian` 导出快照 → 挂载 `/in` → 沙盒跑脚本 → 指标 JSON 交叉校验后回传。

---

## 7. 验收标准与红队测试用例（穿过 `SandboxExecutor.run` 接口）

- [x] **单测（离线，零 Docker）**：
  - 含 `../`、绝对路径、空文件名的 `input_files` key 触发 `SandboxInputRejectedError`。
  - 模拟超时、OOM 与超大 `stdout`/`/out` 均正确置位并截断。
  - 无后端且非测试模式时触发 `SandboxUnavailableError`（不降级执行）。
  - 业务接线契约（`tests/unit/test_sandbox_last_mile_wiring.py`）：`/legal/parse-file`、`/legal/cross-check-files` 沙盒路由与 Fail-Closed，及 `run_sandboxed_python_analysis` 在 `skill_registry` 与 Coder RBAC 中的接入。
- [ ] **集成红队测试（真实 Docker 容器，已编写至 `tests/integration/test_sandbox_docker_redteam.py`，待启动 Docker Desktop 后实跑）**：
  - **外联逃逸**：脚本尝试连接 `1.1.1.1:80` / DNS 解析必须立即失败。
  - **密钥窃取**：宿主存在 `ARGUS_ADMIN_TOKEN` / `OPENAI_API_KEY` 时，沙盒内 `os.environ` 中不可见。
  - **文件系统篡改**：尝试写入 `/in`、`/etc`、`/` 必须失败（`Read-only file system`）。
  - **符号链接逃逸**：在 `/out` 创建指向 `/etc/passwd` 的 symlink，采集层不得回传该内容。
  - **死循环超时**：`while True: pass` 在 `timeout_s` 内被终止且 `timed_out=True`。
  - **内存炸弹**：申请超过 `memory_mb` 的内存时被内核终止且 `oom_killed=True`。
  - **Zip Bomb**：高膨胀比或超文件数压缩包在解析阶段被拒绝。
