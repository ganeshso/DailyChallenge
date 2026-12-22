"""IANA timezone validation and local wall-time conversion."""

from datetime import UTC, datetime
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from fastapi import HTTPException


def resolve_closes_at(value: datetime, time_zone: str) -> datetime:
    """Convert a timezone-local close time to UTC and reject DST ambiguity.

    A supplied UTC offset is accepted only when it is valid for the declared
    IANA zone and local wall time. A naive value must map to exactly one instant.
    """
    try:
        zone = ZoneInfo(time_zone)
    except (ValueError, ZoneInfoNotFoundError):
        raise HTTPException(422, "A valid IANA time_zone is required.") from None

    local = value.replace(tzinfo=None)
    supplied_offset = value.utcoffset()
    candidates: dict[datetime, datetime] = {}
    for fold in (0, 1):
        candidate = local.replace(tzinfo=zone, fold=fold)
        instant = candidate.astimezone(UTC)
        round_trip = instant.astimezone(zone)
        if (
            round_trip.replace(tzinfo=None) == local
            and round_trip.utcoffset() == candidate.utcoffset()
        ):
            candidates[instant] = candidate

    if supplied_offset is not None:
        matching = [
            instant
            for instant, candidate in candidates.items()
            if candidate.utcoffset() == supplied_offset
        ]
        if len(matching) != 1:
            raise HTTPException(
                422, "The supplied UTC offset does not match the selected time_zone."
            )
        return matching[0]

    if not candidates:
        raise HTTPException(422, "closes_at is a nonexistent local time.")
    if len(candidates) != 1:
        raise HTTPException(422, "Ambiguous closes_at requires an explicit UTC offset.")
    return next(iter(candidates))
