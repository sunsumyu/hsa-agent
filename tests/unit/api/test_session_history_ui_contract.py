"""
tests/unit/api/test_session_history_ui_contract.py
==================================================
Contract tests enforcing offline font self-containment, midscreen (1280x800)
anti-squeeze header guards, and navigation links in html/session_history.html.
"""

from __future__ import annotations

import os


def test_session_history_ui_offline_and_midscreen_header_guards():
    repo_root = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "..", ".."))
    html_path = os.path.join(repo_root, "html", "session_history.html")
    with open(html_path, "r", encoding="utf-8") as f:
        html = f.read()

    assert "fonts.googleapis.com" not in html
    assert '<link href="https://' not in html
    assert "flex: 1 1 280px;" in html
    assert "line-height: 1.35;" in html
    assert "white-space: nowrap;" in html
    assert "@media (max-width: 1440px) and (min-width: 901px)" in html
    assert "@media (hover: hover) and (min-width: 900px)" in html
    assert 'href="prompts_manager.html"' in html
    assert 'href="endpoint_management.html"' in html
