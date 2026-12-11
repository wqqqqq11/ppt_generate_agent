import json
import logging
from urllib.parse import urlsplit

from openai import APIConnectionError, APIStatusError, APITimeoutError, OpenAI, omit
from openai.types.chat import ChatCompletionMessageParam
from pydantic import ValidationError

from app.core.errors import AppError

logger = logging.getLogger("ppt_agent.llm")


def require_model(settings):
    url = urlsplit(settings.llm_base_url)
    key = settings.llm_api_key.get_secret_value()
    if (
        settings.llm_provider != "openai_compatible"
        or not key
        or key.startswith("replace-with")
        or not settings.llm_model
        or settings.llm_model == "your-model-id"
        or url.scheme not in {"http", "https"}
        or not url.hostname
        or url.username
        or url.password
        or url.query
        or url.fragment
        or url.hostname == "api.example.com"
    ):
        raise AppError(
            503,
            "model_not_configured",
            "请在服务端配置 LLM_API_KEY、LLM_BASE_URL 和 LLM_MODEL 后重启服务",
        )


def generate_json(settings, contract, system, user, *, model, endpoint):
    require_model(settings)
    schema = json.dumps(contract.model_json_schema(), ensure_ascii=False)
    messages: list[ChatCompletionMessageParam] = [
        {
            "role": "system",
            "content": system
            + "\n只返回一个符合以下 JSON Schema 的 JSON 对象。不要代码围栏。\n"
            + schema,
        },
        {"role": "user", "content": json.dumps(user, ensure_ascii=False)},
    ]
    if len(schema.encode()) + len(json.dumps(user, ensure_ascii=False).encode()) > 100_000:
        raise AppError(422, "context_limit", "资料与需求超过本轮上下文预算，请拆分或缩小资料范围")
    with OpenAI(
        api_key=settings.llm_api_key.get_secret_value(),
        base_url=endpoint,
        timeout=settings.llm_timeout_seconds,
        max_retries=1,
    ) as client:
        for attempt in range(2):
            try:
                response = client.chat.completions.create(
                    model=model,
                    messages=messages,
                    max_tokens=10000,
                    response_format={"type": "json_object"} if settings.llm_json_mode else omit,
                )
            except APITimeoutError:
                raise AppError(504, "model_timeout", "模型响应超时，可重试或减少页数") from None
            except APIConnectionError:
                raise AppError(
                    503, "model_connection", "无法连接模型服务，请检查服务地址与网络"
                ) from None
            except APIStatusError as error:
                logger.warning("model_request_rejected status=%s", error.status_code)
                code = "model_auth" if error.status_code in {401, 403} else "model_request"
                raise AppError(
                    503, code, "模型服务拒绝请求，请检查模型名称、密钥、额度及服务兼容性"
                ) from None
            if not response.choices:
                raise AppError(502, "model_empty", "模型未返回内容")
            choice = response.choices[0]
            if choice.finish_reason == "length":
                raise AppError(502, "model_truncated", "模型输出被截断，请减少页数后重试")
            content = (choice.message.content or "").strip()
            if content.startswith("```"):
                content = content.split("\n", 1)[-1].rsplit("```", 1)[0].strip()
            try:
                return contract.model_validate_json(content)
            except ValidationError as error:
                if attempt:
                    raise AppError(
                        502, "model_schema", "模型输出格式未通过校验，可重试生成"
                    ) from None
                issues = [
                    {"path": list(issue["loc"]), "message": issue["msg"]}
                    for issue in error.errors()[:10]
                ]
                messages.extend(
                    [
                        {"role": "assistant", "content": content[:50000]},
                        {
                            "role": "user",
                            "content": "请纠正以下结构问题，重新输出完整 JSON："
                            + json.dumps(issues, ensure_ascii=False),
                        },
                    ]
                )
