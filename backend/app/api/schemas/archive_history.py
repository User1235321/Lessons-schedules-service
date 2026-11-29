from base64 import b64decode
from binascii import Error as Base64Error
from dataclasses import replace
from functools import partial
from typing import Literal
from uuid import UUID

from pydantic import (
    AwareDatetime,
    BaseModel,
    ConfigDict,
    Field,
    StrictInt,
    TypeAdapter,
    field_validator,
)

from app.api.schemas.archive_graph import ArchiveGraph
from app.api.schemas.transfer_values import check_nesting, check_storage_values
from app.application.import_export.projects import ArchivedFile, ArchivedJob
from app.domain.files import MAX_UPLOAD_BYTES, StoredFile, StoredFileCategory
from app.domain.scheduling.job import ExistingScheduleInput, Job
from app.domain.scheduling.problem import CriterionType, ScheduleProblem
from app.domain.scheduling.schedule import Schedule
from app.domain.shared.errors import InvalidValue
from app.domain.shared.ids import JobId, ProjectId, ScheduleId, StoredFileId, UserId


class PortableJob(BaseModel):
    model_config = ConfigDict(extra="forbid")
    job: Job
    problem: ScheduleProblem | None

    @field_validator("job", mode="before")
    @classmethod
    def validate_job_input(cls, value):
        if isinstance(value, dict):
            date = TypeAdapter(AwareDatetime)
            for name in ("created_at", "started_at", "finished_at"):
                if value.get(name) is not None:
                    date.validate_python(value[name])
            options = value.get("result_options")
            if isinstance(options, dict):
                TypeAdapter(StrictInt | None).validate_python(options.get("top_n"))
        return value


class PortableFile(BaseModel):
    model_config = ConfigDict(extra="forbid")
    id: UUID
    category: StoredFileCategory
    original_name: str
    file_format: Literal["json", "csv", "xlsx", "ods"]
    size_bytes: int = Field(ge=0, le=MAX_UPLOAD_BYTES)
    created_at: AwareDatetime
    schedule_id: UUID | None
    job_id: UUID | None
    content: str


def validate_scores(scores: dict[str, float] | None) -> None:
    if scores is None:
        return
    check_storage_values(scores, "criterion_scores")
    if any(key not in tuple(CriterionType) for key in scores):
        raise InvalidValue("Неизвестный критерий оптимизации", field="criterion_scores")


def _reference(mapping, kind, value, *, historical=False):
    key = mapping.lookup(kind, value, kind, historical=historical)
    return UUID(key) if key is not None else None


def _restore_schedule(source: Schedule, mapping, destination: ProjectId) -> Schedule:
    if source.criterion_scores is not None:
        validate_scores({score.criterion: score.value for score in source.criterion_scores})
    return replace(
        source,
        id=_reference(mapping, "schedules", source.id, historical=True),
        project_id=destination,
        job_id=_reference(mapping, "jobs", source.job_id, historical=True),
        entries=tuple(
            replace(
                entry,
                id=_reference(mapping, "entries", entry.id, historical=True),
                workload_id=_reference(mapping, "workloads", entry.workload_id, historical=True),
                room_id=_reference(mapping, "rooms", entry.room_id, historical=True),
                teachers=tuple(
                    replace(
                        teacher,
                        teacher_id=_reference(
                            mapping, "teachers", teacher.teacher_id, historical=True
                        ),
                    )
                    for teacher in entry.teachers
                ),
            )
            for entry in source.entries
        ),
    )


def _restore_problem(problem: ScheduleProblem, mapping) -> ScheduleProblem:
    codec = TypeAdapter(ScheduleProblem)
    data = codec.dump_python(problem, mode="json")
    check_nesting(data, "problem")
    check_storage_values(data, "problem")
    for kind in (
        "subjects",
        "teachers",
        "rooms",
        "groups",
        "subgroups",
        "streams",
        "workloads",
        "constraints",
    ):
        for index, row in enumerate(data[kind]):
            remapped = mapping.remap(row, historical=True)
            remapped["id"] = mapping.lookup(kind, row["id"], kind, historical=True)
            if kind == "workloads":
                target = row["target"]
                target_kind = {"GROUP": "groups", "SUBGROUP": "subgroups", "STREAM": "streams"}
                remapped["target"]["resource_id"] = mapping.lookup(
                    target_kind[target["kind"]], target["resource_id"], "target", historical=True
                )
            if kind == "constraints" and row["scope"]["resource_id"] is not None:
                scope = row["scope"]
                scope_kind = {
                    "GROUP": "groups",
                    "SUBGROUP": "subgroups",
                    "STREAM": "streams",
                    "WORKLOAD": "workloads",
                }
                remapped["scope"]["resource_id"] = mapping.lookup(
                    scope_kind[scope["kind"]], scope["resource_id"], "scope", historical=True
                )
            data[kind][index] = remapped
    return codec.validate_python(data)


def _restore_existing(
    existing: ExistingScheduleInput, mapping, destination: ProjectId
) -> ExistingScheduleInput:
    schedule = _restore_schedule(existing.schedule, mapping, destination)
    entry_ids = {
        source.id: restored.id
        for source, restored in zip(existing.schedule.entries, schedule.entries, strict=True)
    }
    if len(entry_ids) != len(schedule.entries):
        raise InvalidValue(
            "Повторяющийся идентификатор занятия", field="jobs.existing.schedule.entries"
        )
    if any(key not in entry_ids for key in existing.fixed_entry_ids):
        raise InvalidValue(
            "В снимке расписания отсутствует зафиксированное занятие",
            field="jobs.existing.fixed_entry_ids",
        )
    if any(pin.entry_id not in entry_ids for pin in existing.pins):
        raise InvalidValue(
            "В снимке расписания отсутствует зафиксированное занятие",
            field="jobs.existing.pins",
        )
    return replace(
        existing,
        schedule=schedule,
        fixed_entry_ids=tuple(entry_ids[key] for key in existing.fixed_entry_ids),
        pins=tuple(replace(pin, entry_id=entry_ids[pin.entry_id]) for pin in existing.pins),
    )


def restore_job(record: PortableJob, mapping, destination: ProjectId) -> ArchivedJob:
    job = record.job
    check_storage_values(record.model_dump(mode="json"), "jobs")
    if not job.is_terminal:
        raise InvalidValue("Активное задание нельзя восстановить из архива", field="jobs")
    existing = job.existing
    if existing is not None:
        if existing.schedule.project_id != job.project_id:
            raise InvalidValue("Снимок расписания из другого проекта", field="jobs")
        existing = _restore_existing(existing, mapping, destination)
    restored = replace(
        job,
        id=JobId(_reference(mapping, "jobs", job.id)),
        project_id=destination,
        existing=existing,
        diagnostics=tuple(
            replace(
                diagnostic,
                workload_ids=tuple(
                    _reference(mapping, "workloads", key, historical=True)
                    for key in diagnostic.workload_ids
                ),
                constraint_ids=tuple(
                    _reference(mapping, "constraints", key, historical=True)
                    for key in diagnostic.constraint_ids
                ),
            )
            for diagnostic in job.diagnostics
        ),
    )
    problem = _restore_problem(record.problem, mapping) if record.problem is not None else None
    return ArchivedJob(restored, problem)


def restore_file(
    record: PortableFile,
    mapping,
    destination: ProjectId,
    user: UserId,
    graph: ArchiveGraph | None = None,
) -> ArchivedFile:
    check_storage_values(record.original_name, "files.original_name")
    if graph is not None:
        size = graph.content_size(record.content)
        content = partial(graph.materialize, record.content)
    else:
        try:
            content = b64decode(record.content, validate=True)
        except (ValueError, Base64Error):
            raise InvalidValue("Некорректное содержимое файла", field="files.content") from None
        size = len(content)
    if size != record.size_bytes:
        raise InvalidValue("Размер файла не совпадает с содержимым", field="files.size_bytes")
    file_id = StoredFileId(_reference(mapping, "files", record.id))
    folder = "uploads" if record.category is StoredFileCategory.UPLOAD else "exports"
    file = StoredFile(
        id=file_id,
        project_id=destination,
        user_id=user,
        category=record.category,
        original_name=record.original_name,
        file_format=record.file_format,
        object_key=f"projects/{destination}/{folder}/{file_id}.{record.file_format}",
        size_bytes=record.size_bytes,
        created_at=record.created_at,
        schedule_id=ScheduleId(_reference(mapping, "schedules", record.schedule_id))
        if record.schedule_id is not None
        else None,
        job_id=JobId(_reference(mapping, "jobs", record.job_id))
        if record.job_id is not None
        else None,
    )
    return ArchivedFile(file, content)
