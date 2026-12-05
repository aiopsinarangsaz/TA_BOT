# Architecture

Python 3.10+, aiogram 3, SQLAlchemy 2 async (SQLite by default, any async URL works) and any
OpenAI-compatible model endpoint.

## Layers

```
tg/ (handlers, flows, screens, assistant)   ← Telegram updates
        │  calls
services/ (classes, sessions, verification, explanations, requests, messaging, personas, reports, importer)
        │  inside one Unit of work
db/models.py  ── events + notifications (outbox) written in the same transaction
        │
outbox.py  → Telegram, after commit, status recorded per notification
scheduler.py → services (reminders, timeouts, digests, personas), idempotent via JobMark
```

Handlers don't write to the database themselves. Every change is a service call inside
`app.unit(actor_id, source)`.

## Unit of work, events and the outbox (`services/unit.py`, `outbox.py`)

- `Unit.emit(type, summary, …)` writes an `Event` row. Event types are a closed list in `services/catalog.py`.
- Events carry `chain_id` and `parent_id`. The first event starts a chain and every follow-up (verification
  asked, answer, mismatch, explanation, resolution, makeup) joins it. History screens and reports read chains.
- `Unit.to_user / to_users / to_chats` queue `Notification` rows for the event. The outbox worker sends them
  after commit and stores `sent`, `failed` (with the error) or `no_account` (person hasn't linked Telegram yet).
  People who join later get a summary of their classes instead of the backlog.
- Duplicate notifications to the same person for the same event are dropped inside a unit.

## Main tables (`db/models.py`)

`users` (multi-role, team, invite code, phone), `teams`, `students`, `classes`, `class_staff` (teacher/mentor
assignments with start/end and from-session, so mid-course changes are history, not overwrites),
`enrollments` (student × class × mentor, registration type), `sessions` (regular/makeup/extra, status,
teacher, delays), `attendance` (present/absent/late/excused, notified flag), `incidents` (cancellation,
not_reported, unnotified_absence, teacher_late, outsider_report, complaint), `verifications` (one row per
asked person), `explanations`, `change_requests` (reschedule/makeup proposals that need the teacher),
`staff_messages` (raw + rewritten text + extracted data), `chats` (purpose: class, teachers, mentor_team,
announcements, management), `events`, `notifications`, `personas`, `content_posts`, `imports`, `job_marks`,
`settings`.

## Blind verification (`services/verification.py`)

1. A cancellation (or an unreported session) opens an `Incident` with the reporter's claimed origin
   (student / teacher / academy).
2. The class teacher, the student's mentor(s) and their head mentor each get a question. They do not see
   the claim or each other's answers. The reporter's own claim counts as their answer.
3. `evaluate` runs on every answer and on timeout (`VERIFY_TIMEOUT_HOURS`):
   all answers agree → `confirmed`; they differ → `disputed`, explanations are requested from the people whose
   answer differs from the majority/claim; too few answers → `unverified`.
4. Managers (and head mentors within their team) resolve the incident with a final origin and a note.
   Reports count cancellations by the final origin, falling back to the confirmed one.

## Wizard flows (`tg/wizard.py`, `tg/flows_ops.py`, `tg/flows_people.py`)

A flow is a list of steps (pick class, pick session, pick student, choose, text, date, time, confirm). Each
step only offers what the user may act on (`tg/options.py` + `services/access.py`). Flows can start
pre-filled from a button (`f:<flow>:k=v,…`, short keys in `tg/common.py`) or from the assistant. The last
step is a preview, and the commit calls one service function.

Group buttons open the form in the user's private chat (`private_state`), so nothing personal is typed in a
group.

## Assistant (`tg/assistant.py`, `tg/handlers/assistant_h.py`)

- The model gets the sentence, the intents this user is allowed and a bit of context (their classes, today's
  sessions), and returns one intent plus slot text copied from the sentence.
- Slots are resolved against the user's own scope with fuzzy name matching. Dates and times are parsed by
  `ui/fa.py`, not the model. Names that don't match are asked in the form.
- Without a model a keyword scorer picks the intent. Either way the user ends up in a pre-filled form.
- Short queries that look like a name search (class, student, person) show results directly.
- Voice messages are transcribed when an `audio` model role exists.

## Staff messages (`services/messaging.py`, `llm/tasks.rewrite_message`)

The raw text is kept. The model returns a clean version, a category, urgency, student/date mentions, follow-up
actions (shown as buttons, e.g. pre-notify an absence), persona notes and an optional class announcement. The
sender sees the rewrite before it is sent and can send the original instead.

## Groups (`tg/handlers/groups_h.py`)

- `my_chat_member` registers the chat; a manager picks its purpose (or `/link` in the group).
- In a class group, messages addressed to the bot by people without an account are classified
  (`llm/tasks.classify_group_message`): absence/lateness reports go to the student's mentor with a
  pre-notify button and are logged as `group.report`. Staff who address the bot in a group continue in private.
- With the `group_listen` setting on (and privacy mode off in BotFather) plain group messages are read too.

## Scheduler (`scheduler.py`)

`tick(now)` runs every minute: reminder before class, "did it start?" after `ASK_AFTER_START_MIN`, late alert at
15 minutes, report + attendance request after the end, `not_reported` after `NOT_REPORTED_AFTER_MIN`,
content reminder, day-before reminder, verification/explanation reminders and expiry, nightly digest at
`DIGEST_HOUR`, persona refresh at 03:00. Each job writes a `JobMark` key first, so restarts never resend.

## Import (`ingest/classes_csv.py`, `services/importer.py`)

Header detection over the first rows, Persian/English header aliases, Jalali dates, weekday parsing, time slots
("17:00 - 18:30" gives the duration). Incomplete rows and header-less files go to the model in chunks; every
model record is normalised and validated again. Problems are listed with the file's own row numbers. Applying
creates staff placeholders with invite codes, classes with their session timeline, students and enrollments;
re-importing the same file changes nothing and sends nothing.

## Personas (`services/personas.py`)

Numbers from the database (attendance, lateness, cancellations by origin, response times, notes), refreshed
nightly. With a model there is also a short written analysis based on those numbers. Used on cards and as
context when rewriting messages.

## Permissions (`services/access.py`)

`ACTIONS` maps an action to the roles allowed to do it. Scope (which classes and students) comes from
`class_staff`, `enrollments` and teams. Callbacks check both again, so a hand-made callback can't reach
anything outside the user's scope (`test_permissions_are_enforced_on_crafted_buttons`).

## Tests

- `tests/conftest.py`: temporary SQLite database, `FakeLLM` that returns scripted JSON per task.
- `tests/tgfake.py`: fake Bot API session. Updates go through the real dispatcher with all routers, middleware,
  FSM and the outbox; only the network is fake.
- Nothing talks to Telegram or a real model.
