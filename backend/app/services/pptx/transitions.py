"""Read browser transition hints directly from immutable PresentationML."""

from lxml import etree as ET

from app.schemas.native_web import WebTransition
from app.services.pptx.package import first

SUPPORTED = {"cut", "fade", "push", "wipe", "cover", "uncover", "split"}
DIRECTIONS = {"l": "left", "r": "right", "u": "up", "d": "down"}


def _milliseconds(value, default, maximum):
    try:
        return max(0, min(int(value), maximum)) if value is not None else default
    except (ValueError, TypeError):
        return default


def _boolean(value, default):
    return default if value is None else value.casefold() not in {"0", "false", "off"}


def browser_transition(root):
    transition = first(root, "./p:transition")
    if transition is None:
        # Modern exporters may wrap the entire transition in AlternateContent.
        candidates = root.xpath("./*[local-name()='AlternateContent']/*[local-name()='Choice' or local-name()='Fallback']/*[local-name()='transition']")
        transition = candidates[0] if candidates else None
    if transition is None:
        return WebTransition()
    attributes = {ET.QName(key).localname: value for key, value in transition.attrib.items()}
    children = [child for child in transition if isinstance(child.tag, str) and ET.QName(child).localname not in {"sndAc", "extLst"}]
    effect = children[0] if children else None
    if effect is not None and ET.QName(effect).localname == "AlternateContent":
        choices = effect.xpath("./*[local-name()='Choice' or local-name()='Fallback']/*")
        effect = choices[0] if choices else None
    source = ET.QName(effect).localname if effect is not None else "cut"
    parameters = {ET.QName(key).localname: value for key, value in effect.attrib.items()} if effect is not None else {}
    direction = parameters.get("dir", "l")
    supported = source in SUPPORTED and (source not in {"push", "wipe", "cover", "uncover"} or direction in DIRECTIONS)
    rendered = source if supported else "fade"
    duration = _milliseconds(attributes.get("dur"), {"slow": 1000, "med": 750, "fast": 500}.get(attributes.get("spd", "fast"), 500), 10000)
    return WebTransition(
        effect=rendered, sourceEffect=source, direction=DIRECTIONS.get(direction, "left"),
        orientation="vertical" if parameters.get("orient") == "vert" else "horizontal",
        outward=direction == "out", throughBlack=_boolean(parameters.get("thruBlk"), False),
        durationMs=duration if rendered != "cut" else 0,
        advanceOnClick=_boolean(attributes.get("advClick"), True),
        advanceAfterMs=_milliseconds(attributes.get("advTm"), None, 2147483647),
        approximated=not supported, parameters=parameters,
    )
