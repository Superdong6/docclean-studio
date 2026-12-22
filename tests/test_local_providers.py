"""Local OpenAI-compatible Qwen client, provider choice and cache keys (no network)."""
from __future__ import annotations
import json
import pytest
import docclean.ai.qwen as qwen_mod
from docclean.ai.client import DeepSeekClient, RemoteAssist
from docclean.ai.providers import build_llm_client, llm_provider, provider_model, provider_name
from docclean.ai.qwen import QwenClient
from docclean.cache import ConversionCache, rules_fingerprint
from docclean.config.settings import Settings
from docclean.errors import ApiError, SchemaError
SCHEMA = {'type': 'object', 'required': ['category', 'confidence'],
          'properties': {'category': {'type': 'string', 'enum': ['law', 'policy']},
                         'confidence': {'type': 'number'}}}
class Cred:
    def __init__(self, key=''): self.key = key
    def get(self): return self.key
def _reply(content, finish='stop'):
    return json.dumps({'choices': [{'message': {'content': content}, 'finish_reason': finish}],
                       'usage': {'prompt_tokens': 20, 'completion_tokens': 6}}, ensure_ascii=False)
def test_qwen_chat_json_uses_same_contract_with_schema_and_no_required_key():
    calls = []
    def transport(url, headers, body, timeout):
        calls.append((url, headers, body, timeout))
        return 200, _reply('```json\n{"category":"law","confidence":0.91}\n```')
    client = QwenClient({'base_url': 'http://127.0.0.1:9000/v1/', 'model': 'qwen-test',
                         'max_tokens': 321, 'context_tokens': 100000},
                        credential=Cred(), transport=transport)
    assert client.configured() is True
    result = client.chat_json('请只输出 JSON', SCHEMA, purpose='测试')
    assert result.value == {'category': 'law', 'confidence': 0.91}
    url, headers, body, timeout = calls[0]
    assert url == 'http://127.0.0.1:9000/v1/chat/completions'
    assert 'Authorization' not in headers
    assert body['model'] == 'qwen-test' and body['max_tokens'] == 321
    assert body['temperature'] == 0.0 and body['stream'] is False
    assert body['chat_template_kwargs'] == {'enable_thinking': False}
    fmt = body['response_format']
    assert fmt['type'] == 'json_schema' and fmt['json_schema']['schema'] == SCHEMA
    assert body['messages'][0]['role'] == 'system'
    assert any('请只输出 JSON' in m['content'] for m in body['messages'] if m['role'] == 'user')
def test_qwen_optional_key_used_but_never_leaks_in_error_or_last_error(monkeypatch):
    secret = 'qwen-SECRET-value-do-not-print'
    seen = {}
    def bad(url, headers, body, timeout):
        seen.update(headers)
        raise ApiError('local service rejected key ' + secret)
    client = QwenClient({'base_url':'http://127.0.0.1:9000/v1','max_retries':0},
                        credential=Cred(secret), transport=bad)
    with pytest.raises(ApiError) as exc:
        client.chat_json('x', SCHEMA)
    assert seen.get('Authorization') == 'Bearer ' + secret
    assert secret not in str(exc.value) and secret not in client.last_error
from types import SimpleNamespace
def test_qwen_invalid_json_retries_then_schema_error_and_valid_retry(monkeypatch):
    monkeypatch.setattr(qwen_mod.time, 'sleep', lambda _s: None)
    replies = ['not-json', json.dumps({'category':'law','confidence':0.7})]
    count = {'n': 0}
    def eventually(url, headers, body, timeout):
        out = replies[count['n']]; count['n'] += 1
        return 200, _reply(out)
    client = QwenClient({'base_url':'http://127.0.0.1:9000/v1','max_retries':1},
                        credential=Cred(), transport=eventually)
    assert client.chat_json('x', SCHEMA).value['confidence'] == 0.7
    assert count['n'] == 2
    count['n'] = 0; replies[:] = ['not-json', 'not-json']
    with pytest.raises(SchemaError):
        client.chat_json('x', SCHEMA)
    assert count['n'] == 2
def test_qwen_context_over_budget_fails_immediately_without_transport():
    def must_not_call(*args): raise AssertionError('over-budget request must not be sent')
    client = QwenClient({'base_url':'http://127.0.0.1:9000/v1','max_retries':4,
                         'context_tokens':128,'max_tokens':64},
                         credential=Cred(), transport=must_not_call)
    with pytest.raises(ApiError) as exc:
        client.chat_json('x' * 5000, SCHEMA)
    assert getattr(exc.value, 'code', '') == 'CONTEXT_LIMIT'
def test_qwen_models_discovery_and_connection(monkeypatch):
    status = {'v': 200}
    def models(url, headers, timeout):
        assert url == 'http://127.0.0.1:9000/v1/models'
        payload = {'data':[{'id':'qwen-test','max_model_len':65536}]} if status['v'] == 200 else {'data':[{'id':'other'}]}
        return status['v'], json.dumps(payload)
    client = QwenClient({'base_url':'http://127.0.0.1:9000/v1','model':'qwen-test',
                         'context_tokens':262144}, credential=Cred(), models_transport=models)
    ok, message, limit = client.discover_model()
    assert ok and limit == 65536 and '65536' in message and client._effective_context() == 65536
    ok2, message2 = client.test_connection()
    assert ok2 and '连接成功' in message2
    status['v'] = 200; client.model = 'missing'
    assert client.discover_model()[0] is False
def test_provider_selection_builds_existing_deepseek_or_local_qwen():
    base = Settings().raw()
    assert llm_provider(base) == 'deepseek' and provider_name(base) == 'DeepSeek'
    assert isinstance(build_llm_client(base), DeepSeekClient)
    local = Settings({'llm': {'provider':'local_qwen'},
                      'qwen': {'base_url':'http://127.0.0.1:9000/v1','model':'qwen-test'}}).raw()
    client = build_llm_client(local, transport=lambda *a: (500, ''))
    assert isinstance(client, QwenClient) and client.configured() and client.model == 'qwen-test'
    assert provider_name(local) == '本地千问' and provider_model(local) == 'qwen-test'
    invalid = Settings({'llm': {'provider':'local_qwen'}, 'qwen': {'base_url':'not-a-url'}}).raw()
    assert build_llm_client(invalid).configured() is False
def test_remote_assist_accepts_qwen_client_and_is_provider_neutral():
    client = QwenClient({'base_url':'http://127.0.0.1:9000/v1'}, credential=Cred(),
                        transport=lambda *a: (200, _reply('{"category":"law","confidence":0.8,"reason":"法规体例","evidence":["第一条 为规范"]}')))
    assist = RemoteAssist(client, {}, offline=False, sensitive=False, consent=True)
    assert assist.classify('法规文本')['category'] == 'law'
    bad = QwenClient({'base_url':'bad'}, credential=Cred())
    with pytest.raises(Exception) as exc:
        RemoteAssist(bad, {}, offline=False, sensitive=False, consent=True).classify('x')
    assert '未配置' in str(exc.value)
def test_cache_fingerprints_change_for_provider_model_and_local_mineru_settings(tmp_path):
    ds = Settings().raw(); local = Settings({'llm': {'provider':'local_qwen'}}).raw()
    assert rules_fingerprint(ds) != rules_fingerprint(local)
    local2 = Settings({'llm': {'provider':'local_qwen'}, 'qwen': {'model':'other-qwen'}}).raw()
    assert rules_fingerprint(local) != rules_fingerprint(local2)
    ds2 = Settings({'qwen': {'model':'other-qwen'}}).raw()
    assert rules_fingerprint(ds) == rules_fingerprint(ds2)
    official = Settings({'mineru': {'service':'official'}}).raw()
    localm = Settings({'mineru': {'service':'local_http', 'local':{'base_url':'http://127.0.0.1:8093'}}}).raw()
    cache = ConversionCache(tmp_path)
    assert cache.key_for('sha','.docx',official,mineru_cloud=True) != cache.key_for('sha','.docx',localm,mineru_cloud=True)
def test_checked_in_local_endpoint_defaults_are_loopback_with_official_defaults():
    """Public source defaults must not embed an internal LAN address."""
    from urllib.parse import urlparse
    default = Settings().raw()
    assert default['llm']['provider'] == 'deepseek'
    assert default['mineru']['service'] == 'official'
    hosts = [urlparse(default['qwen']['base_url']).hostname,
             urlparse(default['mineru']['local']['base_url']).hostname]
    assert hosts == ['127.0.0.1', '127.0.0.1']
