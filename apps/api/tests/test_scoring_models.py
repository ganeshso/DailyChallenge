"""Database-free model and migration checks for the scoring ledger."""

from pathlib import Path

from alembic.config import Config
from alembic.script import ScriptDirectory

from app.db.model_registry import metadata

API_ROOT = Path(__file__).resolve().parents[1]


def test_scoring_tables_are_registered_with_approved_constraints() -> None:
    settlement = metadata.tables["challenge_score_settlements"]
    ledger = metadata.tables["point_transactions"]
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


def test_scoring_revision_is_current_head_and_has_database_guards() -> None:
    scripts = ScriptDirectory.from_config(Config(str(API_ROOT / "alembic.ini")))
    assert scripts.get_current_head() == "0018_inbound_poll_association"
    source = (API_ROOT / "alembic/versions/0017_scoring_ledger.py").read_text()
    assert "ENABLE ROW LEVEL SECURITY" in source
    assert "REVOKE ALL" in source
    assert "CREATE POLICY" not in source
    assert "BEFORE UPDATE OR DELETE" in source
    assert "DROP TRIGGER" in source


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
