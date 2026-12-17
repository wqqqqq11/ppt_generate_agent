"""Self-authored engineering fixture, never represented as an approved textbook."""

import hashlib

from app.schemas.document import Doc
from app.schemas.generation import ClassroomDraftPage, LearningActivity, LearningVisual
from app.services.definitions import get_catalog
from app.services.documents import new_id
from app.services.template_binding import compile_bindings
from app.services.timelines import resolve_timelines

TRIANGLE = b"""<svg xmlns="http://www.w3.org/2000/svg" width="640" height="500" viewBox="0 0 640 500"><rect width="640" height="500" rx="24" fill="#eef7f5"/><path d="M125 380 L125 100 L500 380 Z" fill="#d1eae5" stroke="#166b5c" stroke-width="8" stroke-linejoin="round"/><path d="M125 345 L160 345 L160 380" fill="none" stroke="#166b5c" stroke-width="4"/><g font-family="sans-serif" font-size="40" fill="#183e38"><text x="76" y="255">a</text><text x="295" y="430">b</text><text x="340" y="215">c</text></g><circle cx="125" cy="100" r="7" fill="#166b5c"/><circle cx="125" cy="380" r="7" fill="#166b5c"/><circle cx="500" cy="380" r="7" fill="#166b5c"/></svg>"""


def make_sample() -> tuple[Doc, bytes]:
    doc_id, asset_id = new_id(), new_id()
    catalog = get_catalog()

    def text(slot, role, *paragraphs):
        return {
            "id": new_id(),
            "slotId": slot,
            "role": role,
            "type": "text",
            "blocks": [{"id": new_id(), "runs": [{"text": value}]} for value in paragraphs],
        }

    def picture():
        return {
            "id": new_id(),
            "slotId": "visual",
            "role": "image",
            "type": "image",
            "assetId": asset_id,
            "alt": "直角三角形：两条直角边为 a、b，斜边为 c",
        }

    objective = {
        "id": "objective_1",
        "description": "辨认直角三角形的三边，并说明勾股关系的适用条件",
        "assessment": "根据已知边长求斜边，并解释判断依据",
    }
    stage_ids = ["observe", "explain", "practice", "reflect"]
    pages: list[dict] = [
        {
            "id": new_id(),
            "title": "勾股定理",
            "layoutId": "cover",
            "elements": [
                text("title", "title", "勾股定理"),
                text(
                    "subtitle", "subtitle", "从一个直角三角形出发", "观察关系，解释条件，尝试验证。"
                ),
                picture(),
            ],
            "notes": "这是自编工程验收样本，未绑定教材版本，也未通过教师评审。",
        },
        {
            "id": new_id(),
            "title": "先找对边，再讨论关系",
            "layoutId": "image-text",
            "stageIds": ["observe"],
            "objectiveIds": ["objective_1"],
            "elements": [
                text("title", "title", "先找对边，再讨论关系"),
                text(
                    "main",
                    "body",
                    "观察图中的直角标记。",
                    "与直角相邻的两边是直角边，分别记作 a 和 b。",
                    "直角所对的边是斜边，记作 c。",
                ),
                picture(),
            ],
            "notes": "先请学生指认斜边，再说明字母与边的对应关系。示意图不按比例绘制。",
        },
        {
            "id": new_id(),
            "title": "直角，是关系成立的条件",
            "layoutId": "formula",
            "stageIds": ["explain"],
            "objectiveIds": ["objective_1"],
            "elements": [
                text("title", "title", "直角，是关系成立的条件"),
                {
                    "id": new_id(),
                    "slotId": "formula",
                    "role": "formula",
                    "type": "formula",
                    "latex": "a^2 + b^2 = c^2",
                    "description": "直角三角形两条直角边的平方和等于斜边的平方",
                },
                text(
                    "main",
                    "body",
                    "当 a、b 是直角边，c 是斜边时，上述关系成立。",
                    "使用前，先检查三角形类型，再对应边与符号。",
                ),
            ],
            "notes": "公式当前按图片导出，原始 LaTeX 保留在文档中。请勿将关系套用于任意三角形。",
        },
        {
            "id": new_id(),
            "title": "用数值检验你的观察",
            "layoutId": "table",
            "stageIds": ["practice"],
            "objectiveIds": ["objective_1"],
            "elements": [
                text("title", "title", "用数值检验你的观察"),
                {
                    "id": new_id(),
                    "slotId": "main",
                    "role": "table",
                    "type": "table",
                    "columns": ["直角边 a", "直角边 b", "斜边 c", "平方关系"],
                    "rows": [
                        ["3", "4", "5", "9 + 16 = 25"],
                        ["5", "12", "13", "25 + 144 = 169"],
                        ["6", "8", "10", "36 + 64 = 100"],
                    ],
                },
                text("caption", "caption", "这些数值用于检验关系；具体边长单位需保持一致。"),
            ],
            "notes": "表格中的数字均为自编样本。引导学生区分数值检验与一般性证明。",
        },
        {
            "id": new_id(),
            "title": "带着条件解决问题",
            "layoutId": "text",
            "stageIds": ["reflect"],
            "objectiveIds": ["objective_1"],
            "elements": [
                text("title", "title", "带着条件解决问题"),
                text(
                    "main",
                    "body",
                    "一个直角三角形，两条直角边长分别为 6 cm 和 8 cm。斜边长是多少？",
                    "先写出已知条件与边的对应关系，再列式计算。",
                    "思考：如果题目没有给出直角条件，你还可以直接使用这个关系吗？",
                ),
            ],
            "notes": "参考解答：c² = 6² + 8² = 100，因此 c = 10 cm。先让学生独立作答，再展示答案。",
        },
    ]
    stages = [
        {
            "id": sid,
            "name": name,
            "objectiveIds": ["objective_1"],
            "activities": [activity],
            "assessment": assessment,
        }
        for sid, name, activity, assessment in zip(
            stage_ids,
            ["观察", "关系解释", "数值练习", "应用与反思"],
            ["指认三角形的边", "解释符号及条件", "完成数值计算", "独立作答并说明依据"],
            ["能找到斜边", "能说清适用条件", "计算关系正确", "能解释使用依据"],
            strict=True,
        )
    ]
    for page in pages:
        paragraphs = [
            "".join(run["text"] for run in block["runs"])
            for element in page["elements"]
            if element["type"] == "text" and element["role"] != "title"
            for block in element["blocks"]
        ]
        table: dict = next(
            (element for element in page["elements"] if element["type"] == "table"), {}
        )
        formula: dict = next(
            (element for element in page["elements"] if element["type"] == "formula"), {}
        )
        image = next((element for element in page["elements"] if element["type"] == "image"), None)
        source = ClassroomDraftPage(
            heading=page["title"],
            activity=LearningActivity(
                kind="cover" if page["layoutId"] == "cover" else "explain",
                prompt=paragraphs[0],
                content=paragraphs[1:],
            ),
            columns=table.get("columns", []),
            rows=table.get("rows", []),
            formula=formula.get("latex", ""),
        )
        visuals = (
            [(LearningVisual(subject=image["alt"]), {"id": asset_id, "width": 640, "height": 500})]
            if image
            else []
        )
        page["layoutId"], page["elements"] = compile_bindings(source, visuals, page["id"], catalog)
        for element in page["elements"]:
            element.update(
                origin="imported" if element["type"] == "image" else "manual",
                lastEditedBy="importer" if element["type"] == "image" else "user",
            )
    document = Doc.model_validate(
        {
            "docId": doc_id,
            "revision": 1,
            "title": "勾股定理：从观察到验证",
            "spec": {
                "topic": "勾股定理",
                "subject": "数学",
                "grade": "八年级",
                "textbook": {"publisher": "未指定", "edition": "自编工程样本", "volume": "未指定"},
                "audience": "初中学生",
                "templateId": catalog["id"],
                "assumptions": ["本样本用于验证工程链路，未通过教材适配或教学专业评审"],
                "sourcePolicy": {"mode": "strict"},
            },
            "lessonPlan": {
                "id": new_id(),
                "revision": 1,
                "objectives": [objective],
                "stages": stages,
            },
            "contentPlan": {
                "id": new_id(),
                "pages": [
                    {
                        "id": p["id"],
                        "title": p["title"],
                        "stageIds": p.get("stageIds", []),
                        "objectiveIds": p.get("objectiveIds", []),
                        "summary": p["title"],
                    }
                    for p in pages
                ],
            },
            "fontManifestRef": {"id": "noto-sans-sc", "version": "1.0.0"},
            "pages": pages,
            "assets": [
                {
                    "id": asset_id,
                    "sha256": hashlib.sha256(TRIANGLE).hexdigest(),
                    "mediaType": "image/svg+xml",
                    "source": "项目自绘直角三角形示意图",
                    "license": "项目自有素材，允许展示与导出",
                    "allowedUses": ["display", "export"],
                }
            ],
        }
    )
    return resolve_timelines(document, catalog), TRIANGLE
