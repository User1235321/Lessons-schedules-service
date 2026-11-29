from collections import defaultdict
from collections.abc import Iterator
from dataclasses import replace
from uuid import UUID, uuid5

from app.domain.scheduling.job import (
    EntryPinField,
    ExistingScheduleInput,
    JobProgress,
    JobType,
    ResultOptions,
)
from app.domain.scheduling.problem import ScheduleProblem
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
from app.domain.scheduling.validation import WorkloadIndex, validate_schedule
from app.domain.shared.ids import JobId, ScheduleEntryId
from app.scheduling.candidates import (
    LessonRequirements,
    Placement,
    SearchCancelled,
    check_cancelled,
    incomplete_subgroup_diagnostics,
    iter_placements,
    prepare_requirements,
)
from app.scheduling.optimization import PlacementScorer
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
    return sum(
        (
            not _same_day(original, candidate),
            not _same_time(original, candidate),
            original.lesson_format is not None
            and original.lesson_format != candidate.lesson_format,
            (original.room_assignment_known or bool(original.room_id or original.room_name))
            and not _resource_equal(
                original.room_id, original.room_name, candidate.room_id, candidate.room_name
            ),
            (
                original.teacher_assignments_known
                and not original.teachers
                and bool(candidate.teachers)
            )
            or not _teachers_preserved(original, candidate, teacher_names),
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


def _fixed_placement(
    original: ScheduleEntry, candidate: ScheduleEntry, teacher_names: dict[str, set[UUID]]
) -> bool:
    return (
        _same_day(original, candidate)
        and _same_time(original, candidate)
        and (original.lesson_format is None or original.lesson_format == candidate.lesson_format)
        and (
            not (original.room_assignment_known or original.room_id or original.room_name)
            or _resource_equal(
                original.room_id, original.room_name, candidate.room_id, candidate.room_name
            )
        )
        and not (
            original.teacher_assignments_known and not original.teachers and candidate.teachers
        )
        and _teachers_preserved(original, candidate, teacher_names)
    )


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
) -> list[tuple[int, Placement, ScheduleEntry]]:
    result = []
    formats = tuple(dict.fromkeys((original.lesson_format or default_format, default_format)))
    for lesson_format in formats:
        requirement = requirements.get((workload_id, lesson_format))
        if requirement is None:
            continue
        for placement in iter_placements(requirement, problem.settings, control):
            entry = placement.to_entry(original.id)
            if fixed and not _fixed_placement(original, entry, teacher_names):
                continue
            if EntryPinField.DAY in pinned_fields and not _same_day(original, entry):
                continue
            if EntryPinField.TIME in pinned_fields and not _same_time(original, entry):
                continue
            result.append((_distance(original, entry, teacher_names), placement, entry))
    return sorted(result, key=lambda item: item[0])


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
        index = WorkloadIndex(problem)
        teacher_names = teacher_name_index(
            ((teacher.id, teacher.full_name) for teacher in problem.teachers),
            source.schedule.entries,
        )
        fixed = set(source.fixed_entry_ids)
        pins = {pin.entry_id: pin.fields for pin in source.pins}
        mandatory = fixed | pins.keys()
        candidates = defaultdict(list)
        flexible = set()
        pinned_workloads = []
        for entry in source.schedule.entries:
            check_cancelled(control)
            reference = entry
            matches = index.candidates(reference)
            if not matches and entry.workload_id is not None:
                # Нагрузку могли удалить и создать заново. Старый ID сам по себе
                # не даёт права перенести занятие на другую дисциплину или цель.
                reference = replace(entry, workload_id=None)
                matches = index.matches(reference)
            if len(matches) > 1:
                if index.matches(reference):
                    return _infeasible(
                        f"Для «{entry.subject_name}» найдены разные нагрузки. Уточните нагрузку занятия.",
                        tuple(item.id for item in matches),
                    )
                flexible.add(entry.id)
            for workload in matches:
                candidates[workload.id].append(entry)
            if entry.id in mandatory:
                if not matches:
                    return _infeasible(
                        "Зафиксированному занятию не соответствует актуальная нагрузка"
                    )
                pinned_workloads.extend(item.id for item in matches)
        if not problem.workloads:
            if not source.schedule.entries or all(e.workload_id for e in source.schedule.entries):
                return FeasibleScheduleSolver().solve(problem, ResultOptions(), control)
            return _infeasible("Для повторного расчёта отсутствуют данные учебной нагрузки")

        choices = []
        total = sum(item.occurrences_per_cycle for item in problem.workloads)
        # Каждая вставка также оставляет ещё одно исходное занятие несопоставленным.
        # Даже все пять изменений у каждого занятия стоят меньше одной лишней вставки.
        insertion_cost = 5 * total + 1
        min_insertions = 0
        for workload in problem.workloads:
            check_cancelled(control)
            originals = candidates[workload.id]
            count = workload.occurrences_per_cycle
            min_insertions += max(0, count - len(originals))
            options_by_entry = []
            for original in originals:
                options = _options(
                    original,
                    workload.id,
                    workload.lesson_format,
                    requirements,
                    problem,
                    original.id in fixed,
                    pins.get(original.id, ()),
                    control,
                    teacher_names,
                )
                if not options and original.id in mandatory and original.id not in flexible:
                    fields = ", ".join(pins.get(original.id, ()))
                    label = original.subject_name or "занятия"
                    return _infeasible(
                        f"Для «{label}» нет допустимых размещений с фиксацией {fields}".rstrip(),
                        (workload.id,),
                    )
                options_by_entry.append(options)

            # При однозначной связи каждый сохранённый оригинал сам представляет
            # одно проведение. Перебор подмножеств нужен только при избытке или неоднозначности.
            direct = len(originals) <= count and not any(e.id in flexible for e in originals)
            if direct:
                choices.extend(opts for opts in options_by_entry if opts)
                remaining = count - sum(bool(opts) for opts in options_by_entry)
                shared = []
            else:
                remaining = count
                shared = sorted(
                    (opt for opts in options_by_entry for opt in opts), key=lambda opt: opt[0]
                )
            requirement = requirements.get((workload.id, workload.lesson_format))
            for occurrence in range(remaining):
                new_id = ScheduleEntryId(uuid5(source.schedule.id, f"{workload.id}/{occurrence}"))
                additions = (
                    [
                        (insertion_cost, place, place.to_entry(new_id))
                        for place in iter_placements(requirement, problem.settings, control)
                    ]
                    if requirement
                    else []
                )
                options = shared + additions
                if not options:
                    return _infeasible(
                        "Для занятия отсутствуют допустимые размещения", (workload.id,)
                    )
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
            mandatory=mandatory,
            minimum_cost=min_insertions * insertion_cost,
            source_order={entry.id: i for i, entry in enumerate(source.schedule.entries)},
        )

    def _search(
        self,
        schedule: Schedule,
        choices: list[list[tuple[int, Placement, ScheduleEntry]]],
        scorer: PlacementScorer,
        problem: ScheduleProblem,
        control: SolverControl,
        *,
        pinned_workloads: tuple[UUID, ...],
        mandatory: set[UUID],
        minimum_cost: int,
        source_order: dict[UUID, int],
    ) -> SolverResult:
        if not choices:
            return _infeasible("В расписании отсутствуют занятия")
        order = sorted(range(len(choices)), key=lambda i: len(choices[i]))
        selected: list[tuple[Placement, ScheduleEntry]] = []
        stack: list[Iterator[tuple[int, Placement, ScheduleEntry]]] = [iter(choices[order[0]])]
        used = set()
        costs = [0]
        best_rank = None
        best = None
        deepest = 0
        while stack:
            check_cancelled(control)
            option = next(stack[-1], None)
            if option is None:
                stack.pop()
                if selected:
                    _, removed = selected.pop()
                    used.remove(removed.id)
                    costs.pop()
                continue
            delta, placement, candidate = option
            if candidate.id in used:
                continue
            cost = costs[-1] + delta
            if best_rank is not None and cost > best_rank[0]:
                continue
            assignments = (*selected, (placement, candidate))
            entries = tuple(entry for _, entry in assignments)
            complete = len(entries) == len(order)
            if complete and not mandatory <= used | {candidate.id}:
                continue
            if validate_schedule(
                replace(schedule, entries=entries), problem, partial_assignment=not complete
            ):
                continue
            if len(entries) > deepest:
                deepest = len(entries)
                control.report_progress(JobProgress(min(99, 100 * deepest / len(order))))
            if complete:
                slot_order = (item for _, item in sorted(zip(order, assignments, strict=True)))
                original_order = sorted(
                    slot_order, key=lambda item: source_order.get(item[1].id, len(source_order))
                )
                scores = scorer.score(tuple(item[0] for item in original_order), control)
                rank = (cost, *scorer.rank(scores))
                if best_rank is None or rank < best_rank:
                    best_rank = rank
                    best = ScheduleVariant(tuple(item[1] for item in original_order), scores)
                    if rank == (minimum_cost, *scorer.best_possible):
                        break
            else:
                selected.append((placement, candidate))
                used.add(candidate.id)
                costs.append(cost)
                stack.append(iter(choices[order[len(entries)]]))
        if best is None:
            if pinned_workloads:
                return _infeasible(
                    "Не найдено расписание, одновременно соблюдающее фиксации занятий "
                    "и все обязательные ограничения",
                    pinned_workloads,
                )
            return _infeasible("Полное допустимое расписание не найдено")
        return SolverResult(SolverStatus.SOLVED, (best,))
