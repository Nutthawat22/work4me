"""Bounded native error evidence without headers or raw request/response bodies."""

from __future__ import annotations


def native_error_detail(error, private_values=()):
    if not isinstance(error, dict):
        error = {}
    data = error.get("data")
    if not isinstance(data, dict):
        data = {}

    def clean(value, limit):
        if not isinstance(value, str):
            return None
        for private in private_values:
            if isinstance(private, str) and private:
                value = value.replace(private, "<private>")
        return value[:limit]

    result = {"name": clean(error.get("name"), 128) or "UnknownError"}
    message = clean(data.get("message", error.get("message")), 2000)
    if message:
        result["message"] = message
    if isinstance(data.get("statusCode"), int) and not isinstance(data["statusCode"], bool):
        result["status_code"] = data["statusCode"]
    if isinstance(data.get("isRetryable"), bool):
        result["retryable"] = data["isRetryable"]
    return result
