import hashlib
import json
import re

from app.core.settings import APP_ROOT


def resolve_tokens(value, theme):
    if isinstance(value, dict):
        return {key: resolve_tokens(item, theme) for key, item in value.items()}
    if isinstance(value, list):
        return [resolve_tokens(item, theme) for item in value]
    if isinstance(value, str) and re.fullmatch(r"\{[\w.]+\}", value):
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
            raise ValueError("样式继承只允许一层且必须引用已有样式")
        result[name] = {
            **(styles[parent] if parent else {}),
            **{k: v for k, v in rules.items() if k != "extends"},
        }
    return result


def get_catalog() -> dict:
    root = APP_ROOT / "definitions"

    def read(path):
        return json.loads((root / path).read_text("utf-8"))

    catalog = read("catalog.json")
    pack = read("templates/english-studio/layouts.json")
    classroom = read("templates/classroom-board/layouts.json")
    pack["layouts"].update(classroom["layouts"])
    pack["decorations"].update(classroom["decorations"])
    styles = expand_styles(read("styles.json"))
    catalog.update(
        themeLayouts={},
        decorations={},
        tones={},
        templates=[
            {"id": "auto", "name": "自动选择"},
            {"id": "teaching-basic", "name": "基础教学"},
            {"id": pack["id"], "name": pack["name"]},
        ],
    )
    for theme_id in catalog["themes"]:
        theme = read(f"themes/{theme_id}/theme.json")
        if theme["font"]["sans"] != catalog["fontFamily"]:
            raise ValueError("模板字体必须匹配已打包的字体清单")
        resolved = resolve_tokens(styles, theme)
        catalog["themes"][theme_id] = {"name": theme["name"], **theme["palette"]}
        catalog["tones"][theme_id] = resolve_tokens(read("tone.json"), theme)
        layouts = {
            name: {
                slot: {
                    **resolved[spec["style"]],
                    **{key: value for key, value in spec.items() if key != "style"},
                }
                for slot, spec in slots.items()
            }
            for name, slots in pack["layouts"].items()
        }
        catalog["themeLayouts"][theme_id] = layouts
        catalog["decorations"][theme_id] = resolve_tokens(pack["decorations"], theme)
    catalog["layouts"].update(catalog["themeLayouts"]["jade"])
    catalog["templateVersion"] = pack["version"]
    catalog["fingerprint"] = hashlib.sha256(
        json.dumps(catalog, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode()
    ).hexdigest()
    return catalog
