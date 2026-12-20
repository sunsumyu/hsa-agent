# v01 · 剥离汇总行

在 starter.py 里补全 `reconcile`。先读 test_lab.py 的输入和期望值，再对照 solution.py。后续版本导入前一阶段的参考实现，方便独立练习。

从仓库根目录运行以下 PowerShell 命令。

```powershell
python -m tutorial.mini_argus.v01.solution
$env:MINI_STARTER="v01"
try { python -m pytest tutorial/mini_argus/v01 -o "addopts=" -q } finally { Remove-Item Env:MINI_STARTER }
```

参考输出为 `(6440, 3, 3220)`。未补全时测试应失败。
