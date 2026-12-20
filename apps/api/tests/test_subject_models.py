"""Metadata checks for subject, topic, and grade applicability models."""

from sqlalchemy import (
    CheckConstraint,
    Index,
    PrimaryKeyConstraint,
)

from app.db.model_registry import metadata
from app.modules.subjects.models import Subject, Topic, TopicAcademicClass


def test_subject_catalog_constraints_and_indexes() -> None:
    subject = Subject.__table__
    topic = Topic.__table__

    assert subject.c.name.type.length == 100
    assert {
        constraint.name
        for constraint in subject.constraints
        if isinstance(constraint, CheckConstraint)
    } == {
        "ck_subjects_name",
        "ck_subjects_status",
    }
    assert "uq_subjects_name_lower" in {index.name for index in subject.indexes}
    assert topic.c.display_order.server_default is not None
    assert {
        constraint.name
        for constraint in topic.constraints
        if isinstance(constraint, CheckConstraint)
    } == {
        "ck_topics_name",
        "ck_topics_display_order",
        "ck_topics_status",
    }
    assert "uq_topics_subject_name_lower" in {index.name for index in topic.indexes}
    assert "ix_topics_subject_status_order" in {index.name for index in topic.indexes}
    topic_fk = next(iter(topic.c.subject_id.foreign_keys))
    assert topic_fk.ondelete == "RESTRICT"
    assert topic_fk.onupdate == "RESTRICT"


def test_topic_academic_class_uses_restrictive_composite_key() -> None:
    association = TopicAcademicClass.__table__
    primary_key = next(
        constraint
        for constraint in association.constraints
        if isinstance(constraint, PrimaryKeyConstraint)
    )
    assert list(primary_key.columns.keys()) == ["topic_id", "academic_class_id"]
    assert "ix_topic_academic_classes_academic_class_id" in {
        index.name for index in association.indexes if isinstance(index, Index)
    }
    assert {
        foreign_key.name: (foreign_key.ondelete, foreign_key.onupdate)
        for foreign_key in association.foreign_key_constraints
    } == {
        "fk_topic_academic_classes_topic": ("RESTRICT", "RESTRICT"),
        "fk_topic_academic_classes_academic_class": ("RESTRICT", "RESTRICT"),
    }
    assert {"subjects", "topics", "topic_academic_classes"} <= set(metadata.tables)
