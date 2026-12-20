"""Question bank metadata and registration checks."""

from sqlalchemy.dialects import postgresql
from sqlalchemy.schema import CreateTable

from app.db import model_registry
from app.modules.questions.models import Question, QuestionOption


def test_question_models_are_registered_with_approved_constraints() -> None:
    assert model_registry.metadata.tables["questions"] is Question.__table__
    assert (
        model_registry.metadata.tables["question_options"] is QuestionOption.__table__
    )
    question = Question.__table__
    option = QuestionOption.__table__

    assert question.c.academic_class_id.nullable is False
    assert question.c.status.server_default.arg.text == "'draft'"
    assert question.c.id.server_default.arg.text == "gen_random_uuid()"
    assert {index.name for index in question.indexes} == {
        "ix_questions_topic_status_difficulty",
        "ix_questions_class_status_difficulty",
    }
    assert {
        fk.name: (fk.ondelete, fk.onupdate) for fk in question.foreign_key_constraints
    } == {
        "fk_questions_topic": ("RESTRICT", "RESTRICT"),
        "fk_questions_academic_class": ("RESTRICT", "RESTRICT"),
        "fk_questions_author_profile": ("RESTRICT", "RESTRICT"),
    }
    assert (
        option.c.display_order.type.compile(dialect=postgresql.dialect()) == "SMALLINT"
    )
    assert option.c.is_correct.server_default.arg.text == "false"
    assert {
        fk.name: (fk.ondelete, fk.onupdate) for fk in option.foreign_key_constraints
    } == {"fk_question_options_question": ("CASCADE", "RESTRICT")}
    partial = next(
        index
        for index in option.indexes
        if index.name == "uq_question_options_one_correct"
    )
    assert partial.unique is True
    assert (
        str(CreateTable(question).compile(dialect=postgresql.dialect())).find(
            "academic_class_id UUID NOT NULL"
        )
        >= 0
    )
