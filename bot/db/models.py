"""Central database: every record the bot keeps, plus the event log that ties them together.

All datetimes are stored as naive UTC. Dates (class start/end) are local calendar dates.
"""
from __future__ import annotations

from datetime import date, datetime

from sqlalchemy import (JSON, Boolean, Date, DateTime, ForeignKey, Index, Integer, String, Text,
                        UniqueConstraint, BigInteger)
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column

from ..ui.fa import utcnow


class Base(DeclarativeBase):
    pass


# ------------------------------------------------------------------ people
class User(Base):
    """Staff account: admin, deputy, head_mentor, mentor, teacher (one person can hold several roles)."""
    __tablename__ = "users"
    id: Mapped[int] = mapped_column(primary_key=True)
    tg_id: Mapped[int | None] = mapped_column(BigInteger, unique=True, index=True)
    tg_username: Mapped[str | None] = mapped_column(String(64))
    full_name: Mapped[str] = mapped_column(String(200))
    phone: Mapped[str | None] = mapped_column(String(32), index=True)
    roles: Mapped[list] = mapped_column(JSON, default=list)
    team_id: Mapped[int | None] = mapped_column(ForeignKey("teams.id"))
    active: Mapped[bool] = mapped_column(Boolean, default=True)
    invite_code: Mapped[str | None] = mapped_column(String(32), unique=True)
    invite_expires: Mapped[datetime | None] = mapped_column(DateTime)
    external_ref: Mapped[str | None] = mapped_column(String(200), index=True)
    notes: Mapped[str | None] = mapped_column(Text)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)
    linked_at: Mapped[datetime | None] = mapped_column(DateTime)

    def has(self, *roles: str) -> bool:
        return any(r in (self.roles or []) for r in roles)


class Team(Base):
    """A mentor team led by a head mentor (سرگروه)."""
    __tablename__ = "teams"
    id: Mapped[int] = mapped_column(primary_key=True)
    name: Mapped[str] = mapped_column(String(120))
    head_id: Mapped[int | None] = mapped_column(ForeignKey("users.id", use_alter=True))
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)


class Student(Base):
    __tablename__ = "students"
    id: Mapped[int] = mapped_column(primary_key=True)
    full_name: Mapped[str] = mapped_column(String(200), index=True)
    phone: Mapped[str | None] = mapped_column(String(32), index=True)
    tg_username: Mapped[str | None] = mapped_column(String(64))
    age_group: Mapped[str | None] = mapped_column(String(80))
    external_ref: Mapped[str | None] = mapped_column(String(200))
    notes: Mapped[str | None] = mapped_column(Text)
    active: Mapped[bool] = mapped_column(Boolean, default=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)


# ------------------------------------------------------------------ classes
class Klass(Base):
    """A class (one cohort/section of a course) with its weekly pattern."""
    __tablename__ = "classes"
    id: Mapped[int] = mapped_column(primary_key=True)
    code: Mapped[str] = mapped_column(String(64), unique=True, index=True)
    title: Mapped[str] = mapped_column(String(200))
    course_type: Mapped[str | None] = mapped_column(String(120))
    term: Mapped[str | None] = mapped_column(String(32))
    category: Mapped[str] = mapped_column(String(16), default="group")  # private | semi | group
    delivery: Mapped[str] = mapped_column(String(16), default="in_person")  # in_person | online | hybrid
    age_group: Mapped[str | None] = mapped_column(String(80))
    office: Mapped[str | None] = mapped_column(String(120))
    weekdays: Mapped[list] = mapped_column(JSON, default=list)  # 0=Saturday .. 6=Friday
    start_time: Mapped[str | None] = mapped_column(String(5))  # "HH:MM" local
    duration_min: Mapped[int] = mapped_column(Integer, default=90)
    start_date: Mapped[date | None] = mapped_column(Date)
    end_date: Mapped[date | None] = mapped_column(Date)
    planned_sessions: Mapped[int | None] = mapped_column(Integer)
    capacity: Mapped[int | None] = mapped_column(Integer)
    enrolled_count: Mapped[int | None] = mapped_column(Integer)
    status: Mapped[str] = mapped_column(String(16), default="planned")  # planned|active|finished|cancelled
    team_id: Mapped[int | None] = mapped_column(ForeignKey("teams.id"))
    source: Mapped[str] = mapped_column(String(16), default="manual")  # manual|csv|llm
    raw: Mapped[dict | None] = mapped_column(JSON)
    notes: Mapped[str | None] = mapped_column(Text)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow, onupdate=utcnow)
    finished_at: Mapped[datetime | None] = mapped_column(DateTime)


class ClassStaff(Base):
    """Who teaches / mentors a class, with history (end_at set when replaced)."""
    __tablename__ = "class_staff"
    id: Mapped[int] = mapped_column(primary_key=True)
    class_id: Mapped[int] = mapped_column(ForeignKey("classes.id"), index=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id"), index=True)
    role: Mapped[str] = mapped_column(String(16))  # teacher | mentor | assistant
    start_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)
    end_at: Mapped[datetime | None] = mapped_column(DateTime)
    from_seq: Mapped[int | None] = mapped_column(Integer)
    reason: Mapped[str | None] = mapped_column(Text)
    created_by: Mapped[int | None] = mapped_column(ForeignKey("users.id"))


class Enrollment(Base):
    __tablename__ = "enrollments"
    id: Mapped[int] = mapped_column(primary_key=True)
    class_id: Mapped[int] = mapped_column(ForeignKey("classes.id"), index=True)
    student_id: Mapped[int] = mapped_column(ForeignKey("students.id"), index=True)
    mentor_id: Mapped[int | None] = mapped_column(ForeignKey("users.id"), index=True)
    reg_type: Mapped[str] = mapped_column(String(16), default="group")  # private | semi | group
    status: Mapped[str] = mapped_column(String(16), default="active")  # active|dropped|finished|transferred
    joined_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)
    left_at: Mapped[datetime | None] = mapped_column(DateTime)
    notes: Mapped[str | None] = mapped_column(Text)
    __table_args__ = (UniqueConstraint("class_id", "student_id", name="uq_enrollment"),)


class Session(Base):
    """One meeting of a class."""
    __tablename__ = "sessions"
    id: Mapped[int] = mapped_column(primary_key=True)
    class_id: Mapped[int] = mapped_column(ForeignKey("classes.id"), index=True)
    seq: Mapped[int | None] = mapped_column(Integer)  # number among non-cancelled sessions
    kind: Mapped[str] = mapped_column(String(16), default="regular")  # regular | makeup | extra
    status: Mapped[str] = mapped_column(String(16), default="scheduled")  # scheduled|started|held|cancelled
    start_at: Mapped[datetime] = mapped_column(DateTime, index=True)
    duration_min: Mapped[int] = mapped_column(Integer, default=90)
    original_start_at: Mapped[datetime | None] = mapped_column(DateTime)
    teacher_id: Mapped[int | None] = mapped_column(ForeignKey("users.id"), index=True)
    actual_start_at: Mapped[datetime | None] = mapped_column(DateTime)
    ended_at: Mapped[datetime | None] = mapped_column(DateTime)
    teacher_late_min: Mapped[int | None] = mapped_column(Integer)
    announced_delay_min: Mapped[int | None] = mapped_column(Integer)
    cancel_origin: Mapped[str | None] = mapped_column(String(16))  # claimed: student|teacher|academy
    cancel_origin_verified: Mapped[str | None] = mapped_column(String(16))
    cancel_reason: Mapped[str | None] = mapped_column(Text)
    cancelled_at: Mapped[datetime | None] = mapped_column(DateTime)
    cancelled_by: Mapped[int | None] = mapped_column(ForeignKey("users.id"))
    makeup_for_id: Mapped[int | None] = mapped_column(ForeignKey("sessions.id"))
    makeup_plan: Mapped[str | None] = mapped_column(String(16))  # for cancelled: end|later|none|scheduled
    reported_at: Mapped[datetime | None] = mapped_column(DateTime)
    reported_by: Mapped[int | None] = mapped_column(ForeignKey("users.id"))
    not_reported: Mapped[bool] = mapped_column(Boolean, default=False)
    content_count: Mapped[int] = mapped_column(Integer, default=0)
    locked: Mapped[bool] = mapped_column(Boolean, default=False)
    locked_at: Mapped[datetime | None] = mapped_column(DateTime)
    notes: Mapped[str | None] = mapped_column(Text)


class Attendance(Base):
    __tablename__ = "attendance"
    id: Mapped[int] = mapped_column(primary_key=True)
    session_id: Mapped[int] = mapped_column(ForeignKey("sessions.id"), index=True)
    student_id: Mapped[int] = mapped_column(ForeignKey("students.id"), index=True)
    status: Mapped[str] = mapped_column(String(16))  # present | absent | late | excused
    late_min: Mapped[int | None] = mapped_column(Integer)
    notified: Mapped[bool | None] = mapped_column(Boolean)  # absence/lateness announced beforehand?
    mentor_ack: Mapped[str | None] = mapped_column(String(16))  # knew | followed | unknown
    reported_by: Mapped[int | None] = mapped_column(ForeignKey("users.id"))
    source_role: Mapped[str | None] = mapped_column(String(16))
    note: Mapped[str | None] = mapped_column(Text)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow, onupdate=utcnow)
    __table_args__ = (UniqueConstraint("session_id", "student_id", name="uq_attendance"),)


# ------------------------------------------------------------------ incidents & follow-ups
class Incident(Base):
    """A case that needs tracing: cancellation, not-reported session, unnotified absence, report from outsider..."""
    __tablename__ = "incidents"
    id: Mapped[int] = mapped_column(primary_key=True)
    kind: Mapped[str] = mapped_column(String(32), index=True)
    status: Mapped[str] = mapped_column(String(16), default="open")  # open|verifying|confirmed|disputed|unverified|resolved|dismissed
    class_id: Mapped[int | None] = mapped_column(ForeignKey("classes.id"), index=True)
    session_id: Mapped[int | None] = mapped_column(ForeignKey("sessions.id"), index=True)
    student_id: Mapped[int | None] = mapped_column(ForeignKey("students.id"))
    subject_user_id: Mapped[int | None] = mapped_column(ForeignKey("users.id"))
    reported_by: Mapped[int | None] = mapped_column(ForeignKey("users.id"))
    reporter_role: Mapped[str | None] = mapped_column(String(16))
    claimed_origin: Mapped[str | None] = mapped_column(String(16))
    verified_origin: Mapped[str | None] = mapped_column(String(16))
    title: Mapped[str] = mapped_column(String(300))
    description: Mapped[str | None] = mapped_column(Text)
    data: Mapped[dict | None] = mapped_column(JSON)
    chain_id: Mapped[int | None] = mapped_column(Integer, index=True)
    resolution: Mapped[str | None] = mapped_column(Text)
    resolved_by: Mapped[int | None] = mapped_column(ForeignKey("users.id"))
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow, index=True)
    closed_at: Mapped[datetime | None] = mapped_column(DateTime)


class Verification(Base):
    """Blind confirmation asked from one party (mentor / teacher / head mentor)."""
    __tablename__ = "verifications"
    id: Mapped[int] = mapped_column(primary_key=True)
    incident_id: Mapped[int] = mapped_column(ForeignKey("incidents.id"), index=True)
    verifier_id: Mapped[int] = mapped_column(ForeignKey("users.id"), index=True)
    verifier_role: Mapped[str] = mapped_column(String(16))
    status: Mapped[str] = mapped_column(String(16), default="pending")  # pending|answered|expired
    answer: Mapped[str | None] = mapped_column(String(16))  # held|student|teacher|academy|unknown
    note: Mapped[str | None] = mapped_column(Text)
    is_reporter: Mapped[bool] = mapped_column(Boolean, default=False)
    asked_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)
    answered_at: Mapped[datetime | None] = mapped_column(DateTime)


class Explanation(Base):
    """A request for explanation (توضیح) from one person to another, with the answer."""
    __tablename__ = "explanations"
    id: Mapped[int] = mapped_column(primary_key=True)
    incident_id: Mapped[int | None] = mapped_column(ForeignKey("incidents.id"), index=True)
    class_id: Mapped[int | None] = mapped_column(ForeignKey("classes.id"))
    student_id: Mapped[int | None] = mapped_column(ForeignKey("students.id"))
    requester_id: Mapped[int | None] = mapped_column(ForeignKey("users.id"))
    target_id: Mapped[int] = mapped_column(ForeignKey("users.id"), index=True)
    question: Mapped[str] = mapped_column(Text)
    answer: Mapped[str | None] = mapped_column(Text)
    status: Mapped[str] = mapped_column(String(16), default="open")  # open|answered|expired
    chain_id: Mapped[int | None] = mapped_column(Integer)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)
    answered_at: Mapped[datetime | None] = mapped_column(DateTime)
    reminded: Mapped[bool] = mapped_column(Boolean, default=False)


class ChangeRequest(Base):
    """A change that needs someone else's approval (e.g. mentor asks the teacher to move a session)."""
    __tablename__ = "change_requests"
    id: Mapped[int] = mapped_column(primary_key=True)
    kind: Mapped[str] = mapped_column(String(32))  # reschedule | makeup
    class_id: Mapped[int] = mapped_column(ForeignKey("classes.id"))
    session_id: Mapped[int | None] = mapped_column(ForeignKey("sessions.id"))
    requester_id: Mapped[int] = mapped_column(ForeignKey("users.id"))
    approver_id: Mapped[int | None] = mapped_column(ForeignKey("users.id"), index=True)
    data: Mapped[dict] = mapped_column(JSON, default=dict)
    status: Mapped[str] = mapped_column(String(16), default="pending")  # pending|approved|rejected
    decision_note: Mapped[str | None] = mapped_column(Text)
    chain_id: Mapped[int | None] = mapped_column(Integer)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)
    decided_at: Mapped[datetime | None] = mapped_column(DateTime)


class StaffMessage(Base):
    """A message between staff, kept with the original, the rewritten text and the extracted data."""
    __tablename__ = "staff_messages"
    id: Mapped[int] = mapped_column(primary_key=True)
    sender_id: Mapped[int] = mapped_column(ForeignKey("users.id"), index=True)
    recipient_id: Mapped[int] = mapped_column(ForeignKey("users.id"), index=True)
    class_id: Mapped[int | None] = mapped_column(ForeignKey("classes.id"), index=True)
    student_id: Mapped[int | None] = mapped_column(ForeignKey("students.id"))
    session_id: Mapped[int | None] = mapped_column(ForeignKey("sessions.id"))
    reply_to_id: Mapped[int | None] = mapped_column(ForeignKey("staff_messages.id"))
    raw_text: Mapped[str] = mapped_column(Text)
    clean_text: Mapped[str | None] = mapped_column(Text)
    used_clean: Mapped[bool] = mapped_column(Boolean, default=False)
    category: Mapped[str | None] = mapped_column(String(32))
    urgency: Mapped[str | None] = mapped_column(String(16))
    data: Mapped[dict | None] = mapped_column(JSON)
    chain_id: Mapped[int | None] = mapped_column(Integer)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)
    read_at: Mapped[datetime | None] = mapped_column(DateTime)


# ------------------------------------------------------------------ telegram chats
class Chat(Base):
    """A Telegram group or channel the bot is in, and what it is used for."""
    __tablename__ = "chats"
    id: Mapped[int] = mapped_column(primary_key=True)
    tg_chat_id: Mapped[int] = mapped_column(BigInteger, unique=True, index=True)
    title: Mapped[str] = mapped_column(String(200), default="")
    type: Mapped[str] = mapped_column(String(16), default="group")
    purpose: Mapped[str] = mapped_column(String(24), default="unknown")
    # purposes: class | teachers | mentor_team | announcements | management | unknown
    class_id: Mapped[int | None] = mapped_column(ForeignKey("classes.id"), index=True)
    team_id: Mapped[int | None] = mapped_column(ForeignKey("teams.id"))
    status: Mapped[str] = mapped_column(String(16), default="pending")  # pending|linked|removed
    added_by: Mapped[int | None] = mapped_column(ForeignKey("users.id"))
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)
    linked_at: Mapped[datetime | None] = mapped_column(DateTime)


# ------------------------------------------------------------------ the spine
class Event(Base):
    """Append-only event log. chain_id groups every event caused by one origin event."""
    __tablename__ = "events"
    id: Mapped[int] = mapped_column(primary_key=True)
    ts: Mapped[datetime] = mapped_column(DateTime, default=utcnow, index=True)
    type: Mapped[str] = mapped_column(String(48), index=True)
    actor_id: Mapped[int | None] = mapped_column(ForeignKey("users.id"), index=True)
    actor_role: Mapped[str | None] = mapped_column(String(16))
    source: Mapped[str] = mapped_column(String(24), default="menu")
    # sources: menu | assistant | group | scheduler | import | system | manage
    class_id: Mapped[int | None] = mapped_column(ForeignKey("classes.id"), index=True)
    session_id: Mapped[int | None] = mapped_column(ForeignKey("sessions.id"), index=True)
    student_id: Mapped[int | None] = mapped_column(ForeignKey("students.id"), index=True)
    incident_id: Mapped[int | None] = mapped_column(ForeignKey("incidents.id"), index=True)
    subject_user_id: Mapped[int | None] = mapped_column(ForeignKey("users.id"))
    chain_id: Mapped[int | None] = mapped_column(Integer, index=True)
    parent_id: Mapped[int | None] = mapped_column(ForeignKey("events.id"))
    summary: Mapped[str] = mapped_column(Text, default="")
    payload: Mapped[dict | None] = mapped_column(JSON)


class Notification(Base):
    """Outbox: every message the bot sends because of an event, with its delivery result."""
    __tablename__ = "notifications"
    id: Mapped[int] = mapped_column(primary_key=True)
    event_id: Mapped[int | None] = mapped_column(ForeignKey("events.id"), index=True)
    target_kind: Mapped[str] = mapped_column(String(8))  # user | chat
    user_id: Mapped[int | None] = mapped_column(ForeignKey("users.id"), index=True)
    chat_id: Mapped[int | None] = mapped_column(ForeignKey("chats.id"))
    tg_chat_id: Mapped[int | None] = mapped_column(BigInteger)
    audience: Mapped[str] = mapped_column(String(32), default="")
    text: Mapped[str] = mapped_column(Text)
    buttons: Mapped[list | None] = mapped_column(JSON)
    status: Mapped[str] = mapped_column(String(16), default="pending", index=True)
    # pending | sent | failed | no_account
    attempts: Mapped[int] = mapped_column(Integer, default=0)
    error: Mapped[str | None] = mapped_column(Text)
    tg_message_id: Mapped[int | None] = mapped_column(BigInteger)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)
    sent_at: Mapped[datetime | None] = mapped_column(DateTime)


# ------------------------------------------------------------------ personas, content, imports
class Persona(Base):
    __tablename__ = "personas"
    id: Mapped[int] = mapped_column(primary_key=True)
    entity_type: Mapped[str] = mapped_column(String(16))  # student | teacher | mentor | class
    entity_id: Mapped[int] = mapped_column(Integer)
    metrics: Mapped[dict] = mapped_column(JSON, default=dict)
    tags: Mapped[list] = mapped_column(JSON, default=list)
    notes: Mapped[list] = mapped_column(JSON, default=list)  # [{at, by, source, text}]
    ai_summary: Mapped[dict | None] = mapped_column(JSON)
    ai_at: Mapped[datetime | None] = mapped_column(DateTime)
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)
    __table_args__ = (UniqueConstraint("entity_type", "entity_id", name="uq_persona"),)


class ContentPost(Base):
    """A post (lesson notes, assignment, ...) the teacher sent to class groups through the bot."""
    __tablename__ = "content_posts"
    id: Mapped[int] = mapped_column(primary_key=True)
    class_id: Mapped[int] = mapped_column(ForeignKey("classes.id"), index=True)
    session_id: Mapped[int | None] = mapped_column(ForeignKey("sessions.id"))
    kind: Mapped[str] = mapped_column(String(16))
    number: Mapped[int | None] = mapped_column(Integer)
    title: Mapped[str] = mapped_column(String(300), default="")
    summary: Mapped[str | None] = mapped_column(Text)
    html: Mapped[str] = mapped_column(Text, default="")
    topics_new: Mapped[list] = mapped_column(JSON, default=list)
    topics_review: Mapped[list] = mapped_column(JSON, default=list)
    files: Mapped[dict] = mapped_column(JSON, default=dict)
    sent_to: Mapped[list] = mapped_column(JSON, default=list)
    author_id: Mapped[int | None] = mapped_column(ForeignKey("users.id"))
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)


class ImportBatch(Base):
    __tablename__ = "imports"
    id: Mapped[int] = mapped_column(primary_key=True)
    filename: Mapped[str] = mapped_column(String(255))
    kind: Mapped[str] = mapped_column(String(16), default="classes")
    method: Mapped[str] = mapped_column(String(16), default="structured")  # structured | llm | mixed
    status: Mapped[str] = mapped_column(String(16), default="preview")  # preview | applied | discarded
    rows: Mapped[list] = mapped_column(JSON, default=list)
    problems: Mapped[list] = mapped_column(JSON, default=list)
    stats: Mapped[dict] = mapped_column(JSON, default=dict)
    created_by: Mapped[int | None] = mapped_column(ForeignKey("users.id"))
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)


class JobMark(Base):
    """Scheduler bookkeeping so a reminder is never sent twice."""
    __tablename__ = "job_marks"
    key: Mapped[str] = mapped_column(String(120), primary_key=True)
    at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)


class Setting(Base):
    __tablename__ = "settings"
    key: Mapped[str] = mapped_column(String(64), primary_key=True)
    value: Mapped[dict | list | str | int | bool | None] = mapped_column(JSON)


Index("ix_events_class_ts", Event.class_id, Event.ts)
Index("ix_sessions_class_start", Session.class_id, Session.start_at)
