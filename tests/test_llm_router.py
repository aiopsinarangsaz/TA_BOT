"""Model router over a local HTTP transport: key rotation, cooldowns, JSON repair, provider config."""
from __future__ import annotations

import json

import httpx
import pytest

from bot.config import Provider, Settings, _providers_from_env
from bot.llm.router import LLMRouter, LLMUnavailable

pytestmark = pytest.mark.asyncio


def settings(*providers: Provider) -> Settings:
    return Settings(providers=providers, llm_max_wait=1, llm_timeout=5)


def reply(content: str) -> httpx.Response:
    return httpx.Response(200, json={"choices": [{"message": {"content": content}}]})


async def test_rate_limited_key_is_skipped_and_auth_failure_cools_every_model_of_that_key():
    seen: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        key = request.headers["authorization"].split()[-1]
        body = json.loads(request.content)
        seen.append(f"{key}:{body['model']}")
        if key == "k1":
            return httpx.Response(429, headers={"retry-after": "120"}, text="rate limited")
        if key == "k2":
            return httpx.Response(403, text="forbidden")
        return reply('{"ok": true}')

    r = LLMRouter(settings(Provider("a", "https://m.test/v1", "k1", "m1"),
                           Provider("b", "https://m.test/v1", "k2", "m1"),
                           Provider("c", "https://m.test/v1", "k2", "m2"),
                           Provider("d", "https://m.test/v1", "k3", "m1")),
                  transport=httpx.MockTransport(handler))
    assert await r.chat_json([{"role": "user", "content": "x"}]) == {"ok": True}
    assert seen[:2] == ["k1:m1", "k2:m1"] and seen[-1] == "k3:m1"
    assert "k2:m2" not in seen, "a key refused with 403 must not be retried on another model"
    seen.clear()
    assert await r.chat_json([{"role": "user", "content": "y"}]) == {"ok": True}
    assert seen == ["k3:m1"], "cooled endpoints are not called again"
    await r.close()


async def test_non_json_answer_is_repaired_once():
    calls = []

    def handler(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content)
        calls.append(body)
        if len(calls) == 1:
            return reply("Sure! Here it is: {\"intent\": \"show_today\", ")
        return reply('```json\n{"intent": "show_today"}\n```')

    r = LLMRouter(settings(Provider("a", "https://m.test/v1", "k", "m")), transport=httpx.MockTransport(handler))
    assert await r.chat_json([{"role": "user", "content": "x"}]) == {"intent": "show_today"}
    assert len(calls) == 2 and "Repair this into valid JSON" in calls[1]["messages"][1]["content"]
    assert calls[0]["response_format"] == {"type": "json_object"}
    await r.close()


async def test_everything_down_raises_a_readable_error():
    def handler(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("proxy refused")

    r = LLMRouter(settings(Provider("a", "https://m.test/v1", "k", "m")), transport=httpx.MockTransport(handler))
    with pytest.raises(LLMUnavailable):
        await r.chat([{"role": "user", "content": "x"}])
    await r.close()


async def test_provider_config_from_env(monkeypatch):
    monkeypatch.setenv("LLM_PROVIDERS", json.dumps([
        {"name": "main", "base_url": "https://a.test/v1/", "api_key": "x", "model": "big", "roles": ["strong"]},
        {"base_url": "https://b.test/v1", "model": "small", "roles": "fast"}]))
    monkeypatch.setenv("GROQ_API_KEYS", "g1,g2")
    monkeypatch.setenv("TEXT_MODELS", "t1,t2")
    monkeypatch.setenv("VISION_MODELS", "v1")
    monkeypatch.setenv("AUDIO_MODELS", "")
    ps = _providers_from_env()
    assert ps[0].base_url == "https://a.test/v1" and ps[0].roles == ("strong",)
    assert ps[1].name == "provider2" and ps[1].roles == ("fast",)
    groq = [p for p in ps if p.name.startswith("groq")]
    assert [(p.api_key, p.model, p.roles) for p in groq] == [
        ("g1", "t1", ("fast", "strong")), ("g2", "t1", ("fast", "strong")),
        ("g1", "t2", ("fast",)), ("g2", "t2", ("fast",)),
        ("g1", "v1", ("vision",)), ("g2", "v1", ("vision",))]


async def test_region_block_is_reported_as_such_not_as_rate_limit():
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(403, json={"error": {"message": "Access denied. Please check your network settings."}})

    r = LLMRouter(settings(Provider("a", "https://m.test/v1", "k1", "m"), Provider("b", "https://m.test/v1", "k2", "m")),
                  transport=httpx.MockTransport(handler))
    with pytest.raises(LLMUnavailable) as e:
        await r.chat([{"role": "user", "content": "x"}])
    assert "Access denied" in str(e.value) and "VPN" in str(e.value) and "سقف" not in str(e.value)
    await r.close()
