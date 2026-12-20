"""解耦守卫测试：确保 9 个业务插件之间互不依赖，也不反向耦合生产 app/ 或 domains/。"""

from __future__ import annotations

import ast
from pathlib import Path

DOMAIN_CASES_DIR = Path(__file__).resolve().parent
PLUGIN_MODULES = ("cases_part1.py", "cases_part2.py")


def test_core_has_no_domain_imports():
    tree = ast.parse((DOMAIN_CASES_DIR / "core.py").read_text(encoding="utf-8"))
    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom) and node.module:
            assert not node.module.startswith(("app", "domains", "cores")), node.module
            assert "cases_part" not in node.module, node.module
        if isinstance(node, ast.Import):
            for alias in node.names:
                assert not alias.name.startswith(("app", "domains", "cores")), alias.name


def test_domain_plugins_do_not_couple_to_prod_or_other_plugins():
    for filename in PLUGIN_MODULES:
        tree = ast.parse((DOMAIN_CASES_DIR / filename).read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            if isinstance(node, ast.ImportFrom) and node.module:
                assert not node.module.startswith(("app", "domains", "cores")), (filename, node.module)
                assert "cases_part" not in node.module, (filename, node.module)
                assert node.module != "registry", (filename, node.module)
            if isinstance(node, ast.Import):
                for alias in node.names:
                    assert not alias.name.startswith(("app", "domains", "cores")), (filename, alias.name)
