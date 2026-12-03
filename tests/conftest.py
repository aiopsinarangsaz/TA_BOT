from __future__ import annotations

import os
import sys

import pytest_asyncio

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from bot.app import App  # noqa: E402
from bot.config import Settings  # noqa: E402


class FakeLLM:
    """Scripted stand-in for the language model: returns canned JSON per task. Used only in tests."""

    enabled = True

    def __init__(self):
        self.calls: list[dict] = []
        self.responses: dict[str, object] = {}

    def has(self, role):
        return True

    async def close(self):
        pass

    async def chat_json(self, messages, **kw):
        sys_prompt = messages[0]["content"]
        self.calls.append({"system": sys_prompt[:200], "user": messages[-1]["content"]})
        for key, resp in self.responses.items():
            if key in sys_prompt:
                return resp(messages) if callable(resp) else resp
        return {}

    async def chat(self, messages, **kw):
        import json
        return json.dumps(await self.chat_json(messages, **kw), ensure_ascii=False)


@pytest_asyncio.fixture
async def app(tmp_path):
    s = Settings(database_url=f"sqlite+aiosqlite:///{tmp_path / 'test.db'}", data_dir=tmp_path,
                 scheduler_enabled=False)
    a = App(s, llm=FakeLLM())
    await a.init()
    yield a
    await a.close()
