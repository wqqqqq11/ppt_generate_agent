"""Exercise canvas editing against an explicitly isolated instance; never calls a model.

The caller must seed an English teaching document and run its export worker.
Run from backend: uv run --locked python ../scripts/verify_canvas.py --isolated --url http://127.0.0.1:PORT
"""

import argparse
import io
import json
import time
from pathlib import Path

from playwright.sync_api import expect, sync_playwright
from pptx import Presentation

ROOT = Path(__file__).resolve().parents[1]
OUT = ROOT / "outputs/verification/canvas"


def verify(origin):
    OUT.mkdir(parents=True, exist_ok=True)
    with sync_playwright() as p:
        browser = p.chromium.launch(channel="chromium")
        context = browser.new_context(
            viewport={"width": 1440, "height": 1000}, locale="zh-CN", reduced_motion="reduce"
        )
        page = context.new_page()
        errors = []
        page.on("pageerror", lambda error: errors.append(str(error)))
        decks = context.request.get(origin + "/api/decks").json()
        deck_id = next(d["id"] for d in decks if "name" in d["title"].lower())
        endpoint = origin + f"/api/decks/{deck_id}"

        def document():
            return context.request.get(endpoint).json()

        page.goto(origin + f"/decks/{deck_id}")
        expect(page.get_by_text("当前页排版检查通过", exact=True)).to_be_visible()
        page.screenshot(path=OUT / "cover-1440.png", full_page=True)
        page.locator(".canvas-sheet").screenshot(path=OUT / "cover.png")
        initial = document()
        body = next(e for e in initial["pages"][0]["elements"] if e["slotId"] == "main")
        picture = next(e for e in initial["pages"][0]["elements"] if e["type"] == "image")
        # Actual canvas text editing, then dragging at the rendered scale.
        page.locator(f'.canvas-sheet [data-element-id="{body["id"]}"]').dblclick()
        inline = page.get_by_role("textbox", name="直接编辑文字")
        inline.fill("Hello! What's your name?\nMy name is Amy.")
        page.get_by_label("选中对象", exact=True).focus()
        page.get_by_label("选中对象", exact=True).select_option(picture["id"])
        image = page.locator(f'.canvas-sheet [data-element-id="{picture["id"]}"]')
        bounds = image.bounding_box()
        assert bounds
        page.mouse.move(bounds["x"] + bounds["width"] / 2, bounds["y"] + bounds["height"] / 2)
        page.mouse.down()
        page.mouse.move(
            bounds["x"] + bounds["width"] / 2 + 12, bounds["y"] + bounds["height"] / 2 + 8, steps=5
        )
        page.mouse.up()
        moved_x = page.get_by_label("横向位置", exact=True).input_value()
        assert float(moved_x) > 760, moved_x
        page.get_by_role("button", name="撤销", exact=True).click()
        assert page.get_by_label("横向位置", exact=True).input_value() != moved_x
        page.get_by_role("button", name="重做", exact=True).click()
        assert page.get_by_label("横向位置", exact=True).input_value() == moved_x
        # Resize handle is independent of movement and changes the stored dimensions.
        handle = image.locator(".cw-resize").bounding_box()
        assert handle
        page.mouse.move(handle["x"] + handle["width"] / 2, handle["y"] + handle["height"] / 2)
        page.mouse.down()
        page.mouse.move(
            handle["x"] + handle["width"] / 2 - 8, handle["y"] + handle["height"] / 2 - 6, steps=4
        )
        page.mouse.up()

        revision = initial["revision"]

        def save():
            nonlocal revision
            page.get_by_role("button", name="保存修改", exact=True).click()
            revision += 1
            expect(page.locator(".revision-tag")).to_have_text(f"修订 {revision}")

        save()
        moved = document()
        edited = next(e for e in moved["pages"][0]["elements"] if e["id"] == picture["id"])
        assert edited["frameOverride"]["x"] > 760
        assert edited["frameOverride"]["w"] < 450
        assert "Hello!" in json.dumps(moved)
        page.reload()
        expect(page.get_by_text("当前页排版检查通过", exact=True)).to_be_visible()
        page.get_by_label("选中对象", exact=True).select_option(picture["id"])
        expect(page.get_by_label("横向位置", exact=True)).to_have_value(
            str(round(edited["frameOverride"]["x"]))
        )
        # Swap image, crop, lock, and change stacking order.
        library = context.request.get(origin + "/api/asset-library").json()
        pig = next(item for item in library if item["label"] == "小猪")
        page.get_by_label("课堂配图", exact=True).select_option(pig["asset"]["id"])
        page.get_by_role("button", name="替换图片", exact=True).click()
        page.locator(".crop-controls summary").click()
        page.get_by_label("裁剪宽度", exact=True).fill("80")
        page.get_by_label("裁剪宽度", exact=True).press("Tab")
        page.get_by_label("裁剪起点 X", exact=True).fill("10")
        page.get_by_label("裁剪起点 X", exact=True).press("Tab")
        page.get_by_role("button", name="下移一层", exact=True).click()
        page.get_by_role("button", name="锁定对象", exact=True).click()
        expect(page.get_by_label("横向位置", exact=True)).to_be_disabled()
        page.screenshot(path=OUT / "locked-1440.png", full_page=True)
        page.get_by_role("button", name="解锁对象", exact=True).click()
        save()
        final = document()
        edited = next(e for e in final["pages"][0]["elements"] if e["id"] == picture["id"])
        assert edited["assetId"] == pig["asset"]["id"] and edited["crop"]["w"] == 0.8
        assert edited["locked"] is False
        page.screenshot(path=OUT / "edited-1440.png", full_page=True)
        page.locator(".canvas-sheet").screenshot(path=OUT / "edited-slide.png")
        # Saved edits can be undone/redone as new revisions, without losing history.
        page.get_by_role("button", name="撤销", exact=True).click()
        revision += 1
        expect(page.locator(".revision-tag")).to_have_text(f"修订 {revision}")
        page.get_by_role("button", name="重做", exact=True).click()
        revision += 1
        expect(page.locator(".revision-tag")).to_have_text(f"修订 {revision}")
        # Manual text object and keyboard movement are saved through the same command API.
        page.get_by_role("button", name="添加文字", exact=True).click()
        selected = page.get_by_label("选中对象", exact=True).input_value()
        page.get_by_label("横向位置", exact=True).fill("100")
        page.get_by_label("横向位置", exact=True).press("Tab")
        page.get_by_label("纵向位置", exact=True).fill("600")
        page.get_by_label("纵向位置", exact=True).press("Tab")
        page.get_by_label("高度", exact=True).fill("48")
        page.get_by_label("高度", exact=True).press("Tab")
        box = page.locator(f'.canvas-sheet [data-element-id="{selected}"]')
        box.dblclick()
        page.get_by_role("textbox", name="直接编辑文字").fill("Nice to meet you!")
        page.get_by_label("选中对象", exact=True).focus()
        box.focus()
        page.keyboard.press("ArrowRight")
        assert page.get_by_label("横向位置", exact=True).input_value() == "101"
        save()
        page.set_viewport_size({"width": 390, "height": 844})
        assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
        page.screenshot(path=OUT / "editor-390.png", full_page=True)
        page.set_viewport_size({"width": 1440, "height": 1000})
        current = document()
        export = context.request.post(
            endpoint + "/exports",
            data={
                "revision": current["revision"],
                "idempotencyKey": "canvas-export",
                "acceptLossy": True,
            },
        ).json()
        for _ in range(120):
            result = context.request.get(origin + f"/api/exports/{export['id']}").json()
            if result["status"] not in {"queued", "running"}:
                break
            time.sleep(0.25)
        assert result["status"] == "succeeded", result
        payload = context.request.get(origin + f"/api/exports/{export['id']}/download").body()
        (OUT / "edited.pptx").write_bytes(payload)
        deck = Presentation(io.BytesIO(payload))
        exported = next(s for s in deck.slides[0].shapes if s.name == picture["id"])
        assert abs(exported.left - edited["frameOverride"]["x"] * 9525) <= 1
        assert any(
            s.has_text_frame and "Nice to meet you!" in s.text for s in deck.slides[0].shapes
        )
        # Concurrent update produces a conflict and retains the unsaved teacher input.
        title = page.get_by_label("课件名称", exact=True)
        title.fill("保留这次未保存的编辑")
        response = context.request.post(
            endpoint + "/commands",
            data={
                "baseRevision": current["revision"],
                "idempotencyKey": "concurrent-update",
                "reason": "并发验证",
                "operations": [{"op": "renameDeck", "title": "另一个窗口的修改"}],
            },
        )
        assert response.ok
        page.get_by_role("button", name="保存修改", exact=True).click()
        expect(page.get_by_role("alert")).to_contain_text("课件已被更新")
        expect(title).to_have_value("保留这次未保存的编辑")
        page.screenshot(path=OUT / "conflict-1440.png", full_page=True)
        page.on("dialog", lambda dialog: dialog.accept())
        page.add_init_script(
            """const originalFetch=window.fetch; window.fetch=async(...args)=>{if(String(args[0]).startsWith('/api/decks/'))await new Promise(r=>setTimeout(r,1200));return originalFetch(...args)}"""
        )
        page.reload(wait_until="domcontentloaded")
        expect(page.get_by_text("正在打开课件…", exact=True)).to_be_visible()
        page.screenshot(path=OUT / "loading-1440.png", full_page=True)
        expect(page.get_by_text("当前页排版检查通过", exact=True)).to_be_visible()
        pattern = f"**/api/assets/{pig['asset']['id']}"
        page.route(pattern, lambda route: route.abort())
        page.reload()
        expect(page.locator(".layout-issues")).to_contain_text("图片未能加载")
        expect(page.get_by_label("课件名称", exact=True)).to_be_enabled()
        page.screenshot(path=OUT / "partial-1440.png", full_page=True)
        page.unroute(pattern)
        page.goto(origin + "/decks/missing-document")
        expect(page.get_by_role("heading", name="暂时无法打开课件")).to_be_visible()
        page.screenshot(path=OUT / "empty-1440.png", full_page=True)
        assert not errors, errors
        (OUT / "result.json").write_text(
            json.dumps(
                {
                    "modelCalls": 0,
                    "checks": [
                        "inline-text",
                        "drag",
                        "resize",
                        "local-undo-redo",
                        "saved-undo-redo",
                        "crop",
                        "replace-image",
                        "lock",
                        "layer",
                        "keyboard",
                        "refresh",
                        "mobile",
                        "native-export",
                        "conflict-retention",
                    ],
                },
                ensure_ascii=False,
                indent=2,
            ),
            "utf-8",
        )
        browser.close()
    print("Canvas editing and export checks passed; no model API was called")


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--url", required=True)
    parser.add_argument(
        "--isolated",
        action="store_true",
        required=True,
        help="Acknowledge this is a disposable verification instance",
    )
    verify(parser.parse_args().url.rstrip("/"))
