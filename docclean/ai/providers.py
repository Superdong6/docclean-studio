"""模型服务提供方选择：DeepSeek（默认，保留原接口）与本地千问。"""
from __future__ import annotations

from .client import CredentialStore, DeepSeekClient
from .qwen import QwenClient, QwenCredentialStore

LLM_PROVIDERS = {"deepseek": "DeepSeek 官方 API", "local_qwen": "本地/内网千问（OpenAI 兼容）"}
DEFAULT_PROVIDER = "deepseek"


def llm_provider(settings: dict) -> str:
    value = str(((settings or {}).get("llm") or {}).get("provider") or DEFAULT_PROVIDER)
    return value if value in LLM_PROVIDERS else DEFAULT_PROVIDER


def provider_name(settings: dict) -> str:
    return "本地千问" if llm_provider(settings) == "local_qwen" else "DeepSeek"


def provider_model(settings: dict) -> str:
    settings = settings or {}
    if llm_provider(settings) == "local_qwen":
        return str((settings.get("qwen") or {}).get("model") or "")
    return str((settings.get("deepseek") or {}).get("model") or "")


def build_llm_client(settings: dict, *, usage_sink=None, transport=None):
    """构造与 DeepSeekClient.chat_json 同签名的结构化建议客户端。

    DeepSeek 用原客户端与原 CredentialStore，不改变现有行为。
    local_qwen 不要求 API Key（可选 DOCCLEAN_API_KEY / Windows DPAPI）。
    """
    settings = settings or {}
    if llm_provider(settings) == "local_qwen":
        cfg = dict(settings.get("qwen") or {})
        return QwenClient(cfg, credential=QwenCredentialStore(), transport=transport,
                          usage_sink=usage_sink)
    cfg = dict(settings.get("deepseek") or {})
    return DeepSeekClient(cfg, credential=CredentialStore(), transport=transport,
                          usage_sink=usage_sink)


def missing_config_message(settings: dict) -> str:
    if llm_provider(settings) == "local_qwen":
        return "本地千问地址无效：需要 http:// 或 https:// 开头"
    return "未配置 DeepSeek API Key，跳过在线辅助"