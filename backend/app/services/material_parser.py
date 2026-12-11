"""Bounded native extraction, run in a disposable subprocess without model credentials."""

import base64
import io
import json
import sys
import zipfile
from pathlib import Path

from PIL import Image, UnidentifiedImageError

MAX_PAGES = 30
MAX_BLOCKS = 600
MAX_TEXT = 100_000
MAX_IMAGES = 12


def parse(path: Path, suffix: str) -> dict:
    blocks: list[dict] = []
    issues: list[dict] = []
    images: dict[str, str] = {}

    def issue(location, message):
        issues.append({"location": location, "message": message})

    def add(kind, text, location, **extra):
        if len(blocks) >= MAX_BLOCKS:
            raise ValueError("资料内容块超过 600 个，请缩小上传范围")
        block = {
            "id": f"b{len(blocks) + 1}",
            "type": kind,
            "text": text,
            "location": location,
            **extra,
        }
        blocks.append(block)
        return block

    def image(payload, location):
        if len(images) >= MAX_IMAGES:
            raise ValueError("资料图片超过 12 张，请缩小上传范围")
        try:
            source_image = Image.open(io.BytesIO(payload))
        except UnidentifiedImageError:
            issue(location, "图片格式未能提取，请转换为 PNG/JPEG 后重新上传")
            return
        with source_image as source:
            if source.width * source.height > 20_000_000:
                raise ValueError("图片分辨率超过处理上限")
            source.thumbnail((1600, 1600))
            output = io.BytesIO()
            source.convert("RGB").save(output, "PNG")
        block = add("image", "", location)
        images[block["id"]] = base64.b64encode(output.getvalue()).decode()
        issue(location, "图片已提取；图片中的文字与图意需核对，可在课件中作为原图使用")

    if suffix in {".txt", ".md"}:
        text = path.read_text("utf-8-sig")
        for index, paragraph in enumerate(text.splitlines(), 1):
            if paragraph.strip():
                add("text", paragraph.strip(), f"第 {index} 行")
    elif suffix == ".docx":
        from docx import Document
        from docx.table import Table

        with zipfile.ZipFile(path) as archive:
            entries = archive.infolist()
            if len(entries) > 2000 or sum(item.file_size for item in entries) > 50 * 1024 * 1024:
                raise ValueError("DOCX 解压规模超过上限")
            if "word/vbaProject.bin" in archive.namelist():
                raise ValueError("含宏文档需要另存为普通 DOCX")
        document = Document(str(path))
        xml = document.element
        for tag, message in (
            (".//m:oMath", "文档含公式对象，本次原生解析未恢复公式结构"),
            (".//w:txbxContent", "文档含文本框，框内内容需要核对"),
            (".//w:ins", "文档含修订插入，请接受修订后重新上传"),
            (".//w:del", "文档含修订删除，请接受修订后重新上传"),
        ):
            if xml.xpath(tag):
                issue("文档", message)
        for index, item in enumerate(document.iter_inner_content(), 1):
            location = f"文档块 {index}"
            if isinstance(item, Table):
                rows = [[cell.text.strip() for cell in row.cells] for row in item.rows]
                add("table", "\n".join(" | ".join(row) for row in rows), location, rows=rows)
                issue(location, "表格已提取，请核对合并单元格、表头与单位")
            else:
                if item.text.strip():
                    add("text", item.text.strip(), location)
                for blip in item._p.xpath(".//a:blip"):
                    relation_id = blip.get(
                        "{http://schemas.openxmlformats.org/officeDocument/2006/relationships}embed"
                    )
                    if relation_id:
                        image(document.part.related_parts[relation_id].blob, location)
                    else:
                        issue(location, "外部链接图片未提取，请将图片嵌入文档后重新上传")
        if document.sections and any(
            section.header.paragraphs[0].text or section.footer.paragraphs[0].text
            for section in document.sections
        ):
            issue("文档", "页眉页脚作为版面信息处理，正文生成范围不含页眉页脚")
    elif suffix == ".pdf":
        import pdfplumber

        with pdfplumber.open(path) as pdf:
            if len(pdf.pages) > MAX_PAGES:
                raise ValueError("PDF 超过 30 页，请拆分资料")
            for index, page in enumerate(pdf.pages, 1):
                location = f"第 {index} 页"
                if page.width * page.height > 3_000_000:
                    raise ValueError("PDF 页面尺寸超过处理上限")
                tables = page.find_tables()
                table_boxes = [table.bbox for table in tables]

                def outside_tables(obj, table_boxes=table_boxes):
                    return not any(
                        box[0] <= obj.get("x0", -1) <= box[2]
                        and box[1] <= obj.get("top", -1) <= box[3]
                        for box in table_boxes
                    )

                text = page.filter(outside_tables).extract_text() or ""
                if not page.chars:
                    issue(location, "未找到原生文字，扫描页需要 OCR；本次仅保留可提取图片")
                for paragraph in text.splitlines():
                    if paragraph.strip():
                        add("text", paragraph.strip(), location)
                for table in tables:
                    rows = [[cell or "" for cell in row] for row in table.extract()]
                    add(
                        "table",
                        "\n".join(" | ".join(row) for row in rows),
                        location,
                        rows=rows,
                        bbox=list(table.bbox),
                    )
                    issue(location, "表格已提取，请核对行列关系与单位")
                if "\ufffd" in text or "(cid:" in text:
                    issue(location, "文字编码异常，请核对或提供 DOCX 资料")
                if page.curves:
                    issue(location, "页面含矢量图形，请核对图形是否需要单独作为素材提供")
                if any(character in text for character in "√∑∫≤≥²³"):
                    issue(location, "页面含数学符号，请核对公式及上下标的完整性")
                # Column overlap is a review signal, not a claim of correct reading order.
                words = page.extract_words()
                if any(word["x0"] > page.width * 0.55 for word in words) and any(
                    word["x1"] < page.width * 0.45 for word in words
                ):
                    issue(location, "页面可能存在多栏排版，请核对阅读顺序")
                rendered = None
                for pdf_image in page.images:
                    bbox = (
                        max(0, pdf_image["x0"]),
                        max(0, pdf_image["top"]),
                        min(page.width, pdf_image["x1"]),
                        min(page.height, pdf_image["bottom"]),
                    )
                    if bbox[2] - bbox[0] < 10 or bbox[3] - bbox[1] < 10:
                        continue
                    if rendered is None:
                        rendered = page.to_image(resolution=100).original
                    scale_x, scale_y = rendered.width / page.width, rendered.height / page.height
                    crop = rendered.crop(
                        (bbox[0] * scale_x, bbox[1] * scale_y, bbox[2] * scale_x, bbox[3] * scale_y)
                    )
                    output = io.BytesIO()
                    crop.save(output, "PNG")
                    image(output.getvalue(), location)
    else:
        raise ValueError("支持 DOCX、文本型 PDF、UTF-8 TXT 和 Markdown")
    text_length = sum(len(block["text"]) for block in blocks)
    if any("\x00" in block["text"] for block in blocks):
        raise ValueError("资料包含无效文字编码，请重新另存后上传")
    if text_length > MAX_TEXT:
        raise ValueError("文字超过 10 万字，请缩小上传范围")
    if not text_length:
        raise ValueError("资料没有可用于生成的原生文字，请提供 DOCX 或文本型 PDF")
    return {
        "blocks": blocks,
        "images": images,
        "report": {
            "parserVersion": "native-v1",
            "blockCount": len(blocks),
            "textLength": text_length,
            "issues": issues,
        },
    }


if __name__ == "__main__":
    try:
        if sys.platform != "win32":
            import resource

            resource.setrlimit(resource.RLIMIT_AS, (1024**3, 1024**3))
            resource.setrlimit(resource.RLIMIT_CPU, (40, 40))
        result = parse(Path(sys.argv[1]), sys.argv[2])
        print(json.dumps(result, ensure_ascii=True))
    except Exception as error:
        message = (
            str(error)
            if isinstance(error, (ValueError, UnicodeError, zipfile.BadZipFile))
            else "文件解析失败，请检查格式、加密状态或文件是否损坏"
        )
        print(json.dumps({"error": message}, ensure_ascii=True))
        sys.exit(1)
