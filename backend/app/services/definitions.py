"""Resolve one complete template package; never merge unrelated templates."""

import hashlib
import io
import json
import logging
import re
from pathlib import Path, PurePosixPath

from PIL import Image
from pydantic import BaseModel, ValidationError

from app.core.errors import AppError
from app.core.settings import APP_ROOT
from app.schemas.document import Doc
from app.schemas.template import (
    ResolvedSlot,
    TemplateAnimations,
    TemplateAsset,
    TemplateBindings,
    TemplateCatalog,
    TemplateLayouts,
    TemplateManifest,
    TemplateRegistry,
    TemplateStyles,
    TemplateTheme,
    TemplateTone,
)

logger = logging.getLogger("ppt_agent.templates")
DEFINITIONS_ROOT = APP_ROOT / "definitions"


def _safe_path(root: Path, relative: str) -> Path:
    parts = PurePosixPath(relative).parts
    if (
        not parts
        or PurePosixPath(relative).is_absolute()
        or any(not re.fullmatch(r"[A-Za-z0-9_.-]+", part) or part in {".", ".."} for part in parts)
    ):
        raise ValueError("模板文件必须使用包内安全相对路径")
    current = root
    for part in parts:
        current /= part
        if current.is_symlink() or current.is_junction():
            raise ValueError("模板文件不允许使用链接路径")
    if not current.resolve().is_relative_to(root.resolve()):
        raise ValueError("模板文件超出模板包目录")
    return current


def _unique_object(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError(f"重复的配置字段：{key}")
        result[key] = value
    return result


def _read[T: BaseModel](root: Path, name: str, contract: type[T]) -> T:
    path = _safe_path(root, name)
    if path.stat().st_size > 1_000_000:
        raise ValueError(f"模板配置文件过大：{name}")
    try:
        return contract.model_validate(
            json.loads(path.read_text("utf-8-sig"), object_pairs_hook=_unique_object)
        )
    except ValidationError as error:
        raise AppError(
            503,
            "template_invalid",
            "模板配置未通过校验",
            file=name,
            issues=error.errors(include_input=False, include_context=False, include_url=False),
        ) from error


def resolve_tokens(value, theme):
    if isinstance(value, dict):
        return {key: resolve_tokens(item, theme) for key, item in value.items()}
    if isinstance(value, list):
        return [resolve_tokens(item, theme) for item in value]
    if isinstance(value, str) and re.fullmatch(r"\{[\w.-]+\}", value):
        result = theme
        for part in value[1:-1].split("."):
            result = result[part]
        return result
    return value


def expand_styles(styles):
    result = {}
    for name, rules in styles.items():
        parent = rules.get("extends")
        if parent and (parent not in styles or styles[parent].get("extends")):
            raise ValueError("样式继承只允许包内一层，且必须引用已有样式")
        result[name] = {
            **({k: v for k, v in styles[parent].items() if k != "extends"} if parent else {}),
            **{k: v for k, v in rules.items() if k != "extends"},
        }
    return result


def _check_frame(frame):
    if frame["x"] + frame["w"] > 1280 or frame["y"] + frame["h"] > 720:
        raise ValueError("模板区域超出 1280×720 画布")


def _asset_bytes(root: Path, asset: TemplateAsset) -> bytes:
    path = _safe_path(root, asset.path)
    if path.stat().st_size > 20 * 1024 * 1024:
        raise ValueError("模板图片不能超过 20 MiB")
    payload = path.read_bytes()
    if hashlib.sha256(payload).hexdigest() != asset.sha256:
        raise ValueError(f"模板图片哈希不一致：{asset.id}")
    with Image.open(io.BytesIO(payload)) as image:
        if Image.MIME.get(image.format or "") != asset.mediaType:
            raise ValueError(f"模板图片格式与声明不一致：{asset.id}")
        if image.width * image.height > 24_000_000:
            raise ValueError("模板图片像素超过上限")
        image.verify()
    return payload


def _load_catalog(template_id: str | None) -> dict:
    registry = _read(DEFINITIONS_ROOT, "catalog.json", TemplateRegistry)
    selected = template_id or registry.defaultTemplateId
    if selected == "auto":
        selected = registry.defaultTemplateId
    if selected not in registry.templates:
        raise AppError(
            422, "template_missing", "所选模板不存在，请重新选择模板", templateId=selected
        )
    summaries, manifests = [], {}
    for identifier in registry.templates:
        root = _safe_path(DEFINITIONS_ROOT, f"templates/{identifier}")
        manifest = _read(root, "template.json", TemplateManifest)
        if manifest.id != identifier:
            raise ValueError("模板目录名必须与模板 ID 一致")
        manifests[identifier] = manifest
        summaries.append(
            {"id": identifier, "name": manifest.name, "description": manifest.description}
        )
    manifest = manifests[selected]
    root = _safe_path(DEFINITIONS_ROOT, f"templates/{selected}")
    theme = _read(root, manifest.files.theme, TemplateTheme).model_dump(mode="json")
    styles_file = _read(root, manifest.files.styles, TemplateStyles)
    styles = expand_styles(
        {k: v.model_dump(exclude_none=True) for k, v in styles_file.styles.items()}
    )
    resolved = resolve_tokens(styles, theme)
    for style in resolved.values():
        ResolvedSlot.model_validate({"frame": {"x": 0, "y": 0, "w": 1, "h": 1}, **style})
    if styles_file.freeElementStyle not in resolved:
        raise ValueError("自由元素引用的样式不存在")
    compact = {}
    for role, style in styles_file.compactStyles.items():
        rules = style.model_dump(exclude_none=True)
        parent = rules.pop("extends", None)
        if parent and parent not in styles:
            raise ValueError("紧凑样式引用的样式不存在")
        compact[role] = resolve_tokens({**(styles[parent] if parent else {}), **rules}, theme)
        ResolvedSlot.model_validate({"frame": {"x": 0, "y": 0, "w": 1, "h": 1}, **compact[role]})
    tone_path = _safe_path(root, manifest.files.tone)
    if tone_path.stat().st_size > 1_000_000:
        raise ValueError("语义配色配置过大")
    tones = {
        key: TemplateTone.model_validate(value).model_dump(exclude_none=True)
        for key, value in json.loads(
            tone_path.read_text("utf-8-sig"), object_pairs_hook=_unique_object
        ).items()
    }
    if set(tones) != {"default", "accent", "muted", "highlight", "success", "warning"}:
        raise ValueError("语义配色必须完整定义 default/accent/muted/highlight/success/warning")
    resolved_tones = {
        key: TemplateTone.model_validate(resolve_tokens(value, theme)).model_dump(exclude_none=True)
        for key, value in tones.items()
    }
    animations = _read(root, manifest.files.animations, TemplateAnimations)
    pack = _read(root, manifest.files.layouts, TemplateLayouts)
    layouts: dict[str, dict] = {}
    decorations: dict[str, list[dict]] = {}
    layout_animations: dict[str, str] = {}
    asset_ids = {a.id for a in manifest.assets}
    for identifier, layout in pack.layouts.items():
        if layout.animationPreset not in animations.presets:
            raise ValueError(f"版式 {identifier} 引用的动画预设不存在")
        slots = {}
        for slot_id, slot in layout.slots.items():
            if slot.style not in resolved:
                raise ValueError(f"版式 {identifier} 的槽位 {slot_id} 引用未知样式")
            rules = resolve_tokens(
                {
                    **resolved[slot.style],
                    **slot.model_dump(exclude={"style"}, exclude_none=True, exclude_unset=True),
                },
                theme,
            )
            _check_frame(rules["frame"])
            slots[slot_id] = ResolvedSlot.model_validate(rules).model_dump(exclude_none=True)
        layouts[identifier] = slots
        decorations[identifier] = []
        for decoration in layout.decorations:
            rules = decoration.model_dump(mode="json", exclude_none=True, exclude_unset=True)
            _check_frame(rules["frame"])
            if rules["kind"] == "text":
                style_id = rules.pop("style")
                if style_id not in resolved:
                    raise ValueError("文字装饰引用未知样式")
                rules = {**resolved[style_id], **rules}
            if rules["kind"] == "image" and rules["assetId"] not in asset_ids:
                raise ValueError("图片装饰引用未登记素材")
            rules = resolve_tokens(rules, theme)
            if rules["kind"] in {"shape", "text"}:
                color = rules.get("fill" if rules["kind"] == "shape" else "color")
                if color is not None and (
                    not isinstance(color, str) or not re.fullmatch(r"#[0-9A-Fa-f]{6}", color)
                ):
                    raise ValueError("装饰颜色必须引用有效主题颜色")
            decorations[identifier].append(rules)
        layout_animations[identifier] = layout.animationPreset
    if set(pack.roles.values()) - layouts.keys():
        raise ValueError("教学版式角色引用不存在的版式")
    bindings = _read(root, manifest.files.bindings, TemplateBindings)
    assets = {}
    for asset in manifest.assets:
        _asset_bytes(root, asset)
        assets[asset.id] = {
            **asset.model_dump(exclude={"path"}),
            "url": f"/api/template-assets/{selected}/{asset.id}?sha256={asset.sha256}",
        }
    catalog = {
        "id": selected,
        "name": manifest.name,
        "description": manifest.description,
        "defaultTemplateId": registry.defaultTemplateId,
        "templates": summaries,
        "canvas": manifest.canvas.model_dump(),
        "fontFamily": theme["fontFamily"],
        "palette": theme["palette"],
        "layouts": layouts,
        "decorations": decorations,
        "tones": resolved_tones,
        "compactStyles": compact,
        "freeElementStyle": resolved[styles_file.freeElementStyle],
        "classroomMinimumFontSizePt": styles_file.classroomMinimumFontSizePt,
        "layoutRoles": pack.roles,
        "bindings": bindings.model_dump(mode="json")["layouts"],
        "layoutEntrances": {
            key: [item.model_dump() for item in value.entrances]
            for key, value in pack.layouts.items()
        },
        "layoutAnimations": layout_animations,
        "animations": animations.model_dump(mode="json"),
        "assets": assets,
        "engineVersion": "0.3.0",
    }
    from app.services.template_capabilities import validate_capabilities

    catalog["capabilities"] = validate_capabilities(catalog)
    catalog = TemplateCatalog.model_validate({**catalog, "fingerprint": "0" * 64}).model_dump(
        mode="json", exclude_none=True
    )
    catalog.pop("fingerprint")
    catalog["fingerprint"] = hashlib.sha256(
        json.dumps(catalog, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode()
    ).hexdigest()
    return catalog


def get_catalog(template_id: str | None = None) -> dict:
    try:
        return _load_catalog(template_id)
    except AppError:
        raise
    except (OSError, ValueError, KeyError, TypeError, AttributeError) as error:
        logger.exception("template_load_failed template_id=%s", template_id)
        details = {}
        if isinstance(error, ValidationError):
            details["issues"] = error.errors(
                include_input=False, include_context=False, include_url=False
            )
        raise AppError(
            503,
            "template_invalid",
            "模板包不完整或配置无效，请检查服务日志",
            templateId=template_id,
            reason=str(error),
            **details,
        ) from error


def validate_document_template(doc: Doc, catalog: dict) -> None:
    if doc.spec.templateId != catalog["id"]:
        raise AppError(409, "template_mismatch", "文档与模板不一致")
    for page in doc.pages:
        slots = catalog["layouts"].get(page.layoutId)
        if slots is None:
            raise AppError(
                422,
                "template_layout_missing",
                "模板中不存在页面使用的版式",
                pageId=page.id,
                layoutId=page.layoutId,
            )
        decorations = {item["id"] for item in catalog["decorations"][page.layoutId]}
        if page.timeline:
            targets = [
                *page.timeline.initialHidden,
                *[a.target for step in page.timeline.steps for a in step.animations],
            ]
            if any(t.kind == "decoration" and t.id not in decorations for t in targets):
                raise AppError(
                    422, "animation_target_missing", "动画引用不存在的装饰", pageId=page.id
                )
        for element in page.elements:
            if element.visualOverride:
                from app.services.template_capabilities import validate_visual_override

                validate_visual_override(element.visualOverride, element.type)
            if element.slotId is not None and element.slotId not in slots:
                raise AppError(
                    422,
                    "template_slot_missing",
                    "模板中不存在元素使用的槽位",
                    pageId=page.id,
                    elementId=element.id,
                    slotId=element.slotId,
                )


def template_asset(template_id: str, asset_id: str) -> tuple[bytes, str]:
    catalog = get_catalog(template_id)
    if asset_id not in catalog["assets"]:
        raise AppError(404, "template_asset_missing", "模板素材不存在")
    root = _safe_path(DEFINITIONS_ROOT, f"templates/{catalog['id']}")
    manifest = _read(root, "template.json", TemplateManifest)
    asset = next(item for item in manifest.assets if item.id == asset_id)
    try:
        return _asset_bytes(root, asset), asset.mediaType
    except (OSError, ValueError) as error:
        raise AppError(
            409, "template_asset_invalid", "模板素材缺失或完整性校验失败", assetId=asset_id
        ) from error
