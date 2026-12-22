"""Render an immutable PPTX via a native document renderer; never save it back."""

import io
import logging
import re
import shutil
import subprocess
import tempfile
from pathlib import Path
from time import perf_counter

import pdfplumber
from PIL import Image

from app.core.errors import AppError
from app.core.storage import LocalStorage
from app.services.pptx.layout import LAYOUT_POLICY, validate_page_layout
from app.services.pptx.package import Package, first
from app.core.identifiers import digest

logger = logging.getLogger("ppt_agent.native_render")


def _timeout(settings, deadline):
    remaining = settings.native_render_timeout_seconds if deadline is None else min(settings.native_render_timeout_seconds, deadline - perf_counter())
    if remaining < 2:
        raise AppError(503, "native_render_budget", "原生排版校验时间预算不足，已保留通过的页面，可重试继续")
    return remaining


def render_native(payload, settings, expected_pages, expected_texts=None, *, layout_pages=None, publish=True, deadline=None):
    storage = LocalStorage(settings.data_root)
    if not shutil.which(settings.native_soffice) or not shutil.which(settings.native_pdftoppm):
        raise AppError(503, "native_renderer_unavailable", "原生预览需要 LibreOffice Impress 与 pdftoppm，请重建应用镜像")
    sha = digest(payload)
    size = first(Package(payload, settings).presentation, "./p:sldSz")
    if size is None:
        raise AppError(422, "native_render_canvas", "PPTX 缺少可核对的页面尺寸")
    width_pt, height_pt = int(size.get("cx")) / 12700, int(size.get("cy")) / 12700
    if layout_pages is not None and len(layout_pages) != expected_pages:
        raise AppError(500, "native_layout_contract", "原生排版校验输入页数不一致")
    layout_reports, page_sizes = [], []
    with tempfile.TemporaryDirectory(prefix="native-render-", dir=settings.data_root / "tmp" / "staging") as temp:
        root = Path(temp)
        source = root / "source.pptx"
        source.write_bytes(payload)
        try:
            process = subprocess.run([settings.native_soffice, f"-env:UserInstallation={(root / 'profile').as_uri()}", "--headless", "--convert-to", 'pdf:impress_pdf_Export:{"ExportHiddenSlides":{"type":"boolean","value":"true"}}', "--outdir", str(root), str(source)], capture_output=True, timeout=_timeout(settings, deadline), check=False)
            pdf = root / "source.pdf"
            if process.returncode or not pdf.is_file():
                raise AppError(422, "native_render_failed", "PPTX 原生渲染失败，未发布课件", renderer="LibreOffice", exitCode=process.returncode)
            with pdfplumber.open(io.BytesIO(pdf.read_bytes())) as document:
                if len(document.pages) != expected_pages:
                    raise AppError(422, "native_render_pages", "原生渲染页数不一致，请检查隐藏页面和模板设置", expected=expected_pages, actual=len(document.pages))
                missing = []
                normalize = lambda text: re.sub(r"\s+", "", text)
                for index, page in enumerate(document.pages):
                    if abs(page.width - width_pt) > 1.5 or abs(page.height - height_pt) > 1.5:
                        raise AppError(422, "native_render_canvas", "预览页面尺寸与下载 PPTX 不一致", pageIndex=index)
                    page_sizes.append({"widthPt": page.width, "heightPt": page.height})
                    if layout_pages is not None:
                        layout_reports.append(validate_page_layout(page, layout_pages[index], index))
                if expected_texts and layout_pages is None:
                    for index, texts in enumerate(expected_texts):
                        rendered = normalize(document.pages[index].extract_text() or "")
                        for text in texts:
                            if normalize(text) and normalize(text) not in rendered:
                                missing.append({"pageIndex": index, "text": text[:160]})
                if missing:
                    raise AppError(422, "native_render_text", "原生渲染未完整呈现填充文字，请检查区域、字体或遮挡", issues=missing)
            render_sha = digest(pdf.read_bytes())
            if not publish:
                return {"status": "validated", "sourceSha256": sha, "renderer": "LibreOffice Impress", "renderSha256": render_sha, "layoutPolicy": LAYOUT_POLICY, "layout": layout_reports, "pageSizes": page_sizes}
            process = subprocess.run([settings.native_pdftoppm, "-scale-to", "1440", "-png", "-r", "100", str(pdf), str(root / "page")], capture_output=True, timeout=_timeout(settings, deadline), check=False)
            images = sorted(root.glob("page-*.png"), key=lambda path: int(path.stem.split("-")[-1]))
            if process.returncode or len(images) != expected_pages:
                raise AppError(422, "native_preview_failed", "PPTX 缩略图渲染未完成")
            # The immutable PDF hash also separates renderer output after a renderer update.
            base = f"data/native-previews/{sha}/{render_sha}"
            for index, path in enumerate(images, 1):
                with Image.open(path) as image:
                    if abs(image.width / image.height - width_pt / height_pt) > 2 / min(image.width, image.height):
                        raise AppError(422, "native_preview_aspect", "预览图片比例与下载 PPTX 不一致", pageIndex=index - 1)
                    page_sizes[index - 1].update(width=image.width, height=image.height)
            storage.publish(f"{base}/preview.pdf", pdf.read_bytes())
            keys = []
            for index, path in enumerate(images, 1):
                key = f"{base}/page-{index}.png"
                storage.publish(key, path.read_bytes())
                keys.append(key)
        except (subprocess.TimeoutExpired, OSError) as error:
            raise AppError(503, "native_render_failed", "原生渲染超时或进程不可用，请重试", errorType=type(error).__name__) from error
        except AppError:
            raise
        except Exception as error:
            logger.exception("native_render_failed source_sha256=%s error_type=%s", sha, type(error).__name__)
            raise AppError(422, "native_render_failed", "原生渲染结果无法读取，文件未发布，请检查源 PPTX 后重试", errorType=type(error).__name__) from error
    return {"status": "ready", "sourceSha256": sha, "renderer": "LibreOffice Impress", "renderSha256": render_sha, "layoutPolicy": LAYOUT_POLICY, "layout": layout_reports, "pageSizes": page_sizes, "pageKeys": keys, "pdfKey": f"{base}/preview.pdf", "checks": {"pageCount": "passed", "canvasAspect": "passed", "filledTextPresence": "passed" if expected_texts or layout_pages is not None else "not-requested", "textBounds": "passed" if layout_pages is not None else "not-requested", "overlap": "dynamic-text-and-separators-passed" if layout_pages is not None else "manual-review", "imageGeometry": "passed" if layout_pages is not None else "not-requested", "fontSubstitution": "manual-review", "animations": "target-software-review", "powerpointWps": "not-verified"}}
