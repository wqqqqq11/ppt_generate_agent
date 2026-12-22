import logging

import httpx
import pytest
from openai import OpenAI
from pydantic import BaseModel, SecretStr

from app.core.errors import AppError
from app.core.logging import log_job, update_log_context
from app.services.model import client as llm


class Result(BaseModel):
    label: str


@pytest.mark.parametrize("timeout", [False, True])
def test_model_logs_correlate_repair_usage_and_errors_without_payloads(
    environment, monkeypatch, application_logs, timeout
):
    _, settings = environment
    settings.llm_api_key = SecretStr("private-test-key")
    settings.llm_base_url = "https://offline.example.test/v1"
    settings.llm_model = "fixture"
    requests = []

    def respond(request):
        requests.append(request)
        if timeout:
            raise httpx.ReadTimeout("private-network-error", request=request)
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
                        "message": {
                            "role": "assistant",
                            "content": "{}" if len(requests) == 1 else '{"label":"private-output"}',
                            "reasoning_content": "private-reasoning",
                        },
                    }
                ],
                "usage": {
                    "prompt_tokens": 10,
                    "completion_tokens": 20,
                    "total_tokens": 30,
                    "completion_tokens_details": {"reasoning_tokens": 15},
                },
            },
        )

    def client(**kwargs):
        return OpenAI(**kwargs, http_client=httpx.Client(transport=httpx.MockTransport(respond)))

    monkeypatch.setattr(llm, "OpenAI", client)

    @log_job
    def invoke(job_id):
        update_log_context(attempt=2, stage="planning")
        return llm.generate_json(
            settings,
            Result,
            "private-system",
            {"prompt": "private-input"},
            model="fixture",
            endpoint=settings.llm_base_url,
        )

    if timeout:
        with pytest.raises(AppError) as error:
            invoke("offline-model-job")
        assert error.value.code == "model_timeout"
        assert "model_call_failed" in application_logs.text
        assert "code=model_timeout" in application_logs.text
    else:
        assert invoke("offline-model-job").label == "private-output"
        assert "model_schema_invalid" in application_logs.text
        assert "schema_attempt=2" in application_logs.text
        assert "total_tokens=30 reasoning_tokens=15" in application_logs.text
        assert "model_output_validated" in application_logs.text
    records = [r for r in application_logs.records if r.name == "ppt_agent.llm"]
    assert records and all(
        r.job_id == "offline-model-job" and r.job_attempt == 2 and r.stage == "planning"
        for r in records
    )
    for private in [
        "private-test-key",
        "private-input",
        "private-system",
        "private-output",
        "private-reasoning",
        "private-network-error",
    ]:
        assert private not in application_logs.text
    logging.getLogger("ppt_agent.llm").info("outside_task")
    assert application_logs.records[-1].job_id == "-"
