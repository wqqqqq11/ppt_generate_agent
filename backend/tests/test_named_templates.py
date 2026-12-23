import io
import zipfile
from copy import deepcopy
from types import SimpleNamespace

import pytest
from lxml import etree as ET

from app.core.errors import AppError
from app.schemas.generation import ClassroomDraftPage, InitialDisplayPlan, LearningActivity, LearningVisual, PageTeachingPlan
from app.schemas.native_template import NativeBindings
from app.schemas.template_recognition import RecognizedObject, RecognizedPage
from app.services.generation.regions import allocate, native_regions
from app.services.generation.sequence import ordered_native_sequence
from app.services.generation.filling import fill_native
from app.services.pptx.package import Package, first
from app.services.pptx.scan import scan
from app.services.templates.bindings import compile_bindings, compile_page
from app.services.templates.naming import validate_named_slide
from app.services.templates.validation import validate_bindings


def object_fact(object_id, name, *, kind="text", paragraphs=None, animations=None):
    paragraphs = (paragraphs if paragraphs is not None else ["Hello, friends!"]) if kind == "text" else []
    style = {
        "fontSizePt": 24, "lineHeightPt": 30, "paragraphAfterPt": 0,
        "marginsEmu": {side: 0 for side in ("lIns", "rIns", "tIns", "bIns")},
        "paragraphMarginsEmu": {side: 0 for side in ("marL", "marR", "indent")},
    }
    return {
        "id": str(object_id), "name": name, "sha256": "a" * 64, "kind": kind,
        "nativeType": "pic" if kind == "image" else "sp", "hidden": False,
        "groupIds": [], "grouped": False, "dynamicSupported": True, "limitations": [],
        "imageRegionSupported": False, "freezeAutoFit": False,
        "text": "\n".join(paragraphs), "paragraphs": paragraphs,
        "runCounts": [1] * len(paragraphs), "uniformRuns": [True] * len(paragraphs),
        "styles": [deepcopy(style) for _ in paragraphs], "description": "示例说明",
        "frame": {"x": 0, "y": 0, "w": 5486400, "h": 2743200, "rotation": 0},
        "animations": animations or [],
        "exampleImages": [{"part": "ppt/media/example.png", "relationshipId": "rIdImage", "sha256": "b" * 64}] if kind == "image" else [],
    }


def slide_fact(objects, number=1):
    return {"slideId": str(255 + number), "pageNumber": number, "objects": objects, "limitations": [], "transition": {"attributes": {}, "effects": ["fade"]}}


def recognized(objects, role="body", fields=None):
    return RecognizedPage(name="通用页面", role=role, reason="由示例内容判断页面用途", objects=[
        RecognizedObject(objectIndex=index, usage="fixed" if obj["name"].startswith("固定_") else "dynamic", sources=[] if obj["name"].startswith("固定_") else (fields[index] if fields else ["image"] if obj["kind"] == "image" else ["content"]), readingOrder=index)
        for index, obj in enumerate(objects)
    ])


def scan_fact(slides):
    return {"sourceSha256": "c" * 64, "widthEmu": 12192000, "heightEmu": 6858000, "slides": slides}


def test_names_are_authority_and_ambiguous_names_fail_with_location():
    obj = object_fact(1, "固定_品牌")
    choice = RecognizedPage(name="页面", role="ending", reason="结束", objects=[RecognizedObject(objectIndex=0, usage="dynamic", sources=["content"])])
    with pytest.raises(AppError) as conflict:
        compile_page(slide_fact([obj]), choice)
    assert conflict.value.code == "template_named_boundary"
    obj["name"] = "TextBox 1"
    with pytest.raises(AppError) as unmarked:
        validate_named_slide(slide_fact([obj], 3))
    assert unmarked.value.code == "template_object_name"
    assert unmarked.value.details["pageNumber"] == 3
    assert unmarked.value.details["objectId"] == "1"


def test_duplicate_names_wrong_types_and_hidden_replacements_are_rejected():
    first = object_fact(1, "替换文字_正文")
    second = object_fact(2, "替换文字_正文")
    with pytest.raises(AppError, match="唯一"):
        validate_named_slide(slide_fact([first, second]))
    second["name"] = "替换图片_主图"
    with pytest.raises(AppError) as mismatch:
        validate_named_slide(slide_fact([second]))
    assert mismatch.value.code == "template_named_operation"
    first["hidden"] = True
    with pytest.raises(AppError):
        validate_named_slide(slide_fact([first]))


def test_fixed_group_children_inherit_fixed_boundary():
    group = object_fact(1, "固定_插画组合", kind="fixed")
    child = object_fact(2, "Picture 1", kind="image")
    child.update(groupIds=["1"], grouped=True, dynamicSupported=False)
    declarations = validate_named_slide(slide_fact([group, child]))
    assert declarations["2"] == {"kind": "fixed", "hint": "插画组合", "inherited": True}
    child["name"] = "替换图片_主图"
    with pytest.raises(AppError) as conflict:
        validate_named_slide(slide_fact([group, child]))
    assert conflict.value.code == "template_fixed_group"


def test_bindings_keep_examples_background_transition_and_capacity_without_task_box():
    objects = [object_fact(1, "替换文字_正文", paragraphs=["Hello!", "My name is Amy."]), object_fact(2, "固定_页背景", kind="image")]
    slide = slide_fact(objects)
    page = compile_page(slide, recognized(objects))
    binding = NativeBindings(templateId="named", name="命名模板", sourceSha256="c" * 64, prototypes=[page])
    report = validate_bindings(binding, scan_fact([slide]))
    assert report["valid"], report
    assert binding.schemaVersion == "2.0.0"
    assert [source.field for slot in page.slots for source in slot.sources] == ["content"]
    assert page.slots[0].example.paragraphs == ["Hello!", "My name is Amy."]
    assert page.slots[0].semanticHint == "正文"
    assert page.slots[0].textCapacity["lines"] > 0
    assert page.objects[0].example.images[0].part == "ppt/media/example.png"
    assert page.objects[0].action == "keep"
    assert page.transition["effects"] == ["fade"]
    regions = native_regions(page, scan_fact([slide]))
    assert regions[page.slots[0].id]["example"]["text"] == "Hello!\nMy name is Amy."
    values = {"heading": ["仅供大纲的标题"], "task": [], "content": ["Hello!", "My name is Ann."], "support": [], "answer": [], "image": [], "imageLabel": []}
    assert allocate(page, slide, values, 0)[page.slots[0].id] == values["content"]
    values["task"] = ["未被绑定的任务不能丢弃"]
    with pytest.raises(AppError) as uncovered:
        allocate(page, slide, values, 0)
    assert uncovered.value.code == "native_binding_failed"


def test_multiple_regions_reserve_sample_paragraph_ranges():
    objects = [object_fact(1, "替换文字_左栏", paragraphs=["First", "Second"]), object_fact(2, "替换文字_右栏", paragraphs=["Third", "Fourth"])]
    page = compile_page(slide_fact(objects), recognized(objects))
    assert (page.slots[0].sources[0].start, page.slots[0].sources[0].stop) == (0, 2)
    assert (page.slots[1].sources[0].start, page.slots[1].sources[0].stop) == (2, None)


def test_fixed_ending_is_valid_and_dynamic_page_cannot_be_downgraded():
    fixed = [object_fact(1, "固定_结束背景", kind="image")]
    ending = compile_page(slide_fact(fixed), recognized(fixed, "ending"))
    assert ending.enabled and not ending.slots and len(ending.objects) == 1
    assert ending.activities == ["summary"]
    dynamic = [object_fact(1, "替换文字_正文")]
    with pytest.raises(AppError) as invalid:
        compile_page(slide_fact(dynamic), recognized(dynamic, "reference"))
    assert invalid.value.code == "template_role_conflict"


def test_fixed_picture_prompt_is_never_promoted_to_image_slot():
    obj = object_fact(1, "固定_提示", paragraphs=["请插入图片"])
    obj["imagePrompt"] = True
    page = compile_page(slide_fact([obj]), recognized([obj], "ending"))
    assert not page.slots and page.objects[0].action == "keep"


def test_later_caption_entrance_is_not_automatically_an_answer():
    def entrance(step):
        return {"scope": "object", "presetClass": "entr", "click": True, "clickStep": step, "interactive": False}
    objects = [object_fact(1, "替换图片_图片1", kind="image", animations=[entrance(1)]), object_fact(2, "替换文字_图片说明1", paragraphs=["ear"], animations=[entrance(2)])]
    choices = recognized(objects, fields=[["image"], ["imageLabel"]])
    choices.objects[0].labelObjectIndex = 1
    direct = compile_page(slide_fact(objects), choices)
    assert direct.slots[1].presentation == "native-entrance"
    choices.objects[1].revealLabel = True
    revealed = compile_page(slide_fact(objects), choices)
    assert revealed.slots[1].presentation == "answer-reveal"


def test_more_than_three_images_and_two_answers_use_native_capacity():
    visuals = [LearningVisual(subject=f"主体 {index}") for index in range(4)]
    plan = PageTeachingPlan(mainTask="观察并选择", taskType="check", firstDisplay=InitialDisplayPlan(prompt="", content=["Choose."]), answerReveal=True, answerPlan=["First", "Second", "Third"], materials=visuals)
    activity = LearningActivity(kind="check", prompt="", content=["Choose."], answer=plan.answerPlan, materials=visuals)
    assert len(activity.materials) == 4 and len(activity.answer) == 3
    objects = [object_fact(index + 1, f"替换图片_图片{index + 1}", kind="image") for index in range(4)]
    page = compile_page(slide_fact(objects), recognized(objects))
    assert len(page.slots) == 4
    assert all(slot.maxItems == 1 for slot in page.slots)
    assert all(slot.imageAspectRatio == 2 for slot in page.slots)


@pytest.mark.parametrize("page_count", [4, 8, 20])
def test_directory_occurs_once_and_only_body_pages_cycle(page_count):
    roles = ["cover", "contents", "body", "body", "ending"]
    slides, recognitions = [], []
    for number, role in enumerate(roles, 1):
        objs = [object_fact(1, "替换文字_正文")]
        slides.append(slide_fact(objs, number))
        recognitions.append(recognized(objs, role).model_dump())
    scanned = scan_fact(slides)
    binding = compile_bindings("named", "命名模板", scanned, recognitions)
    sequence, _ = ordered_native_sequence(binding, scanned, page_count, False)
    by_id = {page.id: page for page in binding.prototypes}
    selected_roles = [by_id[page.templatePageId].role for page in sequence]
    assert len(sequence) == page_count
    assert selected_roles[0] == "cover" and selected_roles[-1] == "ending"
    assert selected_roles.count("contents") == 1
    assert all(role == "body" for role in selected_roles[2:-1])
    assert sequence[1].cycle == 0


def test_binding_tampering_with_example_or_fixed_boundary_is_detected():
    objs = [object_fact(1, "替换文字_正文"), object_fact(2, "固定_背景", kind="image")]
    slide = slide_fact(objs)
    page = compile_page(slide, recognized(objs))
    binding = NativeBindings(templateId="named", name="模板", sourceSha256="c" * 64, prototypes=[page])
    page.slots[0].example.text = "被修改的示例"
    assert any(issue["code"] == "object_metadata" for issue in validate_bindings(binding, scan_fact([slide]))["issues"])
    page.objects[0].action = "clear"
    assert any(issue["code"] == "fixed_action" for issue in validate_bindings(binding, scan_fact([slide]))["issues"])


@pytest.mark.parametrize("notes_policy", [None, "clear", "keep"])
def test_native_scan_and_fill_preserve_named_background_and_transition(environment, notes_policy):
    _, settings = environment
    p = "http://schemas.openxmlformats.org/presentationml/2006/main"
    a = "http://schemas.openxmlformats.org/drawingml/2006/main"
    r = "http://schemas.openxmlformats.org/officeDocument/2006/relationships"
    rel = "http://schemas.openxmlformats.org/package/2006/relationships"
    parts = {
        "[Content_Types].xml": '<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types"><Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/><Default Extension="xml" ContentType="application/xml"/><Default Extension="png" ContentType="image/png"/><Override PartName="/ppt/presentation.xml" ContentType="application/vnd.openxmlformats-officedocument.presentationml.presentation.main+xml"/><Override PartName="/ppt/slides/slide1.xml" ContentType="application/vnd.openxmlformats-officedocument.presentationml.slide+xml"/></Types>',
        "_rels/.rels": f'<Relationships xmlns="{rel}"><Relationship Id="rIdOffice" Type="{r}/officeDocument" Target="ppt/presentation.xml"/></Relationships>',
        "ppt/presentation.xml": f'<p:presentation xmlns:p="{p}" xmlns:r="{r}"><p:sldIdLst><p:sldId id="256" r:id="rIdSlide"/></p:sldIdLst><p:sldSz cx="12192000" cy="6858000"/></p:presentation>',
        "ppt/_rels/presentation.xml.rels": f'<Relationships xmlns="{rel}"><Relationship Id="rIdSlide" Type="{r}/slide" Target="slides/slide1.xml"/></Relationships>',
        "ppt/slides/slide1.xml": f'<p:sld xmlns:p="{p}" xmlns:a="{a}" xmlns:r="{r}"><p:cSld><p:spTree><p:nvGrpSpPr><p:cNvPr id="1" name=""/><p:cNvGrpSpPr/><p:nvPr/></p:nvGrpSpPr><p:grpSpPr/><p:pic><p:nvPicPr><p:cNvPr id="2" name="固定_页背景" descr="校园背景插画"/><p:cNvPicPr/><p:nvPr/></p:nvPicPr><p:blipFill><a:blip r:embed="rIdImage"/><a:stretch><a:fillRect/></a:stretch></p:blipFill><p:spPr><a:xfrm><a:off x="0" y="0"/><a:ext cx="12192000" cy="6858000"/></a:xfrm><a:prstGeom prst="rect"><a:avLst/></a:prstGeom></p:spPr></p:pic></p:spTree></p:cSld><p:transition spd="med"><p:fade/></p:transition></p:sld>',
        "ppt/slides/_rels/slide1.xml.rels": f'<Relationships xmlns="{rel}"><Relationship Id="rIdImage" Type="{r}/image" Target="../media/background.png"/></Relationships>',
        "ppt/media/background.png": b"fixed embedded image bytes",
    }
    if notes_policy is not None:
        parts["ppt/_rels/presentation.xml.rels"] = parts["ppt/_rels/presentation.xml.rels"].replace("</Relationships>", f'<Relationship Id="rIdExtraNotes" Type="{r}/notesSlide" Target="notesSlides/notesSlide1.xml"/></Relationships>')
        parts["ppt/slides/_rels/slide1.xml.rels"] = parts["ppt/slides/_rels/slide1.xml.rels"].replace("</Relationships>", f'<Relationship Id="rIdNotes" Type="{r}/notesSlide" Target="../notesSlides/notesSlide1.xml"/></Relationships>')
        parts["ppt/notesSlides/notesSlide1.xml"] = f'<p:notes xmlns:p="{p}" xmlns:a="{a}"><p:cSld><p:spTree/></p:cSld></p:notes>'
        parts["ppt/notesSlides/_rels/notesSlide1.xml.rels"] = f'<Relationships xmlns="{rel}"><Relationship Id="rIdSlide" Type="{r}/slide" Target="../slides/slide1.xml"/></Relationships>'
        parts["[Content_Types].xml"] = parts["[Content_Types].xml"].replace("</Types>", '<Override PartName="/ppt/notesSlides/notesSlide1.xml" ContentType="application/vnd.openxmlformats-officedocument.presentationml.notesSlide+xml"/></Types>')
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as archive:
        for name, payload in parts.items():
            archive.writestr(name, payload)
    original = buffer.getvalue()
    scanned = scan(original, settings)
    background = scanned["slides"][0]["objects"][0]
    assert background["name"] == "固定_页背景"
    assert background["exampleImages"][0]["part"] == "ppt/media/background.png"
    prototype = compile_page(scanned["slides"][0], recognized([background], "ending"))
    if notes_policy is not None:
        prototype.notes = notes_policy
    bindings = NativeBindings(templateId="native", name="原生背景", sourceSha256=scanned["sourceSha256"], prototypes=[prototype])
    page = ClassroomDraftPage(heading="结束", activity=LearningActivity(kind="summary", prompt=""))
    blueprint = SimpleNamespace(prototype=prototype, pageId="p1", pageIndex=0, materials=[], teaching=SimpleNamespace(firstDisplay=SimpleNamespace(content=[]), answerPlan=[]))
    payload, preservation, _, _ = fill_native(original, bindings, scanned, SimpleNamespace(pages=[page]), [blueprint], None, settings)
    generated = Package(payload, settings)
    original_package = Package(original, settings)
    _, _, generated_part, result_root = generated.slides()[0]
    _, _, _, original_root = original_package.slides()[0]
    assert ET.tostring(first(result_root, "./p:transition")) == ET.tostring(first(original_root, "./p:transition"))
    assert generated.parts["ppt/media/background.png"] == parts["ppt/media/background.png"]
    assert preservation["unchangedObjectSha256"]
    assert "ppt/slides/slide1.xml" not in generated.parts
    assert "ppt/notesSlides/notesSlide1.xml" not in generated.parts
    assert not any(rel.get("Type", "").endswith("/notesSlide") for rel in generated.relationships("ppt/presentation.xml"))
    notes = generated.linked(generated_part, "notesSlide")
    if notes_policy == "keep":
        assert notes is not None
        assert generated.parts[notes] == parts["ppt/notesSlides/notesSlide1.xml"]
        assert generated.linked(notes, "slide") == generated_part
    else:
        assert notes is None
