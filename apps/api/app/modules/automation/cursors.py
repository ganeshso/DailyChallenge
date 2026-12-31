"""Durable rotating keyset pages shared by bounded lifecycle stages."""

from sqlalchemy import Select, cast
from sqlalchemy.orm import Session, sessionmaker

from app.modules.automation.models import AutomationStageCursor


def rotating_candidate_page(
    sessions: sessionmaker[Session],
    *,
    stage_key: str,
    candidate_key,
    statement: Select,
    limit: int,
) -> list:
    """Advance a durable keyset cursor before returning a bounded candidate page."""
    with sessions() as session:
        cursor = session.get(AutomationStageCursor, stage_key)
        last_key = cursor.last_candidate_id if cursor is not None else None
        base = statement.order_by(None)
        page = []
        if last_key is not None:
            page = session.scalars(
                base.where(candidate_key > cast(last_key, candidate_key.type))
                .order_by(candidate_key)
                .limit(limit)
            ).all()
        if len(page) < limit:
            wrap = base
            if last_key is not None:
                wrap = wrap.where(candidate_key <= cast(last_key, candidate_key.type))
            page.extend(
                session.scalars(
                    wrap.order_by(candidate_key).limit(limit - len(page))
                ).all()
            )
        if page:
            if cursor is None:
                cursor = AutomationStageCursor(stage_key=stage_key)
                session.add(cursor)
            cursor.last_candidate_id = str(page[-1])
            session.commit()
        return page
