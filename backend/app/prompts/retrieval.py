# 教材图片检索阶段：为文本向量编码提供任务指令，用于匹配本地教材图片。
"""Textbook image retrieval instruction."""

# 检索任务指令：随查询文本送入向量模型；其文本也参与现有检索配置指纹计算。
QUERY_PROMPT = "Retrieve textbook images relevant to the user's query."
