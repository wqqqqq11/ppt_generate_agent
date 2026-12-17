import base64
import hashlib
import io
import json
import logging
import mimetypes
from datetime import timedelta
from time import perf_counter
from urllib.parse import unquote, urlsplit

from playwright.sync_api import sync_playwright
from pptx import Presentation
from pptx.dml.color import RGBColor
from pptx.enum.dml import MSO_LINE_DASH_STYLE
from pptx.enum.shapes import MSO_AUTO_SHAPE_TYPE, MSO_CONNECTOR
from pptx.enum.text import MSO_ANCHOR, MSO_AUTO_SIZE, PP_ALIGN
from pptx.oxml.xmlchemy import OxmlElement
from pptx.util import Emu, Pt
from sqlalchemy import and_, or_, select, update

from app.core.errors import AppError
from app.core.logging import log_job, update_log_context
from app.core.settings import Settings
from app.core.storage import LocalStorage
from app.core.time import now
from app.repositories.models import Asset, ExportJob, Revision
from app.schemas.document import Doc
from app.services.classroom import expanded_presentation
from app.services.definitions import get_catalog, template_asset, validate_document_template
from app.services.documents import fingerprint
from app.services.fonts import font_manifest, validate_glyphs
from app.services.pptx_timing import write_entrances

logger = logging.getLogger("ppt_agent.export")


def px_to_emu(value: float) -> int:
    return round(value * 914400 / 96)


def pending_jobs(sessions) -> list[str]:
    with sessions() as db:
        return list(
            db.scalars(
                select(ExportJob.id)
                .where(
                    or_(
                        ExportJob.status == "queued",
                        and_(ExportJob.status == "running", ExportJob.lease_until < now()),
                    )
                )
                .order_by(ExportJob.created_at)
                .limit(20)
            )
        )


def claim_export(job_id: str, settings: Settings, sessions) -> int | None:
    with sessions() as db:
        job = db.get(ExportJob, job_id)
        if not job or job.status not in {"queued", "running"}:
            return None
        if job.status == "running" and job.lease_until and job.lease_until > now():
            return None
        if job.attempt >= 3:
            db.execute(
                update(ExportJob)
                .where(
                    ExportJob.id == job_id,
                    ExportJob.attempt == job.attempt,
                    ExportJob.status.in_(["queued", "running"]),
                )
                .values(status="failed", error_code="worker_interrupted", updated_at=now())
            )
            db.commit()
            return None
        attempt = job.attempt + 1
        result = db.execute(
            update(ExportJob)
            .where(
                ExportJob.id == job_id,
                ExportJob.attempt == job.attempt,
                or_(
                    ExportJob.status == "queued",
                    and_(ExportJob.status == "running", ExportJob.lease_until < now()),
                ),
            )
            .values(
                status="running",
                attempt=attempt,
                lease_until=now() + timedelta(seconds=settings.export_lease_seconds),
                updated_at=now(),
            )
        )
        db.commit()
        return attempt if result.rowcount == 1 else None


def render_document(
    doc: Doc, assets: dict[str, str], settings: Settings, *, catalog: dict | None = None
) -> tuple[dict, dict[str, bytes]]:
    catalog = catalog or get_catalog(doc.spec.templateId)
    validate_document_template(doc, catalog)
    assets = dict(assets)
    for asset_id in catalog["assets"]:
        payload, media_type = template_asset(catalog["id"], asset_id)
        if hashlib.sha256(payload).hexdigest() != catalog["assets"][asset_id]["sha256"]:
            raise AppError(409, "definitions_changed", "模板素材在排版期间发生变化，请重新执行")
        assets[f"template:{asset_id}"] = (
            f"data:{media_type};base64,{base64.b64encode(payload).decode()}"
        )
    missing = [ref.id for ref in doc.assets if ref.id not in assets]
    if missing:
        raise AppError(409, "asset_unavailable", "渲染所需图片尚未加载", assetIds=missing)
    if not (settings.frontend_dist / "render.html").is_file():
        raise AppError(503, "frontend_not_built", "前端排版入口未构建")
    doc_hash = fingerprint(doc.model_dump(mode="json"))
    font_files, font_digest = font_manifest(settings.frontend_dist)
    validate_glyphs(doc, settings.frontend_dist, font_digest)
    with sync_playwright() as p:
        browser = p.chromium.launch(channel="chromium")
        try:
            context = browser.new_context(
                viewport={"width": 1280, "height": 720},
                device_scale_factor=1,
                locale="zh-CN",
                timezone_id="UTC",
                service_workers="block",
            )

            # Supply only bundled assets to an isolated browser. No user cookies, API keys or network.
            def route_static(route):
                url = urlsplit(route.request.url)
                if url.hostname != "render.internal":
                    route.abort()
                    return
                path = (settings.frontend_dist / unquote(url.path).lstrip("/")).resolve()
                if not path.is_relative_to(settings.frontend_dist) or not path.is_file():
                    route.fulfill(status=404, body="not found")
                    return
                route.fulfill(
                    status=200,
                    body=path.read_bytes(),
                    content_type=mimetypes.guess_type(path)[0] or "application/octet-stream",
                )

            context.route("**/*", route_static)
            page = context.new_page()
            page.set_default_timeout(settings.render_timeout_seconds * 1000)
            page.goto("http://render.internal/render.html", wait_until="networkidle")
            page.wait_for_function("typeof window.renderCourseware === 'function'")
            # Race the whole JS operation too; font/image loading must not hang indefinitely.
            snapshot = page.evaluate(
                """async input => await Promise.race([
                window.renderCourseware(input),
                new Promise((_, reject) => setTimeout(() => reject(new Error('render_timeout')), input.timeout))
            ])""",
                {
                    "doc": doc.model_dump(mode="json"),
                    "catalog": catalog,
                    "assets": assets,
                    "inputHash": doc_hash,
                    "timeout": settings.render_timeout_seconds * 1000,
                },
            )
            if (
                snapshot["inputHash"] != doc_hash
                or snapshot["revision"] != doc.revision
                or snapshot["definitionsFingerprint"] != catalog["fingerprint"]
            ):
                raise AppError(409, "snapshot_mismatch", "排版快照与文档不一致")
            issues = [
                issue
                for item in snapshot["pages"]
                for issue in item["diagnostics"]
                if issue["severity"] == "error"
            ]
            if issues:
                raise AppError(
                    422,
                    "layout_invalid",
                    "排版检查未通过",
                    diagnostics=issues,
                    definitionsFingerprint=catalog["fingerprint"],
                    inputHash=doc_hash,
                )
            rasters = {}
            # Rasterize one visual object at a time on transparency. Other page objects
            # must never be baked into a picture when the teacher changes the layering.
            page.add_style_tag(
                content=".cw-slide{background:transparent!important}.cw-decoration,.cw-accent,.cw-footer,.cw-element{visibility:hidden!important}.cw-element[data-raster=true],.cw-decoration[data-raster=true]{visibility:visible!important}"
            )

            def raster_object(locator):
                was_hidden = locator.evaluate(
                    "el => {const hidden=el.hidden; el.hidden=false; el.dataset.raster='true'; return hidden}"
                )
                try:
                    return locator.screenshot(type="png", omit_background=True)
                finally:
                    locator.evaluate(
                        "(el,hidden) => {el.hidden=hidden; delete el.dataset.raster}", was_hidden
                    )

            for doc_page in doc.pages:
                for element in doc_page.elements:
                    if element.type in {"image", "formula"}:
                        locator = page.locator(f'[data-element-id="{element.id}"]')
                        rasters[element.id] = raster_object(locator)
            for doc_page in doc.pages:
                for decoration in catalog["decorations"][doc_page.layoutId]:
                    if decoration["kind"] != "image":
                        continue
                    locator = page.locator(
                        f'[data-page-id="{doc_page.id}"] [data-decoration-id="{decoration["id"]}"]'
                    )
                    rasters[f"decoration:{doc_page.id}:{decoration['id']}"] = raster_object(locator)
            snapshot["browserVersion"] = browser.version
            snapshot["fontFiles"] = font_files
            snapshot["fontFingerprint"] = font_digest
            return snapshot, rasters
        finally:
            browser.close()


def rgb(color: str) -> RGBColor:
    return RGBColor.from_string(color.lstrip("#"))


def set_font(run, size, color, family="Noto Sans SC", bold=False, italic=False, underline=False):
    run.font.name, run.font.size = family, Pt(size)
    run.font.bold, run.font.italic, run.font.underline = bold, italic, underline
    run.font.color.rgb = rgb(color)
    rpr = run._r.get_or_add_rPr()
    for tag in ("a:ea", "a:cs", "a:latin"):
        child = rpr.find(tag, rpr.nsmap)
        if child is None:
            child = OxmlElement(tag)
            rpr.append(child)
        child.set("typeface", family)


def text_frame(frame):
    frame.clear()
    frame.word_wrap = False
    frame.auto_size = MSO_AUTO_SIZE.NONE
    frame.margin_left = frame.margin_right = frame.margin_top = frame.margin_bottom = 0
    frame.vertical_anchor = MSO_ANCHOR.TOP


def text_visual(frame, visual):
    padding = visual.get("padding") or {}
    for side in ("left", "top", "right", "bottom"):
        setattr(frame, "margin_" + side, Emu(px_to_emu(padding.get(side, 0))))
    frame.vertical_anchor = {
        "top": MSO_ANCHOR.TOP,
        "middle": MSO_ANCHOR.MIDDLE,
        "bottom": MSO_ANCHOR.BOTTOM,
    }[visual.get("valign") or "top"]


def build_pptx(doc: Doc, snapshot: dict, rasters: dict[str, bytes]) -> tuple[bytes, dict]:
    if fingerprint(doc.model_dump(mode="json")) != snapshot["inputHash"]:
        raise AppError(409, "snapshot_mismatch", "排版快照已过期")
    catalog = get_catalog(doc.spec.templateId)
    validate_document_template(doc, catalog)
    if snapshot["definitionsFingerprint"] != catalog["fingerprint"]:
        raise AppError(409, "definitions_changed", "排版依赖已更新，请重新导出")
    theme = catalog["palette"]
    prs = Presentation()
    prs.slide_width, prs.slide_height = Emu(px_to_emu(1280)), Emu(px_to_emu(720))
    prs.core_properties.title = doc.title
    prs.core_properties.subject = "教学课件草稿；请完成教学内容与目标软件兼容核验"
    statuses, animation_statuses = [], []
    for source_page, measured_page in zip(doc.pages, snapshot["pages"], strict=True):
        if source_page.id != measured_page["pageId"]:
            raise AppError(409, "snapshot_mismatch", "页面快照不一致")
        slide = prs.slides.add_slide(prs.slide_layouts[6])
        slide.background.fill.solid()
        slide.background.fill.fore_color.rgb = rgb(theme["background"])
        targets, text_targets = {}, set()
        for decoration in catalog["decorations"][source_page.layoutId]:
            f = decoration["frame"]
            x, y, w, h = [Emu(px_to_emu(f[key])) for key in ("x", "y", "w", "h")]
            if decoration["kind"] == "image":
                key = f"decoration:{source_page.id}:{decoration['id']}"
                shape = slide.shapes.add_picture(io.BytesIO(rasters[key]), x, y, w, h)
            elif decoration["kind"] == "text":
                shape = slide.shapes.add_textbox(x, y, w, h)
                text_frame(shape.text_frame)
                text_visual(shape.text_frame, decoration)
                paragraph = shape.text_frame.paragraphs[0]
                paragraph.alignment = {
                    "left": PP_ALIGN.LEFT,
                    "center": PP_ALIGN.CENTER,
                    "right": PP_ALIGN.RIGHT,
                }[decoration["align"]]
                paragraph.line_spacing = Pt(decoration["fontSizePt"] * decoration["lineHeight"])
                measured_decoration = next(
                    (
                        item
                        for item in measured_page["decorations"]
                        if item["id"] == decoration["id"]
                    ),
                    None,
                )
                if measured_decoration is None:
                    raise AppError(409, "snapshot_mismatch", "模板装饰缺少实际排版结果")
                for line_index, line in enumerate(measured_decoration["lines"]):
                    if line_index:
                        paragraph.add_line_break()
                    run = paragraph.add_run()
                    run.text = line
                    set_font(
                        run,
                        decoration["fontSizePt"],
                        decoration["color"],
                        decoration.get("fontFamily") or catalog["fontFamily"],
                        bold=decoration.get("bold", False),
                        italic=decoration.get("italic", False),
                        underline=decoration.get("underline", False),
                    )
            else:
                shape = slide.shapes.add_shape(
                    {
                        "rect": MSO_AUTO_SHAPE_TYPE.RECTANGLE,
                        "roundRect": MSO_AUTO_SHAPE_TYPE.ROUNDED_RECTANGLE,
                        "ellipse": MSO_AUTO_SHAPE_TYPE.OVAL,
                    }[decoration["preset"]],
                    x,
                    y,
                    w,
                    h,
                )
                if decoration["preset"] == "roundRect":
                    shape.adjustments[0] = min(0.5, decoration["radiusPx"] / min(f["w"], f["h"]))
                if decoration.get("fill"):
                    shape.fill.solid()
                    shape.fill.fore_color.rgb = rgb(decoration["fill"])
                else:
                    shape.fill.background()
                if decoration.get("stroke") and decoration["strokeWidthPx"]:
                    shape.line.color.rgb = rgb(decoration["stroke"])
                    shape.line.width = Emu(px_to_emu(decoration["strokeWidthPx"]))
                    shape.line.dash_style = {
                        "solid": MSO_LINE_DASH_STYLE.SOLID,
                        "dash": MSO_LINE_DASH_STYLE.DASH,
                        "dot": MSO_LINE_DASH_STYLE.ROUND_DOT,
                    }[decoration["strokeDash"]]
                else:
                    shape.line.fill.background()
            shape.name = f"template_{decoration['id']}"
            target_key = ("decoration", decoration["id"])
            targets[target_key] = shape.shape_id
            if decoration["kind"] == "text":
                text_targets.add(target_key)
        for element, measured in zip(source_page.elements, measured_page["elements"], strict=True):
            if element.id != measured["id"]:
                raise AppError(409, "snapshot_mismatch", "元素快照不一致")
            f = measured["frame"]
            x, y, w, h = [Emu(px_to_emu(f[key])) for key in ("x", "y", "w", "h")]
            status = {
                "elementId": element.id,
                "pageId": source_page.id,
                "type": element.type,
                "mode": "native",
                "reason": "",
            }
            if element.type == "text":
                shape = slide.shapes.add_textbox(x, y, w, h)
                text_frame(shape.text_frame)
                text_visual(shape.text_frame, measured)
                for block_index, block in enumerate(measured["blocks"]):
                    paragraph = (
                        shape.text_frame.paragraphs[0]
                        if block_index == 0
                        else shape.text_frame.add_paragraph()
                    )
                    paragraph.line_spacing = Pt(measured["lineHeightPx"] * 72 / 96)
                    paragraph.space_before = Pt(0)
                    paragraph.space_after = Pt(block["paragraphAfterPx"] * 72 / 96)
                    paragraph.alignment = {
                        "left": PP_ALIGN.LEFT,
                        "center": PP_ALIGN.CENTER,
                        "right": PP_ALIGN.RIGHT,
                    }[measured.get("align", "left")]
                    for line_index, line in enumerate(block["lines"]):
                        if line_index:
                            paragraph.add_line_break()
                        for value in line:
                            run = paragraph.add_run()
                            run.text = value["text"]
                            tone = value.get("tone", "default")
                            color = (
                                theme["accent"]
                                if tone in {"accent", "success"}
                                else theme["muted"]
                                if tone == "muted"
                                else theme["warning"]
                                if tone == "warning"
                                else measured["color"]
                            )
                            tone_style = catalog["tones"][tone]
                            color = tone_style.get("color", color) if tone != "default" else color
                            set_font(
                                run,
                                measured["fontSizePt"],
                                color,
                                family=measured.get("fontFamily") or catalog["fontFamily"],
                                bold=value.get("bold", False),
                                italic=value.get("italic", False),
                                underline=value.get("underline", False),
                            )
                            if tone == "highlight":
                                highlight = OxmlElement("a:highlight")
                                fill = OxmlElement("a:srgbClr")
                                fill.set(
                                    "val",
                                    tone_style.get("backgroundColor", theme["highlight"]).lstrip(
                                        "#"
                                    ),
                                )
                                highlight.append(fill)
                                run._r.get_or_add_rPr().append(highlight)
            elif element.type in {"image", "formula"}:
                shape = slide.shapes.add_picture(io.BytesIO(rasters[element.id]), x, y, w, h)
                shape._element.nvPicPr.cNvPr.set(
                    "descr", element.alt if element.type == "image" else element.description
                )
                if element.type == "formula":
                    status.update(mode="lossy", reason="公式以图片呈现，LaTeX 保存在工作文档中")
            elif element.type == "table":
                padding = measured.get("padding") or {}
                x = Emu(x + px_to_emu(padding.get("left", 0)))
                y = Emu(y + px_to_emu(padding.get("top", 0)))
                w = Emu(w - px_to_emu(padding.get("left", 0) + padding.get("right", 0)))
                h = Emu(h - px_to_emu(padding.get("top", 0) + padding.get("bottom", 0)))
                shape = slide.shapes.add_table(
                    len(element.rows) + 1, len(element.columns), x, y, w, h
                )
                table = shape.table
                for row_index, values in enumerate([element.columns, *element.rows]):
                    table.rows[row_index].height = Emu(round(h / (len(element.rows) + 1)))
                    for column_index, value in enumerate(values):
                        cell = table.cell(row_index, column_index)
                        cell.margin_left = cell.margin_right = Emu(
                            px_to_emu(measured.get("cellPaddingPx", 16))
                        )
                        cell.margin_top = cell.margin_bottom = Emu(
                            px_to_emu(measured.get("cellPaddingPx", 10))
                        )
                        cell.vertical_anchor = MSO_ANCHOR.MIDDLE
                        cell.fill.solid()
                        cell.fill.fore_color.rgb = rgb(
                            theme["accent"]
                            if row_index == 0
                            else theme["tableStripe"]
                            if row_index % 2 == 0
                            else theme["background"]
                        )
                        cell.text_frame.word_wrap = True
                        paragraph = cell.text_frame.paragraphs[0]
                        paragraph.line_spacing = Pt(measured["lineHeightPx"] * 72 / 96)
                        paragraph.alignment = {
                            "left": PP_ALIGN.LEFT,
                            "center": PP_ALIGN.CENTER,
                            "right": PP_ALIGN.RIGHT,
                        }[measured.get("align", "left")]
                        paragraph.space_before = paragraph.space_after = Pt(0)
                        run = paragraph.add_run()
                        run.text = value
                        set_font(
                            run,
                            measured["fontSizePt"],
                            theme["tableHeaderText"] if row_index == 0 else measured["color"],
                            family=measured.get("fontFamily") or catalog["fontFamily"],
                            bold=row_index == 0 or bool(measured.get("bold")),
                            italic=bool(measured.get("italic")),
                            underline=bool(measured.get("underline")),
                        )
            elif element.type == "shape":
                if element.preset == "rect":
                    shape = slide.shapes.add_shape(MSO_AUTO_SHAPE_TYPE.RECTANGLE, x, y, w, h)
                    shape.fill.solid()
                    shape.fill.fore_color.rgb = rgb(theme["surface"])
                    shape.line.fill.background()
                    shape.text = element.label
                    for paragraph in shape.text_frame.paragraphs:
                        for run in paragraph.runs:
                            set_font(run, measured["fontSizePt"], theme["text"])
                else:
                    shape = slide.shapes.add_connector(
                        MSO_CONNECTOR.STRAIGHT, x, y + h, x + w, y + h
                    )
                    shape.line.color.rgb = rgb(theme["accent"])
                    if element.preset == "arrow":
                        arrow = OxmlElement("a:tailEnd")
                        arrow.set("type", "triangle")
                        shape._element.spPr.get_or_add_ln().append(arrow)
            shape.name = element.id
            target_key = ("element", element.id)
            targets[target_key] = shape.shape_id
            if element.type == "text":
                text_targets.add(target_key)
            statuses.append(status)
        animation_statuses.append(
            {
                "pageId": source_page.id,
                "nativeEntranceSteps": write_entrances(
                    slide, source_page.timeline, targets, text_targets
                ),
            }
        )
        if source_page.notes:
            slide.notes_slide.notes_text_frame.text = source_page.notes
    output = io.BytesIO()
    prs.save(output)
    data = output.getvalue()
    # Parse our own published package again; this is structural verification, not Office compatibility.
    reloaded = Presentation(io.BytesIO(data))
    if len(reloaded.slides) != len(doc.pages):
        raise AppError(500, "package_invalid", "PPTX 结构校验失败")
    report = {
        "docId": doc.docId,
        "revision": doc.revision,
        "inputHash": snapshot["inputHash"],
        "exporterVersion": "0.1.0",
        "engineVersion": snapshot["engineVersion"],
        "browserVersion": snapshot["browserVersion"],
        "fontFingerprint": snapshot["fontFingerprint"],
        "definitionsFingerprint": snapshot["definitionsFingerprint"],
        "status": "draft",
        "packageCheck": "passed",
        "targetSoftwareCheck": "not-verified",
        "teachingReview": "not-verified",
        "elements": statuses,
        "animations": animation_statuses,
        "templateCapabilities": catalog["capabilities"],
        "warnings": [
            "目标设备需安装 Noto Sans SC 字体；本版本不嵌入字体。",
            "本文件为草稿，尚未通过目标 PowerPoint/WPS 版本与教学内容审定。",
        ],
    }
    return data, report


@log_job
def run_export(job_id: str, settings: Settings, sessions) -> bool:
    started = perf_counter()
    attempt = claim_export(job_id, settings, sessions)
    if attempt is None:
        logger.info("export_skipped reason=not_claimed")
        return False
    update_log_context(attempt=attempt, stage="export_loading")
    logger.info("export_started")
    storage = LocalStorage(settings.data_root)
    try:
        with sessions() as db:
            job = db.get(ExportJob, job_id)
            revision = db.get(Revision, (job.deck_id, job.revision))
            doc = Doc.model_validate(revision.document)
            assets = {}
            for ref in doc.assets:
                asset = db.get(Asset, ref.id)
                if not asset or "export" not in ref.allowedUses:
                    raise AppError(409, "asset_unavailable", "素材缺失或无导出权限")
                payload = storage.path(asset.storage_key).read_bytes()
                if hashlib.sha256(payload).hexdigest() != ref.sha256:
                    raise AppError(409, "asset_hash_mismatch", "素材完整性校验失败")
                assets[ref.id] = (
                    f"data:{asset.media_type};base64,{base64.b64encode(payload).decode()}"
                )
            deck_id, revision_number = job.deck_id, job.revision
        update_log_context(stage="export_layout")
        source_page_count = len(doc.pages)
        source_input_hash = fingerprint(doc.model_dump(mode="json"))
        catalog = get_catalog(doc.spec.templateId)
        doc, step_mapping = expanded_presentation(doc, catalog)
        logger.info(
            "export_layout_started deck_id=%s revision=%s page_count=%s",
            deck_id,
            revision_number,
            len(doc.pages),
        )
        snapshot, rasters = render_document(doc, assets, settings, catalog=catalog)
        logger.info("export_layout_passed")
        update_log_context(stage="pptx_building")
        logger.info("pptx_build_started")
        payload, report = build_pptx(doc, snapshot, rasters)
        report.update(
            sourcePageCount=source_page_count,
            presentationSlideCount=len(doc.pages),
            sourceInputHash=source_input_hash,
            steps=step_mapping,
            templateId=catalog["id"],
            animationMode="native-entrances-expanded-reveal",
            nativeAnimation=any(item["nativeEntranceSteps"] for item in report["animations"]),
        )
        logger.info(
            "pptx_build_completed byte_length=%s package_check=%s",
            len(payload),
            report["packageCheck"],
        )
        key = f"data/artifacts/workspace/{deck_id}/{revision_number}/{job_id}/attempt-{attempt}/deck.pptx"
        # Late/cancelled workers must not register or expose an artifact.
        with sessions() as db:
            job = db.get(ExportJob, job_id)
            if job.status != "running" or job.attempt != attempt or job.lease_until < now():
                logger.info("export_discarded reason=cancelled_or_lease_lost")
                return False
        update_log_context(stage="export_saving")
        logger.info("export_save_started")
        digest = storage.publish(key, payload)
        prefix = key.rsplit("/", 1)[0]
        storage.publish(
            f"{prefix}/layout-snapshot.json", json.dumps(snapshot, ensure_ascii=False).encode()
        )
        storage.publish(
            f"{prefix}/export-report.json", json.dumps(report, ensure_ascii=False).encode()
        )
        storage.publish(
            f"{prefix}/manifest.json",
            json.dumps(
                {
                    "docId": deck_id,
                    "revision": revision_number,
                    "sha256": digest,
                    "byteLength": len(payload),
                    "inputHash": snapshot["inputHash"],
                }
            ).encode(),
        )
        with sessions() as db:
            changed = db.execute(
                update(ExportJob)
                .where(
                    ExportJob.id == job_id,
                    ExportJob.status == "running",
                    ExportJob.attempt == attempt,
                    ExportJob.lease_until >= now(),
                )
                .values(
                    status="succeeded",
                    storage_key=key,
                    sha256=digest,
                    report=report,
                    lease_until=None,
                    updated_at=now(),
                )
            )
            db.commit()
            logger.info(
                "export_succeeded deck_id=%s revision=%s byte_length=%s duration_ms=%s"
                if changed.rowcount == 1
                else "export_discarded deck_id=%s revision=%s byte_length=%s duration_ms=%s",
                deck_id,
                revision_number,
                len(payload),
                round((perf_counter() - started) * 1000),
            )
            return changed.rowcount == 1
    except Exception as error:
        code = error.code if isinstance(error, AppError) else "render_failed"
        report = (
            {"status": "failed", "message": error.message, "details": error.details}
            if isinstance(error, AppError)
            else {"status": "failed", "message": "排版或导出失败，请检查浏览器、字体和文件依赖"}
        )
        logger.error(
            "export_failed task_id=%s attempt=%s code=%s error_type=%s duration_ms=%s",
            job_id,
            attempt,
            code,
            type(error).__name__,
            round((perf_counter() - started) * 1000),
        )
        with sessions() as db:
            db.execute(
                update(ExportJob)
                .where(
                    ExportJob.id == job_id,
                    ExportJob.status == "running",
                    ExportJob.attempt == attempt,
                )
                .values(
                    status="failed",
                    error_code=code,
                    report=report,
                    lease_until=None,
                    updated_at=now(),
                )
            )
            db.commit()
        return False
