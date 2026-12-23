"""Bounded schema failure evidence in managed storage; no prompts or HTTP envelopes."""

import hashlib
import json
import logging
from traceback import format_exception
from typing import Any
from uuid import uuid4

from pydantic import ValidationError

from app.core.settings import Settings
from app.core.storage import LocalStorage
from app.core.time import now

logger = logging.getLogger("ppt_agent.llm.diagnostics")
REPORT_ISSUE_LIMIT = 10
ISSUE_MESSAGE_BYTES = 2048
ISSUE_PATH_BYTES = 256
ISSUE_PATH_SEGMENTS = 32


class ModelDiagnostics:
    def __init__(self, settings: Settings, prefix: str):
        self._settings = settings
        self._prefix = prefix
        self._secret = settings.llm_api_key.get_secret_value()
        self._storage: LocalStorage | None = None
        self.records: list[dict[str, Any]] = []

    def child(self):
        """A request-local collector for concurrent calls in the same job."""
        return ModelDiagnostics(self._settings, self._prefix)

    def absorb(self, child):
        self.records.extend(child.records)

    def _capture(self, text: str, limit: int) -> dict[str, Any]:
        redacted = text.replace(self._secret, "[REDACTED]") if self._secret else text
        encoding_replaced = False
        try:
            payload = redacted.encode("utf-8")
        except UnicodeEncodeError:
            payload = redacted.encode("utf-8", errors="replace")
            encoding_replaced = True
        captured = payload[:limit].decode("utf-8", errors="ignore")
        captured_bytes = len(captured.encode("utf-8"))
        return {
            "text": captured,
            "sourceBytes": len(text.encode("utf-8", errors="replace")),
            "redactedBytes": len(payload),
            "capturedBytes": captured_bytes,
            "truncated": captured_bytes < len(payload),
            "redacted": redacted != text,
            "encodingReplaced": encoding_replaced,
            "sha256": hashlib.sha256(payload).hexdigest(),
        }

    def _describe_issue(self, issue: dict[str, Any]) -> dict[str, Any]:
        location = issue["loc"]
        path: list[str | int] = []
        truncated = len(location) > ISSUE_PATH_SEGMENTS
        redacted = False
        for part in location[:ISSUE_PATH_SEGMENTS]:
            if isinstance(part, int):
                path.append(part)
            else:
                captured = self._capture(str(part).replace("\x00", "\\u0000"), ISSUE_PATH_BYTES)
                path.append(captured["text"])
                truncated = truncated or captured["truncated"]
                redacted = redacted or captured["redacted"]
        message = self._capture(issue["msg"].replace("\x00", "\\u0000"), ISSUE_MESSAGE_BYTES)
        return {
            "path": path,
            "type": issue["type"],
            "message": message["text"],
            "pathTruncated": truncated,
            "messageTruncated": message["truncated"],
            "redacted": redacted or message["redacted"],
        }

    def record_schema_failure(
        self,
        *,
        call_id: str,
        contract: str,
        model: str,
        schema: str,
        schema_attempt: int,
        max_attempts: int,
        error: ValidationError,
        raw_output: str,
        validation_input: str,
        response_id: str | None,
        finish_reason: str | None,
        usage: dict[str, Any],
    ) -> None:
        # Never duplicate the whole input or exception objects in individual errors.
        errors = error.errors(include_input=False, include_context=False, include_url=False)
        limit = self._settings.llm_diagnostic_max_issues
        issues = [
            self._describe_issue(item) for item in errors[:max(limit, REPORT_ISSUE_LIMIT)]
        ]
        reported_issues = issues[:REPORT_ISSUE_LIMIT]
        stored_issues = issues[:limit]
        record: dict[str, Any] = {
            "code": "model_schema",
            "callId": call_id,
            "contract": contract,
            "schemaAttempt": schema_attempt,
            "maxAttempts": max_attempts,
            "issueCount": error.error_count(),
            "issues": reported_issues,
            "issuesTruncated": error.error_count() > len(reported_issues),
            "diagnosticKey": None,
            "diagnosticSha256": None,
            "outputTruncated": None,
            "publicationStatus": "failed",
        }
        try:
            budget = self._settings.llm_diagnostic_max_output_bytes
            same_input = raw_output == validation_input
            raw = self._capture(raw_output, budget if same_input else budget // 2)
            normalized = (
                None
                if same_input
                else self._capture(validation_input, budget - raw["capturedBytes"])
            )
            record["outputTruncated"] = raw["truncated"] or bool(
                normalized and normalized["truncated"]
            )
            payload = {
                "capturedAt": now().isoformat() + "Z",
                "callId": call_id,
                "contract": contract,
                "model": self._capture(model, 256)["text"],
                "schemaSha256": hashlib.sha256(schema.encode("utf-8")).hexdigest(),
                "schemaAttempt": schema_attempt,
                "maxAttempts": max_attempts,
                "responseId": self._capture(response_id, 256)["text"] if response_id else None,
                "finishReason": (
                    self._capture(finish_reason, 128)["text"] if finish_reason else None
                ),
                "usage": usage,
                "issueCount": error.error_count(),
                "issues": stored_issues,
                "issuesTruncated": error.error_count() > len(stored_issues),
                "rawOutput": raw,
                "validationInput": normalized,
                "validationInputSameAsRaw": same_input,
                "outputByteLimit": budget,
            }
            key = f"{self._prefix}/call-{call_id}/schema-{schema_attempt:02d}.json"
            if self._storage is None:
                self._storage = LocalStorage(self._settings.data_root)
            digest = self._storage.publish(
                key, (json.dumps(payload, ensure_ascii=False, indent=2) + "\n").encode("utf-8")
            )
            record.update(
                diagnosticKey=key, diagnosticSha256=digest, publicationStatus="saved"
            )
        except Exception as write_error:
            # Diagnostic publication must not replace the actual schema failure.
            record["diagnosticWriteError"] = {"exceptionType": type(write_error).__name__}
            # Avoid logging the active ValidationError exception chain, which can
            # contain input_value even though individual issue records exclude it.
            write_trace = self._capture(
                "".join(format_exception(write_error, chain=False)), 16384
            )
            logger.error(
                "model_diagnostic_publish_failed contract=%s schema_attempt=%s error=%s",
                contract,
                schema_attempt,
                json.dumps(
                    {
                        "exceptionType": type(write_error).__name__,
                        "traceback": write_trace["text"],
                        "tracebackTruncated": write_trace["truncated"],
                    },
                    ensure_ascii=False,
                ),
            )
        self.records.append(record)
        logger.warning(
            "model_schema_details contract=%s schema_attempt=%s issue_count=%s issues=%s "
            "issues_truncated=%s diagnostic_key=%s publication_status=%s",
            contract,
            schema_attempt,
            record["issueCount"],
            json.dumps(reported_issues, ensure_ascii=False),
            record["issuesTruncated"],
            record["diagnosticKey"],
            record["publicationStatus"],
        )

    def error_details(self) -> dict[str, Any]:
        if not self.records:
            return {}
        return {
            "schemaDiagnostics": self.records,
            "lastSchemaIssues": self.records[-1]["issues"],
        }


def standalone_diagnostics(settings: Settings) -> ModelDiagnostics:
    return ModelDiagnostics(settings, f"data/model-diagnostics/{uuid4().hex}")
