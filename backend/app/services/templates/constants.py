"""Teaching source labels, page positions and reusable body activities."""

from app.core.errors import AppError

BODY_ACTIVITIES = ["observe", "model", "guided-practice", "pair-practice", "check", "explain"]
SOURCE_LABELS = {"heading": "页面标题", "task": "学生任务", "content": "教学正文", "support": "作答支架", "answer": "答案", "image": "教材图片", "imageLabel": "图片标签", "audio": "教学音频", "video": "教学视频"}


def page_role(page_number, page_count):
    if page_count < 3:
        raise AppError(422, "template_page_count", "完整模板至少需要三页：第一页封面、中间正文、最后一页结束页", pageCount=page_count)
    if not 1 <= page_number <= page_count:
        raise AppError(422, "template_page_number", "模板页码超出原文件范围", pageNumber=page_number, pageCount=page_count)
    return "cover" if page_number == 1 else "ending" if page_number == page_count else "body"
