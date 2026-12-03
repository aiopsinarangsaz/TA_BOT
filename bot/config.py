"""Runtime settings, read from environment variables (.env)."""
from __future__ import annotations

import json
import os
from dataclasses import dataclass, field
from pathlib import Path

from dotenv import load_dotenv


def _csv(name: str, default: str = "") -> list[str]:
    return [x.strip() for x in os.getenv(name, default).split(",") if x.strip()]


def _int(name: str, default: int) -> int:
    try:
        return int(os.getenv(name, str(default)).strip())
    except ValueError:
        return default


def _bool(name: str, default: bool) -> bool:
    v = os.getenv(name)
    if v is None:
        return default
    return v.strip().lower() in ("1", "true", "yes", "on")


GROQ_URL = "https://api.groq.com/openai/v1"


@dataclass(frozen=True)
class Provider:
    """One OpenAI-compatible endpoint. roles: fast, strong, vision, audio."""
    name: str
    base_url: str
    api_key: str
    model: str
    roles: tuple[str, ...] = ("fast", "strong")


@dataclass(frozen=True)
class Settings:
    bot_token: str = ""
    admin_ids: frozenset[int] = frozenset()
    database_url: str = "sqlite+aiosqlite:///data/academy.db"
    data_dir: Path = Path("data")
    timezone: str = "Asia/Tehran"
    telegram_proxy: str | None = None
    telegram_api_base: str | None = None
    providers: tuple[Provider, ...] = ()
    llm_proxy: str | None = None
    llm_max_wait: int = 25
    llm_timeout: int = 120
    max_input_chars: int = 40000
    reasoning_effort: str = "medium"
    # scheduler (minutes unless noted)
    remind_before_min: int = 30
    ask_after_start_min: int = 5
    late_threshold_min: int = 5
    report_after_end_min: int = 10
    not_reported_after_min: int = 120
    verify_timeout_hours: int = 24
    explanation_timeout_hours: int = 48
    digest_hour: int = 21
    content_reminders: bool = True
    content_lock_hours: int = 24
    scheduler_enabled: bool = True
    demo_mode: bool = False
    extra: dict = field(default_factory=dict)

    @property
    def llm_enabled(self) -> bool:
        return bool(self.providers)


def _providers_from_env() -> tuple[Provider, ...]:
    out: list[Provider] = []
    raw = os.getenv("LLM_PROVIDERS", "").strip()
    if raw:
        for i, p in enumerate(json.loads(raw)):
            roles = p.get("roles") or [p.get("kind", "fast")]
            if isinstance(roles, str):
                roles = [roles]
            out.append(Provider(
                name=p.get("name") or f"provider{i + 1}",
                base_url=p["base_url"].rstrip("/"),
                api_key=p.get("api_key", ""),
                model=p["model"],
                roles=tuple(r.strip() for r in roles),
            ))
    # Compatibility with the previous bot's variables.
    keys = _csv("GROQ_API_KEYS") or _csv("GROQ_API_KEY")
    if keys:
        text_models = _csv("TEXT_MODELS", "openai/gpt-oss-120b,llama-3.3-70b-versatile")
        vision_models = _csv("VISION_MODELS", "meta-llama/llama-4-scout-17b-16e-instruct")
        audio_models = _csv("AUDIO_MODELS", "whisper-large-v3-turbo")
        for m_i, model in enumerate(text_models):
            for k_i, key in enumerate(keys):
                out.append(Provider(f"groq{k_i + 1}", GROQ_URL, key, model,
                                    ("fast", "strong") if m_i == 0 else ("fast",)))
        for model in vision_models:
            for k_i, key in enumerate(keys):
                out.append(Provider(f"groq{k_i + 1}", GROQ_URL, key, model, ("vision",)))
        for model in audio_models:
            for k_i, key in enumerate(keys):
                out.append(Provider(f"groq{k_i + 1}", GROQ_URL, key, model, ("audio",)))
    for i, p in enumerate(json.loads(os.getenv("EXTRA_PROVIDERS_JSON") or "[]")):
        kind = p.get("kind", "text")
        roles = ("fast", "strong") if kind == "text" else (kind,)
        out.append(Provider(p.get("name", f"extra{i + 1}"), p["base_url"].rstrip("/"), p.get("api_key", ""),
                            p["model"], roles))
    return tuple(out)


def env_file() -> Path | None:
    """.env in the current folder, else next to main.py."""
    for p in (Path.cwd() / ".env", Path(__file__).resolve().parent.parent / ".env"):
        if p.is_file():
            return p
    return None


def load_settings(require_token: bool = True) -> Settings:
    path = env_file()
    if path is not None:
        load_dotenv(path, encoding="utf-8-sig")  # tolerate a BOM added by Windows editors
    token = os.getenv("BOT_TOKEN", "").strip()
    if require_token and not token:
        raise SystemExit("BOT_TOKEN is not set in .env")
    data_dir = Path(os.getenv("DATA_DIR", "data")).resolve()
    data_dir.mkdir(parents=True, exist_ok=True)
    db_url = os.getenv("DATABASE_URL", "").strip() or f"sqlite+aiosqlite:///{(data_dir / 'academy.db').as_posix()}"
    admins = frozenset(int(x) for x in _csv("ADMIN_IDS") if x.lstrip("-").isdigit())
    return Settings(
        bot_token=token,
        admin_ids=admins,
        database_url=db_url,
        data_dir=data_dir,
        timezone=os.getenv("TIMEZONE", "Asia/Tehran"),
        telegram_proxy=os.getenv("TELEGRAM_PROXY", "").strip() or None,
        telegram_api_base=os.getenv("TELEGRAM_API_BASE", "").strip() or None,
        providers=_providers_from_env(),
        llm_proxy=os.getenv("LLM_PROXY", "").strip() or None,
        llm_max_wait=_int("LLM_MAX_WAIT_SECONDS", _int("MAX_WAIT_SECONDS", 25)),
        llm_timeout=_int("LLM_TIMEOUT_SECONDS", 120),
        max_input_chars=_int("MAX_INPUT_CHARS", 40000),
        reasoning_effort=os.getenv("REASONING_EFFORT", "medium"),
        remind_before_min=_int("REMIND_BEFORE_MIN", 30),
        ask_after_start_min=_int("ASK_AFTER_START_MIN", 5),
        late_threshold_min=_int("LATE_THRESHOLD_MIN", 5),
        report_after_end_min=_int("REPORT_AFTER_END_MIN", 10),
        not_reported_after_min=_int("NOT_REPORTED_AFTER_MIN", 120),
        verify_timeout_hours=_int("VERIFY_TIMEOUT_HOURS", 24),
        explanation_timeout_hours=_int("EXPLANATION_TIMEOUT_HOURS", 48),
        digest_hour=_int("DIGEST_HOUR", 21),
        content_reminders=_bool("CONTENT_REMINDERS", True),
        content_lock_hours=_int("SESSION_LOCK_HOURS", 24),
        scheduler_enabled=_bool("SCHEDULER_ENABLED", True),
        demo_mode=_bool("DEMO_MODE", False),
    )
