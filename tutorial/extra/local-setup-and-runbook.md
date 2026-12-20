# 番外 2：本地环境启动与排障速查手册

本番外汇总了在本地（尤其是 Windows 环境）运行、调试、验证 **Argus-Agent** 以及预览/发布本 **Hello-Argus** 在线教程站点的常用命令与高频避坑清单。

---

## 1. 启动 Argus-Agent 后端服务

> [!IMPORTANT]
> **Windows 运行时底线**：切勿直接用 `uvicorn app.main:app` 绕过启动入口！必须通过 `python -m app.main` 启动，确保在事件循环创建前注入 `WindowsSelectorEventLoopPolicy` 并避开 Windows 保留端口段（`PHOENIX_GRPC_PORT=4517`）。

```powershell
# 1. 安装依赖（建议使用虚拟环境）
pip install -r requirements.txt

# 2. 复制并填写环境变量（ClickHouse / Neo4j / 模型 API Key 等）
Copy-Item .env.example .env

# 3. 通过唯一主入口启动后端
python -m app.main
```

按需控制启用的业务域插件（默认同时开启医保与法律双域）：

```powershell
# 只启动共用模块（不加载任何领域插件）
$env:ARGUS_ENABLED_DOMAINS="none"; python -m app.main

# 仅启动医保审计域
$env:ARGUS_ENABLED_DOMAINS="hsa"; python -m app.main
```

---

## 2. 离线验证与门禁命令速查

> [!WARNING]
> **切勿直接裸跑 `pytest`**：`pytest.ini` 默认会触发高成本 `basic`（LLM-as-judge）评测套件并消耗真实 Token。

| 场景 | 命令 | 说明 |
| :--- | :--- | :--- |
| **全量离线单测** | `pytest tests/unit -o "addopts="` | 零 LLM 消耗，覆盖全仓单测 |
| **出口门禁守卫** | `pytest tests/unit/egress -o "addopts="` | 放行矩阵、泄露样本库与架构守卫 |
| **法律域契约单测** | `pytest tests/unit/legal -o "addopts=" -q` | 法律深模块与门禁测试 |
| **规则/拒答套件** | `pytest -m "rules or refusal" -o "addopts="` | 意图路由与安全拦截快速验证 |
| **增量并行门禁** | `python scripts/run_parallel_gate.py --mode fast` | 仅跑 `git diff` 受影响离线单测 |
| **提 PR 前全量门禁** | `python scripts/run_parallel_gate.py --mode full` | 跨 Worktree 加锁限核顺序跑全量 |
| **静态代码审计** | `python scripts/code_quality_audit.py` | 长文件、静默异常与复杂度检查 |
| **法律 78 题对抗基准** | `python scripts/run_ci_eval.py --mode legal --threshold 1.0` | 20 维度对抗验收 |

---

## 3. 统一只读诊断工具箱

排查 ClickHouse、模型端点管理、Neo4j、Milvus 或运行日志时，统一使用 `tools/dev_toolkit.py`，不要随手新建临时脚本：

```powershell
python tools/dev_toolkit.py --help
```

更多本地排障细节（代理环境变量冲突、CMD 黑框挂起、端口占用排查等），详见仓库内 `.agents/skills/argus-runbook/SKILL.md` 与 `.agents/skills/argus-dev-tools/SKILL.md`。

---

## 4. 预览与发布本在线教程站点（Docsify）

### 本地预览

在 `argus-agent` 仓库根目录执行：

```powershell
python -m http.server 3080 --bind 127.0.0.1 --directory tutorial
```

浏览器打开 `http://127.0.0.1:3080/` 即可阅读完整在线教程（支持侧边栏、全文搜索、代码复制、Mermaid 流程图与章节翻页）。

### 发布到 GitHub Pages

1. `tutorial/.nojekyll` 已预先就位，确保 GitHub Pages 不会忽略 `_sidebar.md`、`_sidebar.docsify.md` 与 `_coverpage.md`；
2. 推送仓库至 GitHub 后，可在 `Settings → Pages` 中通过 GitHub Actions 将 `tutorial/` 目录部署为静态站点，即可获得与 `hello-agents.datawhale.cc/#/` 同款的公开在线教程地址。

---

[返回学习路线](../README.md) · [经典场景与自测问题清单](classic-scenarios-and-questions.md)
