from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone

import pytest

from docclean.ai.client import DeepSeekClient
from docclean.ai.usage import (
    UsageLedger, budget_status, build_usage_record, estimate_cost, format_balance,
    is_peak, normalize_usage, parse_balance, summarize,
)
from docclean.config.defaults import default_settings
from docclean.errors import ApiError, SchemaError
from docclean.pipeline import DocumentProcessor


CN = timezone(timedelta(hours=8))
PEAK = datetime(2026, 12, 14, 10, 0, tzinfo=CN)       # Monday
MIDDAY = datetime(2026, 12, 14, 12, 30, tzinfo=CN)    # lunch: off-peak
EVENING = datetime(2026, 12, 14, 18, 0, tzinfo=CN)    # off-peak boundary


class FakeCredential:
    def __init__(self, key: str = "sk-test-secret") -> None:
        self.key = key

    def get(self) -> str:
        return self.key


def _chat_envelope(content: str, *, prompt: int, completion: int, hit: int = 0) -> str:
    return json.dumps({
        "choices": [{"message": {"content": content}}],
        "usage": {"prompt_tokens": prompt, "completion_tokens": completion,
                  "total_tokens": prompt + completion,
                  "prompt_cache_hit_tokens": hit,
                  "prompt_cache_miss_tokens": prompt - hit},
    }, ensure_ascii=False)


BALANCE_PAYLOAD = {
    "is_available": True,
    "balance_infos": [{
        "currency": "CNY", "total_balance": "110.00",
        "granted_balance": "10.00", "topped_up_balance": "100.00",
    }],
}


def test_normalize_usage_accepts_official_fields_and_cached_details():
    first = normalize_usage({"prompt_tokens": 1000, "completion_tokens": 200,
                             "total_tokens": 1200, "prompt_cache_hit_tokens": 400,
                             "prompt_cache_miss_tokens": 600})
    assert first["cache_hit_tokens"] == 400
    assert first["cache_miss_tokens"] == 600
    assert first["total_tokens"] == 1200
    second = normalize_usage({"prompt_tokens": 1000, "completion_tokens": 100,
                              "prompt_tokens_details": {"cached_tokens": 300},
                              "completion_tokens_details": {"reasoning_tokens": 20}})
    assert second["cache_hit_tokens"] == 300
    assert second["cache_miss_tokens"] == 700
    assert second["total_tokens"] == 1100
    assert second["reasoning_tokens"] == 20
    assert normalize_usage(None)["total_tokens"] == 0


def test_peak_offpeak_and_cost_estimate_for_flash_and_pro():
    assert PEAK.weekday() == 0
    assert is_peak(PEAK) is True
    assert is_peak(MIDDAY) is False
    assert is_peak(EVENING) is False
    assert is_peak(datetime(2026, 12, 19, 10, 0, tzinfo=CN)) is False  # Saturday
    assert is_peak(PEAK, offpeak_dates=["2026-12-14"]) is False
    usage = {"prompt_tokens": 2_000_000, "completion_tokens": 1_000_000,
             "total_tokens": 3_000_000, "prompt_cache_hit_tokens": 1_000_000,
             "prompt_cache_miss_tokens": 1_000_000}
    peak = estimate_cost("deepseek-flash", usage, now=PEAK)
    off = estimate_cost("deepseek-flash", usage, now=MIDDAY)
    assert peak["priced"] is True and peak["peak"] is True
    assert peak["estimated_cny"] == pytest.approx(10.04)
    assert off["peak"] is False
    assert off["estimated_cny"] == pytest.approx(5.02)
    pro = estimate_cost("deepseek-v4-pro", {"prompt_tokens": 1_000_000,
                         "completion_tokens": 1_000_000, "prompt_cache_miss_tokens": 1_000_000},
                         now=PEAK)
    assert pro["estimated_cny"] == pytest.approx(36.0)
    unknown = estimate_cost("some-unknown-model", usage, now=PEAK)
    assert unknown["priced"] is False and unknown["estimated_cny"] == 0.0


def test_usage_ledger_never_persists_prompt_messages_or_secret(tmp_path):
    event = {
        "model": "deepseek-flash", "purpose": "关键词", "duration_sec": 1.25,
        "usage": {"prompt_tokens": 1000, "completion_tokens": 100,
                  "total_tokens": 1100, "prompt_cache_hit_tokens": 600},
        "prompt": "这是不应当落盘的正文",
        "messages": [{"role": "user", "content": "这是不应当落盘的正文"}],
        "api_key": "sk-never-store-me", "raw_text": "不应当保存的模型回复",
    }
    record = build_usage_record(event, now=PEAK)
    text = json.dumps(record, ensure_ascii=False)
    for secret in ("不应当落盘的正文", "sk-never-store-me", "不应当保存的模型回复"):
        assert secret not in text
    assert record["purpose"] == "关键词"
    assert record["peak"] is True and record["priced"] is True
    ledger = UsageLedger(tmp_path / "usage_ledger.json")
    ledger.append_event(event, now=PEAK)
    ledger.append(record)
    saved = ledger.load()
    assert len(saved) == 2
    file_text = ledger.path.read_text(encoding="utf-8")
    assert "sk-never-store-me" not in file_text
    assert "不应当落盘的正文" not in file_text
    assert not ledger.path.with_name(ledger.path.name + ".tmp").exists()


def test_corrupt_usage_ledger_is_tolerated_and_rebuilt(tmp_path):
    ledger = UsageLedger(tmp_path / "usage.json")
    ledger.path.write_text("not json", encoding="utf-8")
    assert ledger.load() == []
    ledger.append_event({"model": "deepseek-flash", "purpose": "测试",
                         "usage": {"prompt_tokens": 3, "completion_tokens": 2}}, now=PEAK)
    assert len(ledger.load()) == 1
    assert ledger.load()[0]["total_tokens"] == 5


def test_summarize_periods_and_local_budget_states():
    def record(ts: str, cost: float, tokens: int) -> dict:
        return {"timestamp": ts, "estimated_cny": cost, "total_tokens": tokens}

    records = [
        record("2026-12-14T09:00:00+08:00", 0.10, 10),
        record("2026-12-14T11:00:00+08:00", 0.10, 20),
        record("2026-12-13T11:00:00+08:00", 0.10, 30),
        record("2026-11-30T11:00:00+08:00", 0.20, 40),
    ]
    now = datetime(2026, 12, 14, 18, 0, tzinfo=CN)
    daily = summarize(records, "daily", now)
    monthly = summarize(records, "monthly", now)
    total = summarize(records, "total", now)
    assert (daily["calls"], daily["total_tokens"], daily["estimated_cny"]) == (2, 30, pytest.approx(0.2))
    assert (monthly["calls"], monthly["total_tokens"]) == (3, 60)
    assert (total["calls"], total["estimated_cny"]) == (4, pytest.approx(0.5))
    assert budget_status(records, 0, "daily", now)["level"] == "unset"
    assert budget_status(records, 1.0, "daily", now)["level"] == "normal"
    assert budget_status(records, 0.25, "daily", now)["level"] == "near"
    reached = budget_status(records, 0.20, "daily", now)
    assert reached["level"] == "reached" and reached["remaining_cny"] == 0.0
    assert reached["label"] == "已达预算上限"


def test_parse_and_format_balance_payload():
    parsed = parse_balance(BALANCE_PAYLOAD)
    assert parsed["is_available"] is True
    assert parsed["infos"][0]["currency"] == "CNY"
    assert parsed["infos"][0]["total_balance"] == pytest.approx(110.0)
    assert format_balance(BALANCE_PAYLOAD) == "余额：CNY 110.00（可用）"
    unavailable = {**BALANCE_PAYLOAD, "is_available": False}
    assert "接口标记不可用" in format_balance(unavailable)
    with pytest.raises(ValueError):
        parse_balance({"is_available": True})


def test_fetch_balance_uses_official_get_path_and_bearer_token():
    calls = []

    def balance_transport(url, headers, timeout):
        calls.append((url, dict(headers), timeout))
        return 200, json.dumps(BALANCE_PAYLOAD, ensure_ascii=False)

    def chat_transport(*_args, **_kwargs):
        raise AssertionError("balance query must not use chat POST transport")

    client = DeepSeekClient({"base_url": "https://api.deepseek.com"},
                             credential=FakeCredential("sk-test-secret"),
                             transport=chat_transport, balance_transport=balance_transport)
    assert client.fetch_balance() == BALANCE_PAYLOAD
    assert calls[0][0] == "https://api.deepseek.com/user/balance"
    assert calls[0][1]["Authorization"] == "Bearer sk-test-secret"
    assert calls[0][1]["Accept"] == "application/json"


def test_fetch_balance_errors_are_clear_and_do_not_leak_key():
    seen = []

    def transport(url, headers, timeout):
        seen.append(url)
        return 401, '{"error":{"message":"bad key sk-test-secret"}}'

    client = DeepSeekClient({}, credential=FakeCredential("sk-test-secret"),
                             balance_transport=transport)
    with pytest.raises(ApiError) as exc:
        client.fetch_balance()
    assert "sk-test-secret" not in str(exc.value)
    assert "HTTP-401" == exc.value.code
    bad_json = DeepSeekClient({}, credential=FakeCredential(),
                              balance_transport=lambda *_a: (200, "not json"))
    with pytest.raises(ApiError, match="非 JSON"):
        bad_json.fetch_balance()
    missing = DeepSeekClient({}, credential=FakeCredential(),
                             balance_transport=lambda *_a: (200, '{}'))
    with pytest.raises(ApiError, match="balance_infos"):
        missing.fetch_balance()
    no_key_client = DeepSeekClient({}, credential=FakeCredential(""))
    with pytest.raises(ApiError, match="API Key"):
        no_key_client.fetch_balance()


def test_usage_sink_records_returned_usage_even_when_schema_retry(monkeypatch):
    monkeypatch.setattr("docclean.ai.client.time.sleep", lambda *_a, **_k: None)
    calls = []
    sink = []

    def transport(url, headers, body, timeout):
        calls.append(body)
        if len(calls) == 1:
            return 200, _chat_envelope("不是 JSON", prompt=120, completion=20, hit=40)
        return 200, _chat_envelope('{"ok": true}', prompt=130, completion=10, hit=50)

    schema = {"type": "object", "required": ["ok"],
              "properties": {"ok": {"type": "boolean"}}}
    client = DeepSeekClient({"model": "deepseek-flash", "max_retries": 1, "base_url": "https://api.deepseek.com"},
                             credential=FakeCredential("sk-test-secret"),
                             transport=transport, usage_sink=sink.append)
    result = client.chat_json("机密正文不应当被用量记录", schema, purpose="关键词")
    assert result.value == {"ok": True}
    assert len(calls) == 2 and len(sink) == 2
    assert sink[0]["purpose"] == sink[1]["purpose"] == "关键词"
    assert sink[0]["usage"]["total_tokens"] == 140
    assert sink[1]["usage"]["total_tokens"] == 140
    dumped = json.dumps(sink, ensure_ascii=False)
    assert "sk-test-secret" not in dumped
    assert "机密正文不应当被用量记录" not in dumped


def test_failed_http_response_is_not_recorded_as_token_usage():
    sink = []
    client = DeepSeekClient({"max_retries": 0}, credential=FakeCredential(),
                            transport=lambda *_a: (500, "upstream error"),
                            usage_sink=sink.append)
    with pytest.raises(ApiError):
        client.chat_json("输出 json", {"type": "object"})
    assert sink == []


def test_pipeline_usage_recorder_appends_to_injected_ledger(tmp_path):
    ledger = UsageLedger(tmp_path / "usage_ledger.json")
    processor = DocumentProcessor(default_settings(), usage_ledger=ledger)
    processor._record_deepseek_usage({"model": "deepseek-flash", "purpose": "关键词",
                                       "usage": {"prompt_tokens": 1000, "completion_tokens": 10,
                                                 "total_tokens": 1010},
                                       "duration_sec": 0.5, "prompt": "不得保存原文"})
    records = ledger.load()
    assert len(records) == 1
    assert records[0]["purpose"] == "关键词"
    assert records[0]["total_tokens"] == 1010
    assert "不得保存原文" not in ledger.path.read_text(encoding="utf-8")
