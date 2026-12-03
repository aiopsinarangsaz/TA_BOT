"""Apply a previewed import batch: create/update classes, staff placeholders and enrollments."""
from __future__ import annotations

from sqlalchemy import select

from ..db.models import Enrollment, ImportBatch, Klass, User
from ..ingest.classes_csv import CLASS_FIELDS, from_json, match_user
from . import audience, classes, users
from .catalog import MENTOR, TEACHER
from .unit import Unit


async def _staff(u: Unit, name: str | None, role: str, created: list[User]) -> User | None:
    if not name:
        return None
    user = await match_user(u.s, name)
    if user is None:
        user = await users.create_user(u, name, [role], external_ref=name)
        created.append(user)
    elif role not in (user.roles or []):
        user.roles = list(user.roles or []) + [role]
    return user


async def apply(u: Unit, batch: ImportBatch, notify: bool) -> dict:
    stats = {"created": 0, "updated": 0, "unchanged": 0, "skipped": 0, "students": 0, "new_users": []}
    created_users: list[User] = []
    root = await u.emit("import.applied", f"ورود فایل «{batch.filename}» ({len(batch.rows)} ردیف)",
                        payload={"batch": batch.id, "method": batch.method})
    for raw in batch.rows:
        rec = from_json(raw)
        if not (rec.get("title") or "").strip():
            stats["skipped"] += 1  # a class with no name cannot be recognised later; it stays in the preview only
            continue
        teacher = await _staff(u, rec.get("teacher"), TEACHER, created_users)
        mentor = await _staff(u, rec.get("mentor"), MENTOR, created_users)
        k = (await u.s.execute(select(Klass).where(Klass.code == rec["code"]))).scalar_one_or_none()
        if k is None:
            data = {f: rec.get(f) for f in CLASS_FIELDS}
            data.update(code=rec["code"], source="llm" if rec.get("via_llm") else "csv", raw=raw.get("raw"))
            data["duration_min"] = data.get("duration_min") or 90
            k = await classes.create_class(u, data, teacher, mentor, notify=notify)
            stats["created"] += 1
        else:
            changes = {f: rec.get(f) for f in CLASS_FIELDS if rec.get(f) is not None}
            changed = await classes.update_class(u, k, changes, notify=notify)
            if teacher:
                cur = await audience.class_teacher(u.s, k.id)
                if cur is None or cur.id != teacher.id:
                    await classes.change_teacher(u, k, teacher, None, "به‌روزرسانی از فایل")
                    changed.append("teacher")
            stats["updated" if changed else "unchanged"] += 1
        for st in rec.get("students") or []:
            student, _ = await classes.find_or_create_student(u.s, st["name"], st.get("phone"))
            m = await _staff(u, st.get("mentor"), MENTOR, created_users) or mentor
            known = (await u.s.execute(select(Enrollment.id).where(
                Enrollment.class_id == k.id, Enrollment.student_id == student.id,
                Enrollment.status == "active"))).scalar_one_or_none()
            await classes.enroll(u, k, student, m, k.category, notify=notify)
            if known is None:
                stats["students"] += 1
    batch.status = "applied"
    stats["new_users"] = [{"id": x.id, "name": x.full_name, "roles": x.roles, "invite": x.invite_code}
                          for x in created_users]
    root.payload = {**(root.payload or {}), **{k: v for k, v in stats.items() if k != "new_users"},
                    "new_users": [x.id for x in created_users]}
    batch.stats = {**(batch.stats or {}), **{k: v for k, v in stats.items() if k != "new_users"}}
    return stats
