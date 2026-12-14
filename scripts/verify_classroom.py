"""Verify an isolated student-facing classroom and exported question/reveal order. No model calls."""

import argparse
import io
import json
from pathlib import Path

from playwright.sync_api import expect, sync_playwright
from pptx import Presentation

OUT = Path(__file__).resolve().parents[1] / "outputs/verification/classroom"


def verify(origin):
    OUT.mkdir(parents=True, exist_ok=True)
    with sync_playwright() as p:
        browser = p.chromium.launch(channel="chromium")
        context = browser.new_context(
            viewport={"width": 1920, "height": 1080}, locale="zh-CN", reduced_motion="reduce"
        )
        page = context.new_page()
        errors = []
        page.on("pageerror", lambda error: errors.append(str(error)))
        decks = context.request.get(origin + "/api/decks").json()
        deck = next(d for d in decks if d["title"] == "Animal friends")
        endpoint = origin + f"/api/decks/{deck['id']}"
        doc = context.request.get(endpoint).json()
        assert all(p["notes"] == "" for p in doc["pages"])
        question_id = doc["pages"][1]["id"]
        page.goto(origin + f"/decks/{deck['id']}")
        expect(page.get_by_role("heading", name="编辑当前页", exact=True)).to_be_visible()
        expect(page.get_by_label("教师备注", exact=True)).to_have_count(0)
        page.get_by_role("button", name="第 2 页：Look and guess", exact=True).click()
        expect(page.get_by_text("当前页排版检查通过", exact=True)).to_be_visible()
        answer = page.locator(f'.canvas-sheet [data-element-id="{question_id}_answer"]')
        expect(answer).to_be_hidden()
        page.get_by_role("button", name="预览答案", exact=True).click()
        expect(answer).to_be_visible()
        page.get_by_role("button", name="返回问题", exact=True).click()
        page.get_by_role("button", name="课堂演示", exact=True).click()
        expect(page).to_have_url(f"{origin}/decks/{deck['id']}/present?page=2")
        stage = page.locator(".presentation-stage")
        expect(stage.get_by_text("It's a monkey.", exact=True)).to_be_hidden()
        expect(stage.get_by_text("It's a ____.", exact=True)).to_be_visible()
        expect(stage.get_by_role("img", name="monkey", exact=True)).to_be_visible()
        expect(page.locator(".inspector")).to_have_count(0)
        page.screenshot(path=OUT / "question-1920.png", full_page=True)
        stage.screenshot(path=OUT / "question.png")
        page.get_by_role("button", name="显示答案", exact=True).click()
        expect(stage.get_by_text("It's a monkey.", exact=True)).to_be_visible()
        expect(stage.get_by_text("It's a ____.", exact=True)).to_be_hidden()
        page.screenshot(path=OUT / "answer-1920.png", full_page=True)
        page.keyboard.press("ArrowRight")
        expect(stage.get_by_role("img", name="duck", exact=True)).to_be_visible()
        expect(stage.get_by_text("It's a duck.", exact=True)).to_be_visible()
        expect(stage.get_by_text("It's a monkey.", exact=True)).to_have_count(0)
        page.screenshot(path=OUT / "model-1920.png", full_page=True)
        page.keyboard.press("ArrowLeft")
        expect(stage.get_by_text("It's a monkey.", exact=True)).to_be_visible()
        page.keyboard.press("ArrowLeft")
        expect(stage.get_by_text("It's a monkey.", exact=True)).to_be_hidden()
        page.locator("#main").focus()
        page.keyboard.press("Space")
        expect(stage.get_by_text("It's a monkey.", exact=True)).to_be_visible()
        page.get_by_role("button", name="切换全屏", exact=True).click()
        assert page.evaluate("!!document.fullscreenElement")
        page.get_by_role("button", name="切换全屏", exact=True).click()
        page.set_viewport_size({"width": 390, "height": 844})
        assert page.evaluate("document.documentElement.scrollWidth<=innerWidth")
        page.screenshot(path=OUT / "present-390.png", full_page=True)
        page.set_viewport_size({"width": 1920, "height": 1080})
        page.get_by_role("link", name="返回编辑", exact=True).click()
        page.get_by_role("button", name="导出 PPTX", exact=True).click()
        expect(page.get_by_role("dialog")).to_contain_text("分步导出 5 页")
        page.get_by_role("checkbox").check()
        page.get_by_role("button", name="导出当前修订", exact=True).click()
        expect(page.get_by_role("link", name="下载 PPTX（修订 1）", exact=True)).to_be_visible(
            timeout=60000
        )
        job = context.request.get(endpoint + "/exports").json()[0]
        assert (
            job["report"]["sourcePageCount"] == 4 and job["report"]["presentationSlideCount"] == 5
        )
        payload = context.request.get(origin + f"/api/exports/{job['id']}/download").body()
        (OUT / "animal-classroom.pptx").write_bytes(payload)
        exported = Presentation(io.BytesIO(payload))
        assert len(exported.slides) == 5
        assert "It's a monkey." not in " ".join(
            s.text for s in exported.slides[1].shapes if s.has_text_frame
        )
        assert "It's a monkey." in " ".join(
            s.text for s in exported.slides[2].shapes if s.has_text_frame
        )
        page.get_by_role("button", name="关闭导出窗口").click()
        monkey = next(e["assetId"] for e in doc["pages"][1]["elements"] if e["type"] == "image")
        page.route(f"**/api/assets/{monkey}", lambda route: route.abort())
        page.goto(origin + f"/decks/{deck['id']}/present?page=2")
        expect(page.get_by_role("alert")).to_contain_text("图片未能加载")
        expect(page.get_by_role("button", name="显示答案", exact=True)).to_be_disabled()
        page.screenshot(path=OUT / "partial-1920.png", full_page=True)
        page.unroute(f"**/api/assets/{monkey}")
        page.add_init_script(
            """const original=window.fetch;window.fetch=async(...args)=>{if(String(args[0]).startsWith('/api/decks/'))await new Promise(r=>setTimeout(r,1500));return original(...args)}"""
        )
        page.reload(wait_until="domcontentloaded")
        expect(page.get_by_text("正在准备课堂演示…", exact=True)).to_be_visible()
        page.screenshot(path=OUT / "loading-1920.png", full_page=True)
        expect(page.get_by_role("button", name="显示答案", exact=True)).to_be_enabled()
        page.goto(origin + "/decks/missing/present")
        expect(page.get_by_role("heading", name="暂时无法演示课件")).to_be_visible()
        page.screenshot(path=OUT / "error-1920.png", full_page=True)
        assert not errors, errors
        (OUT / "result.json").write_text(
            json.dumps(
                {
                    "modelCalls": 0,
                    "sourcePages": 4,
                    "pptxSlides": 5,
                    "checks": [
                        "no-notes",
                        "editor-answer-preview",
                        "student-only-presentation",
                        "subject-binding",
                        "answer-hidden-first",
                        "keyboard-steps",
                        "fullscreen",
                        "mobile",
                        "export-step-order",
                        "missing-asset-block",
                        "loading",
                        "missing-deck",
                    ],
                },
                ensure_ascii=False,
                indent=2,
            ),
            "utf-8",
        )
        browser.close()
    print("Classroom presentation, answer order and PPTX checks passed; no model API called")


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--url", required=True)
    parser.add_argument("--isolated", required=True, action="store_true")
    verify(parser.parse_args().url.rstrip("/"))
