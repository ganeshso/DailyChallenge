"""Guarded PostgreSQL coverage for DC-74 immutable badge awards."""

from concurrent.futures import ThreadPoolExecutor
from datetime import date, timedelta
from threading import Barrier
from uuid import UUID, uuid4

import pytest
from fastapi import HTTPException
from sqlalchemy import event, func, select, text
from sqlalchemy.exc import DBAPIError
from sqlalchemy.orm import Session, sessionmaker

from app.core.config import Settings
from app.modules.challenges.models import Challenge, ChallengeParticipant
from app.modules.messaging.inbound_repository import InboundClaim
from app.modules.messaging.models import (
    ChallengeResponse,
    ChallengeResponseHistory,
    MessageOutbox,
    MessagingInboundUpdate,
    ProviderPollAssociation,
)
from app.modules.messaging.response_service import (
    ResponseProcessingResult,
    process_poll_answer_in_session,
)
from app.modules.scoring.badges import (
    BadgeEvidenceMismatch,
    ensure_badge_definitions,
    evaluate_settlement_badges,
)
from app.modules.scoring.models import (
    Badge,
    ChallengeScoreSettlement,
    PointTransaction,
    StudentBadge,
)
from app.modules.scoring.services import SettlementResult, settle_challenge
from app.modules.users.models import ApplicationRole, UserProfile
from app.modules.users.services import ActiveUserProfile
from tests.integration.test_poll_answer_resolution_postgres import (
    _add_poll_answer,
    _make_scenario,
)

pytestmark = pytest.mark.integration


def _teacher(profile_id: UUID) -> ActiveUserProfile:
    return ActiveUserProfile(
        profile=UserProfile(
            id=profile_id,
            display_name="DC-74 synthetic teacher",
            account_status="active",
        ),
        roles=frozenset({ApplicationRole.TEACHER}),
    )


def _scenario(
    session: Session,
    profile_id: UUID,
    *,
    group_id: UUID | None = None,
    student_id: UUID | None = None,
    correct: bool = True,
    link_identity: bool = True,
    challenge_date: date | None = None,
    display_name_snapshot: str = "DC67 eligible student",
    closed: bool = True,
):
    bot_id = 8_000_000_000 + uuid4().int % 900_000_000
    return _make_scenario(
        session,
        profile_id,
        account_id=str(bot_id),
        bot_id=bot_id,
        learning_group_id=group_id,
        eligible_student_id=student_id,
        eligible_display_name_snapshot=display_name_snapshot,
        challenge_status="closed" if closed else "published",
        challenge_date=challenge_date,
        option_ids=[0] if correct else [1],
        persistent_ids=["stable-first"] if correct else ["stable-second"],
        link_identity=link_identity,
    )


def _process(
    session: Session, inbox: MessagingInboundUpdate
) -> ResponseProcessingResult:
    assert inbox.claim_token is not None
    result = process_poll_answer_in_session(
        session,
        Settings(
            _env_file=None, telegram_webhook_bot_id=int(inbox.provider_account_id)
        ),
        InboundClaim(inbox.id, inbox.claim_token),
    )
    session.flush()
    return result


def _service_sessions(session: Session) -> sessionmaker[Session]:
    return sessionmaker(
        bind=session.connection(),
        class_=Session,
        expire_on_commit=False,
        join_transaction_mode="create_savepoint",
    )


def _settle(session: Session, profile_id: UUID, challenge_id: UUID) -> SettlementResult:
    with _service_sessions(session)() as service_session:
        return settle_challenge(service_session, _teacher(profile_id), challenge_id)


def _award_count(session: Session, code: str, student_id: UUID, group_id: UUID) -> int:
    statement = (
        select(func.count())
        .select_from(StudentBadge)
        .where(
            StudentBadge.badge_code == code,
            StudentBadge.student_id == student_id,
            StudentBadge.learning_group_id == group_id,
        )
    )
    return session.scalar(statement) or 0


def _assert_pg_state(
    session: Session,
    record: object,
    expected_state: str,
    *,
    expected_constraint_name: str | None = None,
) -> None:
    with pytest.raises(DBAPIError) as captured:
        with session.begin_nested():
            session.add(record)
            session.flush()
    assert getattr(captured.value.orig, "sqlstate", None) == expected_state
    if expected_constraint_name is not None:
        assert captured.value.orig.diag.constraint_name == expected_constraint_name


def test_badge_definitions_are_seeded_exactly_and_idempotently(
    integration_session: Session,
) -> None:
    first = ensure_badge_definitions(integration_session)
    first_ids = {code: row.id for code, row in first.items()}
    second = ensure_badge_definitions(integration_session)

    assert {code: row.id for code, row in second.items()} == first_ids
    assert {
        code: (row.display_name, row.award_scope, row.definition_version)
        for code, row in second.items()
    } == {
        "daily_star": ("Daily Star", "challenge", "v1"),
        "maths_explorer": ("Maths Explorer", "learning_group", "v1"),
    }


@pytest.mark.parametrize(
    "outcome", ("incorrect", "retracted", "unanswered", "unsettled")
)
def test_nonqualifying_outcomes_do_not_receive_badges(
    integration_session: Session, profile_identity: UUID, outcome: str
) -> None:
    challenge, _, inbox, _, _ = _scenario(
        integration_session,
        profile_identity,
        correct=outcome != "incorrect",
        link_identity=outcome != "unanswered",
    )
    original_payload = dict(inbox.normalized_payload)
    _process(integration_session, inbox)
    if outcome == "retracted":
        withdrawal = _add_poll_answer(
            integration_session,
            inbox,
            payload_template=original_payload,
            sequence=78,
            option_ids=[],
            persistent_ids=[],
        )
        _process(integration_session, withdrawal)

    student_id = integration_session.scalar(
        select(ChallengeParticipant.student_id).where(
            ChallengeParticipant.challenge_id == challenge.id
        )
    )
    assert student_id is not None
    if outcome == "unsettled":
        assert (
            integration_session.scalar(
                select(ChallengeScoreSettlement.id).where(
                    ChallengeScoreSettlement.challenge_id == challenge.id
                )
            )
            is None
        )
    else:
        _settle(integration_session, profile_identity, challenge.id)
    assert (
        _award_count(
            integration_session, "daily_star", student_id, challenge.learning_group_id
        )
        == 0
    )
    assert (
        _award_count(
            integration_session,
            "maths_explorer",
            student_id,
            challenge.learning_group_id,
        )
        == 0
    )


def test_daily_star_and_maths_explorer_milestone_at_four_five_and_six(
    integration_session: Session, profile_identity: UUID
) -> None:
    challenge, _identity, inbox, _, _ = _scenario(integration_session, profile_identity)
    group_id = challenge.learning_group_id
    student_id = integration_session.scalar(
        select(ChallengeParticipant.student_id).where(
            ChallengeParticipant.challenge_id == challenge.id
        )
    )
    assert student_id is not None

    next_date = challenge.challenge_date
    for settled_count in range(1, 7):
        if settled_count > 1:
            next_date += timedelta(days=1)
            challenge, _identity, inbox, _, _ = _scenario(
                integration_session,
                profile_identity,
                group_id=group_id,
                student_id=student_id,
                challenge_date=next_date,
            )
        _process(integration_session, inbox)
        if settled_count == 1:
            assert (
                _award_count(integration_session, "daily_star", student_id, group_id)
                == 0
            )
        result = _settle(integration_session, profile_identity, challenge.id)
        assert (
            _award_count(integration_session, "daily_star", student_id, group_id)
            == settled_count
        )
        assert _award_count(
            integration_session, "maths_explorer", student_id, group_id
        ) == int(settled_count >= 5)
        if settled_count == 5:
            explorer = integration_session.scalar(
                select(StudentBadge).where(
                    StudentBadge.badge_code == "maths_explorer",
                    StudentBadge.student_id == student_id,
                    StudentBadge.learning_group_id == group_id,
                )
            )
            assert explorer is not None
            assert explorer.triggering_settlement_id == result.settlement.id


def test_maths_explorer_milestone_is_isolated_by_learning_group(
    integration_session: Session, profile_identity: UUID
) -> None:
    first_a, _identity, inbox_a, _, _ = _scenario(integration_session, profile_identity)
    group_a = first_a.learning_group_id
    student_id = integration_session.scalar(
        select(ChallengeParticipant.student_id).where(
            ChallengeParticipant.challenge_id == first_a.id
        )
    )
    assert student_id is not None
    group_b_challenge, _, inbox_b, _, _ = _scenario(
        integration_session,
        profile_identity,
        student_id=student_id,
        challenge_date=first_a.challenge_date,
    )
    group_b = group_b_challenge.learning_group_id

    next_date = first_a.challenge_date
    group_a_challenges = [first_a]
    group_a_inboxes = [inbox_a]
    for _ in range(3):
        next_date += timedelta(days=1)
        challenge, _, inbox, _, _ = _scenario(
            integration_session,
            profile_identity,
            group_id=group_a,
            student_id=student_id,
            challenge_date=next_date,
        )
        group_a_challenges.append(challenge)
        group_a_inboxes.append(inbox)

    _process(integration_session, inbox_b)
    _settle(integration_session, profile_identity, group_b_challenge.id)
    for challenge, inbox in zip(group_a_challenges, group_a_inboxes, strict=True):
        _process(integration_session, inbox)
        _settle(integration_session, profile_identity, challenge.id)

    assert _award_count(integration_session, "maths_explorer", student_id, group_a) == 0
    assert _award_count(integration_session, "maths_explorer", student_id, group_b) == 0
    assert _award_count(integration_session, "daily_star", student_id, group_a) == 4
    assert _award_count(integration_session, "daily_star", student_id, group_b) == 1

    next_date += timedelta(days=1)
    fifth_a, _, fifth_inbox, _, _ = _scenario(
        integration_session,
        profile_identity,
        group_id=group_a,
        student_id=student_id,
        challenge_date=next_date,
    )
    _process(integration_session, fifth_inbox)
    _settle(integration_session, profile_identity, fifth_a.id)

    assert _award_count(integration_session, "maths_explorer", student_id, group_a) == 1
    assert _award_count(integration_session, "maths_explorer", student_id, group_b) == 0
    assert _award_count(integration_session, "daily_star", student_id, group_a) == 5
    assert _award_count(integration_session, "daily_star", student_id, group_b) == 1


def test_settlement_retry_reconciles_only_its_supported_award(
    integration_session: Session, profile_identity: UUID
) -> None:
    challenge, _identity, inbox, _, _ = _scenario(integration_session, profile_identity)
    _process(integration_session, inbox)
    student_id = integration_session.scalar(
        select(ChallengeParticipant.student_id).where(
            ChallengeParticipant.challenge_id == challenge.id
        )
    )
    response = integration_session.scalar(
        select(ChallengeResponse).where(ChallengeResponse.challenge_id == challenge.id)
    )
    history = integration_session.scalar(
        select(ChallengeResponseHistory).where(
            ChallengeResponseHistory.challenge_id == challenge.id
        )
    )
    association_id = integration_session.scalar(
        select(ProviderPollAssociation.id)
        .join(
            MessageOutbox,
            MessageOutbox.id == ProviderPollAssociation.publication_outbox_id,
        )
        .where(MessageOutbox.challenge_id == challenge.id)
    )
    assert student_id is not None and response is not None and history is not None
    assert association_id is not None
    settlement = ChallengeScoreSettlement(
        challenge_id=challenge.id,
        provider_poll_association_id=association_id,
        closes_at_snapshot=challenge.closes_at,
        closed_at_snapshot=challenge.closed_at,
        effective_cutoff=min(challenge.closes_at, challenge.closed_at),
        participant_count=1,
        answered_count=1,
        correct_count=1,
        settled_by_user_profile_id=profile_identity,
    )
    integration_session.add(settlement)
    integration_session.flush()
    integration_session.add(
        PointTransaction(
            settlement_id=settlement.id,
            challenge_id=challenge.id,
            student_id=student_id,
            final_response_id=response.id,
            final_response_history_id=history.id,
            outcome="correct",
            points=10,
        )
    )
    integration_session.flush()

    first = _settle(integration_session, profile_identity, challenge.id)
    second = _settle(integration_session, profile_identity, challenge.id)

    assert not first.created and not second.created
    assert first.settlement.id == settlement.id == second.settlement.id
    assert (
        _award_count(
            integration_session, "daily_star", student_id, challenge.learning_group_id
        )
        == 1
    )


def test_badge_failure_rolls_back_new_settlement_and_ledger(
    integration_session: Session, profile_identity: UUID
) -> None:
    existing_awards = integration_session.scalar(
        select(func.count()).select_from(StudentBadge)
    )
    assert existing_awards is not None
    challenge, _identity, inbox, _, _ = _scenario(integration_session, profile_identity)
    _process(integration_session, inbox)

    def corrupt_badge_definition(session: Session, *_args) -> None:
        for row in session.new:
            if isinstance(row, StudentBadge):
                row.badge_id = uuid4()

    event.listen(Session, "before_flush", corrupt_badge_definition)
    try:
        with pytest.raises(HTTPException) as failure:
            _settle(integration_session, profile_identity, challenge.id)
        assert failure.value.status_code == 503
    finally:
        event.remove(Session, "before_flush", corrupt_badge_definition)

    assert (
        integration_session.scalar(
            select(ChallengeScoreSettlement.id).where(
                ChallengeScoreSettlement.challenge_id == challenge.id
            )
        )
        is None
    )
    assert (
        integration_session.scalar(
            select(PointTransaction.id).where(
                PointTransaction.challenge_id == challenge.id
            )
        )
        is None
    )
    assert (
        integration_session.scalar(select(func.count()).select_from(StudentBadge))
        == existing_awards
    )
    assert (
        integration_session.scalar(
            select(MessageOutbox.id).where(
                MessageOutbox.challenge_id == challenge.id,
                MessageOutbox.event_type == "private_correct_congratulations",
            )
        )
        is None
    )


def test_inconsistent_triggering_evidence_fails_closed(
    integration_session: Session, profile_identity: UUID
) -> None:
    challenge, _identity, inbox, _, _ = _scenario(integration_session, profile_identity)
    _process(integration_session, inbox)
    missing_id = uuid4()
    with pytest.raises(BadgeEvidenceMismatch):
        evaluate_settlement_badges(
            integration_session, missing_id, challenge.learning_group_id
        )

    settlement = ChallengeScoreSettlement(
        challenge_id=challenge.id,
        provider_poll_association_id=integration_session.scalar(
            select(ProviderPollAssociation.id)
            .join(
                MessageOutbox,
                MessageOutbox.id == ProviderPollAssociation.publication_outbox_id,
            )
            .where(MessageOutbox.challenge_id == challenge.id)
        ),
        closes_at_snapshot=challenge.closes_at,
        closed_at_snapshot=challenge.closed_at,
        effective_cutoff=min(challenge.closes_at, challenge.closed_at),
        participant_count=1,
        answered_count=1,
        correct_count=1,
        settled_by_user_profile_id=profile_identity,
    )
    integration_session.add(settlement)
    integration_session.flush()
    other_group, *_ = _scenario(integration_session, profile_identity)
    with pytest.raises(BadgeEvidenceMismatch):
        evaluate_settlement_badges(
            integration_session, settlement.id, other_group.learning_group_id
        )
    with pytest.raises(BadgeEvidenceMismatch):
        evaluate_settlement_badges(
            integration_session, settlement.id, challenge.learning_group_id
        )


def test_badge_constraints_privileges_stable_code_uniqueness_and_immutability(
    integration_session: Session, profile_identity: UUID
) -> None:
    challenge, _identity, inbox, _, _ = _scenario(integration_session, profile_identity)
    first_challenge = challenge
    first_settlement = None
    student_id = integration_session.scalar(
        select(ChallengeParticipant.student_id).where(
            ChallengeParticipant.challenge_id == challenge.id
        )
    )
    assert student_id is not None
    next_date = challenge.challenge_date
    for index in range(5):
        if index:
            next_date += timedelta(days=1)
            challenge, _identity, inbox, _, _ = _scenario(
                integration_session,
                profile_identity,
                group_id=first_challenge.learning_group_id,
                student_id=student_id,
                challenge_date=next_date,
            )
        _process(integration_session, inbox)
        result = _settle(integration_session, profile_identity, challenge.id)
        if index == 0:
            first_settlement = result
    assert first_settlement is not None
    star = integration_session.scalar(
        select(StudentBadge).where(
            StudentBadge.triggering_settlement_id == first_settlement.settlement.id,
            StudentBadge.badge_code == "daily_star",
        )
    )
    definition = integration_session.get(Badge, star.badge_id) if star else None
    assert star is not None and definition is not None
    explorer = integration_session.scalar(
        select(StudentBadge).where(
            StudentBadge.badge_code == "maths_explorer",
            StudentBadge.student_id == student_id,
            StudentBadge.learning_group_id == first_challenge.learning_group_id,
        )
    )
    assert explorer is not None

    version_two = Badge(
        code="daily_star",
        definition_version="v2",
        display_name="Daily Star",
        award_scope="challenge",
    )
    integration_session.add(version_two)
    integration_session.flush()
    _assert_pg_state(
        integration_session,
        StudentBadge(
            badge_id=version_two.id,
            badge_code="daily_star",
            award_scope="challenge",
            student_id=star.student_id,
            learning_group_id=star.learning_group_id,
            challenge_id=star.challenge_id,
            triggering_settlement_id=star.triggering_settlement_id,
        ),
        "23505",
    )

    explorer_version_two = Badge(
        code="maths_explorer",
        definition_version="v2",
        display_name="Maths Explorer version two",
        award_scope="learning_group",
    )
    integration_session.add(explorer_version_two)
    integration_session.flush()
    _assert_pg_state(
        integration_session,
        StudentBadge(
            badge_id=explorer_version_two.id,
            badge_code="maths_explorer",
            award_scope="learning_group",
            student_id=explorer.student_id,
            learning_group_id=explorer.learning_group_id,
            challenge_id=None,
            triggering_settlement_id=explorer.triggering_settlement_id,
        ),
        "23505",
        expected_constraint_name="uq_student_badges_group_award",
    )

    for statement, row_id in (
        ("UPDATE badges SET display_name='Changed' WHERE id=:id", definition.id),
        ("DELETE FROM badges WHERE id=:id", definition.id),
        ("UPDATE student_badges SET badge_code='other' WHERE id=:id", star.id),
        ("DELETE FROM student_badges WHERE id=:id", star.id),
    ):
        with pytest.raises(DBAPIError) as failure:
            with integration_session.begin_nested():
                integration_session.execute(text(statement), {"id": row_id})
        assert getattr(failure.value.orig, "sqlstate", None) == "55000"

    properties = integration_session.execute(
        text(
            "SELECT c.relname,c.relrowsecurity,"
            "has_table_privilege('anon',c.oid,'SELECT'),"
            "has_table_privilege('authenticated',c.oid,'INSERT') "
            "FROM pg_class c WHERE c.oid IN "
            "('public.badges'::regclass,'public.student_badges'::regclass)"
        )
    ).all()
    assert len(properties) == 2
    assert all(row.relrowsecurity and not row[2] and not row[3] for row in properties)
    assert (
        integration_session.scalar(
            text(
                "SELECT count(*) FROM pg_policies "
                "WHERE schemaname='public' AND tablename IN ('badges','student_badges')"
            )
        )
        == 0
    )
    fk_properties = integration_session.execute(
        text(
            "SELECT conname,confdeltype,confupdtype FROM pg_constraint "
            "WHERE conrelid='public.student_badges'::regclass AND contype='f'"
        )
    ).all()
    assert len(fk_properties) == 6
    assert all(
        row.confdeltype == "r" and row.confupdtype == "r" for row in fk_properties
    )

    for role, statement in (
        ("anon", "SELECT id FROM badges"),
        (
            "authenticated",
            "INSERT INTO student_badges "
            "(badge_id,badge_code,award_scope,student_id,learning_group_id,"
            "triggering_settlement_id) VALUES "
            "(:badge,:code,:scope,:student,:group,:settlement)",
        ),
    ):
        with pytest.raises(DBAPIError) as failure:
            with integration_session.begin_nested():
                integration_session.execute(text(f"SET LOCAL ROLE {role}"))
                integration_session.execute(
                    text(statement),
                    {
                        "badge": star.badge_id,
                        "code": star.badge_code,
                        "scope": star.award_scope,
                        "student": star.student_id,
                        "group": star.learning_group_id,
                        "settlement": star.triggering_settlement_id,
                    },
                )
        assert getattr(failure.value.orig, "sqlstate", None) == "42501"


def test_concurrent_settlements_serialize_daily_and_group_awards(
    integration_session: Session,
    profile_identity: UUID,
    migrated_integration_engine,
) -> None:
    group_id = None
    student_id = None
    next_date = date.today()
    challenge_ids: list[UUID] = []
    for index in range(6):
        if index:
            next_date += timedelta(days=1)
        challenge, _identity, inbox, _, _ = _scenario(
            integration_session,
            profile_identity,
            group_id=group_id,
            student_id=student_id,
            challenge_date=next_date,
            closed=False,
        )
        if group_id is None:
            group_id = challenge.learning_group_id
            student_id = integration_session.scalar(
                select(ChallengeParticipant.student_id).where(
                    ChallengeParticipant.challenge_id == challenge.id
                )
            )
        _process(integration_session, inbox)
        challenge_ids.append(challenge.id)
    assert group_id is not None and student_id is not None
    independent_sessions = sessionmaker(
        bind=migrated_integration_engine,
        class_=Session,
        expire_on_commit=False,
    )
    integration_session.commit()

    def close_challenge(challenge_id: UUID) -> None:
        with independent_sessions.begin() as session:
            challenge = session.get(Challenge, challenge_id)
            assert challenge is not None
            closed_at = session.scalar(
                select(text("clock_timestamp() + interval '1 hour'"))
            )
            challenge.status = "closed"
            challenge.closed_at = closed_at

    # The participant-sealing guard is first committed while these challenges are
    # published. Closure then occurs in its own transaction, as in production.
    for challenge_id in challenge_ids[:4]:
        close_challenge(challenge_id)
        with independent_sessions() as session:
            result = settle_challenge(session, _teacher(profile_identity), challenge_id)
            assert result.created
    with independent_sessions() as verify:
        assert _award_count(verify, "maths_explorer", student_id, group_id) == 0
    candidate_ids = challenge_ids[4:]
    for challenge_id in candidate_ids:
        close_challenge(challenge_id)

    start = Barrier(2)

    def settle_one(challenge_id: UUID) -> SettlementResult:
        with independent_sessions() as session:
            start.wait(timeout=10)
            return settle_challenge(session, _teacher(profile_identity), challenge_id)

    with ThreadPoolExecutor(max_workers=2) as executor:
        results = list(executor.map(settle_one, candidate_ids))

    assert all(result.created for result in results)
    with independent_sessions() as verify:
        assert _award_count(verify, "daily_star", student_id, group_id) == 6
        explorer = verify.scalar(
            select(StudentBadge).where(
                StudentBadge.badge_code == "maths_explorer",
                StudentBadge.student_id == student_id,
                StudentBadge.learning_group_id == group_id,
            )
        )
        assert explorer is not None
        assert explorer.triggering_settlement_id in {
            result.settlement.id for result in results
        }
