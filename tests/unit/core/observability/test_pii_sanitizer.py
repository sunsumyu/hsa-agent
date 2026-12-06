import pytest
from app.core.observability.governance import PIISanitizer

def test_sanitize_id_card():
    raw = "参保人身份证号为 110101199003072345，核查属实"
    result = PIISanitizer.sanitize(raw)
    assert "110101199003072345" not in result
    assert "110101**********2345" in result


def test_sanitize_id_card_with_x():
    raw = "参保人身份证号为 11010119900307234X，核查属实"
    result = PIISanitizer.sanitize(raw)
    assert "11010119900307234X" not in result
    assert "110101**********234X" in result


def test_sanitize_phone():
    raw = "联系方式: 13800138000"
    result = PIISanitizer.sanitize(raw)
    assert "13800138000" not in result
    assert "138****8000" in result


def test_sanitize_card_number():
    raw = "社保卡卡号: 6222021234567890123"
    result = PIISanitizer.sanitize(raw)
    assert "6222021234567890123" not in result
    assert "622202******0123" in result


def test_sanitize_nested_dict():
    payload = {
        "user": {"name": "张三", "id_card": "420101198501011234"},
        "secrets": {"api_key": "sk-super-secret-key", "token": "abc12345"},
        "metrics": {"violation_amount": 1280.50}
    }
    sanitized = PIISanitizer.sanitize(payload)
    assert sanitized["user"]["name"] == "张三"
    assert "420101198501011234" not in sanitized["user"]["id_card"]
    assert sanitized["secrets"]["api_key"] == "[REDACTED]"
    assert sanitized["secrets"]["token"] == "[REDACTED]"
    assert sanitized["metrics"]["violation_amount"] == 1280.50


def test_sanitize_list_and_primitives():
    payload = [
        "联系方式: 13912345678",
        {"secret_key": "raw_secret"},
        12345,
        None,
        True
    ]
    sanitized = PIISanitizer.sanitize(payload)
    assert sanitized[0] == "联系方式: 139****5678"
    assert sanitized[1]["secret_key"] == "[REDACTED]"
    assert sanitized[2] == 12345
    assert sanitized[3] is None
    assert sanitized[4] is True


def test_sanitize_preserves_token_usage_metrics_while_redacting_auth_tokens():
    payload = {
        "usage_metadata": {
            "input_tokens": 120,
            "output_tokens": 45,
            "total_tokens": 165,
            "prompt_tokens": 120,
            "completion_tokens": 45,
            "max_tokens": 2048,
            "reasoning_tokens": 10,
            "cached_tokens": 30,
        },
        "token_usage": {"input_tokens": 120, "output_tokens": 45},
        "tokens": 165,
        "token_count": 165,
        "token": "raw-bearer-token",
        "access_token": "acc-12345",
        "api_token": "api-12345",
        "api_key": "sk-test-key",
    }
    sanitized = PIISanitizer.sanitize(payload)
    assert sanitized["usage_metadata"]["input_tokens"] == 120
    assert sanitized["usage_metadata"]["output_tokens"] == 45
    assert sanitized["usage_metadata"]["total_tokens"] == 165
    assert sanitized["usage_metadata"]["max_tokens"] == 2048
    assert sanitized["token_usage"] == {"input_tokens": 120, "output_tokens": 45}
    assert sanitized["tokens"] == 165
    assert sanitized["token_count"] == 165
    assert sanitized["token"] == "[REDACTED]"
    assert sanitized["access_token"] == "[REDACTED]"
    assert sanitized["api_token"] == "[REDACTED]"
    assert sanitized["api_key"] == "[REDACTED]"
