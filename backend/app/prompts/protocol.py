# 模型调用层：统一 JSON 输出要求，以及返回结构不合法时的纠正指令。
"""JSON output and schema repair instructions."""

# 首次请求的输出约束：附加在业务提示词之后、实际 JSON Schema 之前，要求仅返回 JSON。
JSON_OUTPUT_INSTRUCTION = "\n只返回一个符合以下 JSON Schema 的 JSON 对象。不要代码围栏。\n"

# 结构错误重试：后接本次校验错误列表，要求模型重新输出完整 JSON；重试流程由调用层控制。
JSON_REPAIR_INSTRUCTION = "请纠正以下结构问题，重新输出完整 JSON："
