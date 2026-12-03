"""Command-line tools for the bot's database.

  python manage.py init                                  create the database tables
  python manage.py create-admin "نام و نام خانوادگی"      add an admin account and print its invite
  python manage.py add-user "نام" --roles teacher,mentor [--phone 0912...]
  python manage.py invite <user id>                      new invite code for an account
  python manage.py users                                 list staff accounts
  python manage.py classes                               list classes
  python manage.py import <file.csv|file.xlsx> [--apply] [--notify]
  python manage.py check-llm                             one short test call to each configured model role
  python manage.py check-telegram                        reach Telegram with BOT_TOKEN (and TELEGRAM_PROXY) and print the bot name
  python manage.py admin-invite                          invite link for the first admin (only while no admin has signed in)
  python manage.py import-old <old bot data folder>      groups/channels and signed-in staff of the previous bot
  python manage.py demo                                  fill a demo database (only with DEMO_MODE=true)
"""
from __future__ import annotations

import argparse
import asyncio
import os
import sys
from pathlib import Path

from sqlalchemy import select

from bot.app import App
from bot.config import load_settings
from bot.db.models import ImportBatch, Klass, User
from bot.ingest import classes_csv
from bot.services import importer, legacy, users
from bot.services.catalog import ROLES, roles_label
from bot.ui.fa import utcnow


def invite_text(code: str | None) -> str:
    if not code:
        return "-"
    name = os.getenv("BOT_USERNAME", "").lstrip("@")
    link = f"https://t.me/{name}?start=inv_{code}" if name else ""
    return f"{link}  (or send to the bot: /start inv_{code})" if link else f"send to the bot: /start inv_{code}"


async def main(argv: list[str]) -> int:
    p = argparse.ArgumentParser(prog="manage.py")
    sub = p.add_subparsers(dest="cmd", required=True)
    sub.add_parser("init")
    a = sub.add_parser("create-admin")
    a.add_argument("name")
    a.add_argument("--phone")
    a = sub.add_parser("add-user")
    a.add_argument("name")
    a.add_argument("--roles", required=True, help="comma separated: " + ",".join(ROLES))
    a.add_argument("--phone")
    a = sub.add_parser("invite")
    a.add_argument("user_id", type=int)
    sub.add_parser("users")
    sub.add_parser("classes")
    a = sub.add_parser("import")
    a.add_argument("file")
    a.add_argument("--apply", action="store_true", help="write to the database (otherwise only a preview)")
    a.add_argument("--notify", action="store_true", help="queue notifications for staff and groups")
    sub.add_parser("check-llm")
    sub.add_parser("check-telegram")
    sub.add_parser("admin-invite")
    sub.add_parser("demo")
    a = sub.add_parser("import-old")
    a.add_argument("folder")
    args = p.parse_args(argv)
    if args.cmd == "check-telegram":
        return await check_telegram()

    app = App(load_settings(require_token=False))
    await app.init()
    try:
        if args.cmd == "init":
            print("database ready:", app.settings.database_url.split("///")[-1])
        elif args.cmd in ("create-admin", "add-user"):
            roles = ["admin"] if args.cmd == "create-admin" else [r.strip() for r in args.roles.split(",") if r.strip()]
            bad = [r for r in roles if r not in ROLES]
            if bad:
                print("unknown roles:", ", ".join(bad), "| valid:", ", ".join(ROLES))
                return 2
            async with app.unit(None, "manage") as u:
                user = await users.create_user(u, args.name, roles, phone=args.phone)
                uid, code = user.id, user.invite_code
            print(f"user #{uid} {args.name} ({roles_label(roles)})")
            print("invite:", invite_text(code))
        elif args.cmd == "invite":
            async with app.unit(None, "manage") as u:
                user = await u.s.get(User, args.user_id)
                if user is None:
                    print("no such user")
                    return 2
                code = users.new_invite(user)
            print("invite:", invite_text(code))
        elif args.cmd == "users":
            async with app.read() as s:
                for user in (await s.execute(select(User).order_by(User.id))).scalars():
                    print(f"#{user.id:<4} {'tg' if user.tg_id else '--'} {'on ' if user.active else 'off'} "
                          f"{user.full_name}  [{', '.join(user.roles or [])}]")
        elif args.cmd == "classes":
            async with app.read() as s:
                for k in (await s.execute(select(Klass).order_by(Klass.id))).scalars():
                    print(f"#{k.id:<4} {k.code:<14} {k.status:<9} {k.category:<8} {k.title}")
        elif args.cmd == "import":
            data = Path(args.file).read_bytes()
            parsed = await classes_csv.parse_file(data, Path(args.file).name, app.llm if app.llm_ready else None)
            print(f"method: {parsed['method']}  classes: {len(parsed['rows'])}  problems: {len(parsed['problems'])}")
            for r in parsed["rows"]:
                print(f"  {r['code']:<14} {r.get('category') or '?':<8} {r.get('title')}  "
                      f"days={r.get('weekdays')} time={r.get('start_time')} sessions={r.get('planned_sessions')} "
                      f"teacher={r.get('teacher')} mentor={r.get('mentor')}")
            for pr in parsed["problems"]:
                print("  !", pr)
            if parsed.get("llm_error"):
                print("  llm:", parsed["llm_error"])
            if args.apply and parsed["rows"]:
                async with app.unit(None, "import") as u:
                    b = ImportBatch(filename=Path(args.file).name, method=parsed["method"],
                                    rows=[classes_csv.jsonable(r) for r in parsed["rows"]], problems=parsed["problems"])
                    u.s.add(b)
                    await u.s.flush()
                    stats = await importer.apply(u, b, notify=args.notify)
                print(f"applied: created {stats['created']}, updated {stats['updated']}, unchanged {stats['unchanged']}, "
                      f"students {stats['students']}, skipped {stats['skipped']}")
                for x in stats["new_users"]:
                    print(f"  new account #{x['id']} {x['name']} ({', '.join(x['roles'])}): {invite_text(x['invite'])}")
                if args.notify:
                    print("notifications were queued; they are sent when the bot runs.")
            elif not args.apply:
                print("(preview only; add --apply to write)")
        elif args.cmd == "demo":
            if not app.settings.demo_mode:
                print("demo: refused; the demo academy goes only into a demo database (DEMO_MODE=true)")
                return 2
            from bot.services import demo
            copied = demo.admins_of_main_db(app)
            if copied:
                demo.add_operators(app, copied)
                print(f"demo: {len(copied)} admin(s) of the main database can use the demo too")
            async with app.read() as s:
                if (await s.execute(select(Klass.id).limit(1))).first():
                    print("demo: ready (already filled)")
                    return 0
            st = await demo.seed(app)
            print(f"demo: filled with {st['staff']} staff, {st['classes']} classes, {st['students']} students, "
                  f"{st['held']} held and {st['cancelled']} cancelled sessions")
        elif args.cmd == "import-old":
            folder = Path(args.folder)
            state, teachers = legacy.read_folder(folder)
            if not state and not teachers:
                print(f"old bot data: nothing found in {folder} (expected state.json / teachers.json)")
                return 2
            async with app.unit(None, "import") as u:
                st = await legacy.import_old(u, state, teachers)
            if st["chats"] or st["staff"]:
                print(f"old bot data: {st['chats']} group/channel(s) and {st['staff']} staff account(s) brought over")
            else:
                print("old bot data: nothing new")
        elif args.cmd == "admin-invite":
            async with app.unit(None, "manage") as u:
                admins = [x for x in (await u.s.execute(select(User).where(User.active.is_(True)))).scalars()
                          if "admin" in (x.roles or [])]
                # in the demo a fresh invite is always shown until an admin signs in, as a second way in
                known = app.settings.admin_ids and not app.settings.demo_mode
                if any(x.tg_id for x in admins) or known:
                    print("admin: ready")
                    return 0
                user = admins[0] if admins else await users.create_user(u, "مدیر آکادمی", ["admin"])
                fresh = user.invite_code and user.invite_expires and user.invite_expires > utcnow()
                code = user.invite_code if fresh else users.new_invite(user)
            print("admin invite:", invite_text(code))
        elif args.cmd == "check-llm":
            if not app.llm_ready:
                print("no model provider configured (LLM_PROVIDERS or GROQ_API_KEYS)")
                return 2
            failed = False
            for role in ("fast", "strong"):
                if app.llm.has(role):
                    try:
                        out = await app.llm.chat([{"role": "user", "content": "Reply with the single word: ok"}],
                                                 role=role, max_tokens=20, temperature=0)
                        print(f"{role}: ok -> {out[:40]!r}")
                    except Exception as e:  # noqa: BLE001
                        print(f"{role}: FAILED {e}")
                        failed = True
            if failed:
                found = await find_llm_route(app.settings)
                if found:
                    print(f"llm: ok via proxy={found}")
            for role in ("vision", "audio"):
                print(f"{role}: {'configured' if app.llm.has(role) else 'not configured'}")
    finally:
        await app.close()
    return 0


PROXY_CANDIDATES = ("http://127.0.0.1:10808", "socks5://127.0.0.1:10808", "http://127.0.0.1:10809",
                    "socks5://127.0.0.1:10809", "http://127.0.0.1:2080", "socks5://127.0.0.1:2080",
                    "http://127.0.0.1:1080", "socks5://127.0.0.1:1080", "http://127.0.0.1:7890")


def _port_open(url: str) -> bool:
    import socket
    host, port = url.rsplit("//", 1)[-1].rsplit(":", 1)
    try:
        with socket.create_connection((host, int(port)), timeout=1):
            return True
    except OSError:
        return False


async def _get_me(settings, proxy: str | None):
    from dataclasses import replace

    from bot.runner import build_bot
    bot = build_bot(replace(settings, telegram_proxy=proxy))
    try:
        return await asyncio.wait_for(bot.get_me(), timeout=25)
    finally:
        await bot.session.close()


async def find_llm_route(settings) -> str | None:
    """The model refused or was unreachable: try direct and the usual local proxy ports. Returns the working one."""
    from dataclasses import replace

    from bot.llm.router import LLMRouter
    current = settings.llm_proxy
    routes = [None] + [c for c in PROXY_CANDIDATES if _port_open(c)]
    for route in routes:
        if route == current:
            continue
        r = LLMRouter(replace(settings, llm_proxy=route, llm_max_wait=1))
        try:
            await r.chat([{"role": "user", "content": "Reply with the single word: ok"}], role="fast",
                         max_tokens=20, temperature=0)
            return route or "none"
        except Exception:  # noqa: BLE001
            continue
        finally:
            await r.close()
    return None


async def check_telegram() -> int:
    """Reach Telegram with the configured proxy; if that proxy is closed, try the usual local proxy ports."""
    settings = load_settings(require_token=False)
    if not settings.bot_token:
        print("telegram: FAILED BOT_TOKEN is empty")
        return 3
    tried = [settings.telegram_proxy]
    try:
        me = await _get_me(settings, settings.telegram_proxy)
        print(f"telegram: ok @{me.username}")
        return 0
    except Exception as e:  # noqa: BLE001
        first = f"{type(e).__name__}: {str(e)[:300]}"
        if "TelegramUnauthorized" in type(e).__name__ or "Unauthorized" in str(e):
            print(f"telegram: FAILED the token was refused ({first})")
            return 3
    for cand in PROXY_CANDIDATES:
        if cand in tried or not _port_open(cand):
            continue
        tried.append(cand)
        try:
            me = await _get_me(settings, cand)
        except Exception:  # noqa: BLE001
            continue
        print(f"telegram: ok @{me.username} proxy={cand}")
        return 0
    if settings.telegram_proxy:  # a system-wide VPN needs no proxy at all
        try:
            me = await _get_me(settings, None)
            print(f"telegram: ok @{me.username} proxy=none")
            return 0
        except Exception:  # noqa: BLE001
            pass
    print(f"telegram: FAILED {first}")
    if len(tried) == 1:
        print("telegram: no local proxy port is open (10808, 10809, 2080, 1080, 7890); is v2rayN running?")
    return 3


if __name__ == "__main__":
    sys.exit(asyncio.run(main(sys.argv[1:])))
