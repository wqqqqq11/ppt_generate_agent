"""Author the versioned board layouts and associated theme scales."""

import json
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1] / "definitions"


def slot(style, x, y, w, h, align="left"):
    return {"style": style, "frame": dict(x=x, y=y, w=w, h=h), "align": align}


def build():
    common = {
        "title": slot("title", 70, 38, 1140, 75),
        "main": slot("task", 70, 125, 1140, 96, "center"),
        "response": slot("lessonBody", 80, 590, 1120, 72, "center"),
        "answer": slot("task", 80, 550, 1120, 112, "center"),
    }
    focus = {
        **common,
        "visual1": slot("body", 370, 228, 540, 260),
        "label1": slot("lessonLabel", 370, 490, 540, 54, "center"),
    }
    model = {
        **common,
        "visual1": slot("body", 72, 230, 490, 340),
        "label1": slot("lessonLabel", 72, 580, 490, 50, "center"),
        **{f"content{i + 1}": slot("lessonBody", 632, 230 + i * 112, 568, 108) for i in range(3)},
    }
    board = {
        **common,
        **{f"content{i + 1}": slot("lessonBody", 130, 245 + i * 108, 1020, 104) for i in range(3)},
    }
    gallery = {
        **common,
        "answer": slot("task", 80, 590, 1120, 72, "center"),
        **{f"visual{i + 1}": slot("body", 80 + i * 395, 245, 330, 260) for i in range(3)},
        **{
            f"label{i + 1}": slot("lessonLabel", 80 + i * 395, 515, 330, 64, "center")
            for i in range(3)
        },
    }
    target = ROOT / "templates/classroom-board/layouts.json"
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(
        json.dumps(
            {
                "id": "classroom-board",
                "version": "1.0.0",
                "layouts": {
                    "lesson-focus": focus,
                    "lesson-model": model,
                    "lesson-board": board,
                    "lesson-gallery": gallery,
                },
                "decorations": {},
            },
            ensure_ascii=False,
            indent=2,
        )
        + "\n",
        "utf-8",
    )
    for name in ("jade", "navy"):
        path = ROOT / f"themes/{name}/theme.json"
        theme = json.loads(path.read_text("utf-8"))
        theme["scale"].update(task=36, lessonBody=32, lessonLabel=28)
        theme["space"]["xs"] = 4
        path.write_text(json.dumps(theme, ensure_ascii=False, indent=2) + "\n", "utf-8")
    path = ROOT / "styles.json"
    styles = json.loads(path.read_text("utf-8"))
    styles.update(
        task={"fontSizePt": "{scale.task}", "lineHeight": 1.2, "paragraphAfterPx": "{space.sm}"},
        lessonBody={
            "fontSizePt": "{scale.lessonBody}",
            "lineHeight": 1.25,
            "paragraphAfterPx": "{space.sm}",
        },
        lessonLabel={
            "fontSizePt": "{scale.lessonLabel}",
            "lineHeight": 1.2,
            "paragraphAfterPx": "{space.sm}",
        },
    )
    for name in ("compactTitle", "compactBody", "compactCaption"):
        styles[name]["paragraphAfterPx"] = "{space.xs}"
    path.write_text(json.dumps(styles, ensure_ascii=False, indent=2) + "\n", "utf-8")


if __name__ == "__main__":
    build()
