"""Session helpers for isolating outbox integration tests by challenge."""

from uuid import UUID

from sqlalchemy import event
from sqlalchemy.orm import Session, sessionmaker, with_loader_criteria

from app.modules.messaging.models import MessageOutbox


def challenge_scoped_sessionmaker(
    bind: object,
    challenge_id: UUID | tuple[UUID, ...],
    **session_options: object,
) -> sessionmaker[Session]:
    """Scope dispatcher ORM reads to one test challenge.

    The dispatch implementation itself remains unchanged.
    """

    class ChallengeScopedSession(Session):
        pass

    challenge_ids = (challenge_id,) if isinstance(challenge_id, UUID) else challenge_id

    @event.listens_for(ChallengeScopedSession, "do_orm_execute")
    def scope_outbox_reads(execute_state) -> None:
        if execute_state.is_select:
            execute_state.statement = execute_state.statement.options(
                with_loader_criteria(
                    MessageOutbox,
                    lambda outbox: outbox.challenge_id.in_(challenge_ids),
                    include_aliases=True,
                )
            )

    return sessionmaker(
        bind=bind,
        class_=ChallengeScopedSession,
        **session_options,
    )
