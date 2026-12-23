import json

import httpx
import pytest
from openai import OpenAI
from pydantic import BaseModel, ValidationError

from app.core.errors import AppError
from app.core.settings import Settings
from app.services.model import client as llm


class Result(BaseModel):
    label: str


@pytest.fixture
def offline_model(monkeypatch):
    settings = Settings(
        _env_file=None,
        llm_api_key="offline-key",
        llm_base_url="https://offline.example.test/v1",
        llm_model="fixture",
        llm_schema_retries=3,
    )
    requests = []

    def install(respond):
        def transport(request):
            requests.append(json.loads(request.content))
            result = respond(len(requests))
            if isinstance(result, httpx.Response):
                return result
            return httpx.Response(
                200,
                json={
                    "id": "fixture",
                    "object": "chat.completion",
                    "created": 1,
                    "model": "fixture",
                    "choices": [
                        {
                            "index": 0,
                            "finish_reason": "stop",
                            "message": {"role": "assistant", "content": result},
                        }
                    ],
                },
            )

        def client(**kwargs):
            return OpenAI(
                **kwargs, http_client=httpx.Client(transport=httpx.MockTransport(transport))
            )

        monkeypatch.setattr(llm, "OpenAI", client)

    def invoke(**kwargs):
        return llm.generate_json(
            settings,
            Result,
            "Return a label.",
            {"topic": "offline-test"},
            model="fixture",
            endpoint=settings.llm_base_url,
            **kwargs,
        )

    return settings, requests, install, invoke


def test_schema_repair_succeeds_on_fourth_attempt_without_accumulating_history(
    offline_model, application_logs
):
    _, requests, install, invoke = offline_model
    outputs = ['{"wrong":1}', "invalid-json", '{"label":23}', '{"label":"success"}']
    install(lambda attempt: outputs[attempt - 1])
    assert invoke().label == "success"
    assert len(requests) == 4
    original = requests[0]["messages"]
    for index, request in enumerate(requests[1:], start=1):
        assert len(request["messages"]) == 4
        assert request["messages"][:2] == original
        assert request["messages"][2]["content"] == outputs[index - 1]
        feedback = json.loads(request["messages"][3]["content"].split("：", 1)[1])
        assert feedback and "path" in feedback[0] and "message" in feedback[0]
    assert "schema_attempt=4 max_attempts=4" in application_logs.text
    assert "model_output_validated" in application_logs.text


@pytest.mark.parametrize("retries", [0, 3, 5])
def test_schema_retries_exhaust_at_configured_limit(offline_model, application_logs, retries):
    settings, requests, install, invoke = offline_model
    settings.llm_schema_retries = retries
    install(lambda attempt: "{}")
    with pytest.raises(AppError) as error:
        invoke()
    assert error.value.code == "model_schema"
    assert str(retries + 1) in error.value.message
    assert len(requests) == retries + 1
    assert "repair_next=False" in application_logs.text


def test_schema_repairs_stop_when_task_budget_is_insufficient(
    offline_model, monkeypatch, application_logs
):
    _, requests, install, invoke = offline_model
    clock = [0.0]
    monkeypatch.setattr(llm, "perf_counter", lambda: clock[0])

    def respond(attempt):
        clock[0] = 500.0
        return "{}"

    install(respond)
    with pytest.raises(AppError) as error:
        invoke(deadline=600.0)
    assert error.value.code == "model_timeout"
    assert len(requests) == 1
    assert "model_retry_budget_exhausted" in application_logs.text


def test_authentication_failure_is_not_retried_as_schema_failure(offline_model):
    _, requests, install, invoke = offline_model
    install(lambda attempt: httpx.Response(401, json={"error": {"message": "Unauthorized"}}))
    with pytest.raises(AppError) as error:
        invoke()
    assert error.value.code == "model_auth"
    assert len(requests) == 1


@pytest.mark.parametrize("retries", [-1, 6])
def test_schema_retry_configuration_is_bounded(retries):
    with pytest.raises(ValidationError):
        Settings(_env_file=None, llm_schema_retries=retries)


def test_strict_output_and_filling_reasoning_are_explicit_options(offline_model):
    settings, requests, install, invoke = offline_model
    settings.llm_strict_schema = True
    install(lambda attempt: '{"label":"valid"}')
    assert invoke(reasoning_effort="low").label == "valid"
    request = requests[0]
    assert request["reasoning_effort"] == "low"
    schema = request["response_format"]["json_schema"]
    assert schema["strict"] is True
    assert schema["schema"]["additionalProperties"] is False
    assert schema["schema"]["required"] == ["label"]


def test_default_request_preserves_provider_reasoning_behavior(offline_model):
    _, requests, install, invoke = offline_model
    install(lambda attempt: '{"label":"valid"}')
    invoke()
    assert "reasoning_effort" not in requests[0]
