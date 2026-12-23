import logging

from app.services.templates.diagnostics import log_template_failure


def test_nested_failure_logs_each_real_page_object_and_reason(application_logs):
    scanned = {"slides": [{"slideId": "257", "pageNumber": 2, "objects": [{"id": str(index), "name": f"替换文字_活动{index - 8}"} for index in (9, 10, 11)]}]}
    failure = {"code": "template_named_binding_failed", "message": "页面绑定失败", "details": {"pageNumber": 2, "validation": {"code": "template_automatic_binding_invalid", "message": "对象校验失败", "issues": [{"code": "native_style", "message": f"片段样式无法解析 {index}", "slotId": f"slot_{index}"} for index in (9, 10, 11)]}}, "rawOutput": "do-not-log-model-output"}
    log_template_failure("named", "binding", 5, failure, scanned, level=logging.ERROR)
    messages = [record.getMessage() for record in application_logs.records if "template_validation_issue " in record.getMessage()]
    assert len(messages) == 3
    for index, message in enumerate(messages, 1):
        assert "page_number=2" in message
        assert f"object_id={index + 8}" in message
        assert f"替换文字_活动{index}" in message
        assert "code=native_style" in message and "片段样式无法解析" in message
        assert "do-not-log-model-output" not in message


def test_explicit_location_is_logged_without_scan_and_newlines_are_escaped(application_logs):
    log_template_failure("named", "scanning", 1, {"code": "template_object_name", "message": "名称无效\n请修正", "objectId": "9", "objectName": "未标记\n对象", "pageNumber": 2})
    message = next(record.getMessage() for record in application_logs.records if "code=template_object_name" in record.getMessage())
    assert "page_number=2" in message and "object_id=9" in message
    assert "\n" not in message
    assert "\\n" in message


def test_missing_optional_issue_list_does_not_mask_primary_failure(application_logs):
    log_template_failure("named", "rendering", 3, {"code": "native_style", "message": "无法读取样式", "issues": None}, {"slides": None})
    assert any("code=native_style" in record.getMessage() for record in application_logs.records)
