"""Sanitising and splitting HTML for Telegram."""
from __future__ import annotations

import html as _html
import re

ALLOWED = {"b", "i", "u", "s", "code", "pre", "blockquote", "a", "tg-spoiler"}
ALIAS = {"strong": "b", "em": "i", "ins": "u", "strike": "s", "del": "s"}
TAG_RE = re.compile(r"<(/?)([a-zA-Z][a-zA-Z0-9-]*)((?:\s+[^<>]*?)?)\s*/?>")
ENT_RE = re.compile(r"&(?!(?:amp|lt|gt|quot|#\d{1,6}|#x[0-9a-fA-F]{1,6});)")
PRE_RE = re.compile(r"(<pre>.*?</pre>)", re.S)


def esc(t: str) -> str:
    return _html.escape(str(t), quote=False)


def _text(t: str) -> str:
    return ENT_RE.sub("&amp;", t).replace("<", "&lt;").replace(">", "&gt;")


def _open(name: str, attrs: str) -> str | None:
    if name == "a":
        m = re.search(r'href\s*=\s*(?:"([^"]+)"|\'([^\']+)\')', attrs)
        url = (m.group(1) or m.group(2)) if m else ""
        if not re.match(r"(https?://|tg://|mailto:)", url or ""):
            return None
        return f'<a href="{_html.escape(_html.unescape(url), quote=True)}">'
    if name == "code":
        m = re.search(r'class\s*=\s*"(language-[\w+#.-]+)"', attrs)
        return f'<code class="{m.group(1)}">' if m else "<code>"
    if name == "blockquote":
        return "<blockquote expandable>" if "expandable" in attrs else "<blockquote>"
    return f"<{name}>"


def sanitize(src: str) -> str:
    out, stack, pos = [], [], 0
    for m in TAG_RE.finditer(src):
        out.append(_text(src[pos:m.start()]))
        pos = m.end()
        closing = m.group(1) == "/"
        name = ALIAS.get(m.group(2).lower(), m.group(2).lower())
        if name not in ALLOWED:
            out.append(_text(m.group(0)))
            continue
        if closing:
            if name in stack:
                while stack:
                    t = stack.pop()
                    out.append(f"</{t}>")
                    if t == name:
                        break
            continue
        in_code = "pre" in stack or "code" in stack
        if in_code and not (name == "code" and "pre" in stack and "code" not in stack):
            out.append(_text(m.group(0)))
            continue
        tag = _open(name, m.group(3) or "")
        if tag is None:
            continue
        stack.append(name)
        out.append(tag)
    out.append(_text(src[pos:]))
    while stack:
        out.append(f"</{stack.pop()}>")
    return "".join(out)


def md_to_html(t: str) -> str:
    """اگر مدل به‌اشتباه مارک‌داون نوشت، به HTML تلگرام تبدیلش می‌کند."""
    def fence(m):
        lang = m.group(1) or ""
        cls = f' class="language-{lang}"' if lang else ""
        return f"<pre><code{cls}>{_html.escape(m.group(2).rstrip(chr(10)), quote=False)}</code></pre>"

    t = re.sub(r"```([\w+#.-]*)[ \t]*\n(.*?)```", fence, t, flags=re.S)
    parts = PRE_RE.split(t)
    for i in range(0, len(parts), 2):
        s = parts[i]
        s = re.sub(r"^\s{0,3}#{1,6}\s+(.+?)\s*#*\s*$", r"<b>\1</b>", s, flags=re.M)
        s = re.sub(r"\*\*(.+?)\*\*", r"<b>\1</b>", s)
        s = re.sub(r"(?<![\w`])`([^`\n]+)`(?![\w`])", r"<code>\1</code>", s)
        parts[i] = s
    return "".join(parts)


def strip_tags(t: str) -> str:
    return _html.unescape(re.sub(r"<[^>]+>", "", t))


def clean(t: str) -> str:
    return sanitize(md_to_html(t or ""))


def _hard_split(para: str, limit: int) -> list[str]:
    out, cur = [], ""
    for line in para.split("\n"):
        while len(line) > limit:
            if cur:
                out.append(cur)
                cur = ""
            out.append(line[:limit])
            line = line[limit:]
        if cur and len(cur) + 1 + len(line) > limit:
            out.append(cur)
            cur = line
        else:
            cur = f"{cur}\n{line}" if cur else line
    if cur:
        out.append(cur)
    return out


def _split_pre(block: str, limit: int) -> list[str]:
    inner = block[5:-6]
    m = re.match(r"(<code[^>]*>)(.*)</code>$", inner, re.S)
    op, body, cl = (m.group(1), m.group(2), "</code>") if m else ("", inner, "")
    room = limit - len(op) - len(cl) - 11
    return [f"<pre>{op}{p}{cl}</pre>" for p in _hard_split(body, room)]


def split_html(src: str, limit: int = 3800) -> list[str]:
    src = src.strip()
    if not src:
        return []
    if len(src) <= limit:
        return [src]
    units: list[str] = []
    for part in PRE_RE.split(src):
        if not part.strip():
            continue
        if part.startswith("<pre>"):
            units += _split_pre(part, limit) if len(part) > limit else [part]
        else:
            for para in re.split(r"\n{2,}", part.strip()):
                para = para.strip()
                if para:
                    units += [para] if len(para) <= limit else _hard_split(para, limit)
    chunks, cur = [], ""
    for u in units:
        if cur and len(cur) + 2 + len(u) > limit:
            chunks.append(cur)
            cur = u
        else:
            cur = f"{cur}\n\n{u}" if cur else u
    if cur:
        chunks.append(cur)
    return [sanitize(c) for c in chunks]
