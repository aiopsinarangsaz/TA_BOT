"""Reading what a teacher sends: text, code/document/zip files, photos (vision) and voice (speech to text)."""
from __future__ import annotations

import asyncio
import base64
import io
import json
import logging
import os
import zipfile
from dataclasses import asdict, dataclass

from aiogram import Bot
from aiogram.types import Message

from ..llm.router import LLMError, LLMRouter

log = logging.getLogger("files")

DOC_TEXT = {".md", ".txt", ".csv", ".tsv", ".tex", ".log"}
CODE_EXT = {
    ".py", ".js", ".ts", ".jsx", ".tsx", ".java", ".kt", ".c", ".h", ".cpp", ".hpp", ".cs", ".go", ".rs", ".php",
    ".rb", ".swift", ".dart", ".lua", ".r", ".sql", ".sh", ".bat", ".ps1", ".html", ".htm", ".css", ".scss",
    ".vue", ".svelte", ".json", ".yaml", ".yml", ".toml", ".ini", ".xml", ".m", ".asm", ".v", ".sv", ".gradle",
    ".cfg", ".conf", ".ipynb",
}
TEXT_EXT = CODE_EXT | DOC_TEXT
IMAGE_EXT = {".png", ".jpg", ".jpeg", ".webp"}
AUDIO_EXT = {".mp3", ".wav", ".m4a", ".ogg", ".oga", ".opus", ".flac", ".webm"}
SKIP_PARTS = ("__MACOSX", "node_modules/", ".git/", "venv/", ".venv/", "__pycache__", "dist/", "build/", ".idea/")
MAX_FILE_CHARS = 80_000
TG_LIMIT = 20 * 1024 * 1024

VISION_PROMPT = (
    "You are an OCR + visual analysis engine for a classroom assistant. 1) Transcribe ALL text and code visible in the "
    "image verbatim (keep indentation, keep Persian/English as is). 2) If there are diagrams, tables, whiteboard "
    "drawings or UI screenshots, describe them precisely and briefly. Do not add opinions. Output plain text only."
)


class ExtractError(Exception):
    pass


def ext_of(name: str) -> str:
    return os.path.splitext(name.lower())[1]


@dataclass
class Material:
    kind: str  # text | file | image | audio | answer
    name: str
    text: str
    msg_id: int | None = None
    chat_id: int | None = None

    @property
    def is_code(self) -> bool:
        return self.kind == "file" and ext_of(self.name) in CODE_EXT

    @property
    def attachable(self) -> bool:
        return self.kind in ("file", "image") and self.msg_id is not None

    def label(self) -> str:
        return {
            "text": "پیام متنی استاد",
            "answer": "پاسخ استاد به پرسش ربات",
            "file": f"فایل: {self.name}",
            "image": f"تصویر ({self.name}) — متن/محتوای استخراج‌شده",
            "audio": f"پیام صوتی ({self.name}) — متن پیاده‌شده",
        }.get(self.kind, self.kind)

    def to_dict(self) -> dict:
        return asdict(self)

    @staticmethod
    def from_dict(d: dict) -> "Material":
        return Material(**d)


def _decode(data: bytes) -> str:
    if b"\x00" in data[:4096]:
        raise ExtractError("فایل باینری است و قابل خواندن نیست.")
    for enc in ("utf-8-sig", "cp1256"):
        try:
            return data.decode(enc)
        except UnicodeDecodeError:
            continue
    return data.decode("latin-1", errors="replace")


def _clip(t: str) -> str:
    return t if len(t) <= MAX_FILE_CHARS else t[:MAX_FILE_CHARS] + "\n…[بقیه‌ی فایل به‌دلیل حجم بریده شد]"


def _parse_pdf(data: bytes) -> str:
    from pypdf import PdfReader
    r = PdfReader(io.BytesIO(data))
    return "\n\n".join((p.extract_text() or "") for p in r.pages[:60])


def _parse_docx(data: bytes) -> str:
    import docx
    d = docx.Document(io.BytesIO(data))
    parts = [p.text for p in d.paragraphs if p.text.strip()]
    for t in d.tables:
        for row in t.rows:
            parts.append(" | ".join(c.text.strip() for c in row.cells))
    return "\n".join(parts)


def _parse_xlsx(data: bytes) -> str:
    import openpyxl
    wb = openpyxl.load_workbook(io.BytesIO(data), read_only=True, data_only=True)
    out = []
    for ws in wb.worksheets[:4]:
        out.append(f"## sheet: {ws.title}")
        for i, row in enumerate(ws.iter_rows(values_only=True)):
            if i >= 400:
                out.append("…")
                break
            out.append("\t".join("" if v is None else str(v) for v in row))
    return "\n".join(out)


def _parse_ipynb(data: bytes) -> str:
    nb = json.loads(_decode(data))
    out = []
    for c in nb.get("cells", []):
        src = "".join(c.get("source", []))
        out.append(f"# [{c.get('cell_type')}]\n{src}")
    return "\n\n".join(out)


def read_zip(data: bytes) -> list[tuple[str, str]]:
    out, total = [], 0
    with zipfile.ZipFile(io.BytesIO(data)) as z:
        for info in z.infolist():
            n = info.filename
            if info.is_dir() or any(s in n for s in SKIP_PARTS):
                continue
            if ext_of(n) not in TEXT_EXT or info.file_size > 200_000:
                continue
            try:
                txt = _decode(z.read(info))
            except ExtractError:
                continue
            total += len(txt)
            out.append((n, txt))
            if len(out) >= 60 or total > 400_000:
                break
    return out


async def _download(bot: Bot, file_id: str, size: int | None) -> bytes:
    if size and size > TG_LIMIT:
        raise ExtractError("حجم فایل بیشتر از ۲۰ مگابایت است (محدودیت تلگرام برای ربات‌ها).")
    f = await bot.get_file(file_id)
    buf = io.BytesIO()
    await bot.download_file(f.file_path, buf)
    return buf.getvalue()


async def _vision(llm: LLMRouter | None, data: bytes, mime: str) -> str:
    if llm is None or not llm.has("vision"):
        raise ExtractError("خواندن تصویر به مدل بینایی نیاز دارد که تنظیم نشده؛ متن یا فایل بفرستید.")
    if len(data) > 3_500_000:
        raise ExtractError("تصویر خیلی بزرگ است؛ نسخه‌ی کم‌حجم‌تر بفرستید.")
    b64 = base64.b64encode(data).decode()
    return await llm.vision(VISION_PROMPT, f"data:{mime};base64,{b64}")


async def _transcribe(llm: LLMRouter | None, data: bytes, name: str) -> str:
    if llm is None or not llm.has("audio"):
        raise ExtractError("تبدیل ویس به متن تنظیم نشده؛ لطفاً متن بنویسید.")
    return await llm.transcribe(data, name)


async def extract_message(bot: Bot, m: Message, llm: LLMRouter | None, *, as_answer: bool = False) -> list[Material]:
    out: list[Material] = []
    txt = (m.text or m.caption or "").strip()
    if txt:
        out.append(Material("answer" if as_answer else "text", "", txt, m.message_id, m.chat.id))
    try:
        if m.document:
            d = m.document
            name = d.file_name or "file"
            ext = ext_of(name)
            data = await _download(bot, d.file_id, d.file_size)
            if ext == ".zip":
                entries = await asyncio.to_thread(read_zip, data)
                if not entries:
                    raise ExtractError("داخل فایل زیپ فایل متنی/کدی قابل خواندن پیدا نشد.")
                out += [Material("file", n, _clip(t), m.message_id, m.chat.id) for n, t in entries]
            elif ext in IMAGE_EXT:
                mime = "image/png" if ext == ".png" else "image/webp" if ext == ".webp" else "image/jpeg"
                out.append(Material("image", name, await _vision(llm, data, mime), m.message_id, m.chat.id))
            elif ext in AUDIO_EXT:
                out.append(Material("audio", name, await _transcribe(llm, data, name), m.message_id, m.chat.id))
            else:
                parsers = {".pdf": _parse_pdf, ".docx": _parse_docx, ".xlsx": _parse_xlsx, ".ipynb": _parse_ipynb}
                if ext in parsers:
                    text = await asyncio.to_thread(parsers[ext], data)
                elif ext in TEXT_EXT or ext == "":
                    text = _decode(data)
                else:
                    raise ExtractError(f"فرمت «{ext}» پشتیبانی نمی‌شود.")
                out.append(Material("file", name, _clip(text), m.message_id, m.chat.id))
        elif m.photo:
            data = await _download(bot, m.photo[-1].file_id, m.photo[-1].file_size)
            out.append(Material("image", "photo.jpg", await _vision(llm, data, "image/jpeg"), m.message_id, m.chat.id))
        elif m.voice or m.audio or m.video_note:
            media = m.voice or m.audio or m.video_note
            name = getattr(media, "file_name", None) or ("voice.ogg" if m.voice else "audio.mp3")
            data = await _download(bot, media.file_id, media.file_size)
            text = await _transcribe(llm, data, name)
            out.append(Material("answer" if as_answer else "audio", name, text, m.message_id, m.chat.id))
    except ExtractError:
        raise
    except LLMError as e:
        raise ExtractError(f"پردازش هوش مصنوعی ناموفق بود: {e}") from e
    except Exception as e:  # noqa: BLE001
        log.exception("extract failed")
        raise ExtractError(f"خواندن فایل ناموفق بود ({type(e).__name__}).") from e
    return out
