from __future__ import annotations

import json

import pytest

from docclean.ai.client import DeepSeekClient, RemoteAssist
from docclean.analysis.schema import validate
from docclean.errors import ApiError, SchemaError


class FakeCredential:
    def __init__(self, key: str = "sk-test-secret"):
        self.key = key

    def get(self) -> str:
        return self.key


def _reply(content: str) -> str:
    return json.dumps({"choices": [{"message": {"content": content}}],
                       "usage": {"total_tokens": 10}}, ensure_ascii=False)


def test_schema_validation_accepts_valid():
    schema = {"type": "object", "required": ["category"],
              "properties": {"category": {"type": "string", "enum": ["law", "policy"]}}}
    assert validate({"category": "law"}, schema) == []
    assert validate({"category": "other"}, schema)


def test_chat_json_ok():
    calls = []

    def transport(url, headers, body, timeout):
        calls.append(body)
        return 200, _reply('{"category": "law", "confidence": 0.9}')

    client = DeepSeekClient({"base_url": "https://api.deepseek.com",
                             "chat_path": "/chat/completions", "model": "deepseek-flash"},
                            credential=FakeCredential(), transport=transport)
    schema = {"type": "object", "required": ["category", "confidence"],
              "properties": {"category": {"type": "string"},
                             "confidence": {"type": "number"}}}
    result = client.chat_json("请输出 json", schema)
    assert result.value["category"] == "law"
    assert calls[0]["model"] == "deepseek-flash"
    assert calls[0]["response_format"] == {"type": "json_object"}


def test_invalid_json_retried_then_schema_error():
    state = {"n": 0}

    def transport(url, headers, body, timeout):
        state["n"] += 1
        return 200, _reply("这不是 JSON")

    client = DeepSeekClient({"max_retries": 1}, credential=FakeCredential(),
                            transport=transport)
    with pytest.raises(SchemaError):
        client.chat_json("输出 json", {"type": "object"})
    assert state["n"] == 2


def test_translate_title_returns_english_name():
    calls = []

    def transport(url, headers, body, timeout):
        calls.append(body)
        return 200, _reply('{"english_name": "Regulations on Meteorological Disaster Prevention"}')

    client = DeepSeekClient({"base_url": "https://api.deepseek.com",
                             "chat_path": "/chat/completions", "model": "deepseek-flash"},
                            credential=FakeCredential(), transport=transport)
    assist = RemoteAssist(client, {}, offline=False, sensitive=False, consent=True)
    value = assist.translate_title("气象灾害防御条例")
    assert value == "Regulations on Meteorological Disaster Prevention"
    assert "english_name" in calls[0]["messages"][-1]["content"]


def test_key_never_in_error_message():
    def transport(url, headers, body, timeout):
        raise ApiError("network down for sk-test-secret")

    client = DeepSeekClient({"max_retries": 0}, credential=FakeCredential(),
                            transport=transport)
    with pytest.raises(ApiError) as exc:
        client.chat_json("输出 json", {"type": "object"})
    assert "sk-test-secret" not in str(exc.value)
