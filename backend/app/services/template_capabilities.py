"""Executable template capability gate. Schema acceptance never implies renderer support."""

from typing import NoReturn

from app.core.errors import AppError
from app.schemas.presentation import PresentationEffect
from app.schemas.template import BindingSource


def unsupported(path, message) -> NoReturn:
    raise AppError(503, "template_capability_unsupported", message, path=path)


def compile_effect(identifier, spec):
    key = (spec["filter"], spec["motion"])
    registry = {
        ("fade", "float-up"): ("42", "0", ["opacity", "translateY"]),
        ("circle(in)", "none"): ("6", "16", ["clipCircle"]),
        ("randombar(horizontal)", "none"): ("14", "10", ["randomBars"]),
        ("fade", "zoom"): ("53", "16", ["opacity", "scale"]),
        ("fade", "none"): ("10", "0", ["opacity"]),
    }
    path = f"animations.entrances.{identifier}"
    entry = registry.get(key)
    if not entry or (spec["presetID"], spec["presetSubtype"]) != entry[:2]:
        unsupported(path, "入场效果与当前支持的原生动画描述不匹配")
    if spec["motion"] == "float-up" and not spec["motionFraction"]:
        unsupported(path + ".motionFraction", "浮入动画需要明确的移动距离")
    if spec["motion"] != "float-up" and spec["motionFraction"]:
        unsupported(path + ".motionFraction", "该效果不支持移动距离")
    expected_web = "instant" if "randomBars" in entry[2] else "css"
    if spec["webPlayback"] == "instant" and spec["delayMs"]:
        unsupported(path + ".delayMs", "网页即时呈现不支持延迟，请明确选择已支持的执行方式")
    if spec["webPlayback"] != expected_web:
        unsupported(path + ".webPlayback", "网页执行方式与效果能力不一致")
    return PresentationEffect.model_validate(
        {
            "id": identifier,
            "actions": [
                {
                    "property": prop,
                    "fromValue": spec["motionFraction"] if prop == "translateY" else 0,
                    "toValue": 0 if prop == "translateY" else 1,
                }
                for prop in entry[2]
            ],
            "durationMs": spec["durationMs"],
            "delayMs": spec["delayMs"],
            "nativeFilter": spec["filter"],
            "presetID": spec["presetID"],
            "presetSubtype": spec["presetSubtype"],
            "webPlayback": spec["webPlayback"],
            "webFidelity": "approximate" if spec["filter"] != "fade" else "exact",
        }
    ).model_dump(mode="json")


def _visual(spec, path, font):
    if spec.get("fontFamily", font) != "Noto Sans SC":
        unsupported(path + ".fontFamily", "当前网页与导出仅打包 Noto Sans SC 字体")
    padding = spec.get("padding") or {}
    frame = spec.get("frame")
    if frame and (
        padding.get("left", 0) + padding.get("right", 0) >= frame["w"]
        or padding.get("top", 0) + padding.get("bottom", 0) >= frame["h"]
    ):
        unsupported(path + ".padding", "内边距不能耗尽整个对象区域")
    # These protocol fields are deliberately gated until both output engines implement them.
    for field, identity in [("rotationDeg", 0), ("opacity", 1), ("flipH", False), ("flipV", False)]:
        if spec.get(field, identity) != identity:
            unsupported(path + "." + field, "当前排版与导出尚不支持此对象变换")


def validate_capabilities(catalog):
    if catalog["fontFamily"] != "Noto Sans SC":
        unsupported("theme.fontFamily", "当前网页与导出仅打包 Noto Sans SC 字体")
    layouts, bindings = catalog["layouts"], catalog["bindings"]
    if layouts.keys() != bindings.keys():
        unsupported("bindings.layouts", "每个版式必须有独立的语义绑定，不能遗漏或引用不存在的版式")
    effects = {
        key: compile_effect(key, spec) for key, spec in catalog["animations"]["entrances"].items()
    }
    catalog["entranceEffects"] = effects
    report = []
    for key, slots in layouts.items():
        for slot_id, spec in slots.items():
            _visual(spec, f"layouts.{key}.slots.{slot_id}", catalog["fontFamily"])
        decorations = catalog["decorations"][key]
        for spec in decorations:
            _visual(spec, f"layouts.{key}.decorations.{spec['id']}", catalog["fontFamily"])
        bound = bindings[key]["slots"]
        if bound.keys() - slots.keys():
            unsupported(f"bindings.layouts.{key}.slots", "绑定引用了版式中不存在的槽位")
        covered = set()
        for slot_id, binding in bound.items():
            for source in binding["sources"]:
                reference = BindingSource.model_validate(source)
                stop = 33 if reference.stop is None else reference.stop
                for index in range(reference.start, stop):
                    token = (reference.field, index)
                    if token in covered:
                        unsupported(
                            f"bindings.layouts.{key}.slots.{slot_id}",
                            "同一教学内容不能重复分配给多个槽位",
                        )
                    covered.add(token)
        targets = set()
        for entrance in catalog["layoutEntrances"][key]:
            path = f"layouts.{key}.entrances.{entrance['target']}"
            kind, identifier = entrance["target"].split(":")
            if entrance["target"] in targets:
                unsupported(path, "同一对象只允许一个入场效果")
            targets.add(entrance["target"])
            if identifier not in (slots if kind == "slot" else {d["id"] for d in decorations}):
                unsupported(path, "动画引用了不存在的对象")
            if entrance["effect"] not in effects:
                unsupported(path, "动画引用了不存在的效果")
        report.append(
            {
                "layoutId": key,
                "boundSlots": len(bound),
                "unboundSlots": sorted(slots.keys() - bound.keys()),
                "entrances": len(targets),
            }
        )
    for key, spec in catalog["compactStyles"].items():
        _visual(spec, f"styles.compactStyles.{key}", catalog["fontFamily"])
    _visual(catalog["freeElementStyle"], "styles.freeElementStyle", catalog["fontFamily"])
    return {
        "status": "supported",
        "layouts": report,
        "effects": [
            {"id": key, "web": value["webFidelity"], "pptx": "native"}
            for key, value in effects.items()
        ],
        "answerRevealPptx": "expanded-slides",
        "limits": [
            "1280×720",
            "Noto Sans SC",
            "click entrances",
            "no rotation/opacity/flip transforms",
        ],
    }


def validate_visual_override(visual, element_type):
    spec = visual.model_dump(exclude_none=True)
    try:
        _visual(spec, "visualOverride", "Noto Sans SC")
        if element_type != "text" and spec:
            unsupported("visualOverride", "当前非文字对象不支持文字样式覆盖")
    except AppError as error:
        raise AppError(422, "visual_unsupported", error.message, **error.details) from error
