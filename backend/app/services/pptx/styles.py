"""Resolve native geometry and effective theme/master/layout text styles."""

import colorsys
import re

from lxml import etree as ET

from app.services.pptx.package import first, objects, placeholder, xml, xpath


def inherited_shapes(package, part, shape):
    result = [shape]
    ph = placeholder(shape)
    if ph:
        layout = package.linked(part, "slideLayout")
        inherited_type = ph[1]
        for linked in (layout, package.linked(layout, "slideMaster") if layout else None):
            if linked:
                master_type = "body" if inherited_type in {"obj", "chart", "tbl", "clipArt", "dgm", "media", "pic"} else inherited_type
                match = next((obj for obj in objects(package.root(linked)).values() if placeholder(obj) and (placeholder(obj)[0] == ph[0] if linked == layout else placeholder(obj)[1] == master_type)), None)
                if match is not None:
                    result.append(match)
                    inherited_type = placeholder(match)[1]
    return result


def effective_style(package, part, shape, paragraph, run=None):
    """Resolve paragraph/run defaults from master, layout, theme and local overrides."""
    chain = inherited_shapes(package, part, shape)
    layout = package.linked(part, "slideLayout")
    master = package.linked(layout, "slideMaster") if layout else None
    theme = package.linked(master, "theme") if master else None
    theme_xml = package.root(theme) if theme else None
    level = first(paragraph, "./a:pPr")
    level = int(level.get("lvl", "0")) + 1 if level is not None else 1
    ph = next((placeholder(obj) for obj in chain if placeholder(obj) and placeholder(obj)[1] != "obj"), placeholder(shape))
    category = "titleStyle" if ph and ph[1] in {"title", "ctrTitle"} else "bodyStyle" if ph and ph[1] in {"body", "obj", "subTitle"} else "otherStyle"
    parents, props = [], []
    default = first(package.presentation, f"./p:defaultTextStyle/a:lvl{level}pPr")
    if default is not None:
        parents.append(default)
    if master:
        node = first(package.root(master), f"./p:txStyles/p:{category}/a:lvl{level}pPr")
        if node is not None:
            parents.append(node)
    for inherited in reversed(chain):
        node = first(inherited, f"./p:txBody/a:lstStyle/a:lvl{level}pPr")
        if node is not None:
            parents.append(node)
        if inherited is not shape:
            node = next((n for n in xpath(inherited, "./p:txBody/a:p/a:pPr") if int(n.get("lvl", "0")) == level - 1), None)
            if node is not None:
                parents.append(node)
    local = first(paragraph, "./a:pPr")
    if local is not None:
        parents.append(local)
    for parent in parents:
        node = first(parent, "./a:defRPr")
        if node is not None:
            props.append(node)
    end = first(paragraph, "./a:endParaRPr")
    if run is None and end is not None:
        props.append(end)
    if run is not None:
        local_run = first(run, "./a:rPr")
        if local_run is not None:
            props.append(local_run)
    attrs = {}
    for node in props:
        attrs.update(node.attrib)
    size = int(attrs["sz"]) / 100 if "sz" in attrs else None
    font = next((first(node, "./a:latin").get("typeface") for node in reversed(props) if first(node, "./a:latin") is not None), None)
    font_ref = first(shape, "./p:style/a:fontRef")
    if font is None and font_ref is not None:
        font = "+mj-lt" if font_ref.get("idx") == "major" else "+mn-lt"
    if font and font.startswith("+") and theme_xml is not None:
        family = "majorFont" if font.startswith("+mj") else "minorFont"
        resolved = first(theme_xml, f"./a:themeElements/a:fontScheme/a:{family}/a:latin")
        font = resolved.get("typeface") if resolved is not None else None
    east_asian = next((first(node, "./a:ea").get("typeface") for node in reversed(props) if first(node, "./a:ea") is not None), None)
    if east_asian and east_asian.startswith("+") and theme_xml is not None:
        family = "majorFont" if east_asian.startswith("+mj") else "minorFont"
        ea = first(theme_xml, f'./a:themeElements/a:fontScheme/a:{family}/a:font[@script="Hans"]')
        east_asian = ea.get("typeface") if ea is not None else None
    color = None
    for node in props:
        fill = first(node, "./a:solidFill/*")
        if fill is not None:
            color = ET.tostring(fill).decode()
    if color is None and font_ref is not None and len(font_ref):
        color = ET.tostring(font_ref[0]).decode()
    resolved_color = None
    if color:
        node = xml(color.encode())
        tag = ET.QName(node).localname
        resolved_color = node.get("val") if tag == "srgbClr" else node.get("lastClr") if tag == "sysClr" else None
        if tag == "schemeClr" and theme_xml is not None:
            mapping = {}
            if master:
                master_map = first(package.root(master), "./p:clrMap")
                if master_map is not None:
                    mapping.update(master_map.attrib)
            for inherited_part in (layout, part):
                if inherited_part:
                    override = first(package.root(inherited_part), "./p:clrMapOvr/a:overrideClrMapping")
                    if override is not None:
                        mapping.update(override.attrib)
            key = mapping.get(node.get("val"), node.get("val"))
            source_color = first(theme_xml, f"./a:themeElements/a:clrScheme/a:{key}/*")
            if source_color is not None:
                resolved_color = source_color.get("val") if ET.QName(source_color).localname == "srgbClr" else source_color.get("lastClr")
        if resolved_color and re.fullmatch(r"[a-fA-F0-9]{6}", resolved_color):
            red, green, blue = (int(resolved_color[i:i+2], 16) / 255 for i in (0, 2, 4))
            hue, light, saturation = colorsys.rgb_to_hls(red, green, blue)
            for transform in node:
                value = int(transform.get("val", "100000")) / 100000
                kind = ET.QName(transform).localname
                if kind == "lumMod": light *= value
                elif kind == "lumOff": light += value
                elif kind == "satMod": saturation *= value
            rgb = colorsys.hls_to_rgb(hue, min(1, max(0, light)), min(1, max(0, saturation)))
            resolved_color = "#" + "".join(f"{round(channel*255):02X}" for channel in rgb)
    line_factor, line_points, paragraph_after = 1.2, None, 0
    for node in parents:
        spacing = first(node, "./a:lnSpc/*")
        if spacing is not None:
            if ET.QName(spacing).localname == "spcPct":
                line_factor, line_points = int(spacing.get("val")) / 100000, None
            else:
                line_points = int(spacing.get("val")) / 100
        after = first(node, "./a:spcAft/a:spcPts")
        if after is not None:
            paragraph_after = int(after.get("val")) / 100
    paragraph_margins = {"marL": 0, "marR": 0, "indent": 0}
    for node in parents:
        for key in paragraph_margins:
            if key in node.attrib:
                paragraph_margins[key] = int(node.get(key))
    margins = {"lIns": 91440, "rIns": 91440, "tIns": 45720, "bIns": 45720}
    for inherited in reversed(chain):
        body = first(inherited, "./p:txBody/a:bodyPr")
        if body is not None:
            for key in margins:
                if key in body.attrib:
                    margins[key] = int(body.get(key))
    return {"fontSizePt": size, "fontFamily": font, "eastAsianFont": east_asian, "color": resolved_color, "colorXml": color, "lineHeightPt": line_points or (size * line_factor if size else None), "paragraphAfterPt": paragraph_after, "marginsEmu": margins, "paragraphMarginsEmu": paragraph_margins}


def geometry(package, part, shape):
    transform = None
    for obj in inherited_shapes(package, part, shape):
        transform = first(obj, "./p:spPr/a:xfrm | ./p:xfrm | ./p:grpSpPr/a:xfrm")
        if transform is not None:
            break
    if transform is None:
        return None
    off, ext = first(transform, "./a:off"), first(transform, "./a:ext")
    if off is None or ext is None:
        return None
    return {"x": int(off.get("x")), "y": int(off.get("y")), "w": int(ext.get("cx")), "h": int(ext.get("cy")), "rotation": int(transform.get("rot", "0"))}


def uniform_runs(paragraph):
    signatures = set()
    for run in xpath(paragraph, "./a:r"):
        props = first(run, "./a:rPr")
        attributes = tuple(sorted((key, value) for key, value in props.attrib.items() if key not in {"dirty", "smtClean", "err"})) if props is not None else ()
        children = tuple(ET.tostring(child, method="c14n") for child in props) if props is not None else ()
        signatures.add((attributes, children))
    return len(signatures) <= 1
