from collections.abc import Iterator
from datetime import time
from uuid import UUID

from app.domain.scheduling.constraints import (
    AllowedDaysParameters,
    ClockTimeParameters,
    ConstraintKind,
    ConstraintScope,
    ConstraintScopeKind,
    EveryWeekParameters,
    ExtraConstraintSnapshot,
    FixedDayParameters,
    MinimumGapParameters,
    RelatedWorkloadParameters,
    TimeRangeParameters,
)
from app.domain.scheduling.problem import WorkloadSnapshot, WorkloadTargetKind
from app.domain.scheduling.resources import SubgroupSnapshot, WeeklyWindow
from app.domain.scheduling.schedule import ScheduleConflict, ScheduleEntry
from app.domain.shared.week import Weekday

_DAY_NUMBER = {day: index for index, day in enumerate(Weekday)}
_MICROSECONDS_PER_SECOND = 1_000_000
_REASONS = {
    ConstraintKind.MIN_START_TIME: "Занятие начинается раньше разрешённого времени",
    ConstraintKind.MAX_END_TIME: "Занятие заканчивается позже разрешённого времени",
    ConstraintKind.ALLOWED_DAYS: "Занятие назначено на день вне разрешённого списка",
    ConstraintKind.EVERY_WEEK: "Нагрузка должна быть представлена на каждой неделе",
    ConstraintKind.CONSECUTIVE: "Занятия должны идти подряд в один день",
    ConstraintKind.NOT_CONSECUTIVE: "Занятия не должны идти подряд",
    ConstraintKind.MIN_GAP: "Интервал между занятиями меньше установленного",
    ConstraintKind.BEFORE: "Нарушен заданный порядок проведения занятий",
    ConstraintKind.FIXED_DAY: "Занятие назначено вне зафиксированного дня или недели",
    ConstraintKind.TIME_RANGE: "Занятие выходит за разрешённые временные интервалы",
}


def applies_to_workload(
    scope: ConstraintScope,
    workload: WorkloadSnapshot | None,
    group_ids: tuple[UUID, ...],
    subgroup_id: UUID | None,
    subgroups: dict[UUID, SubgroupSnapshot],
    workload_id: UUID | None = None,
) -> bool:
    if scope.kind is ConstraintScopeKind.PROJECT:
        return True
    if scope.kind is ConstraintScopeKind.WORKLOAD:
        return scope.resource_id == (workload.id if workload is not None else workload_id)
    if scope.kind is ConstraintScopeKind.GROUP:
        return scope.resource_id in group_ids
    if scope.kind is ConstraintScopeKind.SUBGROUP:
        subgroup = subgroups.get(scope.resource_id)
        return scope.resource_id == subgroup_id or (
            subgroup_id is None and subgroup is not None and subgroup.group_id in group_ids
        )
    return bool(
        workload is not None
        and workload.target.kind is WorkloadTargetKind.STREAM
        and workload.target.resource_id == scope.resource_id
    )


def covered_by(windows: tuple[WeeklyWindow, ...], entry: ScheduleEntry) -> bool:
    candidates = sorted(
        (
            window
            for window in windows
            if window.week in (entry.week, "ANY") and window.day == entry.weekday
        ),
        key=lambda window: window.start,
    )
    covered_until = entry.start_time
    for window in candidates:
        if window.start > covered_until:
            break
        covered_until = max(covered_until, window.end)
        if covered_until >= entry.end_time:
            return True
    return False


def seconds(value: time) -> float:
    return _clock_seconds(value) + value.microsecond / _MICROSECONDS_PER_SECOND


def _clock_seconds(value: time) -> int:
    return value.hour * 3600 + value.minute * 60 + value.second


def _cycle_microseconds(entry: ScheduleEntry, value: time) -> int:
    day = _DAY_NUMBER[entry.weekday] + (7 if entry.week == "EVEN" else 0)
    return (day * 86400 + _clock_seconds(value)) * _MICROSECONDS_PER_SECOND + value.microsecond


def _adjacent(left: ScheduleEntry, right: ScheduleEntry) -> bool:
    return (
        left.week == right.week
        and left.weekday == right.weekday
        and (left.end_time == right.start_time or right.end_time == left.start_time)
    )


def _gap_microseconds(left: ScheduleEntry, right: ScheduleEntry) -> int:
    return max(
        _cycle_microseconds(right, right.start_time) - _cycle_microseconds(left, left.end_time),
        _cycle_microseconds(left, left.start_time) - _cycle_microseconds(right, right.end_time),
    )


def _violations(
    constraint: ExtraConstraintSnapshot,
    entries: list[ScheduleEntry],
    related: list[ScheduleEntry],
    complete: bool,
) -> Iterator[tuple[tuple[ScheduleEntry, ...], dict[str, object]]]:
    params = constraint.parameters
    kind = constraint.kind
    if isinstance(params, EveryWeekParameters):
        missing = sorted({"ODD", "EVEN"} - {entry.week for entry in entries})
        if complete and missing:
            yield tuple(entries), {"missing_weeks": missing}
        return
    if kind is ConstraintKind.BEFORE:
        if not entries or not related:
            if complete:
                yield tuple(entries + related), {}
            return
        last_source = max(entries, key=lambda entry: _cycle_microseconds(entry, entry.end_time))
        first_related = min(related, key=lambda entry: _cycle_microseconds(entry, entry.start_time))
        if last_source.id == first_related.id or _cycle_microseconds(
            last_source, last_source.end_time
        ) > _cycle_microseconds(first_related, first_related.start_time):
            yield (last_source, first_related), {}
        return
    for entry in entries:
        if isinstance(params, ClockTimeParameters):
            violates = (
                entry.start_time < params.value
                if kind is ConstraintKind.MIN_START_TIME
                else entry.end_time > params.value
            )
        elif isinstance(params, AllowedDaysParameters):
            violates = entry.weekday not in params.days
        elif isinstance(params, FixedDayParameters):
            violates = entry.weekday != params.day or params.week not in ("ANY", entry.week)
        elif isinstance(params, TimeRangeParameters):
            violates = not covered_by(params.windows, entry)
        elif isinstance(params, RelatedWorkloadParameters) and kind is ConstraintKind.CONSECUTIVE:
            violates = complete and not any(
                entry.id != other.id and _adjacent(entry, other) for other in related
            )
        elif isinstance(params, RelatedWorkloadParameters):
            for other in related:
                if entry.id != other.id and _adjacent(entry, other):
                    yield (entry, other), {}
            continue
        elif isinstance(params, MinimumGapParameters):
            minimum_gap = params.minutes * 60 * _MICROSECONDS_PER_SECOND
            for other in related:
                if entry.id != other.id and _gap_microseconds(entry, other) < minimum_gap:
                    yield (entry, other), {"minimum_minutes": params.minutes}
            continue
        else:
            continue
        if violates:
            yield (entry,), {}


def constraint_conflicts(
    constraint: ExtraConstraintSnapshot,
    entries: list[ScheduleEntry],
    related: list[ScheduleEntry],
    complete: bool,
) -> Iterator[ScheduleConflict]:
    for affected, details in _violations(constraint, entries, related, complete):
        yield ScheduleConflict(
            constraint.kind.value,
            _REASONS[constraint.kind],
            tuple(sorted({entry.id for entry in affected})),
            {"constraint_id": str(constraint.id), **details},
        )
