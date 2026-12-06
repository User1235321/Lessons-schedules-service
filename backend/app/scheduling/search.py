from collections import defaultdict
from collections.abc import Iterator
from dataclasses import dataclass, field, replace
from uuid import UUID

from app.domain.projects.settings import ProjectSettings
from app.domain.scheduling.constraint_validation import constraint_conflicts
from app.domain.scheduling.constraints import (
    ConstraintKind,
    ExtraConstraintSnapshot,
    MinimumGapParameters,
    RelatedWorkloadParameters,
)
from app.domain.scheduling.job import JobProgress
from app.domain.scheduling.schedule import ScheduleEntry
from app.domain.scheduling.solver import SolverControl, SolverDiagnostic
from app.domain.shared.ids import ScheduleEntryId
from app.domain.shared.week import Weekday
from app.scheduling.candidates import (
    LessonRequirements,
    Placement,
    PlacementDomain,
    check_cancelled,
    iter_placements,
)
from app.scheduling.optimization import PlacementRanking

ResourceKey = tuple[UUID, str, Weekday]


def _overlaps(first: Placement, second: Placement) -> bool:
    return first.start_time < second.end_time and second.start_time < first.end_time


@dataclass
class ResourceOccupancy:
    groups: dict[ResourceKey, list[Placement]] = field(
        default_factory=lambda: defaultdict(list)
    )
    teachers: dict[ResourceKey, list[Placement]] = field(
        default_factory=lambda: defaultdict(list)
    )
    rooms: dict[ResourceKey, list[Placement]] = field(
        default_factory=lambda: defaultdict(list)
    )

    def _keys(self, placement: Placement) -> Iterator[tuple[dict, ResourceKey]]:
        for group_id in placement.requirements.participants.group_ids:
            yield self.groups, (group_id, placement.week, placement.weekday)
        for teacher in placement.teachers:
            yield self.teachers, (teacher.id, placement.week, placement.weekday)
        if placement.room is not None:
            yield self.rooms, (placement.room.id, placement.week, placement.weekday)

    def blocking_resource(self, placement: Placement) -> tuple[str, Placement] | None:
        subgroup = placement.requirements.participants.subgroup_id
        for group_id in placement.requirements.participants.group_ids:
            key = (group_id, placement.week, placement.weekday)
            for existing in self.groups.get(key, ()):
                other_subgroup = existing.requirements.participants.subgroup_id
                if (
                    subgroup is not None
                    and other_subgroup is not None
                    and subgroup != other_subgroup
                ):
                    continue
                if _overlaps(placement, existing):
                    return "группы", existing
        for teacher in placement.teachers:
            key = (teacher.id, placement.week, placement.weekday)
            for other in self.teachers.get(key, ()):
                if _overlaps(placement, other):
                    return "преподавателя", other
        if placement.room is not None:
            key = (placement.room.id, placement.week, placement.weekday)
            for other in self.rooms.get(key, ()):
                if _overlaps(placement, other):
                    return "аудитории", other
        return None

    def restrict(
        self,
        domain: PlacementDomain,
        control: SolverControl,
        rejections: "SearchRejections | None" = None,
    ) -> PlacementDomain | None:
        def is_available(placement: Placement) -> bool:
            blocked = self.blocking_resource(placement)
            if blocked is None:
                return True
            if rejections is not None:
                rejections.resource_conflict(blocked[0], placement, blocked[1])
            return False

        if not is_available(domain.placement((), None)):
            return None
        teachers = []
        for teacher in domain.teachers:
            check_cancelled(control)
            if is_available(domain.placement((teacher,), None)):
                teachers.append(teacher)
        if len(teachers) < domain.requirements.workload.required_teacher_count:
            return None
        rooms = []
        for room in domain.rooms:
            check_cancelled(control)
            if is_available(domain.placement((), room)):
                rooms.append(room)
        if not rooms:
            return None
        return replace(domain, teachers=tuple(teachers), rooms=tuple(rooms))

    def add(self, placement: Placement) -> None:
        for mapping, key in self._keys(placement):
            mapping[key].append(placement)

    def remove(self, placement: Placement) -> None:
        for mapping, key in self._keys(placement):
            mapping[key].pop()
            if not mapping[key]:
                del mapping[key]


@dataclass
class SearchRejections:
    constraints: dict[UUID, tuple[UUID, ...]] = field(default_factory=dict)

    occupied: dict[str, set[UUID]] = field(default_factory=dict)

    def resource_conflict(self, resource: str, left: Placement, right: Placement) -> None:
        self.occupied.setdefault(resource, set()).update(
            (left.requirements.workload.id, right.requirements.workload.id)
        )

    def record(self, constraint: ExtraConstraintSnapshot) -> None:
        workloads = (constraint.scope.resource_id,)
        if isinstance(
            constraint.parameters, (RelatedWorkloadParameters, MinimumGapParameters)
        ):
            workloads += (constraint.parameters.workload_id,)
        self.constraints[constraint.id] = workloads

    def diagnostic(self) -> SolverDiagnostic | None:
        if not self.constraints:
            if not self.occupied:
                return None
            return SolverDiagnostic(
                "При поиске обнаружено пересечение занятий по занятости: "
                + ", ".join(self.occupied),
                tuple(sorted(set.union(*self.occupied.values()))),
            )
        return SolverDiagnostic(
            "При поиске отклонялись размещения из-за указанных ограничений",
            tuple(sorted({item for values in self.constraints.values() for item in values})),
            tuple(sorted(self.constraints)),
        )


@dataclass
class ConstraintOccupancy:
    constraints: tuple[ExtraConstraintSnapshot, ...]
    occurrences: dict[UUID, int]
    entries: dict[UUID, list[ScheduleEntry]] = field(
        default_factory=lambda: defaultdict(list)
    )
    relevant: dict[UUID, list[ExtraConstraintSnapshot]] = field(init=False)

    def __post_init__(self) -> None:
        self.relevant = defaultdict(list)
        for constraint in self.constraints:
            if constraint.kind is ConstraintKind.EVERY_WEEK:
                self.relevant[constraint.scope.resource_id].append(constraint)
            elif isinstance(
                constraint.parameters, (RelatedWorkloadParameters, MinimumGapParameters)
            ):
                source = constraint.scope.resource_id
                target = constraint.parameters.workload_id
                self.relevant[source].append(constraint)
                if target != source:
                    self.relevant[target].append(constraint)

    def rejections(self, placement: Placement, depth: int) -> tuple[ExtraConstraintSnapshot, ...]:
        workload_id = placement.requirements.workload.id
        candidate = placement.to_entry(ScheduleEntryId(UUID(int=depth + 1)))
        rejected: list[ExtraConstraintSnapshot] = []
        for constraint in self.relevant.get(workload_id, ()):
            source = constraint.scope.resource_id
            selected = list(self.entries[source])
            if source == workload_id:
                selected.append(candidate)
            if constraint.kind is ConstraintKind.EVERY_WEEK:
                if len(selected) == self.occurrences[source] and any(
                    constraint_conflicts(constraint, selected, [], True)
                ):
                    rejected.append(constraint)
                continue
            related_id = constraint.parameters.workload_id
            if related_id == source:
                related = selected
            else:
                related = list(self.entries[related_id])
                if related_id == workload_id:
                    related.append(candidate)
            complete = (
                len(selected) == self.occurrences[source]
                and len(related) == self.occurrences[related_id]
            )
            if (
                constraint.kind in (ConstraintKind.CONSECUTIVE, ConstraintKind.BEFORE)
                and not complete
            ):
                continue
            if any(constraint_conflicts(constraint, selected, related, complete)):
                rejected.append(constraint)
        return tuple(rejected)

    def add(self, placement: Placement, depth: int) -> None:
        workload_id = placement.requirements.workload.id
        self.entries[workload_id].append(
            placement.to_entry(ScheduleEntryId(UUID(int=depth + 1)))
        )

    def remove(self, placement: Placement) -> None:
        self.entries[placement.requirements.workload.id].pop()


def _difficulty(requirements: LessonRequirements) -> tuple[int, int, int, UUID]:
    teacher_choices = len(requirements.teachers) - requirements.workload.required_teacher_count + 1
    room_choices = max(1, len(requirements.rooms))
    return (
        teacher_choices * room_choices,
        -len(requirements.participants.group_ids),
        -requirements.duration_minutes,
        requirements.workload.id,
    )


def find_placements(
    requirements: tuple[LessonRequirements, ...],
    settings: ProjectSettings,
    control: SolverControl,
    constraints: tuple[ExtraConstraintSnapshot, ...] = (),
    rejections: SearchRejections | None = None,
    ranking: PlacementRanking | None = None,
) -> Iterator[tuple[Placement, ...]]:
    tasks = tuple(
        requirement
        for requirement in sorted(requirements, key=_difficulty)
        for _ in range(requirement.workload.occurrences_per_cycle)
    )
    if not tasks:
        yield ()
        return

    occupied = ResourceOccupancy()
    constrained = (
        ConstraintOccupancy(
            constraints,
            {item.workload.id: item.workload.occurrences_per_cycle for item in requirements},
        )
        if constraints
        else None
    )
    selected: list[Placement] = []
    iterators: list[Iterator[Placement]] = []
    deepest = 0

    def restrict(domain: PlacementDomain) -> PlacementDomain | None:
        domain = occupied.restrict(domain, control, rejections)
        if domain is None:
            return None
        depth = len(selected)
        representative = domain.placement(
            domain.teachers[:domain.requirements.workload.required_teacher_count],
            domain.rooms[0],
        )
        if (
            depth
            and tasks[depth].workload.id == tasks[depth - 1].workload.id
            and representative.order_key[:3] <= selected[-1].order_key[:3]
        ):
            return None
        if constrained is not None:
            rejected_by = constrained.rejections(representative, depth)
            if rejected_by:
                if rejections is not None:
                    for constraint in rejected_by:
                        rejections.record(constraint)
                return None
        return domain

    def candidates(depth: int) -> Iterator[Placement]:
        def can_extend(domain, teachers, tail, count):
            return not ranking.should_prune(
                tuple(selected), tasks[depth:], control,
                domain=domain, prefix=teachers, tail=tail, teacher_count=count,
            )

        return iter_placements(
            tasks[depth],
            settings,
            control,
            restrict_domain=restrict,
            can_extend=can_extend if ranking is not None and ranking.scorer.criteria else None,
        )

    def backtrack() -> None:
        previous = selected.pop()
        occupied.remove(previous)
        if constrained is not None:
            constrained.remove(previous)

    while True:
        check_cancelled(control)
        depth = len(selected)
        if depth == len(tasks):
            yield tuple(selected)
            backtrack()
            continue
        if ranking is not None and ranking.should_prune(tuple(selected), tasks[depth:], control):
            if len(iterators) > depth:
                iterators.pop()
            if not selected:
                return
            backtrack()
            continue
        if len(iterators) == depth:
            iterators.append(candidates(depth))
        try:
            placement = next(iterators[depth])
        except StopIteration:
            iterators.pop()
            if not selected:
                return
            backtrack()
            continue
        occupied.add(placement)
        if constrained is not None:
            constrained.add(placement, depth)
        selected.append(placement)
        if len(selected) > deepest:
            deepest = len(selected)
            control.report_progress(JobProgress(min(99, 100 * deepest / len(tasks))))
