"""Run the academy staff bot:  python main.py"""
from __future__ import annotations

import asyncio
import logging
import sys

from bot.config import load_settings
from bot.runner import run


def main() -> None:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s",
                        stream=sys.stdout)
    logging.getLogger("httpx").setLevel(logging.WARNING)
    logging.getLogger("aiogram.event").setLevel(logging.WARNING)
    settings = load_settings()
    try:
        asyncio.run(run(settings))
    except (KeyboardInterrupt, SystemExit):
        pass


if __name__ == "__main__":
    main()
