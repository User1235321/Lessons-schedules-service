from typing import Literal, Self
from uuid import UUID

from pydantic import BaseModel, Field, ValidationError

from app.api.schemas.academic import HourMinute
from app.api.schemas.column_mapping import mapped_columns
from app.api.schemas.files import StoredFileResponse
from app.api.schemas.schedules import ScheduleValidationResponse, TeacherAssignmentRequest
from app.api.schemas.table_rows import import_rows
from app.api.schemas.transfer_values import check_nesting, check_storage_values, parse_nested_json
from app.application.import_export.schedules import ImportIssue, ImportResult, ScheduleEntryFactory
from app.domain.scheduling.resources import LessonType
from app.domain.scheduling.schedule import (
    LessonFormat,
    ScheduleEntry,
    TeacherAssignment,
    validate_entry_fields,
)
from app.domain.shared.errors import InvalidValue
from app.domain.shared.ids import ScheduleEntryId
from app.domain.shared.week import Weekday


class ImportedEntry(BaseModel):
    week: Literal["ODD", "EVEN"]
    weekday: Weekday
    start_time: HourMinute
    end_time: HourMinute
    workload_id: UUID | None = None
    subject_name: str | None = None
    participant_label: str | None = None
    lesson_type: LessonType | None = None
    lesson_format: LessonFormat | None = None
    room_id: UUID | None = None
    room_name: str | None = None
    teachers: list[TeacherAssignmentRequest] = Field(default_factory=list)

    room_assignment_known: bool = False
    teacher_assignments_known: bool = False

    def to_entry(self, entry_id: ScheduleEntryId) -> ScheduleEntry:
        return ScheduleEntry(
            id=entry_id,
            room_assignment_known=self.room_assignment_known,
            teacher_assignments_known=self.teacher_assignments_known,
            week=self.week,
            weekday=self.weekday,
            start_time=self.start_time,
            end_time=self.end_time,
            workload_id=self.workload_id,
            subject_name=self.subject_name,
            participant_label=self.participant_label,
            lesson_type=self.lesson_type,
            lesson_format=self.lesson_format,
            room_id=self.room_id,
            room_name=self.room_name,
            teachers=tuple(TeacherAssignment(t.display_name, t.teacher_id) for t in self.teachers),
        )


def parse_schedule(
    content: bytes, extension: str, mapping: dict[str, str]
) -> tuple[list[ScheduleEntryFactory], list[ImportIssue]]:
    entry_factories = []
    issues = []
    for index, raw in import_rows(content, extension):
        if isinstance(raw, ImportIssue):
            issues.append(raw)
            continue
        if not isinstance(raw, dict):
            issues.append(ImportIssue(index, None, "Ожидается строка с полями занятия"))
            continue
        columns = mapped_columns(raw, mapping)
        values = {k: v for k, v in columns.items() if v not in ("", None)}
        values.setdefault("room_assignment_known", bool({"room_id", "room_name"} & columns.keys()))
        values.setdefault("teacher_assignments_known", "teachers" in columns)
        try:
            if isinstance(values.get("teachers"), str):
                values["teachers"] = parse_nested_json(values["teachers"], "teachers")
            check_nesting(values, "row")
            entry = ImportedEntry.model_validate(values)
            check_storage_values(entry.model_dump())
            validate_entry_fields(
                entry.start_time, entry.end_time, (teacher.teacher_id for teacher in entry.teachers)
            )
            entry_factories.append(entry.to_entry)
        except ValidationError as error:
            issues.extend(
                ImportIssue(index, ".".join(map(str, item["loc"])), item["msg"])
                for item in error.errors()
            )
        except InvalidValue as error:
            issues.append(ImportIssue(index, error.field, error.message))
    if not entry_factories and not issues:
        issues.append(ImportIssue(None, "entries", "В файле нет занятий"))
    return entry_factories, issues


class UploadedFileResponse(StoredFileResponse):
    category: Literal["UPLOAD"]


class ScheduleImportResponse(BaseModel):
    file: UploadedFileResponse
    imported_count: int
    schedule_ids: list[UUID]
    errors: list[ImportIssue]
    validation: ScheduleValidationResponse | None = None

    @classmethod
    def of(cls, result: ImportResult) -> Self:
        return cls(
            file=UploadedFileResponse.model_validate(result.file),
            imported_count=result.imported_count,
            errors=result.errors,
            schedule_ids=[result.file.schedule_id] if result.file.schedule_id else [],
            validation=ScheduleValidationResponse.of(result.conflicts)
            if result.file.schedule_id
            else None,
        )
