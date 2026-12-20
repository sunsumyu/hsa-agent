"""Generate tutorial/_sidebar.docsify.md from tutorial/_sidebar.md.

_sidebar.md 是侧栏的唯一编辑入口，里面的链接写成相对路径，在编辑器里打开
_sidebar.md 预览时可以直接跳到对应章节。docsify 会按当前页面路由解析侧栏里的
相对链接（在 #/course/13 页面会被拼成 #/course/course/00），所以站点读取的是
由本脚本生成的 _sidebar.docsify.md，其中链接统一以 / 开头。

修改 _sidebar.md 后运行：

    python tutorial/sync_sidebar.py

加 --check 只校验是否同步，不写文件（测试使用）。
"""

import argparse
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent
SOURCE = ROOT / "_sidebar.md"
TARGET = ROOT / "_sidebar.docsify.md"
HEADER = (
    "<!-- 本文件由 sync_sidebar.py 从 _sidebar.md 生成，请勿手改。"
    "修改 _sidebar.md 后运行 python tutorial/sync_sidebar.py -->\n\n"
)


def to_root_link(match: re.Match) -> str:
    target = match.group(1)
    if target.startswith(("/", "#", "http://", "https://")):
        return match.group(0)
    return f"](/{target})"


def render(source: str) -> str:
    return HEADER + re.sub(r"\]\(([^)\s]+)\)", to_root_link, source)


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--check", action="store_true", help="只检查是否同步，不写入文件")
    args = parser.parse_args(argv)

    expected = render(SOURCE.read_text(encoding="utf8"))
    current = TARGET.read_text(encoding="utf8") if TARGET.exists() else None
    if args.check:
        if current != expected:
            print(f"{TARGET.name} 与 {SOURCE.name} 不同步，请运行 python tutorial/sync_sidebar.py", file=sys.stderr)
            return 1
        print(f"{TARGET.name} 已与 {SOURCE.name} 同步")
        return 0

    if current == expected:
        print(f"{TARGET.name} 无变化")
        return 0
    TARGET.write_text(expected, encoding="utf8", newline="\n")
    print(f"已生成 {TARGET}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
