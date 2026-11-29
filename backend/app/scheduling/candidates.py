from collections.abc import Callable, Iterator
from dataclasses import dataclass
from datetime import time
from itertools import combinations
from math import comb
from typing import Literal
from uuid import UUID

from app.domain.projects.settings import DurationModeKind, ProjectSettings, TimeModeKind
from app.domain.scheduling.constraint_validation import (
    applies_to_workload,
    constraint_conflicts,
    covered_by,
)
from app.domain.scheduling.constraints import ConstraintKind, ExtraConstraintSnapshot
from app.domain.scheduling.problem import ScheduleProblem, WorkloadSnapshot, WorkloadTargetKind
from app.domain.scheduling.resources import (
    GroupSnapshot,
    RoomSnapshot,
    RoomType,
    SubgroupSnapshot,
    TeacherSnapshot,
    WeeklyWindow,
    room_allows_lesson,
)
from app.domain.scheduling.schedule import LessonFormat, ScheduleEntry, TeacherAssignment
from app.domain.scheduling.solver import SolverControl, SolverDiagnostic
from app.domain.scheduling.validation import incomplete_subgroup_conflicts
from app.domain.shared.ids import ScheduleEntryId
from app.domain.shared.week import Weekday

_ROOM_TYPES = {
    "LECTURE": (RoomType.LECTURE,),
    "PRACTICE": (RoomType.PRACTICE_UNIVERSAL, RoomType.PRACTICE_SPECIALIZED),
    "LAB": (RoomType.LABORATORY,),
}
_WEEK_ORDER = {"ODD": 0, "EVEN": 1}
_DAY_ORDER = {day: index for index, day in enumerate(Weekday)}
_PROBE_ID = ScheduleEntryId(UUID(int=0))


class SearchCancelled(Exception):
    pass


def check_cancelled(control: SolverControl) -> None:
    if control.is_cancel_requested():
        raise SearchCancelled


@dataclass(frozen=True)
class Participants:
    group_ids: tuple[UUID, ...]
    subgroup_id: UUID | None
    student_count: int
    label: str
    availability: tuple[tuple[WeeklyWindow, ...], ...]


@dataclass(frozen=True)
class LessonRequirements:
    workload: WorkloadSnapshot
    subject_name: str
    participants: Participants
    teachers: tuple[TeacherSnapshot, ...]
    rooms: tuple[RoomSnapshot, ...]
    duration_minutes: int
    constraints: tuple[ExtraConstraintSnapshot, ...] = ()


@dataclass(frozen=True)
class Placement:
    requirements: LessonRequirements
    week: Literal["ODD", "EVEN"]
    weekday: Weekday
    start_time: time
    end_time: time
    teachers: tuple[TeacherSnapshot, ...]
    room: RoomSnapshot | None

    @property
    def order_key(self) -> tuple[object, ...]:
        return (
            _WEEK_ORDER[self.week],
            _DAY_ORDER[self.weekday],
            self.start_time,
            tuple(teacher.id for teacher in self.teachers),
            self.room.id if self.room else UUID(int=0),
        )

    def to_entry(self, entry_id: ScheduleEntryId) -> ScheduleEntry:
        workload = self.requirements.workload
        return ScheduleEntry(
            id=entry_id,
            week=self.week,
            weekday=self.weekday,
            start_time=self.start_time,
            end_time=self.end_time,
            workload_id=workload.id,
            subject_name=self.requirements.subject_name,
            participant_label=self.requirements.participants.label,
            lesson_type=workload.lesson_type,
            lesson_format=workload.lesson_format,
            room_id=self.room.id if self.room else None,
            room_name=self.room.name if self.room else None,
            teachers=tuple(
                TeacherAssignment(teacher.full_name, teacher.id) for teacher in self.teachers
            ),
        )


TeacherIdentities = frozenset[UUID | str | None]
TeacherPrefixFilter = Callable[
    [tuple[TeacherSnapshot, ...], tuple[TeacherSnapshot, ...], int], bool
]


def teacher_set_counts(
    teachers: tuple[TeacherSnapshot, ...], count: int, required: TeacherIdentities
) -> tuple[int, int]:
    total = comb(len(teachers), count)
    preserved = (
        comb(len(teachers) - len(required), count - len(required))
        if len(required) <= count and required <= {teacher.id for teacher in teachers}
        else 0
    )
    return total, preserved


def iter_teacher_sets(
    teachers: tuple[TeacherSnapshot, ...],
    count: int,
    control: SolverControl,
    *,
    required: TeacherIdentities = frozenset(),
    preserve: bool | None = None,
    can_extend: TeacherPrefixFilter | None = None,
) -> Iterator[tuple[TeacherSnapshot, ...]]:
    total, preserved = teacher_set_counts(teachers, count, required)
    if not total or (preserve is True and not preserved) or (
        preserve is False and total == preserved
    ):
        return
    if (preserve is True and total == preserved) or (preserve is False and not preserved):
        preserve = None
    if preserve is None and can_extend is None:
        for assigned in combinations(teachers, count):
            check_cancelled(control)
            yield assigned
        return

    selected: list[TeacherSnapshot] = []
    indices = [0]
    while indices:
        check_cancelled(control)
        index = indices[-1]
        if index > len(teachers) - (count - len(selected)):
            indices.pop()
            if selected:
                selected.pop()
            continue
        indices[-1] += 1
        prefix = (*selected, teachers[index])
        tail = teachers[index + 1:]
        remaining = count - len(prefix)
        if preserve is not None:
            missing = required - {teacher.id for teacher in prefix}
            available = {teacher.id for teacher in tail}
            if preserve and (len(missing) > remaining or not missing <= available):
                continue
            if not preserve and (
                not missing or (remaining == len(tail) and missing <= available)
            ):
                continue
        if can_extend is not None and not can_extend(prefix, tail, remaining):
            continue
        if not remaining:
            yield prefix
        else:
            selected.append(teachers[index])
            indices.append(index + 1)


@dataclass(frozen=True)
class PlacementDomain:
    requirements: LessonRequirements
    week: Literal["ODD", "EVEN"]
    weekday: Weekday
    start_time: time
    end_time: time
    teachers: tuple[TeacherSnapshot, ...]
    rooms: tuple[RoomSnapshot | None, ...]

    def placement(
        self, teachers: tuple[TeacherSnapshot, ...], room: RoomSnapshot | None
    ) -> Placement:
        return Placement(
            self.requirements, self.week, self.weekday, self.start_time, self.end_time,
            teachers, room,
        )


def _participants(
    workload: WorkloadSnapshot,
    groups: dict[UUID, GroupSnapshot],
    subgroups: dict[UUID, SubgroupSnapshot],
    streams: dict[UUID, tuple[str, tuple[UUID, ...]]],
) -> Participants | None:
    target = workload.target.resource_id
    if workload.target.kind is WorkloadTargetKind.GROUP:
        group = groups.get(target)
        if group is None:
            return None
        return Participants(
            (group.id,), None, group.student_count, group.name, (group.availability,)
        )
    if workload.target.kind is WorkloadTargetKind.SUBGROUP:
        subgroup = subgroups.get(target)
        if subgroup is None or subgroup.group_id not in groups:
            return None
        group = groups[subgroup.group_id]
        return Participants(
            (group.id,),
            subgroup.id,
            subgroup.student_count,
            f"{group.name} / {subgroup.name}",
            (group.availability, subgroup.availability),
        )
    stream = streams.get(target)
    if stream is None:
        return None
    label, members = stream
    group_ids = tuple(dict.fromkeys(members))
    if not group_ids or any(group_id not in groups for group_id in group_ids):
        return None
    return Participants(
        group_ids,
        None,
        sum(groups[group_id].student_count for group_id in group_ids),
        label,
        tuple(groups[group_id].availability for group_id in group_ids),
    )


def _qualified_teachers(
    problem: ScheduleProblem, workload: WorkloadSnapshot
) -> tuple[TeacherSnapshot, ...]:
    return tuple(
        sorted(
            (
                teacher
                for teacher in problem.teachers
                if any(
                    capability.subject_id == workload.subject_id
                    and capability.lesson_type == workload.lesson_type
                    for capability in teacher.capabilities
                )
            ),
            key=lambda teacher: teacher.id,
        )
    )


def _suitable_rooms(
    problem: ScheduleProblem, workload: WorkloadSnapshot, students: int
) -> tuple[RoomSnapshot, ...]:
    if workload.lesson_format is LessonFormat.REMOTE:
        return ()
    return tuple(
        sorted(
            (
                room
                for room in problem.rooms
                if room.room_type in _ROOM_TYPES[workload.lesson_type]
                and room.capacity >= students
                and room_allows_lesson(room, workload.subject_id, workload.lesson_type)
            ),
            key=lambda room: room.id,
        )
    )


def incomplete_subgroup_diagnostics(problem: ScheduleProblem) -> tuple[SolverDiagnostic, ...]:
    return tuple(
        SolverDiagnostic(conflict.message) for conflict in incomplete_subgroup_conflicts(problem)
    )


def prepare_requirements(
    problem: ScheduleProblem, control: SolverControl
) -> tuple[tuple[LessonRequirements, ...], tuple[SolverDiagnostic, ...]]:
    subjects = {subject.id: subject.name for subject in problem.subjects}
    groups = {group.id: group for group in problem.groups}
    subgroups = {subgroup.id: subgroup for subgroup in problem.subgroups}
    streams = {stream.id: (stream.name, stream.group_ids) for stream in problem.streams}
    requirements: list[LessonRequirements] = []
    diagnostics = list(incomplete_subgroup_diagnostics(problem))
    unary_kinds = {
        ConstraintKind.MIN_START_TIME,
        ConstraintKind.MAX_END_TIME,
        ConstraintKind.ALLOWED_DAYS,
        ConstraintKind.TIME_RANGE,
        ConstraintKind.FIXED_DAY,
    }

    for workload in sorted(problem.workloads, key=lambda item: item.id):
        check_cancelled(control)
        participants = _participants(workload, groups, subgroups, streams)
        teachers = _qualified_teachers(problem, workload)
        duration = (
            problem.settings.duration_mode.duration_minutes
            if problem.settings.duration_mode.kind is DurationModeKind.UNIFORM
            else workload.duration_minutes
        )
        if workload.subject_id not in subjects:
            reason = "Для учебной нагрузки не найдена дисциплина"
        elif participants is None:
            reason = "Для учебной нагрузки не найдены участники"
        elif duration is None or duration <= 0 or duration >= 1440:
            reason = "Для учебной нагрузки не задана допустимая длительность"
        elif len(teachers) < workload.required_teacher_count:
            reason = "Недостаточно квалифицированных преподавателей"
        else:
            rooms = _suitable_rooms(problem, workload, participants.student_count)
            reason = (
                "Нет подходящих аудиторий для очного занятия"
                if workload.lesson_format is LessonFormat.ONSITE and not rooms
                else None
            )
        if reason is not None:
            diagnostics.append(SolverDiagnostic(reason, (workload.id,)))
            continue
        requirements.append(
            LessonRequirements(
                workload,
                subjects[workload.subject_id],
                participants,
                teachers,
                rooms,
                duration,
                tuple(
                    constraint
                    for constraint in problem.constraints
                    if constraint.kind in unary_kinds
                    and applies_to_workload(
                        constraint.scope,
                        workload,
                        participants.group_ids,
                        participants.subgroup_id,
                        subgroups,
                    )
                ),
            )
        )
    return tuple(requirements), tuple(diagnostics)


def time_slots(
    settings: ProjectSettings, duration: int
) -> Iterator[tuple[Literal["ODD", "EVEN"], Weekday, time, time]]:
    step = (
        60
        if settings.time_mode.kind is TimeModeKind.HOUR_START
        else settings.time_mode.step_minutes
    )
    for week, days in (
        ("ODD", settings.cycle.odd_week_days),
        ("EVEN", settings.cycle.even_week_days),
    ):
        for day in days:
            for minutes in range(0, 1440 - duration, step):
                end = minutes + duration
                yield (
                    week,
                    day,
                    time(minutes // 60, minutes % 60),
                    time(end // 60, end % 60),
                )


def iter_placement_domains(
    requirements: LessonRequirements,
    settings: ProjectSettings,
    control: SolverControl,
    week_filter: Literal["ODD", "EVEN"] | None = None,
) -> Iterator[PlacementDomain]:
    for week, day, start, end in time_slots(settings, requirements.duration_minutes):
        check_cancelled(control)
        if week_filter is not None and week != week_filter:
            continue
        probe = ScheduleEntry(
            id=_PROBE_ID,
            week=week,
            weekday=day,
            start_time=start,
            end_time=end,
        )
        if any(
            windows and not covered_by(windows, probe)
            for windows in requirements.participants.availability
        ):
            continue
        if any(
            any(constraint_conflicts(constraint, [probe], [], False))
            for constraint in requirements.constraints
        ):
            continue
        teachers_list = []
        for teacher in requirements.teachers:
            check_cancelled(control)
            if covered_by(teacher.availability, probe):
                teachers_list.append(teacher)
        teachers = tuple(teachers_list)
        if len(teachers) < requirements.workload.required_teacher_count:
            continue
        if requirements.workload.lesson_format is LessonFormat.ONSITE:
            rooms_list = []
            for room in requirements.rooms:
                check_cancelled(control)
                if covered_by(room.availability, probe):
                    rooms_list.append(room)
            rooms = tuple(rooms_list)
        else:
            rooms = (None,)
        if rooms:
            yield PlacementDomain(requirements, week, day, start, end, teachers, rooms)


def iter_placements(
    requirements: LessonRequirements,
    settings: ProjectSettings,
    control: SolverControl,
    week_filter: Literal["ODD", "EVEN"] | None = None,
    *,
    restrict_domain: Callable[[PlacementDomain], PlacementDomain | None] | None = None,
    can_extend: Callable[
        [PlacementDomain, tuple[TeacherSnapshot, ...], tuple[TeacherSnapshot, ...], int], bool
    ] | None = None,
) -> Iterator[Placement]:
    for domain in iter_placement_domains(requirements, settings, control, week_filter):
        if restrict_domain is not None:
            domain = restrict_domain(domain)
            if domain is None:
                continue

        def allowed(prefix, tail, remaining):
            return can_extend(domain, prefix, tail, remaining)

        if can_extend is not None and not allowed(
            (), domain.teachers, requirements.workload.required_teacher_count
        ):
            continue
        for assigned_teachers in iter_teacher_sets(
            domain.teachers,
            requirements.workload.required_teacher_count,
            control,
            can_extend=allowed if can_extend is not None else None,
        ):
            for room in domain.rooms:
                check_cancelled(control)
                yield domain.placement(assigned_teachers, room)
