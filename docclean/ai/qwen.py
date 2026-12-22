"""OpenAI 兼容的本地千问客户端（与同事项目的调用方式一致）。

连接 vLLM / llama.cpp 等提供的 /v1/chat/completions；可选 Bearer Key，
不要求一定配置。只用于文档分类、元数据、关键词等结构化建议。
模型名、地址、参数都来自 settings.qwen，不把任何部署地址写死在 UI。
"""
from __future__ import annotations

import json
import re
import time
import urllib.error
import urllib.request
from dataclasses import dataclass, field

from ..credentials import SecretStore
from ..errors import ApiError, SchemaError
from ..utils import redact_secrets
from .client import ChatResult, RemotePreview, _validate
from .prompts import SYSTEM_PROMPT

KEY_ENV = "DOCCLEAN_API_KEY"


class QwenCredentialStore(SecretStore):
    """本地千问的可选 API Key（环境变量、keyring、DPAPI 加密文件）。"""

    def __init__(self, app_dir=None):
        super().__init__("DocCleanStudio/Qwen", "api_key", KEY_ENV,
                         "qwen_secret.bin", app_dir=app_dir)


def _direct_opener():
    """内网地址常被系统代理劫持；本地千问请求与同事项目一样 trust_env=False。"""
    return urllib.request.build_opener(urllib.request.ProxyHandler({}))


class QwenClient:
    """兼容 DeepSeekClient.chat_json() 的本地千问客户端。

    chat_json(prompt, schema, purpose="", max_retries=None)->ChatResult
    configured() 为真不要求配置 API Key（本地服务默认不需要）。
    """

    def __init__(self, config: dict | None = None, *, credential=None,
                 transport=None, models_transport=None, usage_sink=None):
        cfg = dict(config or {})
        self.base_url = str(cfg.get("base_url") or "http://127.0.0.1:18000/v1").rstrip("/")
        self.chat_path = cfg.get("chat_path") or "/chat/completions"
        self.models_path = cfg.get("models_path") or "/models"
        self.model = cfg.get("model") or "Qwen3.8-27B"
        self.temperature = float(cfg.get("temperature", 0.0))
        self.max_tokens = int(cfg.get("max_tokens", 10000))
        self.timeout = float(cfg.get("timeout_sec", cfg.get("timeout", 240)))
        self.retries = int(cfg.get("max_retries", cfg.get("retries", 3)))
        self.context_tokens = int(cfg.get("context_tokens", 262144))
        self.enable_thinking = bool(cfg.get("enable_thinking", False))
        self.credentials = credential or QwenCredentialStore()
        self.transport = transport or self._http_transport
        self.models_transport = models_transport or self._http_get_transport
        self.usage_sink = usage_sink
        self.last_error = ""
        self._service_context_limit: int | None = None
        self._models_error = ""

    @property
    def endpoint(self) -> str:
        return self.base_url + self.chat_path

    @property
    def models_endpoint(self) -> str:
        return self.base_url + self.models_path

    def api_key(self) -> str:
        return self.credentials.get()

    def configured(self) -> bool:
        """本地千问不强制 Key；只要求 HTTP(S) 地址存在。"""
        return self.base_url.startswith(("http://", "https://"))

    def _redact(self, text: str) -> str:
        out = redact_secrets(str(text))
        key = self.api_key()
        if key:
            out = out.replace(key, "***")
        return out

    def _headers(self) -> dict:
        headers = {"Content-Type": "application/json"}
        key = self.api_key()
        if key:
            headers["Authorization"] = f"Bearer {key}"
        return headers

    def _models_payload(self):
        status, text = self.models_transport(self.models_endpoint, self._headers(),
                                             min(self.timeout, 30))
        if status != 200:
            raise ApiError(self._explain_status(status, text), code=f"HTTP-{status}")
        try:
            return json.loads(text)
        except (TypeError, ValueError) as exc:
            raise ApiError("本地千问 /models 返回非 JSON") from exc

    def discover_model(self) -> tuple[bool, str, int | None]:
        """GET /models，返回模型是否存在、可读说明、服务声明的上下文长度。"""
        try:
            payload = self._models_payload()
        except Exception as exc:
            return False, self._redact(str(exc)), None
        entries = payload.get("data") if isinstance(payload, dict) else None
        if not isinstance(entries, list):
            return False, "本地千问 /models 返回缺少 data 数组", None
        ids = [str(item.get("id", "")) for item in entries if isinstance(item, dict)]
        match = next((item for item in entries if isinstance(item, dict)
                      and str(item.get("id", "")) == self.model), None)
        if match is None:
            shown = "、".join(ids[:8]) or "（无）"
            return False, f"连接成功，但服务未列出模型 {self.model}；可用：{shown}", None
        raw_limit = match.get("max_model_len") or match.get("context_length") or match.get("context_window")
        limit = int(raw_limit) if isinstance(raw_limit, (int, float)) and raw_limit > 0 else None
        if limit:
            self._service_context_limit = limit
        return True, f"连接成功（模型 {self.model}）" + (f"，上下文 {limit}" if limit else ""), limit

    def test_connection(self) -> tuple[bool, str]:
        if not self.configured():
            return False, "本地千问地址无效：需要 http:// 或 https:// 开头"
        try:
            ok, message, limit = self.discover_model()
            if not ok:
                self.last_error = message
                return False, message
            declared = limit or self.context_tokens
            return True, message + f"；按 {min(self.context_tokens, declared)} 个 token 做保守预算"
        except Exception as exc:
            return False, self._redact(str(exc))

    def preview(self, purpose: str, sample: str) -> RemotePreview:
        return RemotePreview(url=self.endpoint, model=self.model, purpose=purpose,
                             chars=len(sample), sample=sample[:300])

    def _effective_context(self) -> int:
        cap = self.context_tokens if self.context_tokens > 0 else 262144
        if self._service_context_limit:
            cap = min(cap, self._service_context_limit)
        return cap

    def _build_body(self, messages: list[dict], *, schema: dict | None = None) -> dict:
        schema = schema or {}
        body: dict = {
            "model": self.model,
            "messages": [{"role": "system", "content": SYSTEM_PROMPT}] + messages,
            "temperature": self.temperature,
            "max_tokens": self.max_tokens,
            "stream": False,
            # 与同事项目 Qwen 请求一致；vLLM SGLang 等支持，避免思考内容占满输出。
            "chat_template_kwargs": {"enable_thinking": self.enable_thinking},
        }
        if schema:
            body["response_format"] = {
                "type": "json_schema",
                "json_schema": {
                    "name": "docclean_response",
                    "schema": schema,
                },
            }
        return body

    def _budget_check(self, body: dict) -> None:
        # 保守用 UTF-8 字节数当 token 上限（中文通常 <=3 字节/token）。
        # 这是防超长的上界，不会因图片/多模态额外预留（本客户端不发图片）。
        estimated = len(json.dumps(body, ensure_ascii=False).encode("utf-8")) + 512
        context = self._effective_context()
        if estimated + self.max_tokens > context:
            raise ApiError(
                f"Qwen 上下文超限：本次请求保守估计 {estimated}，输出预留 {self.max_tokens}，"
                f"上下文预算 {context}。请缩短片段或减小模型输出上限。",
                code="CONTEXT_LIMIT")

    def chat_json(self, prompt: str, schema: dict, *, purpose: str = "",
                  max_retries: int | None = None) -> ChatResult:
        """与 DeepSeekClient.chat_json 相同的调用签名，返回经 Schema 校验的 JSON。"""
        attempts = (max_retries if max_retries is not None else self.retries) + 1
        last_exc: Exception | None = None
        for attempt in range(max(1, attempts)):
            started = time.time()
            try:
                body = self._build_body([{"role": "user", "content": prompt}], schema=schema)
                self._budget_check(body)
                status, text = self.transport(self.endpoint, self._headers(), body,
                                              self.timeout)
                if status != 200:
                    raise ApiError(self._explain_status(status, text), code=f"HTTP-{status}")
                value, content = self._parse_response(text, schema)
                result = ChatResult(value=value, raw_text=content, model=self.model,
                                    duration_sec=round(time.time() - started, 2),
                                    usage=self._usage(text))
                self._emit_usage(result, purpose)
                return result
            except ApiError as exc:
                last_exc = exc
                self.last_error = self._redact(str(exc))
                if exc.code == "CONTEXT_LIMIT" or exc.code in (
                        "HTTP-400", "HTTP-401", "HTTP-403"):
                    raise
                if attempt >= attempts - 1:
                    break
                time.sleep(min(2 ** attempt, 8))
            except (SchemaError, TimeoutError, urllib.error.URLError, OSError) as exc:
                last_exc = exc
                self.last_error = self._redact(str(exc))
                if attempt >= attempts - 1:
                    break
                time.sleep(min(2 ** attempt, 8))
        if isinstance(last_exc, SchemaError):
            raise last_exc
        raise ApiError("调用本地千问失败：" + self._redact(str(last_exc)))

    def _emit_usage(self, result: ChatResult, purpose: str) -> None:
        if self.usage_sink is None or not result.usage:
            return
        try:
            self.usage_sink({"model": result.model, "purpose": purpose or "",
                             "usage": result.usage or {}, "duration_sec": result.duration_sec})
        except Exception:
            pass

    def _parse_response(self, text: str, schema: dict) -> tuple[dict, str]:
        try:
            payload = json.loads(text)
        except json.JSONDecodeError as exc:
            raise ApiError(f"本地千问接口返回非 JSON：{exc}") from exc
        choices = payload.get("choices") or []
        if not choices:
            raise ApiError("本地千问接口未返回 choices")
        choice = choices[0]
        finish = choice.get("finish_reason")
        if finish != "stop":
            raise SchemaError(f"Qwen 输出未正常结束（finish_reason={finish!r}），请重试")
        content = (choice.get("message") or {}).get("content") or ""
        if not isinstance(content, str):
            content = str(content)
        if not content.strip():
            raise SchemaError("本地千问返回空内容，请重试")
        cleaned = re.sub(r"^\s*```(?:json)?\s*", "", content.strip())
        cleaned = re.sub(r"\s*```\s*$", "", cleaned)
        try:
            value = json.loads(cleaned)
        except json.JSONDecodeError as exc:
            raise SchemaError(f"本地千问输出不是合法 JSON：{exc}") from exc
        errors = _validate(value, schema)
        if errors:
            raise SchemaError("本地千问输出未通过 JSON Schema 校验：" + "；".join(errors[:5]))
        return value, cleaned

    @staticmethod
    def _usage(text: str) -> dict:
        try:
            return json.loads(text).get("usage", {}) or {}
        except Exception:
            return {}

    @staticmethod
    def _explain_status(status: int, text: str) -> str:
        snippet = redact_secrets((text or "").strip().replace("\n", " ")[:200])
        mapping = {400: "请求格式错误（请检查本地服务的 JSON Schema/参数支持）",
                   401: "本地服务要求有效的 API Key", 403: "本地服务拒绝访问",
                   404: "接口或模型不存在", 408: "请求超时", 429: "触发限流，请稍后重试",
                   500: "服务端错误", 502: "网关错误", 503: "服务不可用", 504: "网关超时"}
        return f"{mapping.get(status, '请求失败')}（HTTP {status}）：{snippet}"

    def _http_transport(self, url: str, headers: dict, body: dict, timeout: float):
        data = json.dumps(body, ensure_ascii=False).encode("utf-8")
        req = urllib.request.Request(url, data=data, headers=headers, method="POST")
        try:
            with _direct_opener().open(req, timeout=timeout) as resp:
                return resp.status, resp.read().decode("utf-8", "replace")
        except urllib.error.HTTPError as exc:
            return exc.code, exc.read().decode("utf-8", "replace")
        except urllib.error.URLError as exc:
            raise ApiError(f"本地千问网络不可用：{redact_secrets(str(exc.reason))}") from exc

    def _http_get_transport(self, url: str, headers: dict, timeout: float):
        req = urllib.request.Request(url, headers=headers, method="GET")
        try:
            with _direct_opener().open(req, timeout=timeout) as resp:
                return resp.status, resp.read().decode("utf-8", "replace")
        except urllib.error.HTTPError as exc:
            return exc.code, exc.read().decode("utf-8", "replace")
        except urllib.error.URLError as exc:
            raise ApiError(f"本地千问网络不可用：{redact_secrets(str(exc.reason))}") from exc