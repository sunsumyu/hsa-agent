# 独立业务领域插件项目模板（`dc-01` 规范）

当要把 [9 大业务领域](README.md) 中的任意一个场景从“教学示例”升级为**独立可插拔的 MVP 项目**时，按以下目录结构单独建目录（推荐放在仓库外的独立目录，或 `tutorial/projects/<domain>/`），不修改、也不导入生产仓库的 `app/`、`cores/`、`domains/`。

```text
<domain>-agent/
├── README.md              # 业务范围、运行命令、已知边界
├── config.example.yaml    # 阈值、审批额度、违禁词等可配置项
├── data/
│   └── sample.csv         # 合成示例数据（严禁提交真实隐私数据）
├── plugin.py              # 实现 check_input / execute / filter_output 三个公开函数
├── cli.py                 # 命令行入口（返回明确退出码 0 / 1）
└── test_plugin.py         # 只测公开接缝：正常路径、拦截、人工确认、输出脱敏
```

## 必须遵守的 4 条解耦约束

1. **零反向依赖**：不得 `import app`、`import domains`、`import cores` 或导入其他业务插件目录。
2. **输入先检查，再执行**：业务执行前必须先经过确定性 `check_input`，不通过时明确区分 `blocked`（拒绝）与 `pending_human`（待人工确认）。
3. **输出必过滤**：对外回复与内部调试/隐私/成本字段必须分离，返回中显式记录 `redacted_fields`。
4. **独立可验收**：自带 `test_plugin.py`，不依赖外部数据库或模型 API 即可跑通核心规则测试（退出码 `0`）。

## 最小接入示例（`plugin.py`）

```python
def check_input(payload: dict) -> dict:
    return {"passed": True, "need_human": False, "reason": ""}

def execute(payload: dict) -> dict:
    return {"result": "ok", "internal_note": "仅内部可见"}

def filter_output(raw: dict) -> tuple[str, list[str]]:
    return f"处理完成：{raw['result']}", ["internal_note"]
```

[返回 9 大领域总览](../README.md) · [功能规格](../FUNCTIONAL_SPEC.md) · [测试文档](../TEST_PLAN.md)
