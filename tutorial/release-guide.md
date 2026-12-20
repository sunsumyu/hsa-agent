# Hello-Argus 下载版使用说明

解压后，进入包含 `tutorial/` 的 `hello-argus/` 目录。从 `tutorial/request-walkthrough.md` 或 `tutorial/course/00.md` 开始阅读。20 章采用 5W1H 结构，延伸实验放在 labs。

## 运行第一个实验

以下命令在解压目录的 PowerShell 中运行。第一条只需要 Python 3.11 的标准库。

```powershell
python -m tutorial.mini_argus.v01.solution
```

预期输出为 `(6440, 3, 3220)`，分别表示错误合计、明细笔数和正确合计。金额单位为分。

要运行全部测试，先创建虚拟环境并安装教学依赖。首次安装需要软件源或离线安装包。

```powershell
python -m venv .venv-tutorial
.\.venv-tutorial\Scripts\python.exe -m pip install -r tutorial/mini_argus/requirements.txt
.\.venv-tutorial\Scripts\python.exe -m pytest tutorial/mini_argus -o "addopts=" -q
```

完成安装后，参考实验和教学测试都可以离线运行。

## 在浏览器阅读

从同一个目录启动静态预览。

```powershell
python -m http.server 3080 --bind 127.0.0.1 --directory tutorial
```

在浏览器打开 [本地首页](http://127.0.0.1:3080/)。如果旧链接打开了 Grafana 的登录页，请用上方的 3080 地址进入教程。网页版通过 CDN 加载 Docsify 和图表脚本，断网时可以直接打开 Markdown 阅读。

下载包含 20 章主线、14 章源码精读、Mini-Argus、旧版实验和毕业项目。精读中提到的 Argus-Agent 生产模块和生产环境命令需要在原仓库查阅或运行。

## 维护者复建下载包

在 Argus-Agent 仓库根目录运行以下命令。目标 ZIP 必须尚不存在。

```powershell
python tutorial/build_release.py .release/hello-argus.zip
```

准备对外发布时，核对课程文字、合成样本与参考代码的授权范围，并确定发布渠道。
