# v10 · 接入三种领域任务

在 starter.py 里补全 `dispatch`。先读 test_lab.py 的输入和期望值，再对照 solution.py。后续版本导入前一阶段的参考实现，方便独立练习。

从仓库根目录运行以下 PowerShell 命令。

```powershell
python -m tutorial.mini_argus.v10.solution
$env:MINI_STARTER="v10"
try { python -m pytest tutorial/mini_argus/v10 -o "addopts=" -q } finally { Remove-Item Env:MINI_STARTER }
```

参考输出为三行：`医保 {'status': 'done', 'count': 3, 'cents': 3220}`、`财务 2100`、`法律 True`。未补全时测试应失败。
