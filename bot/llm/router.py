"""Router over OpenAI-compatible endpoints: key rotation, fallback models, cooldown on rate limits."""
from __future__ import annotations

import asyncio
import json
import logging
import re
import time
from dataclasses import dataclass

import httpx

from ..config import GROQ_URL, Provider, Settings

log = logging.getLogger("llm")


class LLMError(Exception):
    ...


class LLMBadRequest(LLMError):
    ...


class LLMUnavailable(LLMError):
    ...


@dataclass(eq=False)
class Endpoint:
    p: Provider
    cooldown_until: float = 0.0
    blocked: str = ""  # why the provider refused (403/401), shown instead of a rate-limit message

    def cool(self, secs: float) -> None:
        self.cooldown_until = time.monotonic() + secs

    @property
    def is_groq(self) -> bool:
        return self.p.base_url == GROQ_URL

    def __repr__(self) -> str:
        return f"{self.p.name}:{self.p.model}"


def extract_json(text: str) -> dict:
    t = re.sub(r"^```(?:json)?|```$", "", (text or "").strip(), flags=re.M).strip()
    try:
        v = json.loads(t)
        if isinstance(v, dict):
            return v
    except json.JSONDecodeError:
        pass
    a, b = t.find("{"), t.rfind("}")
    if a == -1 or b <= a:
        raise ValueError("no json object found")
    return json.loads(t[a:b + 1])


class LLMRouter:
    def __init__(self, s: Settings, transport: httpx.AsyncBaseTransport | None = None):
        self.s = s
        self.by_role: dict[str, list[Endpoint]] = {"fast": [], "strong": [], "vision": [], "audio": []}
        for p in s.providers:
            ep = Endpoint(p)
            for r in p.roles:
                self.by_role.setdefault(r, []).append(ep)
        self._rr: dict[str, int] = {}
        kw: dict = {"timeout": httpx.Timeout(s.llm_timeout, connect=15)}
        if transport is not None:
            kw["transport"] = transport
        elif s.llm_proxy:
            kw["proxy"] = s.llm_proxy
        self.http = httpx.AsyncClient(**kw)

    @property
    def enabled(self) -> bool:
        return bool(self.by_role.get("fast") or self.by_role.get("strong"))

    def has(self, role: str) -> bool:
        return bool(self.by_role.get(role))

    async def close(self) -> None:
        await self.http.aclose()

    def _pool(self, role: str) -> list[Endpoint]:
        pool = self.by_role.get(role) or []
        if not pool and role == "strong":
            pool = self.by_role.get("fast") or []
        if not pool and role == "fast":
            pool = self.by_role.get("strong") or []
        return pool

    async def _acquire(self, role: str, skip: set) -> Endpoint:
        pool = self._pool(role)
        deadline = time.monotonic() + self.s.llm_max_wait
        while True:
            now, soonest = time.monotonic(), None
            start = self._rr.get(role, 0)
            for j in range(len(pool)):
                ep = pool[(start + j) % len(pool)]
                if ep in skip:
                    continue
                if ep.cooldown_until <= now:
                    self._rr[role] = (start + j + 1) % max(len(pool), 1)
                    return ep
                soonest = ep.cooldown_until if soonest is None else min(soonest, ep.cooldown_until)
            if soonest is None:
                raise LLMUnavailable("هیچ مدل زبانی برای این کار تنظیم نشده یا همه در دسترس نیستند.")
            if soonest > deadline:
                reasons = {ep.blocked for ep in pool if ep not in skip and ep.cooldown_until > now}
                if reasons and "" not in reasons:
                    raise LLMUnavailable("سرویس مدل دسترسی را رد کرد (" + "؛ ".join(sorted(reasons))[:200] + ")؛ "
                                         "کلید یا آی‌پی/منطقه اینترنت (VPN) را بررسی کنید.")
                raise LLMUnavailable("همه مدل‌ها موقتاً به سقف محدودیت خورده‌اند؛ چند دقیقه بعد دوباره تلاش کنید.")
            await asyncio.sleep(max(0.2, soonest - now) + 0.2)

    @staticmethod
    def _retry_after(r: httpx.Response) -> float:
        h = r.headers.get("retry-after")
        if h:
            try:
                return min(max(float(h), 1.0), 86400.0)
            except ValueError:
                pass
        m = re.search(r"try again in ([0-9hms.]+)", r.text)
        if m:
            secs = 0.0
            for num, unit in re.findall(r"(\d+(?:\.\d+)?)(ms|h|m|s)", m.group(1)):
                secs += float(num) * {"ms": 0.001, "s": 1, "m": 60, "h": 3600}[unit]
            return min(max(secs, 1.0), 86400.0)
        return 30.0

    def _on_error(self, ep: Endpoint, r: httpx.Response, skip: set) -> None:
        code, body = r.status_code, r.text[:800]
        low = body.lower()
        log.warning("%r -> HTTP %s: %s", ep, code, body[:200])
        if code == 429:
            ep.cool(self._retry_after(r))
        elif code in (401, 403):
            why = f"HTTP {code}: " + (re.search(r'"message"\s*:\s*"([^"]{0,120})', body) or re.search(r"(.{0,80})", body)).group(1)
            for pool in self.by_role.values():
                for e in pool:
                    if e.p.api_key == ep.p.api_key and e.p.base_url == ep.p.base_url:
                        e.cool(3600)
                        e.blocked = why
        elif code == 404 or any(x in low for x in ("decommission", "model_not_found", "does not exist")):
            ep.cool(6 * 3600)
        elif code == 413 or any(x in low for x in ("too large", "context length", "reduce the length", "maximum context")):
            skip.add(ep)
        elif code >= 500 or code == 408:
            ep.cool(20)
        elif code == 400:
            raise LLMBadRequest(body)
        else:
            ep.cool(10)

    async def _call(self, role: str, build):
        skip: set = set()
        total = len(self._pool(role))
        if not total:
            raise LLMUnavailable("مدل زبانی تنظیم نشده است (LLM_PROVIDERS).")
        last = None
        for _ in range(total * 3 + 2):
            ep = await self._acquire(role, skip)
            try:
                r = await build(ep)
            except (httpx.TimeoutException, httpx.TransportError) as e:
                ep.cool(15)
                last = e
                log.warning("%r transport error: %r", ep, e)
                continue
            if r.status_code == 200:
                ep.blocked = ""
                return ep, r
            self._on_error(ep, r, skip)
            last = f"{ep!r} HTTP {r.status_code}"
        raise LLMUnavailable(f"ارتباط با مدل زبانی برقرار نشد: {last}")

    async def chat(self, messages: list, *, role: str = "fast", json_mode: bool = False, effort: str | None = None,
                   max_tokens: int = 4000, temperature: float = 0.3) -> str:
        eff = effort or self.s.reasoning_effort
        for _ in range(2):
            async def build(ep: Endpoint):
                p = {"model": ep.p.model, "messages": messages, "temperature": temperature}
                p["max_completion_tokens" if ep.is_groq else "max_tokens"] = max_tokens
                if json_mode:
                    p["response_format"] = {"type": "json_object"}
                if "gpt-oss" in ep.p.model:
                    p["reasoning_effort"] = eff
                headers = {"Authorization": f"Bearer {ep.p.api_key}"} if ep.p.api_key else {}
                return await self.http.post(f"{ep.p.base_url}/chat/completions", headers=headers, json=p)

            ep, r = await self._call(role, build)
            try:
                choice = r.json()["choices"][0]
                text = (choice["message"].get("content") or "").strip()
            except (ValueError, KeyError, IndexError, TypeError):
                text = ""
            if text:
                return text
            log.warning("%r returned empty content; retrying lighter", ep)
            eff, max_tokens = "low", int(max_tokens * 1.5)
        raise LLMError("مدل پاسخ خالی برگرداند.")

    async def chat_json(self, messages: list, **kw) -> dict:
        try:
            txt = await self.chat(messages, json_mode=True, **kw)
        except LLMBadRequest:
            txt = await self.chat(messages, json_mode=False, **kw)
        try:
            return extract_json(txt)
        except ValueError:
            fix = await self.chat(
                [{"role": "system", "content": "Return ONLY a valid minified JSON object. No prose."},
                 {"role": "user", "content": "Repair this into valid JSON, keep all content:\n" + txt[:15000]}],
                temperature=0, max_tokens=kw.get("max_tokens", 4000))
            return extract_json(fix)

    async def vision(self, prompt: str, data_url: str, max_tokens: int = 3000) -> str:
        msgs = [{"role": "user", "content": [{"type": "text", "text": prompt},
                                             {"type": "image_url", "image_url": {"url": data_url}}]}]
        return await self.chat(msgs, role="vision", max_tokens=max_tokens, temperature=0.1)

    async def transcribe(self, data: bytes, filename: str, language: str | None = "fa") -> str:
        async def build(ep: Endpoint):
            form = {"model": ep.p.model, "response_format": "json", "temperature": "0"}
            if language:
                form["language"] = language
            headers = {"Authorization": f"Bearer {ep.p.api_key}"} if ep.p.api_key else {}
            return await self.http.post(f"{ep.p.base_url}/audio/transcriptions", headers=headers, data=form,
                                        files={"file": (filename, data)})

        _, r = await self._call("audio", build)
        return (r.json().get("text") or "").strip()
