"""Safe OPC package access and native object identity."""

import io
import posixpath
import re
import zipfile
from urllib.parse import unquote

from lxml import etree as ET

from app.core.errors import AppError


NS = {"p": "http://schemas.openxmlformats.org/presentationml/2006/main", "a": "http://schemas.openxmlformats.org/drawingml/2006/main", "r": "http://schemas.openxmlformats.org/officeDocument/2006/relationships", "rel": "http://schemas.openxmlformats.org/package/2006/relationships", "ct": "http://schemas.openxmlformats.org/package/2006/content-types"}
EMU = 914400


def xml(data):
    if b"<!DOCTYPE" in data.upper() or b"<!ENTITY" in data.upper():
        raise AppError(422, "pptx_xml_unsafe", "PPTX 包含不允许的 XML 实体")
    return ET.fromstring(data, ET.XMLParser(resolve_entities=False, no_network=True, huge_tree=False))


def encoded(root):
    return ET.tostring(root, xml_declaration=True, encoding="UTF-8", standalone=True)


def xpath(node, path):
    return node.xpath(path, namespaces=NS)


def first(node, path):
    items = xpath(node, path)
    return items[0] if items else None


def rels_name(part):
    folder, name = posixpath.split(part)
    return f"{folder}/_rels/{name}.rels" if folder else f"_rels/{name}.rels"


def resolve(part, target):
    decoded = unquote(target)
    if "\\" in decoded or "#" in decoded or "?" in decoded:
        raise AppError(422, "pptx_relationship", "包内资源地址不受支持")
    result = posixpath.normpath(posixpath.join(posixpath.dirname(part), decoded)) if not decoded.startswith("/") else decoded[1:]
    if result.startswith("../") or result in {"..", "."}:
        raise AppError(422, "pptx_relationship", "包内资源越界")
    return result


class Package:
    def __init__(self, payload, settings):
        if not payload:
            raise AppError(422, "pptx_empty", "原生 PPTX 文件为空", actualBytes=0)
        self.parts = {}
        self._xml_cache = {}
        try:
            with zipfile.ZipFile(io.BytesIO(payload)) as archive:
                entries = archive.infolist()
                if len(entries) > 20000:
                    raise AppError(422, "pptx_resource_count", "PPTX 包内资源数量超过处理上限", actualEntries=len(entries), limitEntries=20000)
                for info in entries:
                    name = info.filename
                    if info.is_dir():
                        continue
                    if name in self.parts or name.startswith("/") or "\\" in name or any(p in {"", ".", ".."} for p in name.split("/")) or info.flag_bits & 1:
                        raise AppError(422, "pptx_package", "PPTX 包含重复、加密或不安全的文件条目")
                    if info.file_size > 1024 * 1024 and info.file_size > max(info.compress_size, 1) * 1000:
                        raise AppError(422, "pptx_compression_ratio", "PPTX 包内资源压缩比例异常", part=name, uncompressedBytes=info.file_size, compressedBytes=info.compress_size)
                    if any(tag in name.lower() for tag in ("vbaproject", "activex/", "externallinks/", "_xmlsignatures/")):
                        raise AppError(422, "pptx_active_content", "不支持含宏、ActiveX、外部数据连接或数字签名的模板")
                    data = archive.read(info)
                    if name.endswith((".xml", ".rels")):
                        xml(data)
                    elif name.lower().endswith(".svg"):
                        svg = xml(data)
                        for node in svg.iter():
                            if not isinstance(node.tag, str):
                                continue
                            if ET.QName(node).localname in {"script", "foreignObject"} or any(ET.QName(key).localname.lower().startswith("on") for key in node.attrib):
                                raise AppError(422, "pptx_svg_unsafe", "模板内 SVG 含可执行内容")
                            for key, value in node.attrib.items():
                                if ET.QName(key).localname in {"href", "src"} and not (value.startswith("#") or re.match(r"^data:image/(png|jpeg|gif|webp);base64,", value, re.I)):
                                    raise AppError(422, "pptx_svg_unsafe", "模板内 SVG 引用了外部资源")
                            css = " ".join(node.attrib.values()) + (" ".join(node.itertext()) if ET.QName(node).localname == "style" else "")
                            if "@import" in css.lower() or any(not match.group(1).strip().strip("\"'").startswith(("#", "data:")) for match in re.finditer(r"url\s*\(([^)]*)\)", css, re.I)):
                                raise AppError(422, "pptx_svg_unsafe", "模板内 SVG 样式引用了外部资源")
                    self.parts[name] = data
        except (zipfile.BadZipFile, ET.XMLSyntaxError, RuntimeError, OSError) as error:
            raise AppError(422, "pptx_invalid", "无法读取 PPTX 文件，请确认文件完整且未加密", errorType=type(error).__name__) from error
        if "ppt/presentation.xml" not in self.parts or "[Content_Types].xml" not in self.parts:
            raise AppError(422, "pptx_invalid", "文件不是受支持的原生 PPTX")
        content_type = next((n.get("ContentType") for n in xml(self.parts["[Content_Types].xml"]) if n.get("PartName") == "/ppt/presentation.xml"), None)
        if content_type != "application/vnd.openxmlformats-officedocument.presentationml.presentation.main+xml":
            raise AppError(422, "pptx_content_type", "仅支持无宏的标准 PPTX 演示文稿")
        self.presentation = xml(self.parts["ppt/presentation.xml"])
        if self.presentation.tag != f"{{{NS['p']}}}presentation":
            raise AppError(422, "pptx_dialect", "暂不支持此 PresentationML 命名空间，请另存为标准 PPTX")
        for name in self.parts:
            if name.endswith(".rels"):
                owner = "" if name == "_rels/.rels" else name.replace("/_rels/", "/")[:-5]
                ids = set()
                for rel in xml(self.parts[name]):
                    if rel.get("Id") in ids:
                        raise AppError(422, "pptx_relationship", "原生关系标识重复")
                    ids.add(rel.get("Id"))
                    if rel.get("TargetMode") == "External":
                        if not rel.get("Type", "").endswith("/hyperlink") or not re.match(r"^(https?://|mailto:)", rel.get("Target", ""), re.I):
                            raise AppError(422, "pptx_external_resource", "模板引用了外部资源，仅允许网页和邮件超链接")
                    elif resolve(owner, rel.get("Target", "")) not in self.parts:
                        raise AppError(422, "pptx_relationship", "原生包内资源缺失", part=owner)

    def relationships(self, part):
        key = rels_name(part)
        return xml(self.parts[key]) if key in self.parts else ET.Element(f"{{{NS['rel']}}}Relationships", nsmap={None: NS["rel"]})

    def root(self, part):
        data = self.parts[part]
        cached = self._xml_cache.get(part)
        if cached is None or cached[0] is not data:
            self._xml_cache[part] = (data, xml(data))
        return self._xml_cache[part][1]

    def linked(self, part, kind):
        key = rels_name(part)
        if key not in self.parts:
            return None
        return next((resolve(part, r.get("Target")) for r in self.root(key) if r.get("Type", "").endswith("/" + kind) and r.get("TargetMode") != "External"), None)

    def slides(self):
        rels = {r.get("Id"): r for r in self.relationships("ppt/presentation.xml")}
        ids = set()
        result = []
        for index, item in enumerate(xpath(self.presentation, "./p:sldIdLst/p:sldId"), 1):
            slide_id = item.get("id")
            if slide_id in ids or not slide_id or not re.fullmatch(r"[0-9]{1,10}", slide_id) or not 256 <= int(slide_id) < 2**31:
                raise AppError(422, "pptx_slide_id", "原生幻灯片标识无效或重复")
            ids.add(slide_id)
            rel = rels.get(item.get(f"{{{NS['r']}}}id"))
            if rel is None or not rel.get("Type", "").endswith("/slide"):
                raise AppError(422, "pptx_slide_id", "幻灯片关系无效")
            part = resolve("ppt/presentation.xml", rel.get("Target"))
            result.append((slide_id, index, part, xml(self.parts[part])))
        if not result or len(result) > 200:
            raise AppError(422, "pptx_slide_count", "模板须包含 1–200 张幻灯片")
        return result

    def bytes(self, prune=False):
        if prune:
            reachable, queue = {"[Content_Types].xml", "_rels/.rels"}, [""]
            while queue:
                owner = queue.pop()
                rel_name = "_rels/.rels" if owner == "" else rels_name(owner)
                if rel_name not in self.parts:
                    continue
                reachable.add(rel_name)
                for r in xml(self.parts[rel_name]):
                    if r.get("TargetMode") == "External":
                        continue
                    part = resolve(owner, r.get("Target"))
                    if part not in reachable:
                        reachable.add(part)
                        queue.append(part)
            self.parts = {k: v for k, v in self.parts.items() if k in reachable}
            types = xml(self.parts["[Content_Types].xml"])
            for node in list(types):
                if node.get("PartName") and node.get("PartName").lstrip("/") not in self.parts:
                    types.remove(node)
            self.parts["[Content_Types].xml"] = encoded(types)
        out = io.BytesIO()
        if len(self.parts) > 20000:
            raise AppError(422, "pptx_resource_count", "PPTX 包内资源数量超过处理上限", actualEntries=len(self.parts), limitEntries=20000)
        with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as archive:
            for name, data in self.parts.items():
                archive.writestr(name, data)
        return out.getvalue()


def objects(root):
    result = {}
    for shape in xpath(root, "./p:cSld/p:spTree//*[self::p:sp or self::p:pic or self::p:graphicFrame or self::p:grpSp or self::p:cxnSp]"):
        props = first(shape, "./*/p:cNvPr")
        if props is None:
            continue
        object_id = props.get("id")
        if not object_id or not re.fullmatch(r"[0-9]{1,10}", object_id) or object_id in result or int(object_id) >= 2**32:
            raise AppError(422, "pptx_object_id", "原生对象标识无效或重复")
        result[object_id] = shape
    return result


def placeholder(shape):
    ph = first(shape, "./*/p:nvPr/p:ph")
    return (ph.get("idx", "0"), ph.get("type", "obj")) if ph is not None else None
