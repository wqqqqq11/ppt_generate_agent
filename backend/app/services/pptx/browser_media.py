"""Derive browser cues from native media timing; retain unsupported cases explicitly."""

import math
import re

from lxml import etree as ET

from app.schemas.native_web import WebMediaCue, WebMediaPlayback
from app.services.pptx.package import NS, first, xpath


def _milliseconds(value):
    return int(value) if isinstance(value, str) and value.isascii() and value.isdigit() and len(value) <= 10 and int(value) <= 2147483647 else None


def _trim_seconds(value):
    if not isinstance(value, str) or not re.fullmatch(r"[0-9]{1,12}(?:\.[0-9]{1,10})?", value):
        return None
    return float(value) / 1000


def _step(node):
    ancestors = list(node.iterancestors())
    main = next((item for item in ancestors if item.tag == f"{{{NS['p']}}}cTn" and item.get("nodeType") == "mainSeq"), None)
    children = first(main, "./p:childTnLst") if main is not None else None
    return next((index for index, item in enumerate(children, 1) if item in ancestors), 0) if children is not None else 0


def browser_media_playback(root, media):
    result = WebMediaPlayback()
    object_id = media["objectId"]
    timing_nodes = {node.get("id"): node for node in xpath(root, ".//p:timing//p:cTn")}
    resources = {item["relationshipId"] for item in media["resources"]}
    for behavior in xpath(root, ".//p:timing//p:audio | .//p:timing//p:video | .//p:timing//p:cmd"):
        target = first(behavior, "./p:cMediaNode/p:tgtEl/* | ./p:cBhvr/p:tgtEl/*")
        if target is None or not (target.tag == f"{{{NS['p']}}}spTgt" and target.get("spid") == object_id or target.tag == f"{{{NS['p']}}}sndTgt" and target.get(f"{{{NS['r']}}}embed") in resources):
            continue
        action, offset = "play", None
        if ET.QName(behavior).localname == "cmd":
            command = behavior.get("cmd", "")
            play = re.fullmatch(r"playFrom\(([0-9]+(?:\.[0-9]+)?)\)", command)
            if play:
                offset = float(play.group(1))
                if not math.isfinite(offset):
                    result.warnings.append("原生播放起点无法读取，请使用媒体控件。")
                    continue
            elif command in {"play", "pause", "stop"}:
                action = command
            elif command == "togglePause":
                result.warnings.append("原生切换暂停命令使用浏览器媒体播放/暂停控件操作。")
                continue
            else:
                result.warnings.append("部分原生媒体命令不能在浏览器精确执行，请使用播放控件。")
                continue
        media_node = first(behavior, "./p:cMediaNode")
        clock = first(behavior, "./p:cMediaNode/p:cTn | ./p:cBhvr/p:cTn")
        if media_node is not None:
            volume = _milliseconds(media_node.get("vol"))
            if volume is not None:
                result.volume = min(volume / 100000, 1)
            result.muted = media_node.get("mute") in {"1", "true"}
            if (_milliseconds(media_node.get("numSld")) or 1) > 1:
                result.warnings.append("跨页连续播放在浏览器中改为离页停止，完整行为以 PPTX 为准。")
        if clock is not None and media_node is not None:
            result.loop = result.loop or clock.get("repeatCount") == "indefinite"
            if clock.get("repeatCount") not in {None, "1000", "indefinite"}:
                result.warnings.append("有限次数的重复播放在网页使用媒体控件重播，完整次数以 PPTX 为准。")
            duration = _milliseconds(clock.get("dur"))
            if duration and action == "play":
                result.endSeconds = (offset or 0) + duration / 1000
        step = _step(behavior)
        trigger, after, delay, unsupported = None, None, 0, False
        ancestors = [clock, *behavior.iterancestors()]
        interactive = any(node is not None and node.get("nodeType") == "interactiveSeq" for node in ancestors)
        for node in ancestors:
            if node is None:
                continue
            conditions = xpath(node, "./p:stCondLst/p:cond")
            if len(conditions) > 1:
                unsupported = True
                break
            for condition in conditions:
                amount = _milliseconds(condition.get("delay"))
                if amount is not None:
                    delay += amount
                elif condition.get("delay") == "indefinite" and step == 0 and not interactive:
                    unsupported = True
                event = condition.get("evt")
                clicked = first(condition, "./p:tgtEl/p:spTgt")
                dependency = first(condition, "./p:tn")
                if event == "onClick" and clicked is not None:
                    trigger = clicked.get("spid")
                elif dependency is not None:
                    referenced = timing_nodes.get(dependency.get("val"))
                    dependent_media = first(referenced, "./p:childTnLst/p:audio/p:cMediaNode/p:tgtEl/p:spTgt | ./p:childTnLst/p:video/p:cMediaNode/p:tgtEl/p:spTgt") if referenced is not None else None
                    if dependent_media is None and referenced is not None:
                        container = next((ancestor for ancestor in referenced.iterancestors() if ancestor.tag == f"{{{NS['p']}}}cMediaNode"), None)
                        dependent_media = first(container, "./p:tgtEl/p:spTgt") if container is not None else None
                    if event == "onEnd" and dependent_media is not None:
                        after = dependent_media.get("spid")
                    else:
                        duration = _milliseconds(referenced.get("dur")) if referenced is not None else None
                        if event == "onEnd" and duration is not None:
                            delay += duration
                            step = _step(referenced)
                        elif event == "onBegin" and referenced is not None:
                            step = _step(referenced)
                        else:
                            unsupported = True
                elif event not in {None, "onBegin"}:
                    unsupported = True
            # Above the sequence are page-level clocks, not additional cue delays.
            if node.get("nodeType") in {"mainSeq", "interactiveSeq", "tmRoot"}:
                break
        if interactive and not trigger and not after:
            trigger = object_id
        if unsupported or delay > 2147483647:
            result.warnings.append("复杂媒体触发条件保留在 PPTX 中，网页请使用媒体控件启动。")
            continue
        cue = WebMediaCue(action=action, step=None if trigger or after else step, triggerObjectId=trigger, afterObjectId=after, delayMs=delay, fromSeconds=offset)
        if cue not in result.cues:
            result.cues.append(cue)
    for trim in xpath(root, ".//p:cSld/p:spTree//*[local-name()='trim']"):
        shape = next((node for node in trim.iterancestors() if node.tag in {f"{{{NS['p']}}}pic", f"{{{NS['p']}}}sp"}), None)
        props = first(shape, "./*/p:cNvPr") if shape is not None else None
        if props is not None and props.get("id") == object_id:
            # MS-PPTX CT_MediaTrim: end is time removed from the end, not an endpoint.
            # https://learn.microsoft.com/en-us/openspecs/office_standards/ms-pptx/c835eea3-fd6f-4055-8a57-92b193b7b2e3
            start, end = _trim_seconds(trim.get("st")), _trim_seconds(trim.get("end"))
            if start is not None:
                result.startSeconds = start
            if end is not None:
                result.endTrimSeconds = end
    result.warnings = list(dict.fromkeys(result.warnings))
    return result
