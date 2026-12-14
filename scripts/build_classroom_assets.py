"""Rebuild project-authored vector classroom illustrations. No external images or model API."""

import json
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1] / "definitions" / "assets" / "classroom"


def person(x, shirt, hair, wave=False):
    arm = (
        f'<path d="M{x - 30} 270 Q{x - 90} 245 {x - 85} 195" fill="none" stroke="#DFA078" stroke-width="22" stroke-linecap="round"/>'
        if wave
        else ""
    )
    return f'''{arm}<path d="M{x - 32} 430 L{x - 28} 345 M{x + 30} 430 L{x + 25} 345" stroke="#344B6B" stroke-width="28" stroke-linecap="round"/>
    <rect x="{x - 50}" y="250" width="100" height="115" rx="30" fill="{shirt}"/>
    <circle cx="{x}" cy="202" r="53" fill="#E8B18B"/><path d="M{x - 53} 202 Q{x - 60} 125 {x + 15} 145 Q{x + 60} 148 {x + 53} 198 Q{x + 5} 160 {x - 53} 202" fill="{hair}"/>
    <circle cx="{x - 18}" cy="203" r="4" fill="#243D44"/><circle cx="{x + 18}" cy="203" r="4" fill="#243D44"/>
    <path d="M{x - 13} 224 Q{x} 237 {x + 13} 224" fill="none" stroke="#9E5845" stroke-width="4" stroke-linecap="round"/>'''


def build():
    ROOT.mkdir(parents=True, exist_ok=True)
    illustrations = {
        "greeting": (
            "同伴见面问好",
            [
                "name",
                "names",
                "hello",
                "greeting",
                "friend",
                "friends",
                "introduce",
                "问好",
                "姓名",
                "名字",
                "朋友",
                "自我介绍",
            ],
            '<ellipse cx="320" cy="455" rx="250" ry="22" fill="#DBE7DE"/>'
            + person(200, "#EAAE45", "#3D302A", True)
            + person(435, "#328B7B", "#46342D", True)
            + '<path d="M275 62h130a22 22 0 0 1 22 22v36a22 22 0 0 1-22 22h-52l-25 24v-24h-53a22 22 0 0 1-22-22V84a22 22 0 0 1 22-22" fill="#FFF" stroke="#91B4A7" stroke-width="3"/><circle cx="298" cy="102" r="5" fill="#328B7B"/><circle cx="330" cy="102" r="5" fill="#328B7B"/><circle cx="362" cy="102" r="5" fill="#328B7B"/>',
        ),
        "classroom": (
            "课堂合作学习",
            ["classroom", "school", "study", "learning", "class", "课堂", "学习", "学校"],
            '<rect x="80" y="60" width="480" height="180" rx="18" fill="#286E60"/><path d="M125 110h210m-210 45h340m-340 40h130" stroke="#E0EEE3" stroke-width="9" stroke-linecap="round"/>'
            + person(205, "#EAAE45", "#3D302A")
            + person(440, "#5A8CAE", "#46342D")
            + '<rect x="100" y="330" width="450" height="26" rx="8" fill="#C99055"/><path d="M135 356v115m380-115v115" stroke="#A87543" stroke-width="18"/>',
        ),
    }
    for animal, label, color, ears in [
        (
            "pig",
            "小猪",
            "#F1B7B3",
            '<path d="M210 180l-60-90 140 35m140 55 60-90-140 35" fill="#E69B9D"/>',
        ),
        (
            "cat",
            "小猫",
            "#E9B264",
            '<path d="M205 175l-12-115 110 75m132 40 12-115-110 75" fill="#D4974F"/>',
        ),
        (
            "dog",
            "小狗",
            "#D4AE83",
            '<ellipse cx="188" cy="215" rx="47" ry="115" fill="#986D4A"/><ellipse cx="452" cy="215" rx="47" ry="115" fill="#986D4A"/>',
        ),
        (
            "bear",
            "小熊",
            "#C2936E",
            '<circle cx="205" cy="145" r="60" fill="#9E7051"/><circle cx="435" cy="145" r="60" fill="#9E7051"/>',
        ),
        ("duck", "小鸭", "#F2CC59", '<path d="M283 130q-15-60 35-70-10 30 32 65" fill="#E9B942"/>'),
    ]:
        snout = (
            '<ellipse cx="320" cy="292" rx="76" ry="49" fill="#E5959C"/><ellipse cx="295" cy="290" rx="9" ry="15" fill="#B75F70"/><ellipse cx="345" cy="290" rx="9" ry="15" fill="#B75F70"/>'
            if animal == "pig"
            else '<ellipse cx="320" cy="292" rx="85" ry="28" fill="#E89B3D"/>'
            if animal == "duck"
            else '<ellipse cx="320" cy="289" rx="67" ry="51" fill="#F7DFC0"/><path d="M302 272q18-14 36 0l-18 21z" fill="#49382F"/><path d="M294 310q26 24 52 0" fill="none" stroke="#49382F" stroke-width="4"/>'
        )
        body = f'<ellipse cx="320" cy="445" rx="215" ry="25" fill="#E3EADD"/>{ears}<ellipse cx="320" cy="256" rx="145" ry="140" fill="{color}"/><circle cx="263" cy="239" r="9" fill="#3F3934"/><circle cx="377" cy="239" r="9" fill="#3F3934"/>{snout}<path d="M240 388q80 45 160 0v40H240z" fill="{color}"/>'
        aliases = ["家猫", "domestic cat"] if animal == "cat" else []
        illustrations[animal] = (label, [animal, animal + "s", label, label[1:], *aliases], body)
    illustrations["monkey"] = (
        "小猴",
        ["monkey", "monkeys", "小猴", "猴"],
        '<ellipse cx="320" cy="454" rx="205" ry="22" fill="#E3EADD"/><path d="M442 395q135 30 92-75-30-45-55-5" fill="none" stroke="#A97750" stroke-width="23" stroke-linecap="round"/><ellipse cx="320" cy="371" rx="95" ry="72" fill="#AE7C55"/><circle cx="183" cy="225" r="65" fill="#A97750"/><circle cx="457" cy="225" r="65" fill="#A97750"/><circle cx="183" cy="225" r="38" fill="#E9CBA5"/><circle cx="457" cy="225" r="38" fill="#E9CBA5"/><ellipse cx="320" cy="239" rx="132" ry="135" fill="#AE7C55"/><path d="M230 220q-15-90 90-50 105-40 90 50l-5 70q-85 103-170 0z" fill="#F0D5B0"/><circle cx="271" cy="230" r="9" fill="#3F3934"/><circle cx="369" cy="230" r="9" fill="#3F3934"/><ellipse cx="320" cy="267" rx="18" ry="12" fill="#77513C"/><path d="M279 291q41 49 82 0" fill="none" stroke="#77513C" stroke-width="6" stroke-linecap="round"/>',
    )
    manifest = []
    for key, (label, tags, body) in illustrations.items():
        svg = f'<svg xmlns="http://www.w3.org/2000/svg" width="640" height="500" viewBox="0 0 640 500"><title>{label}</title>{body}</svg>'
        (ROOT / f"{key}.svg").write_text(svg + "\n", encoding="utf-8")
        manifest.append({"key": key, "label": label, "tags": tags, "file": f"{key}.svg"})
    (ROOT / "manifest.json").write_text(
        json.dumps(manifest, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
    )


if __name__ == "__main__":
    build()
