from dataclasses import replace
from datetime import time
from itertools import combinations, product
from uuid import UUID

import pytest

from app.domain.scheduling.resources import RoomSnapshot, RoomType, TeachingCapability
from app.domain.scheduling.schedule import CriterionScore, LessonFormat
from app.domain.scheduling.solver import SolverStatus
from app.scheduling.candidates import SearchCancelled, iter_teacher_sets, teacher_set_counts
from tests.unit.solver_performance_cases import (
    generation_result,
    independent_problem,
    lab_problem,
    reprocessing_input,
    reprocessing_result,
)
from tests.unit.test_feasible_solver import SUBJECT, RecordingControl, window


def rank_hours(hours):
    preferred = hours.count(9)
    return -preferred, len(hours) - preferred


def variant_hours(variant):
    entries = sorted(variant.entries, key=lambda item: item.workload_id)
    return tuple(item.start_time.hour for item in entries)


def teacher_ids(variant):
    return tuple(teacher.teacher_id for teacher in variant.entries[0].teachers)


@pytest.mark.parametrize("limit", [1, 3, 30])
def test_independent_schedules_match_cartesian_product(limit):
    count = 4
    expected = sorted(product((8, 9), repeat=count), key=rank_hours)[:limit]
    result = generation_result(independent_problem(count), RecordingControl(), limit)
    assert result.status is SolverStatus.SOLVED
    assert [variant_hours(variant) for variant in result.variants] == expected
    for variant, hours in zip(result.variants, expected, strict=True):
        assert variant.criterion_scores == (
            CriterionScore("BALANCED_STUDENT_LOAD", 1200 * count),
            CriterionScore("TEACHER_PREFERENCES", hours.count(9)),
            CriterionScore("EARLY_LATE_CLASSES", hours.count(8)),
        )


@pytest.mark.parametrize("limit", [1, 5, 100])
def test_teacher_combinations_match_independent_enumeration(limit):
    data = lab_problem(7, 3)
    identifiers = tuple(teacher.id for teacher in data.teachers)
    preferred = set(identifiers[-3:])
    expected = sorted(
        combinations(identifiers, 3), key=lambda ids: -len(preferred.intersection(ids))
    )[:limit]
    result = generation_result(data, RecordingControl(), limit)
    assert result.status is SolverStatus.SOLVED
    assert [teacher_ids(variant) for variant in result.variants] == expected
    for variant, identifiers in zip(result.variants, expected, strict=True):
        assert variant.criterion_scores == (
            CriterionScore("BALANCED_STUDENT_LOAD", 1200),
            CriterionScore("TEACHER_PREFERENCES", len(preferred.intersection(identifiers))),
            CriterionScore("EARLY_LATE_CLASSES", 0),
        )


@pytest.mark.parametrize("preserve", [None, True, False])
@pytest.mark.parametrize("required_indices", [(), (0,), (0, 4), (0, 1, 2, 3), (9,)])
def test_filtered_teacher_sets_preserve_combination_order(preserve, required_indices):
    teachers = lab_problem(6, 3).teachers
    required = frozenset(UUID(int=1000 + index) for index in required_indices)
    all_sets = list(combinations(teachers, 3))
    expected = [
        assigned for assigned in all_sets
        if preserve is None or (required <= {item.id for item in assigned}) == preserve
    ]
    total, preserved = teacher_set_counts(teachers, 3, required)
    assert total == len(all_sets)
    assert preserved == sum(required <= {item.id for item in assigned} for assigned in all_sets)
    assert list(iter_teacher_sets(
        teachers, 3, RecordingControl(), required=required, preserve=preserve
    )) == expected


def test_thirty_independent_loads_without_exhaustive_search():
    control = RecordingControl(cancel_after=2_000_000)
    result = generation_result(independent_problem(30), control)
    assert result.status is SolverStatus.SOLVED
    assert [variant_hours(variant) for variant in result.variants] == [
        (9,) * 30,
        (8,) + (9,) * 29,
        (9, 8) + (9,) * 28,
    ]


def test_twenty_of_forty_teachers_without_exhaustive_search():
    data = lab_problem(40, 20)
    control = RecordingControl(cancel_after=5_000_000)
    result = generation_result(data, control)
    assert result.status is SolverStatus.SOLVED
    identifiers = tuple(item.id for item in data.teachers)
    assert [teacher_ids(variant) for variant in result.variants] == [
        identifiers[20:],
        (identifiers[0], *identifiers[20:39]),
        (identifiers[0], *identifiers[20:38], identifiers[39]),
    ]
    assert [variant.criterion_scores[1].value for variant in result.variants] == [20, 19, 19]


@pytest.mark.parametrize("fixed", [False, True])
def test_large_reprocessing_does_not_materialize_teacher_combinations(fixed):
    data = lab_problem(40, 20)
    control = RecordingControl(cancel_after=2_000_000)
    result = reprocessing_result(data, 20, control, fixed=fixed)
    assert result.status is SolverStatus.SOLVED
    assert teacher_ids(result.variants[0]) == tuple(item.id for item in data.teachers[-20:])


def test_missing_room_rejects_slot_before_teacher_combinations():
    data = lab_problem(40, 20)
    room = RoomSnapshot(
        UUID(int=500), "Лаборатория", 30, RoomType.LABORATORY,
        (window(time(10), time(11)),),
        (TeachingCapability(SUBJECT, "LAB"),),
    )
    data = replace(
        data,
        workloads=(replace(data.workloads[0], lesson_format=LessonFormat.ONSITE),),
        rooms=(room,),
    )
    result = generation_result(data, RecordingControl(cancel_after=100_000))
    assert result.status is SolverStatus.INFEASIBLE


def test_reprocessing_matches_independent_change_count_and_preferences():
    data = lab_problem(7, 3)
    source = reprocessing_input(data, 3)
    original = source.schedule.entries[0]
    required = {item.teacher_id for item in original.teachers}
    identifiers = tuple(item.id for item in data.teachers)
    preferred = set(identifiers[-3:])
    expected = min(
        combinations(identifiers, 3),
        key=lambda ids: (not required <= set(ids), -len(preferred.intersection(ids))),
    )
    result = reprocessing_result(data, 3, RecordingControl())
    assert result.status is SolverStatus.SOLVED
    assert teacher_ids(result.variants[0]) == expected


def test_teacher_prefix_iteration_is_cancellable():
    control = RecordingControl()
    teachers = lab_problem(40, 20).teachers
    iterator = iter_teacher_sets(teachers, 20, control, can_extend=lambda *_: True)
    assert next(iterator) == teachers[:20]
    control.cancel_after = control.polls
    with pytest.raises(SearchCancelled):
        next(iterator)


def test_large_reprocessing_cancellation_discards_results():
    data = lab_problem(40, 20)
    result = reprocessing_result(data, 20, RecordingControl(cancel_after=100))
    assert result.status is SolverStatus.CANCELLED
    assert result.variants == ()
