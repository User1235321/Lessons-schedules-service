from datetime import time

import pytest
from pydantic import ValidationError

from app.api.schemas.resource_import import resource_change
from app.domain.shared.week import Week, Weekday, WeeklyInterval


@pytest.mark.parametrize(
    "legacy",
    [
        {"week": "ANY", "day": "MONDAY", "start": "09:00", "end": "12:00"},
        {"week": "ANY", "weekday": "MONDAY", "start_time": "09:00", "end_time": "12:00"},
    ],
)
def test_legacy_resource_interval_expands_without_losing_availability(legacy: dict) -> None:
    change = resource_change(
        "groups", {"name": "301", "student_count": 20, "availability": [legacy]}, None
    )
    assert change.arguments[2] == (
        WeeklyInterval(Week.ODD, Weekday.MONDAY, time(9), time(12)),
        WeeklyInterval(Week.EVEN, Weekday.MONDAY, time(9), time(12)),
    )


def test_legacy_interval_import_rejects_unknown_fields() -> None:
    legacy = {"week": "ANY", "day": "MONDAY", "start": "09:00", "end": "12:00", "typo": 1}
    with pytest.raises(ValidationError) as error:
        resource_change("groups", {"name": "301", "student_count": 20, "availability": [legacy]}, None)
    assert any(item["type"] == "extra_forbidden" for item in error.value.errors())
