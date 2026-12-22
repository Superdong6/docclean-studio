"""DeepSeek Chat Completions 客户端（仅标准库 HTTP，集中配置）。"""

from __future__ import annotations

import base64
import getpass
import json
import os
import re
import time
import urllib.error
import urllib.request
from dataclasses import dataclass, field
from pathlib import Path

from ..errors import ApiError, RemoteDisabledError, SchemaError, SettingsError
from ..utils import redact_secrets
from .prompts import (
    BLOCK_KEYWORD_SCHEMA, CLASSIFY_SCHEMA, ISSUE_SCHEMA, KEYWORD_SCHEMA, METADATA_SCHEMA,
    SYSTEM_PROMPT, TRANSLATE_SCHEMA, block_keyword_prompt, classify_prompt, issue_prompt,
    keyword_prompt, metadata_prompt, translate_prompt,
)

DEFAULT_BASE_URL = "https://api.deepseek.com"
DEFAULT_CHAT_PATH = "/chat/completions"
DEFAULT_MODEL = "deepseek-flash"
KEY_ENV = "DEEPSEEK_API_KEY"


def _import_keyring():
    try:
        import keyring  # type: ignore
        return keyring
    except Exception:
        return None


class CredentialStore:
    """密钥存储：环境变量 > keyring > Windows DPAPI 加密文件；绝不写明文。"""

    SERVICE = "DocCleanStudio/DeepSeek"
    ACCOUNT = "api_key"

    def __init__(self, app_dir: str | Path | None = None):
        if app_dir:
            base = Path(app_dir)
        else:
            from ..config.settings import default_config_dir
            base = default_config_dir()
        self.path = base / "secret.bin"

    def get(self) -> str:
        env = os.environ.get(KEY_ENV, "").strip()
        if env:
            return env
        kr = _import_keyring()
        if kr is not None:
            try:
                value = kr.get_password(self.SERVICE, self.ACCOUNT)
                if value:
                    return value
            except Exception:
                pass
        if self.path.exists():
            try:
                return _dpapi_unprotect(self.path.read_bytes()).decode("utf-8")
            except Exception:
                return ""
        return ""

    def set(self, value: str) -> None:
        value = (value or "").strip()
        if not value:
            self.delete()
            return
        kr = _import_keyring()
        if kr is not None:
            try:
                kr.set_password(self.SERVICE, self.ACCOUNT, value)
                return
            except Exception:
                pass
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            self.path.write_bytes(_dpapi_protect(value.encode("utf-8")))
        except OSError as exc:
            raise SettingsError(
                f"DeepSeek 密钥保存失败：无法写入 {self.path.parent}（{exc}）。"
                "请检查目录权限，或设置环境变量 DOCCLEAN_CONFIG_DIR 指向可写目录。",
                detail=str(exc)) from exc
        try:
            os.chmod(self.path, 0o600)
        except Exception:
            pass

    def delete(self) -> None:
        kr = _import_keyring()
        if kr is not None:
            try:
                kr.delete_password(self.SERVICE, self.ACCOUNT)
            except Exception:
                pass
        if self.path.exists():
            try:
                self.path.unlink()
            except Exception:
                pass

    def source(self) -> str:
        if os.environ.get(KEY_ENV, "").strip():
            return "环境变量 DEEPSEEK_API_KEY"
        if _import_keyring() is not None:
            try:
                if _import_keyring().get_password(self.SERVICE, self.ACCOUNT):
                    return "系统密钥库"
            except Exception:
                pass
        if self.path.exists():
            return "Windows DPAPI 加密文件"
        return "未配置"


def _dpapi_protect(data: bytes) -> bytes:
    import ctypes
    from ctypes import wintypes

    class DATA_BLOB(ctypes.Structure):
        _fields_ = [("cbData", wintypes.DWORD), ("pbData", ctypes.POINTER(ctypes.c_char))]

    def blob(raw: bytes) -> DATA_BLOB:
        buf = ctypes.create_string_buffer(raw, len(raw))
        return DATA_BLOB(len(raw), ctypes.cast(buf, ctypes.POINTER(ctypes.c_char)))

    crypt32 = ctypes.windll.crypt32  # type: ignore[attr-defined]
    out = DATA_BLOB()
    if not crypt32.CryptProtectData(ctypes.byref(blob(data)), None, None, None, None, 0, ctypes.byref(out)):
        raise OSError("CryptProtectData 失败")
    return ctypes.string_at(out.pbData, out.cbData)


def _dpapi_unprotect(data: bytes) -> bytes:
    import ctypes
    from ctypes import wintypes

    class DATA_BLOB(ctypes.Structure):
        _fields_ = [("cbData", wintypes.DWORD), ("pbData", ctypes.POINTER(ctypes.c_char))]

    def blob(raw: bytes) -> DATA_BLOB:
        buf = ctypes.create_string_buffer(raw, len(raw))
        return DATA_BLOB(len(raw), ctypes.cast(buf, ctypes.POINTER(ctypes.c_char)))

    crypt32 = ctypes.windll.crypt32  # type: ignore[attr-defined]
    out = DATA_BLOB()
    if not crypt32.CryptUnprotectData(ctypes.byref(blob(data)), None, None, None, None, 0, ctypes.byref(out)):
        raise OSError("CryptUnprotectData 失败")
    return ctypes.string_at(out.pbData, out.cbData)


@dataclass
class ChatResult:
    value: dict
    raw_text: str
    model: str
    duration_sec: float
    usage: dict = field(default_factory=dict)


@dataclass
class RemotePreview:
    url: str
    model: str
    purpose: str
    chars: int
    sample: str


class DeepSeekClient:
    def __init__(self, config: dict | None = None, *, credential: CredentialStore | None = None,
                 transport=None, usage_sink=None, balance_transport=None):
        cfg = dict(config or {})
        self.base_url = (cfg.get("base_url") or DEFAULT_BASE_URL).rstrip("/")
        self.chat_path = cfg.get("chat_path") or DEFAULT_CHAT_PATH
        self.model = cfg.get("model") or DEFAULT_MODEL
        self.temperature = float(cfg.get("temperature", 0))
        self.max_tokens = int(cfg.get("max_tokens", 2048))
        self.timeout = float(cfg.get("timeout", 60))
        self.retries = int(cfg.get("max_retries", cfg.get("retries", 2)))
        self.thinking = cfg.get("thinking", "disabled")
        self.reasoning_effort = cfg.get("reasoning_effort", "")
        self.credentials = credential or CredentialStore()
        self.transport = transport or self._http_transport
        # usage_sink(event) 只在成功调用后触发；event 不含提示词或密钥。
        self.usage_sink = usage_sink
        self.balance_transport = balance_transport or self._http_get_transport
        self.last_error = ""

    # ------------------------------------------------------------------
    @property
    def endpoint(self) -> str:
        return self.base_url + self.chat_path

    def api_key(self) -> str:
        return self.credentials.get()

    def configured(self) -> bool:
        return bool(self.api_key())

    def _redact(self, text: str) -> str:
        out = redact_secrets(text)
        key = self.api_key()
        if key:
            out = out.replace(key, "***")
        return out

    def _headers(self) -> dict:
        key = self.api_key()
        if not key:
            raise ApiError("未配置 DeepSeek API Key")
        return {"Authorization": f"Bearer {key}", "Content-Type": "application/json"}

    def test_connection(self) -> tuple[bool, str]:
        if not self.api_key():
            return False, "未配置 API Key"
        try:
            started = time.time()
            body = self._build_body([{"role": "user", "content": "ping, 回复 JSON {\"ok\":true}"}],
                                    response_format=False)
            status, text = self.transport(self.endpoint, self._headers(), body, min(self.timeout, 30))
            if status == 200:
                self._note_usage(text, "连接测试", started)
                return True, f"连接成功（模型 {self.model}）"
            return False, self._explain_status(status, text)
        except Exception as exc:
            return False, redact_secrets(str(exc))

    # ------------------------------------------------------------------
    def preview(self, purpose: str, sample: str) -> RemotePreview:
        return RemotePreview(url=self.endpoint, model=self.model, purpose=purpose,
                             chars=len(sample), sample=sample[:300])

    def _emit_usage(self, result: ChatResult, purpose: str) -> None:
        """通知本地台账；记录失败不能影响模型调用的已有结果。"""
        if self.usage_sink is None or not result.usage:
            return
        try:
            self.usage_sink({"model": result.model, "purpose": purpose or "",
                             "usage": result.usage or {}, "duration_sec": result.duration_sec})
        except Exception:
            pass

    def _note_usage(self, text: str, purpose: str, started: float) -> None:
        """HTTP 200 返回 usage 时立即记一次，重试/后续 Schema 校验失败也已消耗 tokens。"""
        usage = self._usage(text)
        if usage:
            self._emit_usage(ChatResult(value={}, raw_text="", model=self.model,
                                        duration_sec=round(time.time() - started, 2),
                                        usage=usage), purpose)


    def fetch_balance(self) -> dict:
        """GET /user/balance：仅查询当前余额，不返回历史账单。"""
        key = self.api_key()
        if not key:
            raise ApiError("未配置 DeepSeek API Key")
        url = self.base_url + "/user/balance"
        headers = {"Authorization": f"Bearer {key}", "Accept": "application/json"}
        try:
            status, text = self.balance_transport(url, headers, min(self.timeout, 30))
        except ApiError:
            raise
        if status != 200:
            raise ApiError("余额查询失败：" + self._redact(self._explain_status(status, text)),
                           code=f"HTTP-{status}")
        try:
            payload = json.loads(text)
        except (TypeError, ValueError) as exc:
            raise ApiError("余额接口返回非 JSON") from exc
        if not isinstance(payload, dict) or "balance_infos" not in payload:
            raise ApiError("余额接口返回格式异常（缺少 balance_infos）")
        return payload

    def _build_body(self, messages: list[dict], *, response_format: bool = True,
                    schema: dict | None = None) -> dict:
        body: dict = {
            "model": self.model,
            "messages": [{"role": "system", "content": SYSTEM_PROMPT}] + messages,
            "temperature": self.temperature,
            "max_tokens": self.max_tokens,
            "stream": False,
        }
        if response_format:
            body["response_format"] = {"type": "json_object"}
        if self.thinking in ("enabled", "disabled"):
            body["thinking"] = {"type": self.thinking}
        if self.thinking == "enabled" and self.reasoning_effort:
            body["reasoning_effort"] = self.reasoning_effort
        return body

    def chat_json(self, prompt: str, schema: dict, *, purpose: str = "",
                  max_retries: int | None = None) -> ChatResult:
        attempts = (max_retries if max_retries is not None else self.retries) + 1
        last_exc: Exception | None = None
        for attempt in range(attempts):
            started = time.time()
            try:
                body = self._build_body([{"role": "user", "content": prompt}], schema=schema)
                status, text = self.transport(self.endpoint, self._headers(), body, self.timeout)
                if status != 200:
                    raise ApiError(self._explain_status(status, text), code=f"HTTP-{status}")
                self._note_usage(text, purpose, started)
                value, content = self._parse_response(text, schema)
                result = ChatResult(value=value, raw_text=content, model=self.model,
                                    duration_sec=round(time.time() - started, 2),
                                    usage=self._usage(text))
                return result
            except (ApiError, SchemaError, TimeoutError, urllib.error.URLError) as exc:
                last_exc = exc
                self.last_error = self._redact(str(exc))
                if attempt >= attempts - 1:
                    break
                time.sleep(min(2 ** attempt, 8))
        if isinstance(last_exc, SchemaError):
            raise last_exc
        raise ApiError(f"调用 DeepSeek 失败：{self._redact(str(last_exc))}" if last_exc else "调用失败")

    # ------------------------------------------------------------------
    def _parse_response(self, text: str, schema: dict) -> tuple[dict, str]:
        try:
            payload = json.loads(text)
        except json.JSONDecodeError as exc:
            raise ApiError(f"接口返回非 JSON：{exc}") from exc
        choices = payload.get("choices") or []
        if not choices:
            raise ApiError("接口未返回 choices")
        content = (choices[0].get("message") or {}).get("content") or ""
        if not content.strip():
            raise SchemaError("模型返回空内容（JSON Output 偶尔为空，请重试或调整提示词）")
        cleaned = re.sub(r"^\s*```(?:json)?\s*", "", content.strip())
        cleaned = re.sub(r"\s*```\s*$", "", cleaned)
        try:
            value = json.loads(cleaned)
        except json.JSONDecodeError as exc:
            raise SchemaError(f"模型输出不是合法 JSON：{exc}") from exc
        errors = _validate(value, schema)
        if errors:
            raise SchemaError("模型输出未通过 JSON Schema 校验：" + "；".join(errors[:5]))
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
        mapping = {
            400: "请求格式错误", 401: "API Key 无效或已失效", 402: "账户余额不足",
            422: "参数不合法", 429: "触发限流，请稍后重试", 500: "服务端错误",
            503: "服务不可用",
        }
        return f"{mapping.get(status, '请求失败')}（HTTP {status}）：{snippet}"

    @staticmethod
    def _http_transport(url: str, headers: dict, body: dict, timeout: float):
        data = json.dumps(body, ensure_ascii=False).encode("utf-8")
        req = urllib.request.Request(url, data=data, headers=headers, method="POST")
        try:
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                return resp.status, resp.read().decode("utf-8", "replace")
        except urllib.error.HTTPError as exc:
            return exc.code, exc.read().decode("utf-8", "replace")
        except urllib.error.URLError as exc:
            raise ApiError(f"网络不可用：{redact_secrets(str(exc.reason))}") from exc

    @staticmethod
    def _http_get_transport(url: str, headers: dict, timeout: float):
        req = urllib.request.Request(url, headers=headers, method="GET")
        try:
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                return resp.status, resp.read().decode("utf-8", "replace")
        except urllib.error.HTTPError as exc:
            return exc.code, exc.read().decode("utf-8", "replace")
        except urllib.error.URLError as exc:
            raise ApiError(f"网络不可用：{redact_secrets(str(exc.reason))}") from exc


def _validate(value, schema) -> list[str]:
    from ..analysis.schema import validate
    return validate(value, schema)


class RemoteAssist:
    """在隐私闸门之后调用模型，只返回建议，不写成果。"""

    def __init__(self, client, settings: dict, *, offline: bool,
                 sensitive: bool, consent: bool):
        self.client = client
        self.settings = settings or {}
        self.offline = offline
        self.sensitive = sensitive
        self.consent = consent

    def ensure_allowed(self, purpose: str, sample: str) -> None:
        if self.offline:
            raise RemoteDisabledError(f"离线模式下不调用远程模型（{purpose}）")
        if not self.client.configured():
            raise RemoteDisabledError(
                "辅助模型未配置：DeepSeek 需要 API Key，本地千问需要合法的 http(s) 地址")
        if self.sensitive and not self.consent:
            raise RemoteDisabledError("内部/秘密/机密文件默认禁止远程调用，需在单文件层面确认")
        if not self.consent:
            raise RemoteDisabledError("未确认发送范围，已取消远程调用")
        if not sample.strip():
            raise RemoteDisabledError("没有可发送的文本片段")

    def classify(self, sample: str) -> dict:
        self.ensure_allowed("文档分类", sample)
        return self.client.chat_json(classify_prompt(sample), CLASSIFY_SCHEMA,
                                     purpose="文档分类").value

    def metadata(self, sample: str, fields: list[str]) -> dict:
        self.ensure_allowed("元数据候选", sample)
        return self.client.chat_json(metadata_prompt(sample, fields), METADATA_SCHEMA,
                                     purpose="元数据抽取").value

    def keywords(self, chunk: str, context: str = "") -> dict:
        self.ensure_allowed("关键词建议", chunk)
        return self.client.chat_json(keyword_prompt(chunk, context), KEYWORD_SCHEMA,
                                     purpose="关键词").value

    def keywords_blocks(self, blocks: list[dict], context: str = "",
                        feedback: list[str] | None = None) -> dict:
        sample = "\n".join(str(b.get("text") or "") for b in blocks)
        self.ensure_allowed("关键词建议", sample)
        return self.client.chat_json(block_keyword_prompt(blocks, context, feedback),
                                     BLOCK_KEYWORD_SCHEMA, purpose="关键词").value

    def translate_title(self, title: str) -> str:
        self.ensure_allowed("英文名称翻译", title)
        value = self.client.chat_json(translate_prompt(title), TRANSLATE_SCHEMA,
                                      purpose="英文名称翻译").value
        return str((value or {}).get("english_name", "")).strip()

    def issues(self, chunk: str) -> dict:
        self.ensure_allowed("疑点标记", chunk)
        return self.client.chat_json(issue_prompt(chunk), ISSUE_SCHEMA,
                                     purpose="疑点标记").value
