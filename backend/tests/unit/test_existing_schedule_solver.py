from dataclasses import replace
from datetime import UTC, datetime, time
from uuid import uuid4

import pytest

from app.domain.scheduling.constraints import (
    ClockTimeParameters,
    ConstraintKind,
    ConstraintScope,
    ConstraintScopeKind,
    EveryWeekParameters,
    ExtraConstraintSnapshot,
)
from app.domain.scheduling.job import (
    EntryPinField,
    ExistingScheduleInput,
    JobType,
    ScheduleEntryPin,
)
from app.domain.scheduling.problem import OptimizationCriterionSnapshot
from app.domain.scheduling.resources import (
    RoomSnapshot,
    RoomType,
    StreamSnapshot,
    SubgroupSnapshot,
    SubjectSnapshot,
    TeachingCapability,
)
from app.domain.scheduling.schedule import (
    LessonFormat,
    Schedule,
    ScheduleEntry,
    ScheduleSource,
    TeacherAssignment,
)
from app.domain.scheduling.solver import SolverStatus
from app.domain.scheduling.validation import resolve_workload, validate_schedule
from app.domain.shared.week import Weekday
from app.scheduling.reprocessing import ExistingScheduleSolver, _distance
from tests.unit.test_feasible_solver import (
    GROUP,
    LEFT,
    MONDAY,
    ROOM,
    SECOND_TEACHER,
    STREAM,
    TEACHER,
    WORKLOAD,
    RecordingControl,
    problem,
    settings,
    teacher,
    window,
    workload,
)


def entry(start: int = 8) -> ScheduleEntry:
    assigned = teacher()
    return ScheduleEntry(
        id=uuid4(),
        week="ODD",
        weekday=MONDAY,
        start_time=time(start),
        end_time=time(start + 1),
        workload_id=WORKLOAD,
        subject_name="Физика",
        participant_label="П-101",
        lesson_type="LECTURE",
        lesson_format=LessonFormat.REMOTE,
        teachers=(TeacherAssignment(assigned.full_name, TEACHER),),
    )


def schedule(*entries: ScheduleEntry) -> Schedule:
    return Schedule(
        id=uuid4(),
        project_id=uuid4(),
        source=ScheduleSource.IMPORTED,
        entries=entries,
        created_at=datetime.now(UTC),
    )


def test_modes_rank_changes_before_quality_only_for_min_changes():
    original = entry()
    source = ExistingScheduleInput(schedule=schedule(original))
    data = replace(
        problem(teachers=(teacher(availability=(window(time(8), time(10)),)),)),
        optimization_criteria=(OptimizationCriterionSnapshot("EARLY_LATE_CLASSES", 1),),
    )
    solver = ExistingScheduleSolver()
    minimal = solver.solve(source, JobType.REOPTIMIZE_MIN_CHANGES, data, RecordingControl())
    full = solver.solve(source, JobType.REOPTIMIZE_FULL, data, RecordingControl())
    assert minimal.variants[0].entries == (original,)
    assert minimal.variants[0].criterion_scores[0].value == 1
    assert full.variants[0].entries[0].start_time == time(9)
    assert full.variants[0].criterion_scores[0].value == 0
    invalid = replace(source.schedule, entries=(replace(original, weekday=Weekday.SUNDAY),))
    locked = ExistingScheduleInput(schedule=invalid, fixed_entry_ids=(original.id,))
    assert solver.solve(locked, JobType.AUTO_REPAIR, data, RecordingControl()).status is (
        SolverStatus.INFEASIBLE
    )
    assert solver.solve(
        source, JobType.AUTO_REPAIR, data, RecordingControl(cancel_after=0)
    ).status is SolverStatus.CANCELLED


def test_min_changes_uses_quality_to_break_ties():
    original = entry(8)
    assigned = replace(
        teacher(availability=(window(time(9), time(11)),)),
        preferences=(window(time(10), time(11)),),
    )
    data = replace(
        problem(teachers=(assigned,)),
        optimization_criteria=(OptimizationCriterionSnapshot("TEACHER_PREFERENCES", 1),),
    )
    result = ExistingScheduleSolver().solve(
        ExistingScheduleInput(schedule=schedule(original)),
        JobType.REOPTIMIZE_MIN_CHANGES,
        data,
        RecordingControl(),
    )
    assert result.status is SolverStatus.SOLVED
    assert result.variants[0].entries == (replace(original, start_time=time(10), end_time=time(11)),)


def test_change_count_compares_all_five_fields_and_ignores_teacher_order():
    first, second = entry().teachers[0], TeacherAssignment("Другой преподаватель", SECOND_TEACHER)
    original = replace(entry(), lesson_format=LessonFormat.ONSITE, teachers=(first, second))

    for changed in (
        replace(original, week="EVEN"),
        replace(original, weekday=Weekday.TUESDAY),
        replace(original, start_time=time(9), end_time=time(10)),
        replace(original, lesson_format=LessonFormat.REMOTE),
        replace(original, teachers=(first,)),
    ):
        assert _distance(original, changed) == 1
    assert _distance(original, replace(original, teachers=(second, first))) == 0
    assigned_room = replace(original, room_id=ROOM, room_name="101")
    assert _distance(assigned_room, replace(assigned_room, room_id=uuid4(), room_name="102")) == 1
    assert _distance(original, assigned_room) == 0


def test_change_count_ignores_unknown_assignments():
    original = replace(entry(9), lesson_format=None, teachers=())
    assigned = replace(entry(9), lesson_format=LessonFormat.ONSITE, room_id=ROOM, room_name="101")
    assert _distance(original, assigned) == 0
    partial = replace(original, teachers=assigned.teachers)
    added_teacher = TeacherAssignment("Другой преподаватель", SECOND_TEACHER)
    assert _distance(partial, replace(assigned, teachers=(*assigned.teachers, added_teacher))) == 0


@pytest.mark.parametrize(
    ("field", "expected_week", "expected_day", "expected_start"),
    [
        (EntryPinField.DAY, "ODD", MONDAY, 9),
        (EntryPinField.TIME, "ODD", Weekday.TUESDAY, 8),
    ],
)
def test_auto_repair_pins_only_requested_field(field, expected_week, expected_day, expected_start):
    original = entry(8)
    available = (
        window(time(9), time(10), week="ODD"),
        window(time(8), time(9), week="ODD", day=Weekday.TUESDAY),
        window(time(8), time(9), week="EVEN"),
    )
    data = problem(
        teachers=(teacher(availability=available),),
        project_settings=settings(odd=(MONDAY, Weekday.TUESDAY), even=(MONDAY,)),
    )
    source = ExistingScheduleInput(
        schedule=schedule(original), pins=(ScheduleEntryPin(original.id, (field,)),)
    )

    result = ExistingScheduleSolver().solve(source, JobType.AUTO_REPAIR, data, RecordingControl())

    assert result.status is SolverStatus.SOLVED
    expected = replace(
        original,
        week=expected_week,
        weekday=expected_day,
        start_time=time(expected_start),
        end_time=time(expected_start + 1),
    )
    assert result.variants[0].entries == (expected,)


def test_auto_repair_keeps_pinned_occurrence_and_moves_only_one_neighbor():
    neighbor, pinned, independent = entry(9), entry(9), entry(11)
    data = problem(
        workloads=(workload(occurrences=3),),
        teachers=(teacher(availability=(window(time(9), time(12)),)),),
    )
    source = ExistingScheduleInput(
        schedule=schedule(neighbor, pinned, independent),
        pins=(ScheduleEntryPin(pinned.id, (EntryPinField.DAY, EntryPinField.TIME)),),
    )

    result = ExistingScheduleSolver().solve(source, JobType.AUTO_REPAIR, data, RecordingControl())

    assert result.status is SolverStatus.SOLVED
    variant = result.variants[0]
    assert variant.entries == (
        replace(neighbor, start_time=time(10), end_time=time(11)),
        pinned,
        independent,
    )
    assert not validate_schedule(replace(source.schedule, entries=variant.entries), data)


def test_auto_repair_can_change_format_with_both_day_and_time_pinned():
    original = replace(entry(9), lesson_format=LessonFormat.ONSITE, room_id=ROOM, room_name="101")
    source = ExistingScheduleInput(
        schedule=schedule(original),
        pins=(ScheduleEntryPin(original.id, (EntryPinField.DAY, EntryPinField.TIME)),),
    )

    result = ExistingScheduleSolver().solve(
        source, JobType.AUTO_REPAIR, problem(), RecordingControl()
    )

    assert result.status is SolverStatus.SOLVED
    assert result.variants[0].entries == (
        replace(original, lesson_format=LessonFormat.REMOTE, room_id=None, room_name=None),
    )


def test_auto_repair_explains_when_pinned_day_has_no_placements():
    original = replace(entry(9), weekday=Weekday.SUNDAY)
    source = ExistingScheduleInput(
        schedule=schedule(original), pins=(ScheduleEntryPin(original.id, (EntryPinField.DAY,)),)
    )

    result = ExistingScheduleSolver().solve(
        source, JobType.AUTO_REPAIR, problem(), RecordingControl()
    )

    assert result.status is SolverStatus.INFEASIBLE
    assert not result.variants
    (diagnostic,) = result.diagnostics
    assert diagnostic.workload_ids == (WORKLOAD,)
    assert original.subject_name in diagnostic.message
    assert "DAY" in diagnostic.message


def test_auto_repair_reports_infeasible_when_pinned_occurrences_overlap():
    first, second = entry(9), entry(9)
    source = ExistingScheduleInput(
        schedule=schedule(first, second),
        pins=tuple(
            ScheduleEntryPin(item.id, (EntryPinField.DAY, EntryPinField.TIME))
            for item in (first, second)
        ),
    )
    data = problem(
        workloads=(workload(occurrences=2),),
        teachers=(teacher(availability=(window(time(9), time(11)),)),),
    )

    result = ExistingScheduleSolver().solve(source, JobType.AUTO_REPAIR, data, RecordingControl())

    assert result.status is SolverStatus.INFEASIBLE
    assert not result.variants
    assert result.diagnostics[0].workload_ids == (WORKLOAD,)
    assert "фиксации" in result.diagnostics[0].message


def test_import_without_workload_id_can_match_unique_workload():
    original = replace(entry(9), workload_id=None)
    source = ExistingScheduleInput(schedule=schedule(original))
    result = ExistingScheduleSolver().solve(
        source, JobType.REOPTIMIZE_MIN_CHANGES, problem(), RecordingControl()
    )
    assert result.status is SolverStatus.SOLVED
    assert result.variants[0].entries[0].workload_id == WORKLOAD


@pytest.mark.parametrize("lesson_format", [LessonFormat.ONSITE, LessonFormat.REMOTE])
def test_import_matches_workload_by_known_format(lesson_format):
    onsite = workload(uuid4(), lesson_format=LessonFormat.ONSITE)
    remote = workload()
    data = problem(workloads=(onsite, remote))
    original = replace(entry(9), workload_id=None, lesson_format=lesson_format)
    expected = onsite if lesson_format is LessonFormat.ONSITE else remote

    assert resolve_workload(original, data) == expected


@pytest.mark.parametrize("same_format", [False, True])
def test_import_ambiguous_workload_remains_unlinked(same_format):
    first = workload()
    second = workload(
        uuid4(), lesson_format=LessonFormat.REMOTE if same_format else LessonFormat.ONSITE
    )
    data = problem(workloads=(first, second))
    original = replace(
        entry(9), workload_id=None, lesson_format=LessonFormat.REMOTE if same_format else None
    )

    assert resolve_workload(original, data) is None
    (conflict,) = validate_schedule(schedule(original), data)
    assert conflict.code == "WORKLOAD_AMBIGUOUS"
    assert conflict.entry_ids == (original.id,)
    assert set(conflict.details["workload_ids"]) == {str(first.id), str(second.id)}


@pytest.mark.parametrize("job_type", [JobType.REOPTIMIZE_MIN_CHANGES, JobType.AUTO_REPAIR])
def test_processing_matches_both_imported_formats(job_type):
    onsite = workload(uuid4(), lesson_format=LessonFormat.ONSITE)
    remote = workload()
    room = RoomSnapshot(ROOM, "Аудитория", 30, RoomType.LECTURE, (window(),))
    data = problem(
        workloads=(onsite, remote),
        rooms=(room,),
        teachers=(teacher(availability=(window(time(9), time(11)),)),),
    )
    first = replace(
        entry(9), workload_id=None, lesson_format=LessonFormat.ONSITE,
        room_id=room.id, room_name=room.name,
    )
    second = replace(entry(10), workload_id=None)
    source = ExistingScheduleInput(schedule=schedule(first, second))

    assert not validate_schedule(source.schedule, data)
    result = ExistingScheduleSolver().solve(source, job_type, data, RecordingControl())
    assert result.status is SolverStatus.SOLVED
    entries = result.variants[0].entries
    assert [(item.id, item.workload_id, item.lesson_format) for item in entries] == [
        (first.id, onsite.id, LessonFormat.ONSITE),
        (second.id, remote.id, LessonFormat.REMOTE),
    ]


@pytest.mark.parametrize("job_type", [JobType.REOPTIMIZE_MIN_CHANGES, JobType.AUTO_REPAIR])
def test_processing_rejects_ambiguous_import(job_type):
    data = problem(workloads=(workload(), workload(uuid4())))
    original = replace(entry(9), workload_id=None)
    source = ExistingScheduleInput(schedule=schedule(original))

    result = ExistingScheduleSolver().solve(source, job_type, data, RecordingControl())

    assert result.status is SolverStatus.INFEASIBLE
    assert not result.variants
    assert original.subject_name in result.diagnostics[0].message


def test_explicit_workload_id_takes_precedence_over_format():
    onsite = workload(WORKLOAD, lesson_format=LessonFormat.ONSITE)
    remote = workload(uuid4())
    data = problem(workloads=(onsite, remote))
    original = entry(9)

    assert resolve_workload(original, data) == onsite
    assert not any(
        conflict.code in {"WORKLOAD_AMBIGUOUS", "WORKLOAD_ID_MISMATCH"}
        for conflict in validate_schedule(schedule(original), data)
    )
    assert resolve_workload(replace(original, workload_id=None), data) == remote
    unknown_format = replace(original, lesson_format=None, workload_id=None)
    assert resolve_workload(unknown_format, problem(workloads=(remote,))) == remote


@pytest.mark.parametrize("field", ["subject_name", "participant_label", "lesson_type"])
def test_import_rejects_incompatible_explicit_id(field):
    other = uuid4()
    data = problem()
    data = replace(
        data,
        subjects=(*data.subjects, SubjectSnapshot(other, "История")),
        groups=(*data.groups, replace(data.groups[0], id=other, name="П-102")),
    )
    values = {"subject_name": "История", "participant_label": "П-102", "lesson_type": "LAB"}
    original = replace(entry(9), **{field: values[field]})

    assert resolve_workload(original, data) is None
    conflicts = validate_schedule(schedule(original), data)
    (conflict,) = [item for item in conflicts if item.code == "WORKLOAD_ID_MISMATCH"]
    assert conflict.entry_ids == (original.id,)
    assert conflict.details["workload_id"] == str(WORKLOAD)


@pytest.mark.parametrize("job_type", [JobType.REOPTIMIZE_MIN_CHANGES, JobType.AUTO_REPAIR])
def test_import_without_workload_data_does_not_produce_invalid_generated_schedule(job_type):
    original = replace(entry(9), workload_id=None)
    source = ExistingScheduleInput(schedule=schedule(original))
    result = ExistingScheduleSolver().solve(
        source, job_type, problem(workloads=()), RecordingControl()
    )
    assert result.status is SolverStatus.INFEASIBLE
    assert result.diagnostics
    assert not result.variants


@pytest.mark.parametrize(
    "job_type", [JobType.REOPTIMIZE_FULL, JobType.REOPTIMIZE_MIN_CHANGES, JobType.AUTO_REPAIR]
)
def test_reprocessing_rejects_incomplete_subgroup_split(job_type):
    source = ExistingScheduleInput(schedule=schedule(entry(9)))
    data = problem(subgroups=(SubgroupSnapshot(LEFT, GROUP, "1", 10),))
    conflict = next(
        item for item in validate_schedule(source.schedule, data)
        if item.code == "INCOMPLETE_SUBGROUP_SPLIT"
    )

    result = ExistingScheduleSolver().solve(source, job_type, data, RecordingControl())

    assert result.status is SolverStatus.INFEASIBLE
    assert not result.variants
    assert any(item.message == conflict.message for item in result.diagnostics)


def test_full_reoptimization_uses_current_workload_instead_of_old_entries():
    original = replace(entry(9), workload_id=uuid4())
    source = ExistingScheduleInput(schedule=schedule(original))
    data = problem(
        workloads=(workload(occurrences=2),),
        teachers=(teacher(availability=(window(time(9), time(11)),)),),
    )
    result = ExistingScheduleSolver().solve(
        source, JobType.REOPTIMIZE_FULL, data, RecordingControl()
    )
    assert result.status is SolverStatus.SOLVED
    entries = result.variants[0].entries
    assert len(entries) == 2
    assert all(item.workload_id == WORKLOAD for item in entries)
    assert {item.start_time for item in entries} == {time(9), time(10)}


def test_full_reoptimization_without_current_workloads_returns_empty_variant():
    source = ExistingScheduleInput(schedule=schedule(entry(9)))
    result = ExistingScheduleSolver().solve(
        source, JobType.REOPTIMIZE_FULL, problem(workloads=()), RecordingControl()
    )
    assert result.status is SolverStatus.SOLVED
    assert len(result.variants) == 1
    assert result.variants[0].entries == ()


def test_reprocessing_uses_actual_format_instead_of_requiring_workload_default():
    original = entry(9)
    source = ExistingScheduleInput(schedule=schedule(original))
    data = problem(workloads=(workload(lesson_format=LessonFormat.ONSITE),))
    result = ExistingScheduleSolver().solve(
        source, JobType.REOPTIMIZE_MIN_CHANGES, data, RecordingControl()
    )
    assert result.status is SolverStatus.SOLVED
    assert result.variants[0].entries[0].lesson_format is LessonFormat.REMOTE


def test_reprocessing_maximizes_teacher_preferences():
    original = entry(9)
    data = replace(
        problem(teachers=(replace(
            teacher(availability=(window(time(9), time(11)),)),
            preferences=(window(time(10), time(11)),),
        ),)),
        optimization_criteria=(OptimizationCriterionSnapshot("TEACHER_PREFERENCES", 1),),
    )
    result = ExistingScheduleSolver().solve(
        ExistingScheduleInput(schedule=schedule(original)),
        JobType.REOPTIMIZE_FULL, data, RecordingControl(),
    )
    assert result.variants[0].entries[0].start_time == time(10)
    assert result.variants[0].criterion_scores[0].value == 1


def test_import_checks_known_workload_occurrences_and_every_week():
    data = replace(
        problem(
            workloads=(workload(occurrences=2),),
            project_settings=settings(even=(MONDAY,)),
        ),
        constraints=(ExtraConstraintSnapshot(
            uuid4(), ConstraintKind.EVERY_WEEK,
            ConstraintScope(ConstraintScopeKind.WORKLOAD, WORKLOAD),
            EveryWeekParameters(),
        ),),
    )
    assert {item.code for item in validate_schedule(schedule(entry(9)), data)} == {
        "EVERY_WEEK", "WORKLOAD_OCCURRENCES",
    }
    assert "EVERY_WEEK" not in {
        item.code for item in validate_schedule(
            schedule(entry(9)), data, partial_assignment=True
        )
    }


def test_import_checks_capabilities_without_workload():
    other_subject = uuid4()
    assigned = replace(
        teacher(), capabilities=(TeachingCapability(other_subject, "PRACTICE"),)
    )
    room = RoomSnapshot(
        ROOM, "Аудитория", 30, RoomType.PRACTICE_SPECIALIZED, (window(),),
        (TeachingCapability(other_subject, "PRACTICE"),),
    )
    original = replace(
        entry(9), workload_id=None, lesson_type="PRACTICE", lesson_format=LessonFormat.ONSITE,
        room_name=room.name, teachers=(TeacherAssignment(assigned.full_name),),
    )
    data = problem(workloads=(), teachers=(assigned,), rooms=(room,))
    data = replace(data, subjects=(*data.subjects, SubjectSnapshot(other_subject, "История")))
    assert {item.code for item in validate_schedule(schedule(original), data)} == {
        "TEACHER_NOT_QUALIFIED", "ROOM_SPECIALIZATION",
    }
    unknown = replace(original, subject_name="Неизвестная дисциплина")
    assert not validate_schedule(schedule(unknown), data)
    ambiguous = replace(
        data, subjects=(*data.subjects, SubjectSnapshot(uuid4(), "Физика"))
    )
    assert not validate_schedule(schedule(original), ambiguous)


def test_import_checks_stream_constraints_without_workload():
    original = replace(entry(9), workload_id=None, participant_label="Поток")
    data = replace(
        problem(workloads=(), streams=(StreamSnapshot(STREAM, "Поток", (GROUP,)),)),
        constraints=(ExtraConstraintSnapshot(
            uuid4(), ConstraintKind.MIN_START_TIME,
            ConstraintScope(ConstraintScopeKind.STREAM, STREAM),
            ClockTimeParameters(time(10)),
        ),),
    )
    assert {item.code for item in validate_schedule(schedule(original), data)} == {
        "MIN_START_TIME",
    }


def test_change_count_deduplicates_mixed_assignments_and_ignores_order():
    first = entry().teachers[0]
    second = TeacherAssignment("Другой преподаватель", SECOND_TEACHER)
    original = replace(
        entry(), teachers=(TeacherAssignment(first.display_name), second, first)
    )
    candidate = replace(original, teachers=(second, first))

    assert _distance(original, candidate) == 0
    assert _distance(original, replace(candidate, teachers=(first,))) == 1


def test_change_count_does_not_match_namesakes_by_text():
    first = entry().teachers[0]
    second = TeacherAssignment(first.display_name, SECOND_TEACHER)
    original = replace(entry(), teachers=(first, TeacherAssignment(first.display_name)))
    candidate = replace(original, teachers=(first, second))

    assert _distance(original, candidate) == 1
    assert _distance(original, replace(candidate, teachers=(second, first))) == 1
    assert _distance(
        replace(original, teachers=(first,)),
        replace(candidate, teachers=(second,)),
    ) == 1


@pytest.mark.parametrize("reverse", [False, True])
def test_fixed_lab_preserves_mixed_assignments_independently_of_order(reverse):
    first = teacher(lesson_type="LAB")
    second = teacher(SECOND_TEACHER, lesson_type="LAB")
    assignments = (
        TeacherAssignment(second.full_name),
        TeacherAssignment(first.full_name, first.id),
    )
    original = replace(
        entry(9),
        lesson_type="LAB",
        teachers=assignments[::-1] if reverse else assignments,
    )
    data = problem(
        workloads=(workload(lesson_type="LAB", teacher_count=2),),
        teachers=(first, second),
    )
    source = ExistingScheduleInput(schedule=schedule(original), fixed_entry_ids=(original.id,))

    result = ExistingScheduleSolver().solve(source, JobType.AUTO_REPAIR, data, RecordingControl())

    assert result.status is SolverStatus.SOLVED
    (fixed,) = result.variants[0].entries
    assert {item.teacher_id for item in fixed.teachers} == {first.id, second.id}
    assert (fixed.week, fixed.weekday, fixed.start_time, fixed.end_time) == (
        original.week, original.weekday, original.start_time, original.end_time,
    )


def test_fixed_entry_does_not_choose_teacher_from_ambiguous_name():
    first = teacher()
    second = replace(teacher(SECOND_TEACHER), full_name=first.full_name)
    original = replace(entry(9), teachers=(TeacherAssignment(first.full_name),))
    source = ExistingScheduleInput(schedule=schedule(original), fixed_entry_ids=(original.id,))
    data = problem(teachers=(first, second))

    result = ExistingScheduleSolver().solve(source, JobType.AUTO_REPAIR, data, RecordingControl())

    assert result.status is SolverStatus.INFEASIBLE
    assert not result.variants


@pytest.mark.parametrize("mode", [JobType.REOPTIMIZE_MIN_CHANGES, JobType.AUTO_REPAIR])
def test_partial_schedule_retains_occurrence_and_adds_missing_one(mode):
    original = entry(10)
    data = problem(
        workloads=(workload(occurrences=2),),
        teachers=(teacher(availability=(window(time(9), time(11)),)),),
    )
    source = ExistingScheduleInput(schedule=schedule(original))
    result = ExistingScheduleSolver().solve(source, mode, data, RecordingControl())
    assert result.status is SolverStatus.SOLVED
    entries = result.variants[0].entries
    assert original in entries
    assert len({row.id for row in entries}) == 2
    assert {row.start_time for row in entries} == {time(9), time(10)}


@pytest.mark.parametrize("reverse", [False, True])
def test_surplus_keeps_best_occurrence_regardless_of_source_order(reverse):
    missing_slot, retained = entry(8), entry(9)
    originals = (missing_slot, retained)
    source = ExistingScheduleInput(schedule=schedule(*(originals[::-1] if reverse else originals)))
    result = ExistingScheduleSolver().solve(
        source, JobType.REOPTIMIZE_MIN_CHANGES, problem(), RecordingControl()
    )
    assert result.variants[0].entries == (retained,)


def test_surplus_occurrence_with_fixed_day_must_survive():
    pinned, cheaper = entry(8), entry(9)
    source = ExistingScheduleInput(
        schedule=schedule(cheaper, pinned),
        pins=(ScheduleEntryPin(pinned.id, (EntryPinField.DAY,)),),
    )
    result = ExistingScheduleSolver().solve(
        source, JobType.AUTO_REPAIR, problem(), RecordingControl()
    )
    assert result.variants[0].entries == (replace(pinned, start_time=time(9), end_time=time(10)),)


def test_unrelated_import_row_does_not_hide_known_missing_occurrences_or_week():
    other = replace(entry(10), workload_id=None, lesson_type="LAB")
    data = replace(
        problem(workloads=(workload(occurrences=2),)),
        constraints=(
            ExtraConstraintSnapshot(
                uuid4(),
                ConstraintKind.EVERY_WEEK,
                ConstraintScope(ConstraintScopeKind.WORKLOAD, WORKLOAD),
                EveryWeekParameters(),
            ),
        ),
    )
    assert {"EVERY_WEEK", "WORKLOAD_OCCURRENCES"} <= {
        c.code for c in validate_schedule(schedule(entry(9), other), data)
    }
    unknown = replace(other, lesson_type=None, week="EVEN")
    assert not {"EVERY_WEEK", "WORKLOAD_OCCURRENCES"} & {
        c.code for c in validate_schedule(schedule(entry(9), unknown), data)
    }


@pytest.mark.parametrize("change", ["lesson_type", "subject_id", "target"])
def test_historical_occurrence_cannot_cover_changed_workload(change):
    from app.domain.scheduling.problem import WorkloadTarget, WorkloadTargetKind
    from app.domain.scheduling.resources import GroupSnapshot

    original = entry(9)
    data = problem()
    subject = SubjectSnapshot(uuid4(), "Алгебра")
    group = GroupSnapshot(uuid4(), "Другая группа", 20)
    changes = {
        "lesson_type": "PRACTICE",
        "subject_id": subject.id,
        "target": WorkloadTarget(WorkloadTargetKind.GROUP, group.id),
    }
    data = replace(
        data,
        subjects=(*data.subjects, subject),
        groups=(*data.groups, group),
        workloads=(replace(data.workloads[0], **{change: changes[change]}),),
    )
    imported = schedule(original)
    generated = replace(
        imported,
        source=ScheduleSource.GENERATED,
        job_id=uuid4(),
        result_index=1,
        criterion_scores=(),
    )
    for current in (imported, generated):
        conflicts = validate_schedule(current, data)
        assert {"WORKLOAD_ID_MISMATCH", "WORKLOAD_OCCURRENCES"} <= {c.code for c in conflicts}
        assert next(c for c in conflicts if c.code == "WORKLOAD_OCCURRENCES").details["actual"] == 0
        assert current.entries == (original,)


def test_recreated_workload_keeps_matching_source_occurrence():
    original = replace(entry(9), workload_id=uuid4())
    source = ExistingScheduleInput(schedule=schedule(original))
    result = ExistingScheduleSolver().solve(
        source, JobType.REOPTIMIZE_MIN_CHANGES, problem(), RecordingControl()
    )
    assert result.variants[0].entries == (replace(original, workload_id=WORKLOAD),)


def test_reprocessing_keeps_source_order_when_workload_order_differs():
    first, second = entry(9), replace(entry(10), workload_id=uuid4())
    data = problem(
        workloads=(workload(second.workload_id), workload(first.workload_id)),
        teachers=(teacher(availability=(window(time(9), time(11)),)),),
    )
    result = ExistingScheduleSolver().solve(
        ExistingScheduleInput(schedule=schedule(first, second)),
        JobType.REOPTIMIZE_MIN_CHANGES, data, RecordingControl(),
    )
    assert result.variants[0].entries == (first, second)
