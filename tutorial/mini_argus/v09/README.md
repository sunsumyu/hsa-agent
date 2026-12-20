# v09 · 逐条核验回归集

在 starter.py 里补全 `evaluate`。先读 test_lab.py 的输入和期望值，再对照 solution.py。后续版本导入前一阶段的参考实现，方便独立练习。

从仓库根目录运行以下 PowerShell 命令。

```powershell
python -m tutorial.mini_argus.v09.solution
$env:MINI_STARTER="v09"
try { python -m pytest tutorial/mini_argus/v09 -o "addopts=" -q } finally { Remove-Item Env:MINI_STARTER }
```

参考输出先打印 `[]`（没有失败用例），再打印一行 `(报告, 实测纳秒数)` 元组。未补全时测试应失败。
