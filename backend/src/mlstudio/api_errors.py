from __future__ import annotations

import re
from typing import Any

from fastapi import HTTPException

_VALIDATION_MARKERS = (
    "долж",
    "некоррект",
    "невалид",
    "неверн",
    "укажите",
    "передайте",
    "слишком",
    "пуст",
    "не может быть",
    "не похож",
    "не является",
    "поддерживаются",
    "разобрать",
    "неизвестн",
    "неподдерживаем",
    "ошибка",
    "максимум",
    "минимум",
)
_RANGE_RE = re.compile(r"\bот \d+ до \d+\b", re.IGNORECASE)


def _detail_text(detail: Any) -> str:
    if isinstance(detail, dict):
        return " ".join(str(value) for value in detail.values()).lower()
    return str(detail or "").lower()


def error_code_for(status_code: int, detail: Any = None) -> str:
    if status_code == 400:
        if isinstance(detail, dict):
            return "VALIDATION_ERROR" if ("errors" in detail or "message" in detail) else "BAD_REQUEST"
        text = _detail_text(detail)
        if _RANGE_RE.search(text) or any(marker in text for marker in _VALIDATION_MARKERS):
            return "VALIDATION_ERROR"
        return "BAD_REQUEST"
    if status_code == 401:
        return "AUTH_REQUIRED"
    if status_code == 403:
        text = _detail_text(detail)
        if "csrf" in text or "origin" in text:
            return "CSRF"
        return "FORBIDDEN"
    if status_code == 404:
        return "NOT_FOUND"
    if status_code == 409:
        text = _detail_text(detail)
        if "проект изменён" in text or "project_version" in text:
            return "PROJECT_VERSION_CONFLICT"
        return "CONFLICT"
    if status_code == 422:
        return "VALIDATION_ERROR"
    if status_code == 429:
        return "RATE_LIMITED"
    if status_code == 413:
        return "PAYLOAD_TOO_LARGE"
    if status_code == 410:
        return "GONE"
    if status_code == 405:
        return "METHOD_NOT_ALLOWED"
    if status_code >= 500:
        return "INTERNAL_ERROR"
    return "BAD_REQUEST"


class ApiError(HTTPException):
    def __init__(
        self,
        status_code: int,
        detail: Any = None,
        code: str | None = None,
        headers: dict[str, str] | None = None,
    ) -> None:
        super().__init__(status_code=status_code, detail=detail, headers=headers)
        self.code = code


def api_error(
    status_code: int,
    detail: Any = None,
    code: str | None = None,
    headers: dict[str, str] | None = None,
) -> ApiError:
    return ApiError(status_code, detail, code or error_code_for(status_code, detail), headers)


def error_payload(status_code: int, detail: Any = None, code: str | None = None) -> dict[str, Any]:
    return {"detail": detail, "code": code or error_code_for(status_code, detail)}
