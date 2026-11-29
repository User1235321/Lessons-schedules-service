from collections import defaultdict
from collections.abc import Iterable, Iterator
from dataclasses import dataclass
from datetime import time
from fractions import Fraction
from heapq import heappush, heapreplace
from uuid import UUID

from app.domain.scheduling.problem import CriterionType, ScheduleProblem
from app.domain.scheduling.resources import TeacherSnapshot
from app.domain.scheduling.schedule import CriterionScore
from app.domain.scheduling.solver import SolverControl
from app.domain.shared.week import Weekday
from app.scheduling.candidates import (
    LessonRequirements,
    Placement,
    PlacementDomain,
    check_cancelled,
    iter_placement_domains,
)


@dataclass(frozen=True)
class _Cohort:
    """Студенты одной подгруппы либо остаток группы с общим расписанием."""

    group_id: UUID
    subgroup_id: UUID | None
    size: int


def _student_cohorts(
    problem: ScheduleProblem, requirements: tuple[LessonRequirements, ...]
) -> dict[UUID, tuple[_Cohort, ...]]:
    by_group: dict[UUID, list[_Cohort]] = defaultdict(list)
    for subgroup in problem.subgroups:
        by_group[subgroup.group_id].append(
            _Cohort(subgroup.group_id, subgroup.id, subgroup.student_count)
        )
    for group in problem.groups:
        remaining = group.student_count - sum(cohort.size for cohort in by_group[group.id])
        if remaining:
            by_group[group.id].append(_Cohort(group.id, None, remaining))

    result = {}
    for requirement in requirements:
        participants = requirement.participants
        if participants.subgroup_id is not None:
            cohorts = (
                _Cohort(
                    participants.group_ids[0], participants.subgroup_id, participants.student_count
                ),
            )
        else:
            cohorts = tuple(
                cohort for group in participants.group_ids for cohort in by_group[group]
            )
        result[requirement.workload.id] = cohorts
    return result


@dataclass
class _DayLoad:
    first: int = 24 * 60
    last: int = 0
    taught: int = 0

    def add(self, start: int, end: int) -> None:
        self.first = min(self.first, start)
        self.last = max(self.last, end)
        self.taught += end - start

    @property
    def gaps(self) -> int:
        # Поиск уже исключил пересечения для каждого участника в этот день.
        return self.last - self.first - self.taught


StudentDays = dict[tuple[_Cohort, str], dict[Weekday, _DayLoad]]


def _load_imbalance(student_days: StudentDays, problem: ScheduleProblem) -> Fraction:
    cycle = problem.settings.cycle
    week_lengths = {"ODD": len(cycle.odd_week_days), "EVEN": len(cycle.even_week_days)}
    numerators: dict[str, int] = defaultdict(int)
    for (cohort, week), days in student_days.items():
        length = week_lengths[week]
        total = sum(day.taught for day in days.values())
        # У пустого учебного дня отклонение от среднего равно total / length.
        deviation = sum(abs(day.taught * length - total) for day in days.values())
        deviation += (length - len(days)) * total
        numerators[week] += cohort.size * deviation
    return sum(
        (Fraction(value, week_lengths[week]) for week, value in numerators.items()), Fraction()
    )


def _prefers(placement: Placement | PlacementDomain, teacher: TeacherSnapshot) -> bool:
    return any(
        window.week in ("ANY", placement.week)
        and window.day == placement.weekday
        and window.start <= placement.start_time
        and placement.end_time <= window.end
        for window in teacher.preferences
    )


def _preference_matches(placement: Placement) -> int:
    return sum(_prefers(placement, teacher) for teacher in placement.teachers)


def _early_late(placement: Placement | PlacementDomain) -> bool:
    return placement.start_time < time(9) or placement.end_time > time(18)


def domain_bounds(
    domain: PlacementDomain, include_preferences: bool, control: SolverControl
) -> tuple[int, int]:
    preferred = 0
    if include_preferences:
        for teacher in domain.teachers:
            check_cancelled(control)
            preferred += _prefers(domain, teacher)
    return int(_early_late(domain)), min(
        domain.requirements.workload.required_teacher_count, preferred
    )


def _score_data(
    placements: tuple[Placement, ...],
    criteria: tuple[CriterionType, ...],
    cohorts: dict[UUID, tuple[_Cohort, ...]],
    control: SolverControl,
) -> tuple[StudentDays, dict[tuple[UUID, str, Weekday], _DayLoad], int, int]:
    student_days: StudentDays = defaultdict(lambda: defaultdict(_DayLoad))
    teacher_days: dict[tuple[UUID, str, Weekday], _DayLoad] = defaultdict(_DayLoad)
    early_late = 0
    preferences = 0
    for placement in placements:
        check_cancelled(control)
        start = placement.start_time.hour * 60 + placement.start_time.minute
        end = placement.end_time.hour * 60 + placement.end_time.minute
        if cohorts:
            for cohort in cohorts[placement.requirements.workload.id]:
                student_days[cohort, placement.week][placement.weekday].add(start, end)
        if CriterionType.TEACHER_GAPS in criteria:
            for teacher in placement.teachers:
                teacher_days[teacher.id, placement.week, placement.weekday].add(start, end)
        if CriterionType.TEACHER_PREFERENCES in criteria:
            preferences += _preference_matches(placement)
        if CriterionType.EARLY_LATE_CLASSES in criteria:
            early_late += _early_late(placement)
    return student_days, teacher_days, early_late, preferences


def _scores(
    placements: tuple[Placement, ...],
    criteria: tuple[CriterionType, ...],
    cohorts: dict[UUID, tuple[_Cohort, ...]],
    problem: ScheduleProblem,
    control: SolverControl,
) -> tuple[CriterionScore, ...]:
    student_days, teacher_days, early_late, preferences = _score_data(
        placements, criteria, cohorts, control
    )
    values: dict[CriterionType, float] = {
        CriterionType.TEACHER_PREFERENCES: preferences,
        CriterionType.EARLY_LATE_CLASSES: early_late,
        CriterionType.TEACHER_GAPS: sum(day.gaps for day in teacher_days.values()),
    }
    if CriterionType.STUDENT_GAPS in criteria:
        values[CriterionType.STUDENT_GAPS] = sum(
            cohort.size * day.gaps
            for (cohort, _), days in student_days.items()
            for day in days.values()
        )
    if CriterionType.BALANCED_STUDENT_LOAD in criteria:
        values[CriterionType.BALANCED_STUDENT_LOAD] = float(_load_imbalance(student_days, problem))
    return tuple(CriterionScore(kind.value, values[kind]) for kind in criteria)


class PlacementScorer:
    def __init__(
        self,
        problem: ScheduleProblem,
        requirements: tuple[LessonRequirements, ...],
    ) -> None:
        self.problem = problem
        self.criteria = tuple(
            CriterionType(criterion.criterion_type)
            for criterion in sorted(problem.optimization_criteria, key=lambda c: c.priority)
            if criterion.is_active
        )
        self.cohorts = (
            _student_cohorts(problem, requirements)
            if CriterionType.STUDENT_GAPS in self.criteria
            or CriterionType.BALANCED_STUDENT_LOAD in self.criteria
            else {}
        )
        self.task_bounds = {
            item.workload.id: (
                0,
                min(
                    item.workload.required_teacher_count,
                    sum(bool(teacher.preferences) for teacher in item.teachers),
                ) if CriterionType.TEACHER_PREFERENCES in self.criteria else 0,
            )
            for item in requirements
        }
        max_preferences = sum(
            item.workload.occurrences_per_cycle * self.task_bounds[item.workload.id][1]
            for item in requirements
        )
        self.best_possible = tuple(
            -max_preferences if kind is CriterionType.TEACHER_PREFERENCES else 0
            for kind in self.criteria
        )

    def prepare_bounds(
        self, requirements: tuple[LessonRequirements, ...], control: SolverControl
    ) -> None:
        if not (
            CriterionType.EARLY_LATE_CLASSES in self.criteria
            or CriterionType.TEACHER_PREFERENCES in self.criteria
        ):
            return
        for item in requirements:
            early_late = 1
            preferences = 0
            for domain in iter_placement_domains(item, self.problem.settings, control):
                early, preferred = domain_bounds(
                    domain, CriterionType.TEACHER_PREFERENCES in self.criteria, control
                )
                early_late = min(early_late, early)
                preferences = max(preferences, preferred)
                if early_late == 0 and preferences == self.task_bounds[item.workload.id][1]:
                    break
            self.task_bounds[item.workload.id] = (early_late, preferences)

    def lower_bound(
        self,
        selected: tuple[Placement, ...],
        remaining: tuple[LessonRequirements, ...],
        control: SolverControl,
        *,
        domain: PlacementDomain | None = None,
        prefix: tuple[TeacherSnapshot, ...] = (),
        tail: tuple[TeacherSnapshot, ...] = (),
        teacher_count: int = 0,
        task_bounds: tuple[tuple[int, int], ...] | None = None,
    ) -> tuple[float, ...]:
        if not self.criteria:
            return ()
        if not remaining:
            return self.rank(self.score(selected, control))

        student_days, teacher_days, early_late, preferences = _score_data(
            selected, self.criteria, self.cohorts, control
        )
        student_minutes: dict[_Cohort, int] = defaultdict(int)
        student_tasks: dict[_Cohort, int] = defaultdict(int)
        teacher_minutes: dict[UUID, int] = defaultdict(int)
        for index, item in enumerate(remaining):
            check_cancelled(control)
            duration = item.duration_minutes
            for cohort in self.cohorts.get(item.workload.id, ()):
                student_minutes[cohort] += duration
                student_tasks[cohort] += 1
            if CriterionType.TEACHER_GAPS in self.criteria:
                for teacher in item.teachers:
                    teacher_minutes[teacher.id] += duration
            early, preferred = (
                self.task_bounds[item.workload.id] if task_bounds is None else task_bounds[index]
            )
            if index == 0 and domain is not None:
                early = int(_early_late(domain))
                if CriterionType.TEACHER_PREFERENCES in self.criteria:
                    matched = 0
                    possible = 0
                    for teacher in prefix:
                        check_cancelled(control)
                        matched += _prefers(domain, teacher)
                    for teacher in tail:
                        check_cancelled(control)
                        possible += _prefers(domain, teacher)
                    preferred = matched + min(teacher_count, possible)
            early_late += early
            preferences += preferred

        values = {
            CriterionType.EARLY_LATE_CLASSES: early_late,
            CriterionType.TEACHER_PREFERENCES: -preferences,
            CriterionType.STUDENT_GAPS: sum(
                cohort.size * max(0, day.gaps - student_minutes[cohort])
                for (cohort, _), days in student_days.items()
                for day in days.values()
            ),
            CriterionType.TEACHER_GAPS: sum(
                max(0, day.gaps - teacher_minutes[teacher_id])
                for (teacher_id, _, _), day in teacher_days.items()
            ),
            CriterionType.BALANCED_STUDENT_LOAD: 0.0,
        }
        if CriterionType.BALANCED_STUDENT_LOAD in self.criteria:
            values[CriterionType.BALANCED_STUDENT_LOAD] = self._imbalance_bound(
                student_days, student_minutes, student_tasks
            )
        return tuple(values[kind] for kind in self.criteria)

    def _imbalance_bound(
        self,
        student_days: StudentDays,
        minutes: dict[_Cohort, int],
        tasks: dict[_Cohort, int],
    ) -> float:
        completed = {
            key: days for key, days in student_days.items() if not minutes.get(key[0])
        }
        bound = _load_imbalance(completed, self.problem)
        active = {cohort for cohort, _ in student_days}
        cycle = self.problem.settings.cycle
        lengths = tuple(
            length for length in (len(cycle.odd_week_days), len(cycle.even_week_days)) if length
        )
        if lengths:
            length = min(lengths)
            for cohort, count in tasks.items():
                if count == 1 and cohort not in active:
                    bound += Fraction(2 * cohort.size * minutes[cohort] * (length - 1), length)
        return float(bound)

    def score(
        self, placements: tuple[Placement, ...], control: SolverControl
    ) -> tuple[CriterionScore, ...]:
        return _scores(placements, self.criteria, self.cohorts, self.problem, control)

    def rank(self, scores: tuple[CriterionScore, ...]) -> tuple[float, ...]:
        return tuple(
            -score.value if kind is CriterionType.TEACHER_PREFERENCES else score.value
            for kind, score in zip(self.criteria, scores, strict=True)
        )


class PlacementRanking:
    def __init__(self, scorer: PlacementScorer, limit: int) -> None:
        self.scorer = scorer
        self.limit = limit
        self.results: list[
            tuple[tuple[float, ...], int, tuple[Placement, ...], tuple[CriterionScore, ...]]
        ] = []

    def can_improve(self, bound: tuple[float, ...]) -> bool:
        return len(self.results) < self.limit or tuple(-value for value in bound) > (
            self.results[0][0]
        )

    def should_prune(
        self,
        selected: tuple[Placement, ...],
        remaining: tuple[LessonRequirements, ...],
        control: SolverControl,
        **kwargs,
    ) -> bool:
        if len(self.results) < self.limit:
            return False
        return not self.can_improve(
            self.scorer.lower_bound(selected, remaining, control, **kwargs)
        )

    def select(
        self, candidates: Iterable[tuple[Placement, ...]], control: SolverControl
    ) -> Iterator[tuple[tuple[Placement, ...], tuple[CriterionScore, ...]]]:
        for index, candidate in enumerate(candidates):
            check_cancelled(control)
            scores = self.scorer.score(candidate, control) if self.scorer.criteria else ()
            rank = self.scorer.rank(scores)
            if self.can_improve(rank):
                item = (tuple(-value for value in rank), -index, candidate, scores)
                if len(self.results) < self.limit:
                    heappush(self.results, item)
                else:
                    heapreplace(self.results, item)
            if not self.can_improve(self.scorer.best_possible):
                break
        for _, _, candidate, scores in sorted(self.results, reverse=True):
            yield candidate, scores


def select_placements(
    candidates: Iterable[tuple[Placement, ...]],
    problem: ScheduleProblem,
    requirements: tuple[LessonRequirements, ...],
    limit: int,
    control: SolverControl,
) -> Iterator[tuple[tuple[Placement, ...], tuple[CriterionScore, ...]]]:
    ranking = PlacementRanking(PlacementScorer(problem, requirements), limit)
    yield from ranking.select(candidates, control)
