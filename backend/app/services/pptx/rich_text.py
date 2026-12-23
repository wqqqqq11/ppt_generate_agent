"""Preserve native run styles using explicit, lossless text assignments."""

import copy

from lxml import etree as ET

from app.core.errors import AppError
from app.services.pptx.package import NS, first, xpath


def paragraph_text(paragraph):
    return "".join("\n" if child.tag == f"{{{NS['a']}}}br" else "".join(xpath(child, ".//a:t/text()")) for child in paragraph if child.tag in {f"{{{NS['a']}}}r", f"{{{NS['a']}}}fld", f"{{{NS['a']}}}br"})


def uniform_runs(paragraph):
    signatures = set()
    for run in xpath(paragraph, "./a:r"):
        props = first(run, "./a:rPr")
        attributes = tuple(sorted((key, value) for key, value in props.attrib.items() if key not in {"dirty", "smtClean", "err"})) if props is not None else ()
        children = tuple(ET.tostring(child, method="c14n") for child in props) if props is not None else ()
        signatures.add((attributes, children))
    return len(signatures) <= 1


def rich_text_description(paragraphs, run_styles):
    if all(uniform_runs(paragraph) for paragraph in paragraphs):
        return []
    result = []
    for paragraph_index, paragraph in enumerate(paragraphs):
        runs = []
        for run_index, run in enumerate(xpath(paragraph, "./a:r")):
            props = first(run, "./a:rPr")
            attrs = props.attrib if props is not None else {}
            style = {key: value for key, value in run_styles[paragraph_index][run_index].items() if key in {"fontSizePt", "fontFamily", "eastAsianFont", "color", "lineHeightPt"}}
            # Unspecified flags inherit their paragraph/theme formatting. The
            # writer copies rPr itself, including flags not summarized here.
            style.update({key: attrs[key] for key in ("b", "i", "u", "strike", "baseline") if key in attrs})
            runs.append({"run": run_index, "exampleText": "".join(xpath(run, "./a:t/text()")), "style": style})
        result.append({"paragraph": paragraph_index, "exampleText": paragraph_text(paragraph), "runs": runs})
    return result


def validate_fragments(text, fragments, run_count):
    if not fragments or len(fragments) > 1000:
        raise AppError(422, "native_rich_text_structure", "每个格式段落须包含 1–1000 个文字片段")
    for fragment in fragments:
        if not 0 <= fragment.run < run_count:
            raise AppError(422, "native_rich_text_reference", "文字格式引用了不存在的原生片段", runIndex=fragment.run, availableRuns=run_count)
    if "".join(fragment.text for fragment in fragments) != text:
        raise AppError(422, "native_rich_text_mismatch", "格式片段拼接结果与确认正文不一致，拒绝截断、补写或丢弃文字")


def write_rich_paragraph(paragraph, text, fragments=None):
    """Return True when handled, leaving the ordinary uniform writer intact."""
    runs = xpath(paragraph, "./a:r")
    original = paragraph_text(paragraph)
    if fragments is None:
        if text == original:
            return True
        if not text:
            # Clear original content while retaining each native style. A hard
            # break carries no teaching content and can remain for blanking.
            for node in xpath(paragraph, "./a:r/a:t | ./a:fld/a:t"):
                node.text = ""
            return True
        if uniform_runs(paragraph):
            return False
        raise AppError(422, "native_rich_text_required", "混合格式文字需要按原生片段分配新内容，不能统一为首片段格式")
    validate_fragments(text, fragments, len(runs))
    replacements = []
    for fragment in fragments:
        for index, line in enumerate(fragment.text.split("\n")):
            if index:
                replacements.append(ET.Element(f"{{{NS['a']}}}br"))
            run = copy.deepcopy(runs[fragment.run])
            node = first(run, "./a:t")
            if node is None:
                node = ET.SubElement(run, f"{{{NS['a']}}}t")
            node.text = line
            node.set("{http://www.w3.org/XML/1998/namespace}space", "preserve")
            replacements.append(run)
    for child in list(paragraph):
        if child.tag in {f"{{{NS['a']}}}r", f"{{{NS['a']}}}br", f"{{{NS['a']}}}fld"}:
            paragraph.remove(child)
    end = first(paragraph, "./a:endParaRPr")
    position = list(paragraph).index(end) if end is not None else len(paragraph)
    for child in replacements:
        paragraph.insert(position, child)
        position += 1
    return True
