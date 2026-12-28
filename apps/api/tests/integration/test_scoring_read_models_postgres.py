"""Guarded PostgreSQL coverage for DC-75 historical read models."""

from datetime import timedelta
from uuid import UUID, uuid4

import pytest
from fastapi import FastAPI, HTTPException
from fastapi.testclient import TestClient
from sqlalchemy import event, select, text, update
from sqlalchemy.orm import Session, sessionmaker

from app.modules.challenges.models import Challenge, ChallengeParticipant
from app.modules.groups.models import GroupMembership
from app.modules.scoring import read_models
from app.modules.scoring.models import ChallengeScoreSettlement
from app.modules.scoring.routes import router as scoring_router
from app.modules.scoring.services import settle_challenge
from app.modules.students.models import Student
from app.modules.users.models import ApplicationRole
from app.modules.users.services import (
    ActiveUserProfile,
    get_active_profile,
    get_user_session,
)
from tests.integration.test_badges_postgres import (
    _process,
    _scenario,
    _settle,
    _teacher,
)
from tests.integration.test_poll_answer_resolution_postgres import _add_poll_answer

pytestmark = pytest.mark.integration


def _progress(session: Session, profile_id: UUID, group_id: UUID, student_id: UUID):
    return read_models.get_student_progress(
        session, _teacher(profile_id), group_id, student_id
    )


def _staff_client(session: Session, current: ActiveUserProfile) -> TestClient:
    app = FastAPI()
    app.include_router(scoring_router, prefix="/api/v1")
    app.dependency_overrides[get_active_profile] = lambda: current
    app.dependency_overrides[get_user_session] = lambda: session
    return TestClient(app)


def test_leaderboard_ranks_all_settled_snapshot_participants_without_join_duplication(
    integration_session: Session, profile_identity: UUID
) -> None:
    first, _, inbox, _, _ = _scenario(integration_session, profile_identity)
    group_id = first.learning_group_id
    first_date = first.challenge_date
    top_student = integration_session.scalar(
        select(ChallengeParticipant.student_id).where(
            ChallengeParticipant.challenge_id == first.id
        )
    )
    assert top_student is not None
    _process(integration_session, inbox)
    _settle(integration_session, profile_identity, first.id)

    top_again, _, top_inbox, _, _ = _scenario(
        integration_session,
        profile_identity,
        group_id=group_id,
        student_id=top_student,
        challenge_date=first_date + timedelta(days=1),
        display_name_snapshot="Most recent snapshot",
    )
    _process(integration_session, top_inbox)
    _settle(integration_session, profile_identity, top_again.id)

    tied_students = []
    for day, display_name in ((2, "zulu"), (3, "Alpha")):
        challenge, _, answer, _, _ = _scenario(
            integration_session,
            profile_identity,
            group_id=group_id,
            challenge_date=first_date + timedelta(days=day),
            display_name_snapshot=display_name,
        )
        tied_student = integration_session.scalar(
            select(ChallengeParticipant.student_id).where(
                ChallengeParticipant.challenge_id == challenge.id
            )
        )
        assert tied_student is not None
        tied_students.append(tied_student)
        _process(integration_session, answer)
        _settle(integration_session, profile_identity, challenge.id)

    zero, _, no_answer, _, _ = _scenario(
        integration_session,
        profile_identity,
        group_id=group_id,
        link_identity=False,
        challenge_date=first_date + timedelta(days=4),
    )
    zero_student = integration_session.scalar(
        select(ChallengeParticipant.student_id).where(
            ChallengeParticipant.challenge_id == zero.id
        )
    )
    assert zero_student is not None
    _process(integration_session, no_answer)
    _settle(integration_session, profile_identity, zero.id)

    unsettled, _, _, _, _ = _scenario(
        integration_session,
        profile_identity,
        group_id=group_id,
        challenge_date=first_date + timedelta(days=5),
        closed=False,
    )
    unsettled_student = integration_session.scalar(
        select(ChallengeParticipant.student_id).where(
            ChallengeParticipant.challenge_id == unsettled.id
        )
    )
    assert unsettled_student is not None

    other_group_challenge, _, other_group_answer, _, _ = _scenario(
        integration_session, profile_identity
    )
    _process(integration_session, other_group_answer)
    _settle(integration_session, profile_identity, other_group_challenge.id)

    # Historical participation is sufficient even without current membership;
    # changing the current Student label does not replace the stored snapshot.
    integration_session.execute(
        update(Student)
        .where(Student.id == top_student)
        .values(display_name="Changed current roster name")
    )
    assert (
        integration_session.scalar(
            select(GroupMembership.id).where(
                GroupMembership.learning_group_id == group_id,
                GroupMembership.student_id == top_student,
                GroupMembership.status == "active",
            )
        )
        is None
    )

    result = read_models.get_group_leaderboard(
        integration_session, _teacher(profile_identity), group_id
    )
    by_student = {entry.student_id: entry for entry in result.entries}
    assert len(result.entries) == 4
    assert result.entries[0].student_id == top_student
    assert (by_student[top_student].total_points, by_student[top_student].rank) == (
        20,
        1,
    )
    assert {by_student[student].rank for student in tied_students} == {2}
    assert all(by_student[student].total_points == 10 for student in tied_students)
    assert [entry.student_id for entry in result.entries[1:3]] == sorted(
        tied_students, key=lambda student: by_student[student].display_name.casefold()
    )
    assert (by_student[zero_student].total_points, by_student[zero_student].rank) == (
        0,
        4,
    )
    assert by_student[top_student].display_name == "Most recent snapshot"
    assert by_student[top_student].badge_counts.daily_star == 2
    assert by_student[zero_student].badge_counts.daily_star == 0
    assert unsettled_student not in by_student
    other_group_student = integration_session.scalar(
        select(ChallengeParticipant.student_id).where(
            ChallengeParticipant.challenge_id == other_group_challenge.id
        )
    )
    assert other_group_student not in by_student


def test_progress_aggregates_final_outcomes_rates_badges_and_group_scope(
    integration_session: Session, profile_identity: UUID
) -> None:
    first, _, inbox, _, _ = _scenario(integration_session, profile_identity)
    group_id = first.learning_group_id
    student_id = integration_session.scalar(
        select(ChallengeParticipant.student_id).where(
            ChallengeParticipant.challenge_id == first.id
        )
    )
    assert student_id is not None
    first_date = first.challenge_date

    outcomes: list[tuple[str, object, object]] = [("correct", first, inbox)]
    for day in range(1, 5):
        challenge, _, answer, _, _ = _scenario(
            integration_session,
            profile_identity,
            group_id=group_id,
            student_id=student_id,
            challenge_date=first_date + timedelta(days=day),
        )
        outcomes.append(("correct", challenge, answer))
    for day in range(5, 7):
        challenge, _, answer, _, _ = _scenario(
            integration_session,
            profile_identity,
            group_id=group_id,
            student_id=student_id,
            correct=False,
            challenge_date=first_date + timedelta(days=day),
        )
        outcomes.append(("incorrect", challenge, answer))
    withdrawn, _, withdrawal_source, _, _ = _scenario(
        integration_session,
        profile_identity,
        group_id=group_id,
        student_id=student_id,
        challenge_date=first_date + timedelta(days=7),
    )
    withdrawal_payload = dict(withdrawal_source.normalized_payload)
    withdrawal = _add_poll_answer(
        integration_session,
        withdrawal_source,
        payload_template=withdrawal_payload,
        sequence=78,
        option_ids=[],
        persistent_ids=[],
    )
    outcomes.append(("retracted", withdrawn, (withdrawal_source, withdrawal)))
    unanswered, _, no_answer, _, _ = _scenario(
        integration_session,
        profile_identity,
        group_id=group_id,
        student_id=student_id,
        link_identity=False,
        challenge_date=first_date + timedelta(days=8),
    )
    outcomes.append(("unanswered", unanswered, no_answer))

    for outcome, challenge, inbox_or_pair in outcomes:
        if outcome == "retracted":
            source, withdrawal = inbox_or_pair
            _process(integration_session, source)
            _process(integration_session, withdrawal)
        else:
            _process(integration_session, inbox_or_pair)
        _settle(integration_session, profile_identity, challenge.id)

    unsettled, _, _, _, _ = _scenario(
        integration_session,
        profile_identity,
        group_id=group_id,
        student_id=student_id,
        challenge_date=first_date + timedelta(days=9),
        closed=False,
    )
    other_group, _, other_answer, _, _ = _scenario(
        integration_session,
        profile_identity,
        student_id=student_id,
    )
    _process(integration_session, other_answer)
    _settle(integration_session, profile_identity, other_group.id)

    progress = _progress(integration_session, profile_identity, group_id, student_id)
    assert progress.settled_challenges_count == 9
    assert (
        progress.answered_count,
        progress.correct_count,
        progress.incorrect_count,
    ) == (
        7,
        5,
        2,
    )
    assert (progress.retracted_count, progress.no_response_count) == (1, 1)
    assert progress.unanswered_count == 2
    assert (progress.answer_rate, progress.correctness_rate) == (77.8, 71.4)
    assert progress.total_points == 50
    assert progress.badge_counts.daily_star == 5
    assert progress.badge_counts.maths_explorer == 1
    assert (
        integration_session.scalar(
            select(ChallengeScoreSettlement.id).where(
                ChallengeScoreSettlement.challenge_id == unsettled.id
            )
        )
        is None
    )

    with pytest.raises(HTTPException) as missing:
        _progress(integration_session, profile_identity, group_id, uuid4())
    assert missing.value.status_code == 404
    assert missing.value.detail == "Student progress not found."


def test_read_models_enforce_group_ownership_admin_access_and_empty_groups(
    integration_session: Session, profile_identity: UUID
) -> None:
    challenge, _, inbox, _, _ = _scenario(integration_session, profile_identity)
    _process(integration_session, inbox)
    _settle(integration_session, profile_identity, challenge.id)

    owner_teacher = _teacher(profile_identity)
    admin = ActiveUserProfile(
        profile=_teacher(uuid4()).profile,
        roles=frozenset({ApplicationRole.ADMIN}),
    )
    other_teacher = _teacher(uuid4())
    assert read_models.get_group_leaderboard(
        integration_session, owner_teacher, challenge.learning_group_id
    ).entries
    assert read_models.get_group_leaderboard(
        integration_session, admin, challenge.learning_group_id
    ).entries
    with pytest.raises(HTTPException) as denied:
        read_models.get_group_leaderboard(
            integration_session, other_teacher, challenge.learning_group_id
        )
    assert denied.value.status_code == 404

    empty, _, _, _, _ = _scenario(integration_session, profile_identity, closed=False)
    empty_response = read_models.get_group_leaderboard(
        integration_session, owner_teacher, empty.learning_group_id
    )
    assert empty_response.entries == []


def test_http_read_routes_return_allowlisted_results_and_deny_other_teacher(
    integration_session: Session, profile_identity: UUID
) -> None:
    challenge, _, inbox, _, _ = _scenario(integration_session, profile_identity)
    _process(integration_session, inbox)
    _settle(integration_session, profile_identity, challenge.id)
    student_id = integration_session.scalar(
        select(ChallengeParticipant.student_id).where(
            ChallengeParticipant.challenge_id == challenge.id
        )
    )
    assert student_id is not None

    owner_client = _staff_client(integration_session, _teacher(profile_identity))
    leaderboard = owner_client.get(
        f"/api/v1/groups/{challenge.learning_group_id}/leaderboard"
    )
    assert leaderboard.status_code == 200
    assert leaderboard.json()["entries"][0]["total_points"] == 10
    assert set(leaderboard.json()["entries"][0]) == {
        "student_id",
        "display_name",
        "total_points",
        "rank",
        "badge_counts",
    }
    progress = owner_client.get(
        f"/api/v1/groups/{challenge.learning_group_id}/students/{student_id}/progress"
    )
    assert progress.status_code == 200
    assert progress.json()["correct_count"] == 1
    assert "provider_account_id" not in progress.json()
    admin_profile = _teacher(uuid4())
    admin_client = _staff_client(
        integration_session,
        ActiveUserProfile(
            profile=admin_profile.profile,
            roles=frozenset({ApplicationRole.ADMIN}),
        ),
    )
    assert (
        admin_client.get(
            f"/api/v1/groups/{challenge.learning_group_id}/leaderboard"
        ).status_code
        == 200
    )
    other_teacher_client = _staff_client(integration_session, _teacher(uuid4()))
    denied = other_teacher_client.get(
        f"/api/v1/groups/{challenge.learning_group_id}/leaderboard"
    )
    assert denied.status_code == 404
    assert denied.json() == {"detail": "Group not found."}


def test_incomplete_ledger_evidence_fails_closed_without_inventing_zero_points(
    integration_session: Session, profile_identity: UUID
) -> None:
    challenge, _, inbox, _, _ = _scenario(integration_session, profile_identity)
    _process(integration_session, inbox)
    assert inbox.provider_poll_association_id is not None
    settlement = ChallengeScoreSettlement(
        challenge_id=challenge.id,
        provider_poll_association_id=inbox.provider_poll_association_id,
        policy_version="scoring-v1",
        closes_at_snapshot=challenge.closes_at,
        closed_at_snapshot=challenge.closed_at,
        effective_cutoff=min(challenge.closes_at, challenge.closed_at),
        participant_count=1,
        answered_count=0,
        correct_count=0,
        settled_by_user_profile_id=profile_identity,
    )
    integration_session.add(settlement)
    integration_session.flush()

    with pytest.raises(HTTPException) as failure:
        read_models.get_group_leaderboard(
            integration_session, _teacher(profile_identity), challenge.learning_group_id
        )
    assert failure.value.status_code == 503
    assert failure.value.detail == "Database is unavailable."


def test_progress_uses_one_snapshot_during_concurrent_settlement_commit(
    integration_session: Session,
    profile_identity: UUID,
    migrated_integration_engine,
) -> None:
    first, _, first_answer, _, _ = _scenario(
        integration_session, profile_identity, correct=False, closed=False
    )
    group_id = first.learning_group_id
    student_id = integration_session.scalar(
        select(ChallengeParticipant.student_id).where(
            ChallengeParticipant.challenge_id == first.id
        )
    )
    assert student_id is not None
    _process(integration_session, first_answer)
    integration_session.commit()

    independent_sessions = sessionmaker(
        bind=migrated_integration_engine,
        class_=Session,
        expire_on_commit=False,
    )
    with independent_sessions() as writer:
        challenge = writer.get(Challenge, first.id)
        assert challenge is not None
        challenge.closed_at = writer.scalar(
            select(text("clock_timestamp() + interval '1 hour'"))
        )
        challenge.status = "closed"
        writer.flush()
        assert settle_challenge(writer, _teacher(profile_identity), first.id).created
        writer.commit()

    pending, _, pending_answer, _, _ = _scenario(
        integration_session,
        profile_identity,
        group_id=group_id,
        student_id=student_id,
        challenge_date=first.challenge_date + timedelta(days=1),
        closed=False,
    )
    _process(integration_session, pending_answer)
    integration_session.commit()
    settlement_committed = False
    read_connection = None
    read_statement_count = 0

    def commit_after_read_statement(
        connection, cursor, statement, parameters, context, executemany
    ) -> None:
        nonlocal read_statement_count, settlement_committed
        del cursor, parameters, context, executemany
        normalized = statement.lower()
        if connection is read_connection:
            read_statement_count += 1
        if not settlement_committed and "sum(point_transactions.points)" in normalized:
            settlement_committed = True
            with independent_sessions() as writer:
                challenge = writer.get(Challenge, pending.id)
                assert challenge is not None
                challenge.closed_at = writer.scalar(
                    select(text("clock_timestamp() + interval '1 hour'"))
                )
                challenge.status = "closed"
                writer.flush()
                result = settle_challenge(
                    writer, _teacher(profile_identity), pending.id
                )
                assert result.created
                writer.commit()

    event.listen(
        migrated_integration_engine,
        "after_cursor_execute",
        commit_after_read_statement,
    )
    try:
        with independent_sessions() as reader:
            read_connection = reader.connection()
            during_commit = read_models.get_student_progress(
                reader, _teacher(profile_identity), group_id, student_id
            )
    finally:
        event.remove(
            migrated_integration_engine,
            "after_cursor_execute",
            commit_after_read_statement,
        )

    assert settlement_committed
    assert read_statement_count == 1
    assert (during_commit.settled_challenges_count, during_commit.total_points) == (
        1,
        0,
    )
    assert during_commit.badge_counts.daily_star == 0

    with independent_sessions() as after:
        after_commit = read_models.get_student_progress(
            after, _teacher(profile_identity), group_id, student_id
        )
    assert (after_commit.settled_challenges_count, after_commit.total_points) == (2, 10)
    assert after_commit.badge_counts.daily_star == 1
