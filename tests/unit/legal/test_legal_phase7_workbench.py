"""
tests/unit/legal/test_legal_phase7_workbench.py
===============================================
Phase 7 法律智能体工作台界面与路由集成验证：
1. GET /legal/workbench 返回 200 HTML 页面
2. 5 大核心后端 API (/legal/chat, /legal/parse-file, /legal/export-redline, /legal/calculate, /legal/playbooks) 均已对接
3. 遵循 frontend-ui-guard 去 AI 感清单（单舞台容器、内陷分段控制器、仅桌面端显示快捷键提示、无外部 CDN 白屏依赖、按钮无装饰 Emoji）
"""

from __future__ import annotations

import os
import re

from starlette.testclient import TestClient

from app.main import app


def test_legal_workbench_endpoint_serves_html():
    with TestClient(app) as client:
        resp = client.get("/legal/workbench")
    assert resp.status_code == 200
    assert "text/html" in resp.headers["content-type"]
    assert "Argus 法律智能体工作台" in resp.text


def test_legal_workbench_api_wiring_and_de_ai_checklist():
    repo_root = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "..", ".."))
    html_path = os.path.join(repo_root, "domains", "legal", "html", "legal_workbench.html")
    index_path = os.path.join(repo_root, "html", "index.html")

    with open(html_path, "r", encoding="utf-8") as f:
        html = f.read()
    with open(index_path, "r", encoding="utf-8") as f:
        portal_html = f.read()

    # 1. 全部 7 组核心端点接入
    for endpoint in (
        "/legal/chat",
        "/legal/parse-file",
        "/legal/export-redline",
        "/legal/calculate",
        "/legal/playbooks",
        "/legal/cross-check",
        "/legal/audit-trail",
    ):
        assert endpoint in html

    # 2. 门户首页保留通用运维入口链接（法律工作台已剥离至 /legal/workbench）
    assert "eval_workbench.html" in portal_html

    # 3. 去 AI 感清单与离线自包含约束
    assert "https://" not in html and "http://" not in html.replace("http://127.0.0.1:18882", "")
    assert ".stage-card" in html
    assert ".segmented-track" in html
    assert "@media (hover: hover) and (min-width: 900px)" in html
    assert "function escapeHtml(" in html

    # 4. 带文字的 Tab 与主要按钮不含装饰性 Emoji
    tab_texts = re.findall(r'<button[^>]*class="seg-btn[^"]*"[^>]*>(.*?)</button>', html)
    assert len(tab_texts) >= 8
    for txt in tab_texts:
        assert not re.search(r"[\U0001F300-\U0001FAFF\u2600-\u27BF]", txt)
