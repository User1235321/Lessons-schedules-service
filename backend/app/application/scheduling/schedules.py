from dataclasses import dataclass, replace
from datetime import time
from typing import Literal, TypedDict
from uuid import UUID

from app.application.auth.access import owned_project
from app.application.scheduling.validation_data import enqueue_with_snapshot, load_validation_data
from app.application.shared.ports import Clock, IdGenerator
from app.application.shared.uow import UnitOfWork
from app.domain.scheduling.job import (
    ExistingScheduleInput,
    Job,
    JobStatus,
    JobType,
    ResultOptions,
    ScheduleEntryPin,
)
from app.domain.scheduling.problem import ScheduleProblem
from app.domain.scheduling.resources import LessonType
from app.domain.scheduling.schedule import (
    LessonFormat,
    Schedule,
    ScheduleConflict,
    ScheduleEntry,
    ScheduleSource,
    TeacherAssignment,
)
from app.domain.scheduling.validation import resolve_workload, validate_schedule
from app.domain.shared.errors import InvalidValue, NotFound
from app.domain.shared.ids import JobId, ProjectId, ScheduleEntryId, ScheduleId, UserId
from app.domain.shared.week import Weekday


class EntryChanges(TypedDict, total=False):
    week: Literal["ODD", "EVEN"]
    weekday: Weekday
    start_time: time
    end_time: time
    subject_name: str | None
    participant_label: str | None
    lesson_type: LessonType | None
    lesson_format: LessonFormat | None
    room_id: UUID | None
    room_name: str | None
    teachers: tuple[TeacherAssignment, ...]


def _owned_schedule(
    uow: UnitOfWork, schedule_id: ScheduleId, user_id: UserId, *, for_update: bool = False
) -> Schedule:
    schedule = uow.schedules.get_owned(schedule_id, user_id, for_update=for_update)
    if schedule is None:
        raise NotFound("Расписание не найдено", schedule_id=str(schedule_id))
    return schedule


def _updated_entry(
    entry: ScheduleEntry, changes: EntryChanges, problem: ScheduleProblem
) -> ScheduleEntry:
    changes = changes.copy()
    room_id = changes.get("room_id")
    if room_id is not None:
        room = next((room for room in problem.rooms if room.id == room_id), None)
        if room is None:
            raise InvalidValue("Аудитория не найдена в проекте", field="room_id")
        changes.setdefault("room_name", room.name)
    if changes.get("lesson_format") is LessonFormat.REMOTE:
        # Старое назначение очищается, а явно переданные поля проходят проверку домена.
        changes.setdefault("room_id", None)
        changes.setdefault("room_name", None)
    if "teachers" in changes:
        names = {teacher.id: teacher.full_name for teacher in problem.teachers}
        assignments: list[TeacherAssignment] = []
        for index, assignment in enumerate(changes["teachers"]):
            if assignment.teacher_id is None:
                if not assignment.display_name.strip():
                    raise InvalidValue(
                        "Укажите имя преподавателя", field=f"teachers.{index}.display_name"
                    )
                assignments.append(assignment)
                continue
            if assignment.teacher_id not in names:
                raise InvalidValue(
                    "Преподаватель не найден в проекте", field=f"teachers.{index}.teacher_id"
                )
            assignments.append(
                TeacherAssignment(names[assignment.teacher_id], assignment.teacher_id)
            )
        changes["teachers"] = tuple(assignments)
    updated = replace(
        entry,
        room_assignment_known=entry.room_assignment_known
        or bool({"room_id", "room_name"} & changes.keys()),
        teacher_assignments_known=entry.teacher_assignments_known or "teachers" in changes,
        **changes,
    )
    if {"room_id", "room_name", "lesson_format"} & changes.keys():
        updated.check_room_assignment()
    return updated


@dataclass(frozen=True)
class ListSchedules:
    uow: UnitOfWork

    def execute(self, user_id: UserId, project_id: ProjectId) -> list[Schedule]:
        with self.uow:
            owned_project(self.uow, project_id, user_id)
            return self.uow.schedules.list_in_project(project_id)


@dataclass(frozen=True)
class GetSchedule:
    uow: UnitOfWork

    def execute(self, user_id: UserId, schedule_id: ScheduleId) -> Schedule:
        with self.uow:
            return _owned_schedule(self.uow, schedule_id, user_id)


@dataclass(frozen=True)
class QueueScheduleProcessing:
    uow: UnitOfWork
    clock: Clock
    ids: IdGenerator

    def execute(
        self,
        user_id: UserId,
        schedule_id: ScheduleId,
        job_type: JobType,
        fixed_entry_ids: tuple[ScheduleEntryId, ...] = (),
        *,
        pins: tuple[ScheduleEntryPin, ...] = (),
    ) -> Job:
        with self.uow:
            project_id = self.uow.schedules.owned_project_id(schedule_id, user_id)
            if project_id is None:
                raise NotFound("Расписание не найдено", schedule_id=str(schedule_id))
            project = owned_project(self.uow, project_id, user_id, for_update=True)
            schedule = _owned_schedule(self.uow, schedule_id, user_id, for_update=True)
            pinned_ids = set(fixed_entry_ids)
            if len(pinned_ids) != len(fixed_entry_ids):
                raise InvalidValue("Занятие указано повторно", field="fixed_entry_ids")
            entry_ids = {entry.id for entry in schedule.entries}
            if pinned_ids - entry_ids:
                raise InvalidValue("Занятие отсутствует в расписании", field="fixed_entry_ids")
            for index, pin in enumerate(pins):
                field = f"pins.{index}"
                if pin.entry_id not in entry_ids:
                    raise InvalidValue("Занятие отсутствует в расписании", field=f"{field}.entry_id")
                if pin.entry_id in pinned_ids:
                    raise InvalidValue("Занятие указано повторно", field=f"{field}.entry_id")
                if not pin.fields or len(set(pin.fields)) != len(pin.fields):
                    raise InvalidValue(
                        "Укажите закрепляемые поля без повторов", field=f"{field}.fields"
                    )
                pinned_ids.add(pin.entry_id)
            job = Job(
                id=JobId(self.ids.new_id()),
                project_id=schedule.project_id,
                job_type=job_type,
                status=JobStatus.QUEUED,
                result_options=ResultOptions(),
                existing=ExistingScheduleInput(
                    schedule=schedule, fixed_entry_ids=fixed_entry_ids, pins=pins
                ),
                created_at=self.clock.now(),
            )
            enqueue_with_snapshot(self.uow, job, project)
            self.uow.commit()
        return job


@dataclass(frozen=True)
class UpdateScheduleEntry:
    uow: UnitOfWork

    def execute(
        self,
        user_id: UserId,
        schedule_id: ScheduleId,
        entry_id: ScheduleEntryId,
        changes: EntryChanges,
    ) -> tuple[ScheduleEntry, list[ScheduleConflict]]:
        with self.uow:
            schedule = _owned_schedule(self.uow, schedule_id, user_id, for_update=True)
            entry = next((entry for entry in schedule.entries if entry.id == entry_id), None)
            if entry is None:
                raise NotFound("Занятие не найдено", entry_id=str(entry_id))
            project = owned_project(self.uow, schedule.project_id, user_id)
            problem = load_validation_data(self.uow, project)
            edited = _updated_entry(entry, changes, problem)
            if schedule.source is ScheduleSource.IMPORTED and entry.workload_id is None:
                workload = resolve_workload(entry, problem) or resolve_workload(edited, problem)
                if workload is not None:
                    edited = replace(edited, workload_id=workload.id)
            updated = replace(
                schedule,
                entries=tuple(edited if item.id == entry.id else item for item in schedule.entries),
            )
            conflicts = validate_schedule(updated, problem)
            if edited != entry:
                self.uow.schedules.save(updated)
                self.uow.commit()
            return edited, conflicts


@dataclass(frozen=True)
class ValidateSchedule:
    uow: UnitOfWork

    def execute(self, user_id: UserId, schedule_id: ScheduleId) -> list[ScheduleConflict]:
        with self.uow:
            schedule = _owned_schedule(self.uow, schedule_id, user_id)
            project = owned_project(self.uow, schedule.project_id, user_id)
            problem = load_validation_data(self.uow, project)
        return validate_schedule(schedule, problem)
