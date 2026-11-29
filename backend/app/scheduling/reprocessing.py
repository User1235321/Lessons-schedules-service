from collections import Counter
from collections.abc import Callable, Iterator
from dataclasses import dataclass, replace
from uuid import UUID

from app.domain.scheduling.job import (
    EntryPinField,
    ExistingScheduleInput,
    JobProgress,
    JobType,
    ResultOptions,
)
from app.domain.scheduling.problem import CriterionType, ScheduleProblem
from app.domain.scheduling.resources import RoomSnapshot, TeacherSnapshot
from app.domain.scheduling.schedule import (
    LessonFormat,
    Schedule,
    ScheduleEntry,
    ScheduleSource,
    teacher_identities,
    teacher_name_index,
)
from app.domain.scheduling.solver import (
    ScheduleVariant,
    SolverControl,
    SolverDiagnostic,
    SolverResult,
    SolverStatus,
)
from app.domain.scheduling.validation import resolve_workload, validate_schedule
from app.domain.shared.ids import JobId
from app.scheduling.candidates import (
    LessonRequirements,
    Placement,
    PlacementDomain,
    SearchCancelled,
    TeacherIdentities,
    check_cancelled,
    incomplete_subgroup_diagnostics,
    iter_placement_domains,
    iter_teacher_sets,
    prepare_requirements,
    teacher_set_counts,
)
from app.scheduling.optimization import PlacementScorer, domain_bounds
from app.scheduling.search import ResourceOccupancy
from app.scheduling.solver import FeasibleScheduleSolver


def _label(value: str | None) -> str:
    return " ".join(value.casefold().split()) if value else ""


def _resource_equal(left_id, left_name, right_id, right_name) -> bool:
    if left_id is not None and right_id is not None:
        return left_id == right_id
    return _label(left_name) == _label(right_name)


def _teachers_preserved(
    original: ScheduleEntry, candidate: ScheduleEntry, teacher_names: dict[str, set[UUID]]
) -> bool:
    original_ids = set(teacher_identities(original.teachers, teacher_names))
    candidate_ids = set(teacher_identities(candidate.teachers, teacher_names))
    return None not in original_ids and original_ids <= candidate_ids


def _same_day(original: ScheduleEntry, candidate: ScheduleEntry) -> bool:
    return (original.week, original.weekday) == (candidate.week, candidate.weekday)


def _same_time(original: ScheduleEntry, candidate: ScheduleEntry) -> bool:
    return (original.start_time, original.end_time) == (candidate.start_time, candidate.end_time)


def _distance(
    original: ScheduleEntry,
    candidate: ScheduleEntry,
    teacher_names: dict[str, set[UUID]] | None = None,
) -> int:
    if teacher_names is None:
        teacher_names = teacher_name_index((), (original, candidate))
    return _base_distance(original, candidate) + int(
        not _teachers_preserved(original, candidate, teacher_names)
    )


def _base_distance(original: ScheduleEntry, candidate: ScheduleEntry) -> int:
    return sum(
        (
            not _same_day(original, candidate),
            not _same_time(original, candidate),
            original.lesson_format is not None
            and original.lesson_format != candidate.lesson_format,
            bool(original.room_id or original.room_name)
            and not _resource_equal(
                original.room_id, original.room_name, candidate.room_id, candidate.room_name
            ),
        )
    )


def _requirements_by_format(
    problem: ScheduleProblem, control: SolverControl
) -> dict[tuple[UUID, LessonFormat], LessonRequirements]:
    result = {}
    for lesson_format in LessonFormat:
        formatted = replace(
            problem,
            workloads=tuple(
                replace(workload, lesson_format=lesson_format) for workload in problem.workloads
            ),
        )
        requirements, _ = prepare_requirements(formatted, control)
        result.update(((item.workload.id, lesson_format), item) for item in requirements)
    return result


Option = tuple[int, Placement, ScheduleEntry]
OptionFilter = Callable[
    [int, PlacementDomain, tuple[TeacherSnapshot, ...], tuple[TeacherSnapshot, ...], int],
    bool,
]


@dataclass(frozen=True)
class _OptionDomain:
    domain: PlacementDomain
    room_costs: tuple[tuple[RoomSnapshot | None, int], ...]


@dataclass(frozen=True)
class _Options:
    original: ScheduleEntry
    required_teachers: TeacherIdentities
    fixed: bool
    factory: Callable[[], Iterator[_OptionDomain]]
    requirements: LessonRequirements
    count: int
    min_cost: int
    quality_bound: tuple[int, int]

    def _domain_options(
        self,
        option: _OptionDomain,
        delta: int,
        occupied: ResourceOccupancy,
        control: SolverControl,
        allowed: OptionFilter,
    ) -> Iterator[Option]:
        domain = occupied.restrict(option.domain, control)
        if domain is None:
            return
        rooms = set(domain.rooms)
        room_costs = tuple(
            (room, cost) for room, cost in option.room_costs if room in rooms
        )
        unchanged = any(cost == delta for _, cost in room_costs)
        changed = not self.fixed and any(cost + 1 == delta for _, cost in room_costs)
        if not unchanged and not changed:
            return
        count = domain.requirements.workload.required_teacher_count
        if not allowed(delta, domain, (), domain.teachers, count):
            return

        def can_extend(prefix, tail, remaining):
            return allowed(delta, domain, prefix, tail, remaining)

        preserve = None if unchanged and changed else unchanged
        for teachers in iter_teacher_sets(
            domain.teachers, count, control,
            required=self.required_teachers, preserve=preserve, can_extend=can_extend,
        ):
            teacher_cost = int(not self.required_teachers <= {teacher.id for teacher in teachers})
            for room, cost in room_costs:
                check_cancelled(control)
                if delta != cost + teacher_cost or (self.fixed and teacher_cost):
                    continue
                if not allowed(delta, domain, teachers, (), 0):
                    break
                placement = domain.placement(teachers, room)
                yield delta, placement, placement.to_entry(self.original.id)

    def iterate(
        self, occupied: ResourceOccupancy, control: SolverControl, allowed: OptionFilter
    ) -> Iterator[Option]:
        for delta in range(self.min_cost, 1 if self.fixed else 6):
            for option in self.factory():
                check_cancelled(control)
                yield from self._domain_options(option, delta, occupied, control, allowed)


def _options(
    original: ScheduleEntry,
    workload_id: UUID,
    default_format: LessonFormat,
    requirements: dict[tuple[UUID, LessonFormat], LessonRequirements],
    problem: ScheduleProblem,
    fixed: bool,
    pinned_fields: tuple[EntryPinField, ...],
    control: SolverControl,
    teacher_names: dict[str, set[UUID]],
) -> _Options | None:
    formats = tuple(dict.fromkeys((original.lesson_format or default_format, default_format)))
    required = frozenset(teacher_identities(original.teachers, teacher_names))

    def domains() -> Iterator[_OptionDomain]:
        for lesson_format in formats:
            requirement = requirements.get((workload_id, lesson_format))
            if requirement is None:
                continue
            for domain in iter_placement_domains(requirement, problem.settings, control):
                probe = domain.placement((), domain.rooms[0]).to_entry(original.id)
                if EntryPinField.DAY in pinned_fields and not _same_day(original, probe):
                    continue
                if EntryPinField.TIME in pinned_fields and not _same_time(original, probe):
                    continue
                room_costs = []
                for room in domain.rooms:
                    check_cancelled(control)
                    entry = domain.placement((), room).to_entry(original.id)
                    cost = _base_distance(original, entry)
                    if not fixed or cost == 0:
                        room_costs.append((room, cost))
                if room_costs:
                    yield _OptionDomain(domain, tuple(room_costs))

    count = 0
    min_cost = 6
    early_late = 1
    max_preferences = 0
    include_preferences = any(
        criterion.is_active and criterion.criterion_type == CriterionType.TEACHER_PREFERENCES
        for criterion in problem.optimization_criteria
    )
    representative = None
    for option in domains():
        domain = option.domain
        representative = domain.requirements
        total, preserved = teacher_set_counts(
            domain.teachers, domain.requirements.workload.required_teacher_count, required
        )
        count += (preserved if fixed else total) * len(option.room_costs)
        if preserved or (not fixed and total):
            early, preferred = domain_bounds(domain, include_preferences, control)
            early_late = min(early_late, early)
            max_preferences = max(max_preferences, preferred)
            min_cost = min(
                min_cost,
                min(cost for _, cost in option.room_costs) + int(not preserved),
            )
    if not count:
        return None
    return _Options(
        original, required, fixed, domains, representative, count, min_cost,
        (early_late, max_preferences),
    )


def _infeasible(message: str, workload_ids: tuple[UUID, ...] = ()) -> SolverResult:
    return SolverResult(
        SolverStatus.INFEASIBLE, diagnostics=(SolverDiagnostic(message, workload_ids),)
    )


class ExistingScheduleSolver:
    def solve(
        self,
        source: ExistingScheduleInput,
        job_type: JobType,
        problem: ScheduleProblem,
        control: SolverControl,
    ) -> SolverResult:
        try:
            return self._solve(source, job_type, problem, control)
        except SearchCancelled:
            return SolverResult(SolverStatus.CANCELLED)

    def _solve(
        self,
        source: ExistingScheduleInput,
        job_type: JobType,
        problem: ScheduleProblem,
        control: SolverControl,
    ) -> SolverResult:
        check_cancelled(control)
        if job_type is JobType.REOPTIMIZE_FULL:
            return FeasibleScheduleSolver().solve(problem, ResultOptions(), control)
        diagnostics = incomplete_subgroup_diagnostics(problem)
        if diagnostics:
            return SolverResult(SolverStatus.INFEASIBLE, diagnostics=diagnostics)
        requirements = _requirements_by_format(problem, control)
        by_workload = {item.workload.id: item for item in requirements.values()}
        workloads = {item.id: item for item in problem.workloads}
        linked = []
        for entry in source.schedule.entries:
            check_cancelled(control)
            workload = (
                resolve_workload(entry, problem)
                if source.schedule.source is ScheduleSource.IMPORTED
                else workloads.get(entry.workload_id)
            )
            if workload is None:
                return _infeasible(
                    f"Для занятия {entry.id} не найдена однозначная учебная нагрузка "
                    "с данными для расчёта. Уточните данные занятия или идентификатор нагрузки."
                )
            linked.append(workload.id)
        counts = Counter(linked)
        mismatched = tuple(
            workload.id
            for workload in problem.workloads
            if counts[workload.id] != workload.occurrences_per_cycle
        )
        if mismatched:
            return _infeasible("Количество занятий не соответствует учебной нагрузке", mismatched)
        teacher_names = teacher_name_index(
            ((teacher.id, teacher.full_name) for teacher in problem.teachers),
            source.schedule.entries,
        )
        fixed = set(source.fixed_entry_ids)
        pins = {pin.entry_id: pin.fields for pin in source.pins}
        pinned_workloads = []
        choices = []
        for entry, workload_id in zip(source.schedule.entries, linked, strict=True):
            check_cancelled(control)
            is_fixed = entry.id in fixed
            pinned_fields = pins.get(entry.id, ())
            options = _options(
                entry,
                workload_id,
                workloads[workload_id].lesson_format,
                requirements,
                problem,
                is_fixed,
                pinned_fields,
                control,
                teacher_names,
            )
            if not options:
                if pinned_fields:
                    fields = ", ".join(pinned_fields)
                    return _infeasible(
                        f"Для занятия {entry.id} нет допустимых размещений "
                        f"с фиксацией полей {fields}",
                        (workload_id,),
                    )
                if is_fixed:
                    return _infeasible(
                        f"Зафиксированное размещение занятия {entry.id} недопустимо",
                        (workload_id,),
                    )
                return _infeasible("Для занятия отсутствуют допустимые размещения", (workload_id,))
            if is_fixed or pinned_fields:
                pinned_workloads.append(workload_id)
            choices.append(options)
        template = replace(
            source.schedule,
            source=ScheduleSource.GENERATED,
            job_id=JobId(UUID(int=0)),
            result_index=1,
            criterion_scores=(),
            entries=(),
        )
        scorer = PlacementScorer(problem, tuple(by_workload.values()))
        return self._search(
            template,
            choices,
            scorer,
            problem,
            control,
            pinned_workloads=tuple(dict.fromkeys(pinned_workloads)),
        )

    def _search(
        self,
        schedule: Schedule,
        choices: list[_Options],
        scorer: PlacementScorer,
        problem: ScheduleProblem,
        control: SolverControl,
        *,
        pinned_workloads: tuple[UUID, ...],
    ) -> SolverResult:
        if not choices:
            return _infeasible("В расписании отсутствуют занятия")
        order = sorted(range(len(choices)), key=lambda i: choices[i].count)
        selected: list[tuple[Placement, ScheduleEntry]] = []
        costs = [0]
        best_rank = None
        best = None
        deepest = 0
        occupied = ResourceOccupancy()
        ordered = tuple(choices[index] for index in order)
        remaining_tasks = tuple(choice.requirements for choice in ordered)
        quality_bounds = tuple(choice.quality_bound for choice in ordered)
        suffix_costs = [0] * (len(ordered) + 1)
        for index in range(len(ordered) - 1, -1, -1):
            suffix_costs[index] = suffix_costs[index + 1] + ordered[index].min_cost

        def can_improve(depth: int, delta: int | None = None, **kwargs) -> bool:
            if best_rank is None:
                return True
            minimum = costs[-1] + (
                suffix_costs[depth] if delta is None else delta + suffix_costs[depth + 1]
            )
            if minimum != best_rank[0]:
                return minimum < best_rank[0]
            quality = scorer.lower_bound(
                tuple(placement for placement, _ in selected),
                remaining_tasks[depth:], control, task_bounds=quality_bounds[depth:], **kwargs,
            )
            return (minimum, *quality) < best_rank

        def candidates(depth: int) -> Iterator[Option]:
            def allowed(delta, domain, prefix, tail, remaining):
                return can_improve(
                    depth, delta, domain=domain, prefix=prefix, tail=tail,
                    teacher_count=remaining,
                )

            return ordered[depth].iterate(occupied, control, allowed)

        stack = [candidates(0)]
        while stack:
            check_cancelled(control)
            depth = len(selected)
            option = next(stack[-1], None) if can_improve(depth) else None
            if option is None:
                stack.pop()
                if selected:
                    previous, _ = selected.pop()
                    occupied.remove(previous)
                    costs.pop()
                continue
            delta, placement, candidate = option
            cost = costs[-1] + delta
            if best_rank is not None and cost + suffix_costs[depth + 1] > best_rank[0]:
                continue
            assignments = (*selected, (placement, candidate))
            entries = tuple(entry for _, entry in assignments)
            complete = len(entries) == len(order)
            if validate_schedule(
                replace(schedule, entries=entries), problem, partial_assignment=not complete
            ):
                continue
            if len(entries) > deepest:
                deepest = len(entries)
                control.report_progress(JobProgress(min(99, 100 * deepest / len(order))))
            if complete:
                original_order = tuple(
                    item for _, item in sorted(zip(order, assignments, strict=True))
                )
                scores = scorer.score(tuple(item[0] for item in original_order), control)
                rank = (cost, *scorer.rank(scores))
                if best_rank is None or rank < best_rank:
                    best_rank = rank
                    best = ScheduleVariant(tuple(item[1] for item in original_order), scores)
                    if rank == (0, *scorer.best_possible):
                        break
            else:
                selected.append((placement, candidate))
                occupied.add(placement)
                costs.append(cost)
                stack.append(candidates(len(entries)))
        check_cancelled(control)
        if best is None:
            if pinned_workloads:
                return _infeasible(
                    "Не найдено расписание, одновременно соблюдающее фиксации занятий "
                    "и все обязательные ограничения",
                    pinned_workloads,
                )
            return _infeasible("Полное допустимое расписание не найдено")
        return SolverResult(SolverStatus.SOLVED, (best,))
