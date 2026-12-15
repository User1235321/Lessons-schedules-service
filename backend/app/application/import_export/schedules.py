from collections.abc import Callable
from dataclasses import dataclass, replace

from app.application.auth.access import owned_project
from app.application.import_export.files import SaveUpload, Upload, lock_upload
from app.application.import_export.ports import ObjectStorage
from app.application.scheduling.validation_data import load_validation_data
from app.application.shared.ports import Clock, IdGenerator
from app.application.shared.uow import UnitOfWork
from app.domain.files import StoredFile
from app.domain.scheduling.problem import ScheduleProblem
from app.domain.scheduling.schedule import Schedule, ScheduleConflict, ScheduleEntry, ScheduleSource
from app.domain.scheduling.validation import WorkloadIndex, validate_schedule
from app.domain.shared.ids import ProjectId, ScheduleEntryId, ScheduleId, UserId

ScheduleEntryFactory = Callable[[ScheduleEntryId], ScheduleEntry]


@dataclass(frozen=True)
class ImportIssue:
    row: int | None
    field: str | None
    message: str


@dataclass(frozen=True)
class ImportResult:
    file: StoredFile
    imported_count: int
    errors: list[ImportIssue]
    conflicts: list[ScheduleConflict]


def _normalize_entries(
    entries: list[ScheduleEntry], problem: ScheduleProblem
) -> tuple[list[ScheduleEntry], list[ImportIssue]]:
    index = WorkloadIndex(problem)
    rooms = {room.id: room.name for room in problem.rooms}
    teachers = {teacher.id: teacher.full_name for teacher in problem.teachers}
    normalized = []
    errors = []
    for entry in entries:
        workload_id = entry.workload_id if entry.workload_id in index.workloads else None
        if workload_id is not None and index.resolve(entry) is None:
            errors.append(ImportIssue(
                None,
                "workload_id",
                f"Для занятия {entry.id} указана несовместимая учебная нагрузка {workload_id}",
            ))
            workload_id = None
        workload = index.resolve(replace(entry, workload_id=workload_id))
        normalized.append(
            replace(
                entry,
                workload_id=workload.id if workload is not None else None,
                room_id=entry.room_id if entry.room_id in rooms else None,
                room_name=rooms.get(entry.room_id, entry.room_name)
                or (str(entry.room_id) if entry.room_id else None),
                teachers=tuple(
                    replace(
                        assignment,
                        teacher_id=assignment.teacher_id
                        if assignment.teacher_id in teachers
                        else None,
                        display_name=teachers.get(assignment.teacher_id, assignment.display_name),
                    )
                    for assignment in entry.teachers
                ),
            )
        )
    return normalized, errors


@dataclass
class ImportSchedule:
    uow: UnitOfWork
    storage: ObjectStorage
    ids: IdGenerator
    clock: Clock

    def execute(
        self,
        user_id: UserId,
        project_id: ProjectId,
        filename: str,
        extension: str,
        content: bytes,
        content_type: str,
        parse: Callable[[], tuple[list[ScheduleEntryFactory], list[ImportIssue]]],
    ) -> ImportResult:
        upload = Upload(filename, extension, content, content_type)
        file = SaveUpload(self.uow, self.storage, self.ids, self.clock).execute(
            user_id, project_id, upload
        )
        with self.uow:
            project = owned_project(self.uow, project_id, user_id, for_update=True)
            lock_upload(self.uow, file)
            entry_factories, errors = parse()
            entries = [
                make_entry(ScheduleEntryId(self.ids.new_id())) for make_entry in entry_factories
            ]
            conflicts = []
            if entries:
                problem = load_validation_data(self.uow, project)
                entries, normalization_errors = _normalize_entries(entries, problem)
                errors.extend(normalization_errors)
                schedule_id = ScheduleId(self.ids.new_id())
                schedule = Schedule(
                    id=schedule_id,
                    project_id=project_id,
                    source=ScheduleSource.IMPORTED,
                    created_at=self.clock.now(),
                    entries=tuple(entries),
                )
                conflicts = validate_schedule(schedule, problem)
                self.uow.schedules.add(schedule)
                file = replace(file, schedule_id=schedule_id)
                self.uow.files.update_schedule_link(file)
            self.uow.commit()
        return ImportResult(file, len(entries), errors, conflicts)
