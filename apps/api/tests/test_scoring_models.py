"""Database-free model and migration checks for the scoring ledger."""

from pathlib import Path
from uuid import uuid4

from alembic.config import Config
from alembic.script import ScriptDirectory

from app.db.model_registry import metadata
from app.modules.scoring.badges import maths_explorer_eligible

API_ROOT = Path(__file__).resolve().parents[1]


def test_scoring_tables_are_registered_with_approved_constraints() -> None:
    settlement = metadata.tables["challenge_score_settlements"]
    ledger = metadata.tables["point_transactions"]
    badges = metadata.tables["badges"]
    student_badges = metadata.tables["student_badges"]
    assert set(settlement.c.keys()) == {
        "id",
        "challenge_id",
        "provider_poll_association_id",
        "policy_version",
        "closes_at_snapshot",
        "closed_at_snapshot",
        "effective_cutoff",
        "participant_count",
        "answered_count",
        "correct_count",
        "settled_by_user_profile_id",
        "settled_at",
        "created_at",
    }
    assert set(ledger.c.keys()) == {
        "id",
        "settlement_id",
        "challenge_id",
        "student_id",
        "final_response_id",
        "final_response_history_id",
        "outcome",
        "points",
        "created_at",
    }
    assert {item.name for item in settlement.constraints} >= {
        "pk_challenge_score_settlements",
        "uq_challenge_score_settlements_challenge",
        "uq_challenge_score_settlements_id_challenge",
        "fk_challenge_score_settlements_challenge",
        "fk_challenge_score_settlements_poll_association",
        "fk_challenge_score_settlements_actor",
        "ck_challenge_score_settlements_policy",
        "ck_challenge_score_settlements_cutoff",
        "ck_challenge_score_settlements_counts",
    }
    assert {item.name for item in ledger.constraints} >= {
        "pk_point_transactions",
        "uq_point_transactions_settlement_student",
        "fk_point_transactions_settlement_challenge",
        "fk_point_transactions_participant",
        "fk_point_transactions_final_response",
        "fk_point_transactions_final_history",
        "ck_point_transactions_outcome_evidence",
        "ck_point_transactions_points",
    }
    assert ledger.c.points.server_default is None
    assert {index.name for index in settlement.indexes} == {
        "ix_challenge_score_settlements_poll_association"
    }
    assert {index.name for index in ledger.indexes} == {
        "ix_point_transactions_student_settlement",
        "ix_point_transactions_challenge_student",
    }
    assert set(badges.c.keys()) == {
        "id",
        "code",
        "definition_version",
        "display_name",
        "award_scope",
        "created_at",
    }
    assert {constraint.name for constraint in badges.constraints} >= {
        "pk_badges",
        "uq_badges_code_version",
        "uq_badges_id_code_scope",
        "ck_badges_code_scope",
        "ck_badges_definition_version_nonblank",
        "ck_badges_display_name_nonblank",
    }
    assert set(student_badges.c.keys()) == {
        "id",
        "badge_id",
        "badge_code",
        "award_scope",
        "student_id",
        "learning_group_id",
        "challenge_id",
        "triggering_settlement_id",
        "awarded_at",
        "created_at",
    }
    assert {constraint.name for constraint in student_badges.constraints} >= {
        "pk_student_badges",
        "fk_student_badges_definition_code_scope",
        "fk_student_badges_student",
        "fk_student_badges_group",
        "fk_student_badges_participant",
        "fk_student_badges_settlement",
        "fk_student_badges_challenge_settlement",
        "ck_student_badges_scope_shape",
    }
    assert {index.name for index in student_badges.indexes} == {
        "uq_student_badges_challenge_award",
        "uq_student_badges_group_award",
        "ix_student_badges_student_group_awarded",
    }
    assert student_badges.indexes
    assert all(
        index.unique
        for index in student_badges.indexes
        if index.name.startswith("uq_student_badges_")
    )


def test_scoring_revision_is_current_head_and_has_database_guards() -> None:
    scripts = ScriptDirectory.from_config(Config(str(API_ROOT / "alembic.ini")))
    assert scripts.get_current_head() == "0023_final_group_explanation_handoff"
    source = (API_ROOT / "alembic/versions/0017_scoring_ledger.py").read_text()
    assert "ENABLE ROW LEVEL SECURITY" in source
    assert "REVOKE ALL" in source
    assert "CREATE POLICY" not in source
    assert "BEFORE UPDATE OR DELETE" in source
    assert "DROP TRIGGER" in source


def test_badge_revision_seeds_exact_approved_definitions_and_is_reversible() -> None:
    scripts = ScriptDirectory.from_config(Config(str(API_ROOT / "alembic.ini")))
    revision = scripts.get_revision("0019_badges")
    assert revision is not None
    assert revision.down_revision == "0018_inbound_poll_association"
    source = (API_ROOT / "alembic/versions/0019_badges.py").read_text()
    assert "('daily_star', 'v1', 'Daily Star', 'challenge')" in source
    assert "('maths_explorer', 'v1', 'Maths Explorer', 'learning_group')" in source
    assert "ON CONFLICT (code, definition_version) DO NOTHING" in source
    assert "Approved badge definition mismatch" in source
    assert source.count("ENABLE ROW LEVEL SECURITY") == 2
    assert "CREATE POLICY" not in source
    assert "REVOKE ALL" in source
    assert "trg_badges_immutable" in source
    assert "trg_student_badges_immutable" in source
    assert 'op.drop_table("student_badges"' in source
    assert 'op.drop_table("badges"' in source


def test_maths_explorer_requires_five_distinct_challenges_and_the_trigger() -> None:
    challenge_ids = [uuid4() for _ in range(6)]
    assert not maths_explorer_eligible(set(challenge_ids[:4]), challenge_ids[3])
    assert maths_explorer_eligible(set(challenge_ids[:5]), challenge_ids[4])
    assert maths_explorer_eligible(set(challenge_ids[:6]), challenge_ids[5])
    assert not maths_explorer_eligible(set(challenge_ids[:5]), challenge_ids[5])


def test_dc73_inbox_association_reference_and_settlement_route_are_registered() -> None:
    inbox = metadata.tables["messaging_inbound_updates"]
    assert "provider_poll_association_id" in inbox.c
    assert {constraint.name for constraint in inbox.foreign_key_constraints} >= {
        "fk_messaging_inbound_updates_poll_association"
    }
    migration = (
        API_ROOT / "alembic/versions/0018_inbound_poll_association_reference.py"
    ).read_text()
    assert "OLD.provider_poll_association_id IS NOT NULL" in migration
    assert "delivery_status = 'sent'" in migration
    from app.main import app

    assert "/api/v1/challenges/{challenge_id}/settle" in app.openapi()["paths"]
    assert "post" in app.openapi()["paths"]["/api/v1/challenges/{challenge_id}/settle"]
