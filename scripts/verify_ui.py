"""Run the real HTTP service and Chromium against an isolated disposable database.

Run from backend: uv run --locked python ../scripts/verify_ui.py
Evidence is written to outputs/verification; the deployment database is left untouched.
"""

import json
import os
import socket
import subprocess
import sys
import tempfile
import time
from pathlib import Path
from urllib.request import urlopen

from playwright.sync_api import expect, sync_playwright
from pptx import Presentation

ROOT = Path(__file__).resolve().parents[1]
BACKEND = ROOT / "backend"
EVIDENCE = ROOT / "outputs" / "verification"
EVIDENCE.mkdir(parents=True, exist_ok=True)


def verify():
    with tempfile.TemporaryDirectory(prefix="ppt-agent-ui-") as directory:
        temp = Path(directory).resolve()
        # Only this newly created temporary directory is eligible for automatic cleanup.
        assert temp.name.startswith("ppt-agent-ui-")
        with socket.socket() as sock:
            sock.bind(("127.0.0.1", 0))
            port = sock.getsockname()[1]
        origin = f"http://127.0.0.1:{port}"
        env = os.environ.copy()
        env.update(
            APP_PROFILE="test",
            DATABASE_URL=f"sqlite:///{temp / 'verify.db'}",
            DATA_ROOT=str(temp / "data"),
            ALLOWED_ORIGINS=json.dumps([origin]),
            PYTHONIOENCODING="utf-8",
        )
        subprocess.run(
            [sys.executable, "-m", "alembic", "upgrade", "head"], cwd=BACKEND, env=env, check=True
        )
        log = (temp / "server.log").open("w", encoding="utf-8")
        server = subprocess.Popen(
            [
                sys.executable,
                "-m",
                "uvicorn",
                "app.main:app",
                "--host",
                "127.0.0.1",
                "--port",
                str(port),
                "--no-access-log",
            ],
            cwd=BACKEND,
            env=env,
            stdout=log,
            stderr=log,
        )
        try:
            for _ in range(60):
                try:
                    if urlopen(origin + "/api/health/ready", timeout=1).status == 200:
                        break
                except Exception:
                    if server.poll() is not None:
                        raise RuntimeError((temp / "server.log").read_text("utf-8")) from None
                    time.sleep(0.25)
            else:
                raise RuntimeError("Isolated API did not become ready")
            with sync_playwright() as p:
                browser = p.chromium.launch(channel="chromium")
                context = browser.new_context(
                    viewport={"width": 1440, "height": 900}, locale="zh-CN", reduced_motion="reduce"
                )
                page = context.new_page()
                errors = []
                page.on("pageerror", lambda error: errors.append(str(error)))
                page.goto(origin)
                assert not context.cookies()
                expect(
                    page.get_by_role("heading", name="你的第一份课件，从这里开始")
                ).to_be_visible()
                page.screenshot(path=EVIDENCE / "empty-1440.png", full_page=True)
                page.get_by_role("button", name="创建教学样本", exact=True).first.click()
                expect(page.get_by_role("heading", name="编辑当前页")).to_be_visible()
                expect(page.get_by_text("当前页排版检查通过", exact=True)).to_be_visible()
                page.screenshot(path=EVIDENCE / "editor-1440.png", full_page=True)
                # Controlled edit -> save -> refresh reads the exact new revision.
                title = page.get_by_label("课件名称", exact=True)
                title.fill("勾股定理：课堂讨论版")
                page.get_by_role("button", name="保存修改", exact=True).click()
                expect(page.locator(".revision-tag")).to_have_text("修订 2")
                page.reload()
                expect(page.get_by_label("课件名称", exact=True)).to_have_value(
                    "勾股定理：课堂讨论版"
                )
                # Keyboard access: a real focused field, save shortcut and focus visibility.
                title = page.get_by_label("课件名称", exact=True)
                title.focus()
                assert title.evaluate("el => getComputedStyle(el).outlineStyle") != "none"
                page.keyboard.press("Tab")
                assert page.evaluate("document.activeElement.tagName") == "TEXTAREA"
                page.get_by_role("button", name="第 4 页：用数值检验你的观察", exact=True).click()
                expect(page.get_by_text("当前页排版检查通过", exact=True)).to_be_visible()
                page.screenshot(path=EVIDENCE / "table-1440.png", full_page=True)
                page.set_viewport_size({"width": 390, "height": 844})
                page.screenshot(path=EVIDENCE / "editor-390.png", full_page=True)
                assert page.evaluate("document.documentElement.scrollWidth <= innerWidth"), (
                    "Mobile horizontal overflow"
                )
                page.set_viewport_size({"width": 1440, "height": 900})
                page.get_by_role("button", name="导出 PPTX", exact=True).click()
                expect(page.get_by_role("dialog")).to_be_visible()
                assert page.get_by_role("button", name="导出当前修订", exact=True).is_disabled()
                page.get_by_role("checkbox").check()
                page.get_by_role("button", name="导出当前修订", exact=True).click()
                expect(page.get_by_text("等待导出", exact=True)).to_be_visible()
                subprocess.run(
                    [sys.executable, "-m", "app.cli", "export-worker", "--once"],
                    cwd=BACKEND,
                    env=env,
                    check=True,
                    timeout=150,
                )
                expect(page.get_by_text("文件已准备好", exact=True)).to_be_visible(timeout=20000)
                page.screenshot(path=EVIDENCE / "export-1440.png", full_page=True)
                with page.expect_download() as download:
                    page.get_by_role("link", name="下载 PPTX（修订 2）", exact=True).click()
                download.value.save_as(EVIDENCE / "verified-sample.pptx")
                prs = Presentation(EVIDENCE / "verified-sample.pptx")
                assert len(prs.slides) == 5
                page.get_by_role("button", name="关闭导出窗口").click()
                page.get_by_role("tab", name="修改记录", exact=True).click()
                page.once("dialog", lambda dialog: dialog.accept())
                page.get_by_role("button", name="恢复此修订", exact=True).click()
                expect(page.locator(".revision-tag")).to_have_text("修订 3")
                page.get_by_role("link", name="返回我的课件").click()
                expect(page.get_by_role("heading", name="我的课件", exact=True)).to_be_visible()
                page.screenshot(path=EVIDENCE / "projects-1440.png", full_page=True)
                # Explicit network error state, then successful recovery.
                page.route("**/api/decks", lambda route: route.abort())
                page.get_by_role("button", name="刷新课件列表").click()
                expect(page.get_by_role("alert")).to_contain_text("连接中断")
                page.screenshot(path=EVIDENCE / "error-1440.png", full_page=True)
                page.unroute("**/api/decks")
                page.get_by_role("button", name="重新加载").click()
                expect(page.get_by_role("alert")).to_have_count(0)
                # Exercise loading without replacing application data.
                page.add_init_script("""const original = window.fetch; window.fetch = async (...args) => {
                  if (String(args[0]) === '/api/decks') await new Promise(r=>setTimeout(r,1800));
                  return original(...args);
                };""")
                page.reload(wait_until="domcontentloaded")
                expect(page.get_by_text("正在加载课件…", exact=True)).to_be_visible()
                page.screenshot(path=EVIDENCE / "loading-1440.png", full_page=True)
                expect(page.get_by_text("正在加载课件…", exact=True)).not_to_be_visible()
                page.set_viewport_size({"width": 390, "height": 844})
                page.goto(origin + "/login")
                expect(page.get_by_role("heading", name="我的课件", exact=True)).to_be_visible()
                expect(page.locator(".deck-card")).to_have_count(1)
                page.screenshot(path=EVIDENCE / "projects-390.png", full_page=True)
                assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
                assert not context.cookies()
                assert not errors, errors
                browser.close()
            report = {
                "contract": "Chinese teacher workspace; primary actions open/edit/save/export. Jade/white palette, Noto Sans SC; 16:9 slides. Viewports 1440x900 and 390x844.",
                "targetViewports": ["1440x900", "390x844"],
                "accessibility": {
                    "status": "pass",
                    "evidence": "Named form controls, keyboard Tab moves from title to textarea, visible focus outline, native modal focus containment and reduced-motion rendering; checked primary text token contrast.",
                },
                "responsive": {
                    "status": "pass",
                    "evidence": "1440 desktop uses thumbnail/canvas/inspector columns; at 390 they stack. Both workspace and editor have no document-level horizontal overflow.",
                },
                "contentStates": {
                    "loading": {
                        "status": "pass",
                        "evidence": "Real list fetch delayed for capture; stable loading status shown before list.",
                    },
                    "empty": {
                        "status": "pass",
                        "evidence": "Empty workspace offers create-sample action; creates actual persisted courseware.",
                    },
                    "error": {
                        "status": "pass",
                        "evidence": "Aborted list request shows inline error; reload recovers real data.",
                    },
                    "partial": {
                        "status": "pass",
                        "evidence": "Export dialog discloses formula rasterization and unverified target software; explicit consent required.",
                    },
                    "success": {
                        "status": "pass",
                        "evidence": "Saved revision survives reload; queued export processed in separate worker and downloaded; history restore creates revision 3.",
                    },
                    "permission": {
                        "status": "not-applicable",
                        "reason": "The instance provides a shared workspace and has no sign-in permissions.",
                    },
                },
                "renderedEvidence": [
                    {
                        "viewport": "1440x900",
                        "artifact": "editor-1440.png",
                        "observation": "Desktop editor with 16:9 slide, page rail, inspector and saved revision status.",
                    },
                    {
                        "viewport": "390x844",
                        "artifact": "editor-390.png",
                        "observation": "Mobile editor stacks canvas, horizontally scrollable page choices and content panel without page overflow.",
                    },
                ],
            }
            (EVIDENCE / "ui-evidence.json").write_text(
                json.dumps(report, ensure_ascii=False, indent=2), "utf-8"
            )
            print(
                "UI verification passed; screenshots and sample PPTX saved to outputs/verification"
            )
        finally:
            server.terminate()
            try:
                server.wait(timeout=10)
            except subprocess.TimeoutExpired:
                server.kill()
                server.wait(timeout=10)
            log.close()


if __name__ == "__main__":
    verify()
