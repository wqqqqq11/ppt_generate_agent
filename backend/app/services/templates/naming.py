"""Author-owned replacement boundaries; model output cannot override names."""

from app.core.errors import AppError
from app.services.templates.constants import page_role

PREFIXES = {"替换文字_": "text", "替换图片_": "image", "替换视频_": "video", "替换音频_": "audio", "固定_": "fixed"}


def object_declaration(obj, by_id=None):
    name = obj["name"]
    for prefix, kind in PREFIXES.items():
        if name.startswith(prefix) and name[len(prefix):].strip():
            return {"kind": kind, "hint": name[len(prefix):].strip(), "inherited": False}
    # Fixed groups may contain office-generated child names. Their complete
    # subtree stays native; a child never becomes writable by inference.
    for group_id in reversed(obj.get("groupIds", [])):
        parent = (by_id or {}).get(group_id, {})
        if parent.get("name", "").startswith("固定_") and parent["name"][3:].strip():
            return {"kind": "fixed", "hint": parent["name"][3:].strip(), "inherited": True}
    raise AppError(422, "template_object_name", "模板对象须命名为替换文字_<用途>、替换图片_<用途>、替换视频_<用途>、替换音频_<用途>或固定_<用途>", objectId=obj["id"], objectName=name)


def validate_named_slide(slide):
    by_id = {obj["id"]: obj for obj in slide["objects"]}
    names = set()
    declarations = {}
    for obj in slide["objects"]:
        try:
            declaration = object_declaration(obj, by_id)
            if len(obj["name"]) > 160 or obj["name"] != obj["name"].strip():
                raise AppError(422, "template_object_name", "对象名称不能超过 160 个字符或包含首尾空白", objectName=obj["name"])
            if not declaration["inherited"]:
                if obj["name"] in names:
                    raise AppError(422, "template_object_name_duplicate", "同一页的对象名称必须唯一", objectName=obj["name"])
                names.add(obj["name"])
            if declaration["kind"] != "fixed":
                if any(by_id[group]["name"].startswith("固定_") for group in obj.get("groupIds", [])):
                    raise AppError(422, "template_fixed_group", "固定组合内不能包含可替换对象", objectName=obj["name"])
                image_region = declaration["kind"] == "image" and obj.get("imageRegionSupported", False)
                supported = obj.get("mediaReplacementSupported", False) if declaration["kind"] in {"audio", "video"} else obj["dynamicSupported"]
                if not supported or obj["hidden"] or (declaration["kind"] != obj["kind"] and not image_region):
                    raise AppError(422, "template_named_operation", "命名的可替换对象类型或原生结构不支持安全填写", objectName=obj["name"], limitations=obj["limitations"])
            declarations[obj["id"]] = declaration
        except AppError as error:
            error.details.update(pageNumber=slide["pageNumber"], objectId=obj["id"])
            raise
    return declarations


def validate_named_template(scanned):
    page_role(1, len(scanned["slides"]))
    for slide in scanned["slides"]:
        validate_named_slide(slide)
