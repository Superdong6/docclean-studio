"""DeepSeek 用量记录、官方价目估算与本地“平价预算”状态。

说明：
- DeepSeek 官方接口返回每次调用的 usage；余额接口 /user/balance 只返回当前余额。
- 这里只保存 token 计数和估算金额，不保存提示词/回复/密钥。
- “平价预算”是用户自行设置的提醒阈值，不是 DeepSeek 官方价格等级或账单承诺。
"""

from __future__ import annotations

import json
import os
import threading
import uuid
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Iterable
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError


try:
    SHANGHAI = ZoneInfo("Asia/Shanghai")
except ZoneInfoNotFoundError:  # Windows 未安装 tzdata 时的等价固定时区（中国无夏令时）
    SHANGHAI = timezone(timedelta(hours=8), "Asia/Shanghai")
PRICE_AS_OF = "2026-12-14"
PRICE_SOURCE_URL = "https://api-docs.deepseek.com/zh-cn/quick_start/pricing"
BALANCE_API_DOC = "https://api-docs.deepseek.com/zh-cn/api/get-user-balance"

# 元组按 (空闲时段, 高峰时段) 排列，单位：人民币元 / 百万 tokens。
# 高峰：北京时间周一至周五（法定节假日除外）9:00-12:00、14:00-18:00；其余为空闲。
# 官方价目会调整；价格表集中在此，更新时同步 PRICE_AS_OF / PRICE_SOURCE_URL。
PRICE_TABLE: dict[str, dict[str, tuple[float, float]]] = {
    "deepseek-flash": {
        "cache_hit": (0.02, 0.04),
        "cache_miss": (1.0, 2.0),
        "output": (4.0, 8.0),
    },
    "deepseek-v4-pro": {
        "cache_hit": (0.15, 0.30),
        "cache_miss": (4.5, 9.0),
        "output": (13.5, 27.0),
    },
}

PERIOD_LABELS = {"daily": "每日", "monthly": "每月", "total": "累计"}


def _safe_int(value: Any) -> int:
    try:
        return max(0, int(value or 0))
    except (TypeError, ValueError):
        return 0


def _as_shanghai(now: datetime | None) -> datetime:
    if now is None:
        return datetime.now(SHANGHAI)
    if now.tzinfo is None:
        return now.replace(tzinfo=SHANGHAI)
    return now.astimezone(SHANGHAI)


def is_peak(now: datetime | None = None, offpeak_dates: Iterable[str] = ()) -> bool:
    """按 DeepSeek 官方说明判断调用时间是否处于高峰价时段。"""
    dt = _as_shanghai(now)
    if dt.strftime("%Y-%m-%d") in {str(x) for x in offpeak_dates}:
        return False
    if dt.weekday() >= 5:  # 周六、周日
        return False
    minutes = dt.hour * 60 + dt.minute
    return 9 * 60 <= minutes < 12 * 60 or 14 * 60 <= minutes < 18 * 60


def normalize_usage(usage: dict[str, Any] | None) -> dict[str, int]:
    """把 Chat Completions 的 usage（含缓存命中明细）归一化为 token 数。"""
    u = usage if isinstance(usage, dict) else {}
    details = u.get("prompt_tokens_details") if isinstance(u.get("prompt_tokens_details"), dict) else {}
    prompt = _safe_int(u.get("prompt_tokens"))
    completion = _safe_int(u.get("completion_tokens"))
    hit = u.get("prompt_cache_hit_tokens")
    if hit is None:
        hit = details.get("cached_tokens", 0)
    hit = _safe_int(hit)
    miss = u.get("prompt_cache_miss_tokens")
    if miss is None:
        miss = max(prompt - hit, 0)
    miss = _safe_int(miss)
    if prompt <= 0:
        prompt = hit + miss
    total = _safe_int(u.get("total_tokens")) or prompt + completion
    reasoning = _safe_int((u.get("completion_tokens_details") or {}).get("reasoning_tokens")) if isinstance(u.get("completion_tokens_details"), dict) else 0
    return {
        "prompt_tokens": prompt,
        "completion_tokens": completion,
        "total_tokens": max(total, prompt + completion),
        "cache_hit_tokens": hit,
        "cache_miss_tokens": miss,
        "reasoning_tokens": reasoning,
    }


def _price_spec(model: str) -> dict[str, tuple[float, float]] | None:
    name = (model or "").strip().lower()
    if name in PRICE_TABLE:
        return PRICE_TABLE[name]
    if "flash" in name:
        return PRICE_TABLE["deepseek-flash"]
    if name.endswith("-pro") or "v4-pro" in name or "reasoner" in name or name == "deepseek-reasoner":
        return PRICE_TABLE["deepseek-v4-pro"]
    return None


def estimate_cost(
    model: str,
    usage: dict[str, Any] | None,
    *,
    now: datetime | None = None,
    offpeak_dates: Iterable[str] = (),
) -> dict[str, Any]:
    """按官方公开价目估算本次调用的人民币成本；未知模型标记为无法估算。"""
    tokens = normalize_usage(usage)
    peak = is_peak(now, offpeak_dates)
    spec = _price_spec(model)
    if spec is None:
        return {"priced": False, "peak": peak, "estimated_cny": 0.0,
                "pricing_as_of": PRICE_AS_OF, "price_source": PRICE_SOURCE_URL, **tokens}
    idx = 1 if peak else 0
    cost = (
        tokens["cache_hit_tokens"] * spec["cache_hit"][idx]
        + tokens["cache_miss_tokens"] * spec["cache_miss"][idx]
        + tokens["completion_tokens"] * spec["output"][idx]
    ) / 1_000_000
    return {"priced": True, "peak": peak, "estimated_cny": round(cost, 8),
            "pricing_as_of": PRICE_AS_OF, "price_source": PRICE_SOURCE_URL, **tokens}


def build_usage_record(event: dict[str, Any], *, now: datetime | None = None,
                       offpeak_dates: Iterable[str] = ()) -> dict[str, Any]:
    """从一次 DeepSeek 调用事件生成可持久化的用量记录（不含消息文本）。"""
    dt = _as_shanghai(now)
    pricing = estimate_cost(str(event.get("model") or ""), event.get("usage") or {},
                            now=dt, offpeak_dates=offpeak_dates)
    return {
        "id": uuid.uuid4().hex,
        "timestamp": dt.isoformat(timespec="seconds"),
        "purpose": str(event.get("purpose") or "未注明"),
        "model": str(event.get("model") or ""),
        "duration_sec": float(event.get("duration_sec") or 0.0),
        **pricing,
    }


def _normalize_period(period: str) -> str:
    mapping = {"today": "daily", "daily": "daily", "month": "monthly", "monthly": "monthly",
               "all": "total", "total": "total"}
    return mapping.get(str(period or "monthly").lower(), "monthly")


def _record_time(record: dict[str, Any]) -> datetime | None:
    raw = str(record.get("timestamp") or "")
    try:
        return _as_shanghai(datetime.fromisoformat(raw))
    except (TypeError, ValueError):
        return None


def summarize(records: Iterable[dict[str, Any]], period: str = "monthly",
              now: datetime | None = None) -> dict[str, Any]:
    """汇总某时段（daily/monthly/total）的调用次数、tokens 与估算金额。"""
    period = _normalize_period(period)
    now_dt = _as_shanghai(now)
    selected: list[dict[str, Any]] = []
    for record in records:
        if not isinstance(record, dict):
            continue
        dt = _record_time(record)
        if dt is None:
            continue
        if period == "daily" and dt.date() != now_dt.date():
            continue
        if period == "monthly" and (dt.year, dt.month) != (now_dt.year, now_dt.month):
            continue
        selected.append(record)
    return {
        "period": period,
        "calls": len(selected),
        "prompt_tokens": sum(_safe_int(r.get("prompt_tokens")) for r in selected),
        "completion_tokens": sum(_safe_int(r.get("completion_tokens")) for r in selected),
        "total_tokens": sum(_safe_int(r.get("total_tokens")) for r in selected),
        "cache_hit_tokens": sum(_safe_int(r.get("cache_hit_tokens")) for r in selected),
        "cache_miss_tokens": sum(_safe_int(r.get("cache_miss_tokens")) for r in selected),
        "estimated_cny": round(sum(float(r.get("estimated_cny") or 0.0) for r in selected), 8),
        "unpriced_calls": sum(1 for r in selected if not r.get("priced", True)),
        "duration_sec": round(sum(float(r.get("duration_sec") or 0.0) for r in selected), 2),
    }


def budget_status(records: Iterable[dict[str, Any]], budget_cny: float,
                  period: str = "monthly", now: datetime | None = None,
                  warn_ratio: float = 0.8) -> dict[str, Any]:
    """计算用户自设“平价预算”的本地状态：unset / normal / near / reached。"""
    period = _normalize_period(period)
    now_dt = _as_shanghai(now)
    summary = summarize(records, period, now_dt)
    try:
        budget = max(0.0, float(budget_cny or 0.0))
    except (TypeError, ValueError):
        budget = 0.0
    spent = float(summary["estimated_cny"])
    ratio = (spent / budget) if budget > 0 else 0.0
    if budget <= 0:
        level, label, short = "unset", "未设预算", "未设预算"
    elif spent >= budget - 1e-12:
        level, label, short = "reached", "已达预算上限", "已达上限"
    elif ratio >= max(0.0, min(1.0, float(warn_ratio or 0.8))):
        level, label, short = "near", "接近预算上限", "接近上限"
    else:
        level, label, short = "normal", "预算内（自设平价区）", "预算正常"
    return {
        "level": level, "label": label, "short_label": short,
        "spent_cny": spent, "budget_cny": budget, "ratio": ratio,
        "remaining_cny": max(0.0, budget - spent) if budget > 0 else 0.0,
        "period": period, "period_label": PERIOD_LABELS.get(period, "每月"),
        "unpriced_calls": int(summary.get("unpriced_calls", 0)),
        "warn_ratio": max(0.0, min(1.0, float(warn_ratio or 0.8))),
    }


def parse_balance(payload: dict[str, Any]) -> dict[str, Any]:
    """解析 GET /user/balance 的响应（只做格式校验，不联网）。"""
    if not isinstance(payload, dict) or not isinstance(payload.get("balance_infos"), list):
        raise ValueError("余额接口返回格式异常（缺少 balance_infos）")
    infos: list[dict[str, Any]] = []
    for item in payload.get("balance_infos") or []:
        if not isinstance(item, dict):
            continue
        try:
            total = float(item.get("total_balance") or 0.0)
            granted = float(item.get("granted_balance") or 0.0)
            topped = float(item.get("topped_up_balance") or 0.0)
        except (TypeError, ValueError):
            total = granted = topped = 0.0
        infos.append({"currency": str(item.get("currency") or ""), "total_balance": total,
                      "granted_balance": granted, "topped_up_balance": topped})
    return {"is_available": bool(payload.get("is_available")), "infos": infos}


def format_balance(payload: dict[str, Any]) -> str:
    """把余额响应转为界面文本。"""
    parsed = parse_balance(payload)
    infos = parsed["infos"]
    if not infos:
        return "余额：接口未返回余额信息"
    parts = [f"{i['currency']} {i['total_balance']:,.2f}" for i in infos if i.get("currency")]
    if not parts:
        parts = [f"{i['total_balance']:,.2f}" for i in infos]
    suffix = "可用" if parsed["is_available"] else "接口标记不可用"
    return "余额：" + " / ".join(parts) + f"（{suffix}）"


class UsageLedger:
    """本地 JSON 台账：每次成功调用的 token 用量（不含任何密钥或正文）。"""

    def __init__(self, path: str | os.PathLike[str] | None = None) -> None:
        if path is None:
            from ..config.settings import default_config_dir
            path = default_config_dir() / "usage_ledger.json"
        self.path = Path(path)
        self._lock = threading.RLock()

    def load(self) -> list[dict[str, Any]]:
        try:
            text = self.path.read_text(encoding="utf-8")
        except FileNotFoundError:
            return []
        except OSError:
            return []
        try:
            data = json.loads(text)
        except (TypeError, ValueError):
            return []
        if isinstance(data, dict):
            data = data.get("records", [])
        return [r for r in data if isinstance(r, dict)] if isinstance(data, list) else []

    def append(self, record: dict[str, Any]) -> dict[str, Any]:
        with self._lock:
            records = self.load()
            records.append(record)
            self.path.parent.mkdir(parents=True, exist_ok=True)
            tmp = self.path.with_name(self.path.name + ".tmp")
            with open(tmp, "w", encoding="utf-8") as fh:
                json.dump({"version": 1, "records": records}, fh, ensure_ascii=False, indent=1)
            os.replace(tmp, self.path)
        return record

    def append_event(self, event: dict[str, Any], *, now: datetime | None = None,
                     offpeak_dates: Iterable[str] = ()) -> dict[str, Any]:
        record = build_usage_record(event, now=now, offpeak_dates=offpeak_dates)
        return self.append(record)

