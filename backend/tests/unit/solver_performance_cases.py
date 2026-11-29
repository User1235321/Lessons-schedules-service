from dataclasses import replace
from datetime import time
from uuid import UUID

from app.domain.scheduling.job import ExistingScheduleInput, JobType, ResultMode, ResultOptions
from app.domain.scheduling.problem import CriterionType, OptimizationCriterionSnapshot
from app.domain.scheduling.resources import GroupSnapshot, SubjectSnapshot, TeachingCapability
from app.domain.scheduling.schedule import TeacherAssignment
from app.domain.shared.week import Weekday
from app.scheduling.reprocessing import ExistingScheduleSolver
from tests.unit.test_existing_schedule_solver import entry, schedule
from tests.unit.test_feasible_solver import (
    MONDAY,
    RecordingControl,
    problem,
    settings,
    solve,
    teacher,
    window,
    workload,
)


def performance_criteria() -> tuple[OptimizationCriterionSnapshot, ...]:
    return tuple(
        OptimizationCriterionSnapshot(kind, priority)
        for priority, kind in enumerate(
            (
                CriterionType.BALANCED_STUDENT_LOAD,
                CriterionType.TEACHER_PREFERENCES,
                CriterionType.EARLY_LATE_CLASSES,
            ),
            1,
        )
    )


def independent_problem(count: int):
    availability = (window(time(8), time(10)),)
    preference = (window(time(9), time(10)),)
    groups = tuple(
        GroupSnapshot(UUID(int=1000 + index), f"Группа {index}", 20, availability)
        for index in range(count)
    )
    subjects = tuple(
        SubjectSnapshot(UUID(int=2000 + index), f"Дисциплина {index}")
        for index in range(count)
    )
    teachers = tuple(
        replace(
            teacher(UUID(int=3000 + index), availability=availability),
            capabilities=(TeachingCapability(subject.id, "LECTURE"),),
            preferences=preference,
        )
        for index, subject in enumerate(subjects)
    )
    workloads = tuple(
        replace(
            workload(UUID(int=4000 + index), target=group.id),
            subject_id=subject.id,
        )
        for index, (group, subject) in enumerate(zip(groups, subjects, strict=True))
    )
    return replace(
        problem(
            workloads=workloads, teachers=teachers, groups=groups,
            project_settings=settings((MONDAY, Weekday.TUESDAY)),
        ),
        subjects=subjects,
        optimization_criteria=performance_criteria(),
    )


def lab_problem(total: int, selected: int):
    teachers = tuple(
        replace(
            teacher(UUID(int=1000 + index), lesson_type="LAB"),
            preferences=(window(),) if index >= total - selected else (),
        )
        for index in range(total)
    )
    return replace(
        problem(
            workloads=(workload(lesson_type="LAB", teacher_count=selected),),
            teachers=teachers,
            project_settings=settings((MONDAY, Weekday.TUESDAY)),
        ),
        optimization_criteria=performance_criteria(),
    )


def reprocessing_input(data, selected: int, *, fixed: bool = False):
    original = replace(
        entry(9),
        lesson_type="LAB",
        teachers=tuple(
            TeacherAssignment(item.full_name, item.id) for item in data.teachers[-selected:]
        ),
    )
    return ExistingScheduleInput(
        schedule=schedule(original), fixed_entry_ids=(original.id,) if fixed else ()
    )


def generation_result(data, control: RecordingControl, limit: int = 3):
    return solve(data, ResultOptions(ResultMode.TOP_N, limit), control)


def reprocessing_result(data, selected: int, control: RecordingControl, *, fixed: bool = False):
    return ExistingScheduleSolver().solve(
        reprocessing_input(data, selected, fixed=fixed),
        JobType.AUTO_REPAIR if fixed else JobType.REOPTIMIZE_MIN_CHANGES,
        data,
        control,
    )
