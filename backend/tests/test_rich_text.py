from copy import deepcopy

import pytest
from lxml import etree as ET

from app.core.errors import AppError
from app.schemas.generation import InitialDisplayPlan, PageTeachingPlan
from app.schemas.native_planning import NativePageTeaching, NativeRegionRepair, NativeRegionValues
from app.schemas.native_template import NativeBindings, NativePrototype, NativeSlot, NativeSource, NativeTarget
from app.schemas.rich_text import NativeTextFormatting
from app.schemas.template_recognition import RecognizedObject, RecognizedPage
from app.services.generation.planning import _apply_region_repair
from app.services.generation.regions import validate_text_formatting
from app.services.pptx.capacity import capacity
from app.services.pptx.mutations import replace_text
from app.services.pptx.package import NS, first, xpath
from app.services.pptx.rich_text import paragraph_text, rich_text_description
from app.services.templates.bindings import compile_page
from app.services.templates.validation import validate_bindings


def text_shape():
    return ET.fromstring(f'''<p:sp xmlns:p="{NS['p']}" xmlns:a="{NS['a']}">
      <p:nvSpPr><p:cNvPr id="9" name="替换文字_活动1"/><p:cNvSpPr/><p:nvPr/></p:nvSpPr>
      <p:spPr><a:xfrm><a:off x="0" y="0"/><a:ext cx="5486400" cy="2743200"/></a:xfrm></p:spPr>
      <p:txBody><a:bodyPr/><a:lstStyle/><a:p>
        <a:pPr algn="l"><a:lnSpc><a:spcPct val="125000"/></a:lnSpc></a:pPr>
        <a:r><a:rPr sz="1900" b="1"><a:solidFill><a:srgbClr val="1E4B78"/></a:solidFill><a:latin typeface="Arial"/></a:rPr><a:t xml:space="preserve">Look: </a:t></a:r>
        <a:r><a:rPr sz="1900" b="0"><a:solidFill><a:srgbClr val="2D3748"/></a:solidFill><a:latin typeface="Arial"/></a:rPr><a:t>Who can you see?</a:t></a:r>
        <a:endParaRPr lang="en-US"/>
      </a:p></p:txBody>
    </p:sp>''')


def text_slot():
    return NativeSlot(id="slot_9", name="替换文字_活动1", purpose="教学正文", target=NativeTarget(objectId="9", objectSha256="a" * 64), kind="text", sources=[NativeSource(field="content", start=0, stop=1)], maxItems=1)


def formatting(first_text="Read: ", body="Work with a friend.", slot_id="slot_9"):
    return NativeTextFormatting(slotId=slot_id, paragraphs=[[{"run": 0, "text": first_text}, {"run": 1, "text": body}]])


def object_fact():
    style = {"fontSizePt": 19.0, "lineHeightPt": 23.75, "paragraphAfterPt": 0, "fontFamily": "Arial", "eastAsianFont": "Arial", "color": "#1E4B78", "marginsEmu": {key: 0 for key in ("lIns", "rIns", "tIns", "bIns")}, "paragraphMarginsEmu": {key: 0 for key in ("marL", "marR", "indent")}}
    body_style = {**deepcopy(style), "color": "#2D3748"}
    paragraph = first(text_shape(), "./p:txBody/a:p")
    run_styles = [[style, body_style]]
    return {"id": "9", "name": "替换文字_活动1", "sha256": "a" * 64, "kind": "text", "nativeType": "sp", "dynamicSupported": True, "hidden": False, "groupIds": [], "grouped": False, "limitations": [], "freezeAutoFit": False, "text": paragraph_text(paragraph), "paragraphs": [paragraph_text(paragraph)], "styles": [style], "runStyles": run_styles, "runCounts": [2], "runTexts": [["Look: ", "Who can you see?"]], "uniformRuns": [False], "richText": rich_text_description([paragraph], run_styles), "frame": {"x": 0, "y": 0, "w": 5486400, "h": 2743200, "rotation": 0}, "animations": []}


def test_write_keeps_each_native_style_geometry_identity_and_animation():
    shape = text_shape()
    root = ET.Element(f"{{{NS['p']}}}sld", nsmap={"p": NS["p"], "a": NS["a"]})
    root.append(shape)
    timing = ET.SubElement(root, f"{{{NS['p']}}}timing")
    ET.SubElement(timing, f"{{{NS['p']}}}spTgt", spid="9")
    paragraph = first(shape, "./p:txBody/a:p")
    before_styles = [ET.tostring(node, method="c14n") for node in xpath(paragraph, "./a:r/a:rPr")]
    before_properties = ET.tostring(first(paragraph, "./a:pPr"), method="c14n")
    before_geometry = ET.tostring(first(shape, "./p:spPr"), method="c14n")
    before_timing = ET.tostring(timing, method="c14n")
    replace_text(shape, text_slot(), ["Read: Work with a friend."], formatting=formatting())
    assert paragraph_text(paragraph) == "Read: Work with a friend."
    assert [ET.tostring(node, method="c14n") for node in xpath(paragraph, "./a:r/a:rPr")] == before_styles
    assert ET.tostring(first(paragraph, "./a:pPr"), method="c14n") == before_properties
    assert ET.tostring(first(shape, "./p:spPr"), method="c14n") == before_geometry
    assert first(shape, "./p:nvSpPr/p:cNvPr").get("id") == "9"
    assert ET.tostring(timing, method="c14n") == before_timing


@pytest.mark.parametrize("case", ["missing", "unknown-style", "lost-space"])
def test_ambiguous_or_lossy_assignment_does_not_flatten_mixed_runs(case):
    shape = text_shape()
    paragraph = first(shape, "./p:txBody/a:p")
    before = ET.tostring(paragraph, method="c14n")
    spec = None if case == "missing" else formatting()
    if case == "unknown-style":
        spec.paragraphs[0][1].run = 2
    elif case == "lost-space":
        spec.paragraphs[0][0].text = "Read:"
    with pytest.raises(AppError) as caught:
        replace_text(shape, text_slot(), ["Read: Work with a friend."], formatting=spec)
    expected = {"missing": "native_rich_text_required", "unknown-style": "native_rich_text_reference", "lost-space": "native_rich_text_mismatch"}
    assert caught.value.code == expected[case]
    assert ET.tostring(paragraph, method="c14n") == before


def test_example_roundtrip_preserves_existing_runs_and_clear_removes_all_content():
    shape = text_shape()
    paragraph = first(shape, "./p:txBody/a:p")
    before = ET.tostring(paragraph, method="c14n")
    replace_text(shape, text_slot(), ["Look: Who can you see?"])
    assert ET.tostring(paragraph, method="c14n") == before
    styles = [ET.tostring(node, method="c14n") for node in xpath(paragraph, "./a:r/a:rPr")]
    replace_text(shape, text_slot(), [])
    assert paragraph_text(paragraph) == ""
    assert [ET.tostring(node, method="c14n") for node in xpath(paragraph, "./a:r/a:rPr")] == styles


def test_unicode_whitespace_and_hard_breaks_are_lossless():
    shape = text_shape()
    text = "观察： 看图 👋\n  找到朋友。"
    spec = formatting("观察： ", "看图 👋\n  找到朋友。")
    replace_text(shape, text_slot(), [text], formatting=spec)
    paragraph = first(shape, "./p:txBody/a:p")
    assert paragraph_text(paragraph) == text
    assert len(xpath(paragraph, "./a:br")) == 1
    assert [node.get("val") for node in xpath(paragraph, "./a:r/a:rPr/a:solidFill/a:srgbClr")] == ["1E4B78", "2D3748", "2D3748"]


def test_uniform_empty_paragraph_inside_rich_shape_can_inherit_paragraph_defaults():
    shape = text_shape()
    body = first(shape, "./p:txBody")
    paragraph = ET.SubElement(body, f"{{{NS['a']}}}p")
    props = ET.SubElement(paragraph, f"{{{NS['a']}}}pPr")
    ET.SubElement(props, f"{{{NS['a']}}}defRPr", sz="1900")
    slot = text_slot()
    slot.maxItems = 2
    spec = formatting()
    spec.paragraphs.append(None)
    replace_text(shape, slot, ["Read: Work with a friend.", "Take turns."], formatting=spec)
    assert [paragraph_text(item) for item in xpath(body, "./a:p")] == ["Read: Work with a friend.", "Take turns."]
    assert first(paragraph, "./a:pPr/a:defRPr").get("sz") == "1900"


def test_rich_template_is_bindable_and_capacity_carries_native_style_palette():
    obj = object_fact()
    slide = {"slideId": "257", "pageNumber": 2, "objects": [obj], "transition": {}, "limitations": []}
    recognition = RecognizedPage(name="观察活动", role="body", reason="正文", objects=[RecognizedObject(objectIndex=0, usage="dynamic", sources=["content"])])
    prototype = compile_page(slide, recognition)
    assert not prototype.slots[0].allowParagraphChange
    assert prototype.slots[0].textCapacity["richText"][0]["runs"][0]["style"]["b"] == "1"
    bindings = NativeBindings(templateId="rich", name="混合格式模板", sourceSha256="b" * 64, prototypes=[prototype])
    report = validate_bindings(bindings, {"sourceSha256": "b" * 64, "slides": [slide]})
    assert report["valid"], report["issues"]
    obj["animations"] = [{"scope": "characters", "presetClass": "entr", "click": True, "clickStep": 1, "interactive": False}]
    assert any(item["code"] == "character_animation" for item in validate_bindings(bindings, {"sourceSha256": "b" * 64, "slides": [slide]})["issues"])


def test_capacity_uses_largest_run_size_instead_of_only_prefix_size():
    obj = object_fact()
    obj["runStyles"][0][1].update(fontSizePt=34, lineHeightPt=42.5)
    cap = capacity(obj, text_slot())
    assert cap["fontSizePt"] == 34 and cap["lineHeightPt"] == 42.5


def test_formatter_preflight_identifies_page_object_and_invalid_run():
    obj = object_fact()
    prototype = NativePrototype(id="prototype_257", name="活动", slideId="257", pageNumber=2, enabled=True, activities=["observe"], slots=[text_slot()])
    slide = {"objects": [obj]}
    allocations = {"slot_9": ["Read: Work with a friend."]}
    with pytest.raises(AppError) as missing:
        validate_text_formatting(prototype, slide, allocations, [], 0)
    assert missing.value.details["pageNumber"] == 2
    assert missing.value.details["objectName"] == "替换文字_活动1"
    spec = formatting()
    spec.paragraphs[0][1].run = 2
    with pytest.raises(AppError) as invalid:
        validate_text_formatting(prototype, slide, allocations, [spec], 0)
    assert invalid.value.details["runIndex"] == 2
    assert invalid.value.details["paragraphIndex"] == 0
    assert validate_text_formatting(prototype, slide, allocations, [formatting()], 0)["slot_9"].slotId == "slot_9"


def test_local_repair_changes_only_target_formatting_and_source_slice():
    first_slot = text_slot()
    second_slot = text_slot().model_copy(deep=True)
    second_slot.id = "slot_10"
    second_slot.target.objectId = "10"
    second_slot.sources = [NativeSource(field="content", start=1, stop=2)]
    prototype = NativePrototype(id="prototype_257", name="活动", slideId="257", pageNumber=2, slots=[first_slot, second_slot])
    previous = NativePageTeaching(pageId="p1", title="Meet friends", teaching=PageTeachingPlan(mainTask="交流", taskType="practice", firstDisplay=InitialDisplayPlan(prompt="", content=["Look: Who can you see?", "Think: Are they happy?"]), answerReveal=False), textFormatting=[formatting("Look: ", "Who can you see?"), formatting("Think: ", "Are they happy?", "slot_10")])
    repair = NativeRegionRepair(pageId="p1", regionId="slot_9", changes=[NativeRegionValues(field="content", texts=["Read: Work with a friend."])], textFormatting=formatting())
    changed = _apply_region_repair(previous, repair, prototype, "slot_9")
    assert changed.teaching.firstDisplay.content[1] == previous.teaching.firstDisplay.content[1]
    assert next(item for item in changed.textFormatting if item.slotId == "slot_10") == previous.textFormatting[1]
    wrong_region = repair.model_copy(deep=True)
    assert wrong_region.textFormatting is not None
    wrong_region.textFormatting.slotId = "slot_10"
    with pytest.raises(AppError):
        _apply_region_repair(previous, wrong_region, prototype, "slot_9")
