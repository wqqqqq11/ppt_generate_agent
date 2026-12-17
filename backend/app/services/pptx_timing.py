"""Native click entrances for the explicitly supported PresentationML subset."""

from itertools import count

from pptx.oxml.xmlchemy import OxmlElement

from app.core.errors import AppError


def _node(parent, tag, **attrs):
    child = OxmlElement("p:" + tag)
    for key, value in attrs.items():
        child.set(key, str(value))
    parent.append(child)
    return child


def write_entrances(slide, timeline, targets, text_targets):
    if not timeline or not timeline.steps:
        return 0
    ids = count(1)

    def time(parent, **attrs):
        return _node(parent, "cTn", id=next(ids), **attrs)

    def start(parent, delay):
        _node(_node(parent, "stCondLst"), "cond", delay=delay)

    def behavior(parent, shape_id, duration, attr=None, *, hold=False):
        bhvr = _node(parent, "cBhvr")
        time(bhvr, dur=duration, **({"fill": "hold"} if hold else {}))
        _node(_node(bhvr, "tgtEl"), "spTgt", spid=shape_id)
        if attr:
            _node(_node(bhvr, "attrNameLst"), "attrName").text = attr
        return bhvr

    timing = OxmlElement("p:timing")
    root = time(
        _node(_node(timing, "tnLst"), "par"), dur="indefinite", restart="never", nodeType="tmRoot"
    )
    seq = _node(_node(root, "childTnLst"), "seq", concurrent="1", nextAc="seek")
    main = time(seq, dur="indefinite", nodeType="mainSeq")
    groups = _node(main, "childTnLst")
    built = set()
    for step in timeline.steps:
        outer = time(_node(groups, "par"), fill="hold")
        start(outer, "indefinite")
        inner = time(_node(_node(outer, "childTnLst"), "par"), fill="hold")
        start(inner, 0)
        children = _node(inner, "childTnLst")
        for index, animation in enumerate(step.animations):
            if animation.operation != "enter":
                raise AppError(
                    422,
                    "animation_export_unsupported",
                    "原生入口仅接受入场步骤；答案需按模板声明展开",
                )
            key = (animation.target.kind, animation.target.id)
            if key not in targets:
                raise AppError(
                    409,
                    "animation_target_missing",
                    "动画目标没有对应的导出对象",
                    target=animation.target.model_dump(),
                )
            spid = targets[key]
            effect = animation.effect
            event = time(
                _node(children, "par"),
                presetID=effect.presetID,
                presetClass="entr",
                presetSubtype=effect.presetSubtype,
                fill="hold",
                grpId="0",
                nodeType="clickEffect" if index == 0 else "withEffect",
            )
            start(event, effect.delayMs)
            actions = _node(event, "childTnLst")
            setter = _node(actions, "set")
            bhvr = behavior(setter, spid, 1, "style.visibility", hold=True)
            start(bhvr[0], 0)
            _node(_node(setter, "to"), "strVal", val="visible")
            for action in effect.actions:
                if action.property not in {"translateY", "scale"}:
                    continue
                attrs = ["ppt_y"] if action.property == "translateY" else ["ppt_w", "ppt_h"]
                for attr in attrs:
                    anim = _node(actions, "anim", calcmode="lin", valueType="num")
                    behavior(anim, spid, effect.durationMs, attr, hold=True)
                    values = _node(anim, "tavLst")
                    first = _node(_node(values, "tav", tm=0), "val")
                    if action.property == "translateY":
                        _node(first, "strVal", val=f"#{attr}+{action.fromValue:g}")
                    else:
                        _node(first, "fltVal", val=action.fromValue)
                    _node(_node(_node(values, "tav", tm=100000), "val"), "strVal", val=f"#{attr}")
            if effect.nativeFilter:
                behavior(
                    _node(actions, "animEffect", transition="in", filter=effect.nativeFilter),
                    spid,
                    effect.durationMs,
                )
            if key in text_targets:
                built.add(spid)
    for name, event in [("prevCondLst", "onPrev"), ("nextCondLst", "onNext")]:
        condition = _node(_node(seq, name), "cond", evt=event, delay=0)
        _node(_node(condition, "tgtEl"), "sldTgt")
    if built:
        build_list = _node(timing, "bldLst")
        for spid in sorted(built):
            _node(build_list, "bldP", spid=spid, grpId=0)
    slide._element.insert_element_before(timing, "p:extLst")
    return len(timeline.steps)
