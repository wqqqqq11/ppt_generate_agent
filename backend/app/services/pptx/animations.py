"""Inspect original object, paragraph and character animation targets."""

from lxml import etree as ET

from app.core.identifiers import digest
from app.services.pptx.package import NS, first, xpath


def animations(root, object_id):
    result = []
    for target in xpath(root, ".//p:timing//p:spTgt"):
        if target.get("spid") != object_id:
            continue
        paragraph = first(target, "./p:txEl/p:pRg")
        chars = first(target, "./p:txEl/p:charRg")
        ancestors = list(target.iterancestors())
        main = next((node for node in ancestors if node.tag == f"{{{NS['p']}}}cTn" and node.get("nodeType") == "mainSeq"), None)
        child_list = first(main, "./p:childTnLst") if main is not None else None
        click_step = next((index for index, node in enumerate(child_list, 1) if node in ancestors), None) if child_list is not None else None
        effect = next((n for parent in ancestors for n in xpath(parent, "./p:cTn[@presetClass]") if n.get("presetClass")), None)
        nodes = [n for parent in ancestors for n in xpath(parent, "./p:cTn")]
        result.append({"scope": "paragraph" if paragraph is not None else "characters" if chars is not None else "object", "range": dict((paragraph if paragraph is not None else chars).attrib) if paragraph is not None or chars is not None else None, "presetClass": effect.get("presetClass") if effect is not None else None, "click": any(n.get("nodeType") == "clickEffect" for n in nodes), "clickStep": click_step, "interactive": any(n.get("nodeType") == "interactiveSeq" for n in nodes), "sha256": digest(ET.tostring(target, method="c14n"))})
    for build in xpath(root, ".//p:timing/p:bldLst/p:bldP"):
        if build.get("spid") == object_id and build.get("build", "whole") in {"p", "cust"}:
            result.append({"scope": "paragraph", "range": dict(build.attrib), "presetClass": "paragraph-build", "click": False, "interactive": False, "sha256": digest(ET.tostring(build, method="c14n"))})
    return result
