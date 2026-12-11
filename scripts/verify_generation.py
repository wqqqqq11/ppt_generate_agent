"""Explicit live-model UI check against a running instance. Creates one real courseware job."""

import argparse
import json
import time
from pathlib import Path

from playwright.sync_api import expect, sync_playwright
from pptx import Presentation


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--url", default="http://127.0.0.1:8000")
    parser.add_argument("--live-model", action="store_true", required=True)
    parser.add_argument("--with-material", action="store_true")
    parser.add_argument("--output-subdir", default="generation")
    args = parser.parse_args()
    if not args.output_subdir.replace("-", "").replace("_", "").isalnum():
        parser.error("output-subdir must be a simple directory name")
    output = Path(__file__).resolve().parents[1] / "outputs" / "verification" / args.output_subdir
    output.mkdir(parents=True, exist_ok=True)
    label = "material" if args.with_material else "topic"
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch(channel="chromium")
        context = browser.new_context(
            viewport={"width": 1440, "height": 1000}, locale="zh-CN", reduced_motion="reduce"
        )
        page = context.new_page()
        errors = []
        page.on("pageerror", lambda error: errors.append(str(error)))
        page.goto(args.url + "/generate")
        expect(page.get_by_role("heading", name="生成教学课件", exact=True)).to_be_visible()
        page.get_by_role("button", name="填入三年级英语示例").click()
        if args.with_material:
            from docx import Document

            document = Document()
            document.add_heading("What's your name?", 0)
            document.add_paragraph("Target: Pupils can ask and answer names politely.")
            document.add_paragraph(
                "A: Hello! What's your name? B: My name is Amy. A: Nice to meet you. B: Nice to meet you, too."
            )
            document.add_paragraph(
                "Activity: Practise in pairs. Change partners and introduce a new friend."
            )
            table = document.add_table(rows=2, cols=2)
            table.cell(0, 0).text, table.cell(0, 1).text = "Question", "Answer"
            table.cell(1, 0).text, table.cell(1, 1).text = "What's your name?", "My name is Sam."
            source = output / "english-reference.docx"
            document.save(source)
            page.get_by_label("参考资料（可选）").set_input_files(source)
            expect(page.get_by_text("english-reference.docx", exact=True)).to_be_visible(
                timeout=60000
            )
            page.get_by_text("查看解析结果与问题", exact=True).click()
            expect(
                page.get_by_text("表格已提取，请核对合并单元格、表头与单位", exact=False)
            ).to_be_visible()
            page.get_by_role("checkbox").check()
            page.get_by_label("资料使用方式").select_option("strict")
            page.get_by_label("课件页数").fill("4")
        page.evaluate("window.scrollTo(0, 0)")
        page.screenshot(path=output / f"{label}-request-1440.png", full_page=True)
        page.set_viewport_size({"width": 390, "height": 844})
        page.evaluate("window.scrollTo(0, 0)")
        page.screenshot(path=output / f"{label}-request-390.png", full_page=True)
        assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
        page.get_by_label("教学需求", exact=True).focus()
        assert (
            page.get_by_label("教学需求", exact=True).evaluate(
                "el => getComputedStyle(el).outlineStyle"
            )
            != "none"
        )
        page.set_viewport_size({"width": 1440, "height": 1000})
        with page.expect_response(
            lambda response: (
                response.url.endswith("/api/generations") and response.request.method == "POST"
            )
        ) as submitted:
            page.get_by_role("button", name="生成教学大纲", exact=True).click()
        response = submitted.value
        assert response.status == 202, response.text()
        job_id = response.json()["id"]
        print(f"{label}: submitted {job_id}", flush=True)
        page.screenshot(path=output / f"{label}-processing-1440.png", full_page=True)
        deadline = time.monotonic() + 600
        last_status = ""
        while time.monotonic() < deadline:
            job = context.request.get(f"{args.url}/api/generations/{job_id}").json()
            status = job["status"]
            if status != last_status:
                print(f"{label}: {status} / {job['stage']}", flush=True)
                last_status = status
            if status == "failed":
                raise AssertionError(f"Live model failed: {job['errorCode']} / {job['report']}")
            if status == "awaiting_confirmation":
                expect(page.get_by_role("button", name="确认大纲并生成课件")).to_be_visible(
                    timeout=10000
                )
                page.evaluate("window.scrollTo(0, 0)")
                page.screenshot(path=output / f"{label}-outline-1440.png", full_page=True)
                page.reload()
                expect(page.get_by_role("button", name="确认大纲并生成课件")).to_be_visible()
                page.get_by_role("button", name="确认大纲并生成课件").click()
                expect(page.get_by_role("button", name="确认大纲并生成课件")).to_have_count(0)
            if status == "succeeded":
                break
            page.wait_for_timeout(2000)
        else:
            raise AssertionError("Generation did not finish within ten minutes")
        document = context.request.get(f"{args.url}/api/decks/{job['deckId']}").json()
        assert len(document["pages"]) == (4 if args.with_material else 8)
        assert "三年级" in document["spec"]["grade"]
        assert "name" in json.dumps(document, ensure_ascii=False).lower()
        assert "勾股" not in json.dumps(document, ensure_ascii=False)
        if args.with_material:
            assert document["citations"]
        else:
            assert not document["citations"]
        page.goto(f"{args.url}/decks/{job['deckId']}")
        expect(page.get_by_text("AI 生成教学草稿", exact=True)).to_be_visible()
        expect(page.get_by_text("当前页排版检查通过", exact=True)).to_be_visible()
        page.screenshot(path=output / f"{label}-editor-1440.png", full_page=True)
        page.get_by_role("button", name="导出 PPTX", exact=True).click()
        page.get_by_role("checkbox").check()
        with page.expect_response(
            lambda response: response.url.endswith("/exports") and response.request.method == "POST"
        ) as exported:
            page.get_by_role("button", name="导出当前修订", exact=True).click()
        assert exported.value.status == 202
        expect(page.get_by_text("文件已准备好", exact=True)).to_be_visible(timeout=120000)
        with page.expect_download() as downloaded:
            page.get_by_role("link", name="下载 PPTX（修订 1）", exact=True).click()
        artifact = output / f"whats-your-name-{label}.pptx"
        downloaded.value.save_as(artifact)
        assert len(Presentation(artifact).slides) == len(document["pages"])
        (output / f"{label}-document.json").write_text(
            json.dumps(document, ensure_ascii=False, indent=2), "utf-8"
        )
        (output / f"{label}-result.json").write_text(
            json.dumps(
                {"job": job, "artifact": artifact.name, "browserErrors": errors},
                ensure_ascii=False,
                indent=2,
            ),
            "utf-8",
        )
        assert not errors, errors
        print(
            f"{label}: model={job['model']}, outline confirmation, layout and PPTX download passed",
            flush=True,
        )
        browser.close()


if __name__ == "__main__":
    main()
