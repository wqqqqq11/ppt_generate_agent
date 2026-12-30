import json
import logging
from time import perf_counter
from urllib.parse import urlsplit
from uuid import uuid4

from openai import APIConnectionError, APIStatusError, APITimeoutError, OpenAI, omit
from openai.types.chat import ChatCompletionMessageParam
from pydantic import ValidationError

from app.core.errors import AppError
from app.prompts.protocol import JSON_OUTPUT_INSTRUCTION, JSON_REPAIR_INSTRUCTION
from app.services.model.diagnostics import ModelDiagnostics, standalone_diagnostics

logger = logging.getLogger("ppt_agent.llm")
# The locked SDK honors provider Retry-After delays of up to two minutes.
SDK_RETRY_DELAY_BUDGET_SECONDS = 120
MODEL_CONTEXT_MAX_BYTES = 100_0000


def response_format(settings, contract):
    if settings.llm_strict_schema:
        def strict(node):
            if isinstance(node, list):
                return [strict(item) for item in node]
            if not isinstance(node, dict):
                return node
            result = {key: strict(value) for key, value in node.items() if key != "default"}
            if "properties" in result:
                result["required"] = list(result["properties"])
                result["additionalProperties"] = False
            return result
        return {"type": "json_schema", "json_schema": {"name": contract.__name__, "strict": True, "schema": strict(contract.model_json_schema())}}
    return {"type": "json_object"} if settings.llm_json_mode else omit


def model_context_bytes(contract, user) -> int:
    return len(json.dumps(contract.model_json_schema(), ensure_ascii=False).encode()) + len(json.dumps(user, ensure_ascii=False).encode())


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


def generate_json(
    settings,
    contract,
    system,
    user,
    *,
    model,
    endpoint,
    deadline=None,
    diagnostics: ModelDiagnostics | None = None,
    reasoning_effort=None,
    output_contract=None,
):
    started = perf_counter()
    diagnostics = diagnostics if diagnostics is not None else standalone_diagnostics(settings)
    call_id = uuid4().hex
    try:
        result = _generate_json(
            settings,
            contract,
            system,
            user,
            model=model,
            endpoint=endpoint,
            deadline=deadline,
            diagnostics=diagnostics,
            call_id=call_id,
            reasoning_effort=reasoning_effort,
            output_contract=output_contract,
        )
        logger.info(
            "model_output_validated contract=%s duration_ms=%s",
            contract.__name__,
            round((perf_counter() - started) * 1000),
        )
        return result
    except AppError as error:
        error.details.update(diagnostics.error_details())
        logger.error(
            "model_call_failed contract=%s code=%s duration_ms=%s",
            contract.__name__,
            error.code,
            round((perf_counter() - started) * 1000),
        )
        raise


def _generate_json(
    settings,
    contract,
    system,
    user,
    *,
    model,
    endpoint,
    deadline=None,
    diagnostics: ModelDiagnostics,
    call_id: str,
    reasoning_effort=None,
    output_contract=None,
):
    require_model(settings)
    request_contract = output_contract if output_contract is not None else contract
    schema = json.dumps(request_contract.model_json_schema(), ensure_ascii=False)
    messages: list[ChatCompletionMessageParam] = [
        {
            "role": "system",
            "content": system
            + JSON_OUTPUT_INSTRUCTION
            + schema,
        },
        {"role": "user", "content": json.dumps(user, ensure_ascii=False)},
    ]
    if model_context_bytes(request_contract, user) > MODEL_CONTEXT_MAX_BYTES:
        raise AppError(422, "context_limit", "资料与需求超过本轮上下文预算，请拆分或缩小资料范围")
    original_messages = messages.copy()
    max_attempts = settings.llm_schema_retries + 1
    with OpenAI(
        api_key=settings.llm_api_key.get_secret_value(),
        base_url=endpoint,
        timeout=settings.llm_timeout_seconds,
        max_retries=1,
    ) as client:
        for attempt in range(max_attempts):
            # Reserve both SDK transport attempts and backoff before starting a request.
            if (
                deadline is not None
                and deadline - perf_counter()
                < 2 * settings.llm_timeout_seconds + SDK_RETRY_DELAY_BUDGET_SECONDS
            ):
                logger.warning(
                    "model_retry_budget_exhausted contract=%s schema_attempt=%s max_attempts=%s",
                    contract.__name__,
                    attempt + 1,
                    max_attempts,
                )
                raise AppError(
                    504,
                    "model_timeout",
                    "模型生成时间预算不足，已停止自动重试，请重新生成或减少页数",
                )
            started = perf_counter()
            logger.info(
                "model_request_started contract=%s model=%r schema_attempt=%s max_attempts=%s timeout_seconds=%s max_tokens=%s sdk_max_retries=1",
                contract.__name__,
                model,
                attempt + 1,
                max_attempts,
                settings.llm_timeout_seconds,
                settings.llm_max_tokens,
            )
            try:
                response = client.chat.completions.create(
                    model=model,
                    messages=messages,
                    max_tokens=settings.llm_max_tokens,
                    response_format=response_format(settings, request_contract),
                    reasoning_effort=reasoning_effort or omit,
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
            usage = response.usage
            details = usage.completion_tokens_details if usage else None
            logger.info(
                "model_response_received contract=%s schema_attempt=%s duration_ms=%s finish_reason=%r prompt_tokens=%s completion_tokens=%s total_tokens=%s reasoning_tokens=%s",
                contract.__name__,
                attempt + 1,
                round((perf_counter() - started) * 1000),
                response.choices[0].finish_reason if response.choices else None,
                usage.prompt_tokens if usage else None,
                usage.completion_tokens if usage else None,
                usage.total_tokens if usage else None,
                details.reasoning_tokens if details else None,
            )
            if not response.choices:
                raise AppError(502, "model_empty", "模型未返回内容")
            choice = response.choices[0]
            if choice.finish_reason == "length":
                raise AppError(502, "model_truncated", "模型输出被截断，请减少页数后重试")
            raw_output = choice.message.content or ""
            content = raw_output.strip()
            if content.startswith("```"):
                content = content.split("\n", 1)[-1].rsplit("```", 1)[0].strip()
            try:
                output = request_contract.model_validate_json(content)
                # Keep durable/API contracts independent of per-page models.
                return contract.model_validate(output.model_dump(mode="json")) if output_contract is not None else output
            except ValidationError as error:
                diagnostics.record_schema_failure(
                    call_id=call_id,
                    contract=contract.__name__,
                    model=model,
                    schema=schema,
                    schema_attempt=attempt + 1,
                    max_attempts=max_attempts,
                    error=error,
                    raw_output=raw_output,
                    validation_input=content,
                    response_id=getattr(response, "id", None),
                    finish_reason=choice.finish_reason,
                    usage={
                        "promptTokens": usage.prompt_tokens if usage else None,
                        "completionTokens": usage.completion_tokens if usage else None,
                        "totalTokens": usage.total_tokens if usage else None,
                        "reasoningTokens": details.reasoning_tokens if details else None,
                    },
                )
                logger.warning(
                    "model_schema_invalid contract=%s schema_attempt=%s max_attempts=%s issue_count=%s repair_next=%s",
                    contract.__name__,
                    attempt + 1,
                    max_attempts,
                    error.error_count(),
                    attempt + 1 < max_attempts,
                )
                if attempt + 1 == max_attempts:
                    raise AppError(
                        502,
                        "model_schema",
                        f"模型输出格式经 {max_attempts} 次尝试仍未通过校验，可重试生成",
                    ) from None
                issues = [
                    {"path": list(issue["loc"]), "message": issue["msg"]}
                    for issue in error.errors()[:10]
                ]
                # Keep only the latest failed output; repeated repairs must not grow history.
                messages = original_messages + [
                    {"role": "assistant", "content": content[:50000]},
                    {
                        "role": "user",
                        "content": JSON_REPAIR_INSTRUCTION
                        + json.dumps(issues, ensure_ascii=False),
                    },
                ]
