"""Keep the public course routes and printed exercises aligned with the code."""
import ast
import re
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]

# A Python block immediately followed by a text block is a standalone example
# with an exact expected output. Timing examples describe variable output in prose.
OUTPUT_EXAMPLE = re.compile(
    r"^```python\n((?:(?!^```).)*)^```\n[ \t\n]*"
    r"^```text\n((?:(?!^```).)*)^```$",
    re.MULTILINE | re.DOTALL,
)


def output_examples():
    for page in sorted([*(ROOT / "course").glob("*.md"), *(ROOT / "labs").glob("*.md")]):
        source = page.read_text(encoding="utf8")
        for match in OUTPUT_EXAMPLE.finditer(source):
            code, expected = match.groups()
            line = source.count("\n", 0, match.start()) + 1
            yield pytest.param(page, line, code, expected, id=f"{page.parent.name}/{page.stem}:{line}")


@pytest.mark.parametrize("page,line,code,expected", list(output_examples()))
def test_printed_output(page, line, code, expected, capsys):
    exec(compile(code, f"{page.name}:{line}", "exec"), {})
    assert capsys.readouterr().out.rstrip("\n") == expected.rstrip("\n")


def test_all_chapters_linked():
    sidebar = (ROOT / "_sidebar.md").read_text(encoding="utf8")
    assert re.findall(r"\(course/(\d+)\.md\)", sidebar) == [
        f"{n:02}" for n in range(20)
    ]
    for page in ROOT.rglob("*.md"):
        for link in re.findall(r"\]\(([^)]+\.md)\)", page.read_text(encoding="utf8")):
            if "://" not in link:
                target = ROOT / link[1:] if link.startswith("/") else page.parent / link
                assert target.is_file(), (page, link)


def test_chapter_code_matches_reference():
    for page in (ROOT / "labs").glob("*.md"):
        text = page.read_text(encoding="utf8")
        source = re.search(r"下面摘自 `tutorial/(.*?)`", text)[1]
        snippet = re.search(r"下面摘自 .*?```python\n(.*?)\n```", text, re.S)[1]
        assert snippet in (ROOT / source).read_text(encoding="utf8"), page
        for code in re.findall(r"```python\n(.*?)\n```", text, re.S):
            ast.parse(code)


def test_course_explains_all_six_questions():
    pages = sorted((ROOT / "course").glob("*.md"))
    assert len(pages) == 20
    for index, page in enumerate(pages):
        source = page.read_text(encoding="utf8")
        for offset, question in enumerate(("What", "Why", "Who", "When", "Where", "How"), 1):
            assert f"## {index}.{offset} {question} ·" in source, (page, question)
        assert f"../labs/{index:02}.md" in source
        assert (ROOT / "labs" / f"{index:02}.md").is_file()


def test_course_has_self_check_questions():
    for page in sorted((ROOT / "course").glob("*.md")):
        source = page.read_text(encoding="utf8")
        assert "## 本章自测" in source, page
        assert source.index("## 本章自测") < source.index("## 动手验证（选读）"), page
        section = source.split("## 本章自测", 1)[1].split("## 动手验证（选读）", 1)[0]
        body, _, answers = section.partition("<details>")
        assert len(re.findall(r"^\d+\. ", body, re.M)) >= 3, page
        assert "<summary>参考答案</summary>" in answers, page
        assert "</details>" in answers, page
        assert len(re.findall(r"^\d+\. ", answers, re.M)) >= 3, page


def test_search_index_covers_every_tutorial_page():
    html = (ROOT / "index.html").read_text(encoding="utf8")
    block = re.search(r"paths:\s*\[(.*?)\]\s*,\s*placeholder", html, re.S)
    assert block, "search.paths 列表缺失或格式变化"
    indexed = set(re.findall(r"'(/[^']+\.md)'", block.group(1)))
    excluded = {"_sidebar.md", "_sidebar.docsify.md", "_coverpage.md", "AGENTS.md", "planning/spec.md"}
    expected = {
        "/" + page.relative_to(ROOT).as_posix()
        for page in ROOT.rglob("*.md")
        if page.relative_to(ROOT).as_posix() not in excluded
        and not page.relative_to(ROOT).as_posix().startswith("planning/issues/")
    }
    assert expected - indexed == set(), f"搜索漏掉页面: {sorted(expected - indexed)}"
    assert indexed - expected == set(), f"搜索列表指向不存在或已排除页面: {sorted(indexed - expected)}"


def test_classic_scenarios_page_lists_every_chapter_question():
    page = ROOT / "extra" / "classic-scenarios-and-questions.md"
    text = page.read_text(encoding="utf8")
    for index in range(20):
        source = (ROOT / "course" / f"{index:02}.md").read_text(encoding="utf8")
        title = source.splitlines()[0].lstrip("# ").strip()
        assert f"## {title}" in text, title
        section = source.split("## 本章自测", 1)[1].split("## 动手验证（选读）", 1)[0]
        body = section.partition("<details>")[0]
        for question in re.findall(r"^\d+\. (.+)$", body, re.M):
            assert re.search(r"^- \[[ xX]\] " + re.escape(question) + r"$", text, re.M), (title, question)
        assert f"(../course/{index:02}.md)" in text
        assert f"(../labs/{index:02}.md)" in text


def test_every_reader_page_links_to_classic_scenarios_page():
    target = "classic-scenarios-and-questions.md"
    pages = (
        sorted((ROOT / "course").glob("*.md"))
        + sorted((ROOT / "labs").glob("*.md"))
        + sorted((ROOT / "chapters").glob("*.md"))
        + [
            ROOT / "request-walkthrough.md",
            ROOT / "projects" / "README.md",
            ROOT / "code" / "README.md",
            ROOT / "extra" / "interview-qa.md",
            ROOT / "extra" / "local-setup-and-runbook.md",
            ROOT / "planning" / "mapping.md",
            ROOT / "writing-guide.md",
        ]
    )
    for page in pages:
        source = page.read_text(encoding="utf8")
        assert target in source, page
        link = re.search(r"\]\(([^)]*" + re.escape(target) + r")\)", source)
        assert link, page
        assert (page.parent / link.group(1)).resolve().is_file(), (page, link.group(1))


def test_docsify_sidebar_in_sync_with_relative_sidebar():
    import importlib.util

    spec = importlib.util.spec_from_file_location("sync_sidebar", ROOT / "sync_sidebar.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    source = (ROOT / "_sidebar.md").read_text(encoding="utf8")
    generated = (ROOT / "_sidebar.docsify.md").read_text(encoding="utf8")
    assert generated == module.render(source), (
        "侧栏副本 _sidebar.docsify.md 已过期，请运行 python tutorial/sync_sidebar.py"
    )
    assert "](/course/00.md)" in generated and "](/course/19.md)" in generated
    html = (ROOT / "index.html").read_text(encoding="utf8")
    assert "loadSidebar: '_sidebar.docsify.md'" in html
    assert "'/.*/_sidebar.docsify.md': '/_sidebar.docsify.md'" in html


def test_reader_pages_use_relative_links_only():
    for page in ROOT.rglob("*.md"):
        rel = page.relative_to(ROOT).as_posix()
        if rel in {"_sidebar.docsify.md"} or any(part.startswith(".") for part in page.parts):
            continue
        source = page.read_text(encoding="utf8")
        for target in re.findall(r"\]\(([^)\s]+)", source):
            if target.startswith(("http://", "https://", "#")):
                continue
            assert not target.startswith("/"), (rel, target)
