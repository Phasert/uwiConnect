"""Query persisted notifications for a user's inbox."""

from __future__ import annotations

from typing import Any

from sqlalchemy import update
from sqlmodel import Session, select

from app.database import engine
from app.models.notification import Notification


def inbox(user_id: int) -> list[dict[str, Any]]:
    with Session(engine) as session:
        rows = session.exec(
            select(Notification)
            .where(Notification.user_id == user_id)
            .order_by(Notification.id.desc())
        ).all()
        return [r.model_dump() for r in rows]


def mark_all_read(user_id: int) -> int:
    with Session(engine) as session:
        result = session.execute(
            update(Notification)
            .where(
                Notification.user_id == user_id,
                Notification.is_read.is_(False),
            )
            .values(is_read=True)
        )
        session.commit()
        return result.rowcount or 0


def notification_for_user(user_id: int, notification_id: int) -> Notification | None:
    with Session(engine) as session:
        return session.exec(
            select(Notification).where(
                Notification.id == notification_id, Notification.user_id == user_id
            )
        ).first()


def mark_read(user_id: int, notification_id: int) -> bool:
    with Session(engine) as session:
        result = session.execute(
            update(Notification)
            .where(Notification.id == notification_id, Notification.user_id == user_id)
            .values(is_read=True)
        )
        session.commit()
        return bool(result.rowcount)
