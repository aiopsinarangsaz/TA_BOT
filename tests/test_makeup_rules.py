from __future__ import annotations

from bot.db.models import User
from bot.services import access
from bot.tg import flows_ops


def _user(*roles: str) -> User:
    return User(full_name="x", roles=list(roles), active=True)


def test_mentors_only_add_to_end_or_leave_to_platform():
    for roles in (("mentor",), ("head_mentor", "mentor")):
        assert [v for _, v in flows_ops._makeup_choices(_user(*roles))] == ["end", "later"]
        assert not access.can(_user(*roles), "session.makeup")
    for roles in (("teacher",), ("admin",), ("deputy",)):
        assert [v for _, v in flows_ops._makeup_choices(_user(*roles))] == ["end", "set", "later", "none"]
        assert access.can(_user(*roles), "session.makeup")
