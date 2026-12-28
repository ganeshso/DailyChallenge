"""Allowlisted staff scoring and progress read contracts."""

from datetime import datetime
from uuid import UUID

from pydantic import BaseModel


class BadgeCounts(BaseModel):
    """Approved badge totals for one authorized learning group."""

    daily_star: int
    maths_explorer: int


class LeaderboardEntryResponse(BaseModel):
    """One historical group participant and their all-time settled totals."""

    student_id: UUID
    display_name: str
    total_points: int
    rank: int
    badge_counts: BadgeCounts


class GroupLeaderboardResponse(BaseModel):
    """All-time leaderboard for one authorized learning group."""

    learning_group_id: UUID
    as_of: datetime
    entries: list[LeaderboardEntryResponse]


class StudentProgressResponse(BaseModel):
    """Allowlisted all-time progress for a settled group participant."""

    learning_group_id: UUID
    student_id: UUID
    display_name: str
    settled_challenges_count: int
    answered_count: int
    correct_count: int
    incorrect_count: int
    retracted_count: int
    no_response_count: int
    unanswered_count: int
    answer_rate: float | None
    correctness_rate: float | None
    total_points: int
    badge_counts: BadgeCounts
