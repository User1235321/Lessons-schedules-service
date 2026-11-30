from typing import Literal
from uuid import UUID

from pydantic import AwareDatetime, BaseModel, ConfigDict, Field, FiniteFloat, ValidationError

from app.api.schemas import academic, academic_resources
from app.api.schemas.archive_graph import ArchiveGraph, decode_archive_document
from app.api.schemas.archive_history import (
    PortableFile,
    PortableJob,
    restore_file,
    restore_job,
    validate_scores,
)
from app.api.schemas.constraints import ConstraintResponse, CriterionSchema
from app.api.schemas.jobs import ScheduleResponse
from app.api.schemas.projects import CreateProjectRequest, ProjectResponse
from app.api.schemas.resource_import import resource_change
from app.api.schemas.schedule_import import ImportedEntry
from app.api.schemas.transfer_values import check_nesting, check_storage_values
from app.application.import_export.projects import ArchivedResource, ProjectContents, ProjectRestore
from app.application.import_export.resources import OPERATIONS
from app.application.shared.ports import IdGenerator
from app.domain.files import validate_archive_history
from app.domain.scheduling.job import JobStatus
from app.domain.scheduling.schedule import CriterionScore, Schedule, ScheduleSource
from app.domain.shared.errors import InvalidValue
from app.domain.shared.ids import JobId, ProjectId, ScheduleEntryId, ScheduleId, UserId


class PortableSchedule(BaseModel):
    model_config = ConfigDict(extra="forbid")
    id: UUID | None = None
    source: ScheduleSource = ScheduleSource.IMPORTED
    job_id: UUID | None = None
    created_at: AwareDatetime
    result_index: int | None = Field(gt=0, le=2**31 - 1)
    criterion_scores: dict[str, FiniteFloat] | None
    entries: list[dict]


class Archive(BaseModel):
    model_config = ConfigDict(extra="forbid")
    version: Literal[1, 2]
    project: CreateProjectRequest
    subjects: list[dict]
    groups: list[dict]
    subgroups: list[dict]
    teachers: list[dict]
    rooms: list[dict]
    streams: list[dict]
    workloads: list[dict]
    constraints: list[dict]
    criteria: list[CriterionSchema]
    schedules: list[PortableSchedule]
    jobs: list[PortableJob] = Field(default_factory=list)
    files: list[PortableFile] = Field(default_factory=list)


def encode_project(contents: ProjectContents) -> bytes:
    project = ProjectResponse.of(contents.project).model_dump(
        mode="json", exclude={"id", "created_at", "updated_at"}
    )
    groups, subgroups = [], []
    for group in contents.groups:
        row = academic.GroupResponse.of(group).model_dump(mode="json")
        subgroups.extend(dict(s, group_id=row["id"]) for s in row.pop("subgroups"))
        groups.append(row)
    schedules = []
    for schedule in contents.schedules:
        data = ScheduleResponse.of(schedule).model_dump(mode="json", exclude={"project_id"})
        schedules.append(dict(data, created_at=schedule.created_at.isoformat()))
    document = {
        "version": 2,
        "project": project,
        "groups": groups,
        "subgroups": subgroups,
        "subjects": [
            academic.SubjectResponse.of(x).model_dump(mode="json") for x in contents.subjects
        ],
        "teachers": [
            academic.TeacherResponse.of(x).model_dump(mode="json") for x in contents.teachers
        ],
        "rooms": [
            academic_resources.RoomResponse.of(x).model_dump(mode="json") for x in contents.rooms
        ],
        "streams": [
            academic_resources.StreamResponse.of(x).model_dump(mode="json")
            for x in contents.streams
        ],
        "workloads": [
            academic_resources.WorkloadResponse.of(x).model_dump(mode="json")
            for x in contents.workloads
        ],
        "constraints": [
            ConstraintResponse.of(contents.project.id, x).model_dump(
                mode="json", exclude={"project_id"}
            )
            for x in contents.constraints
        ],
        "criteria": [CriterionSchema.of(x).model_dump(mode="json") for x in contents.criteria],
        "schedules": schedules,
        "jobs": [
            PortableJob(job=x.job, problem=x.problem).model_dump(mode="json")
            for x in contents.jobs
        ],
    }
    graph = ArchiveGraph()
    state = graph.add({"type": "state", "data": document})
    files = []
    for archived in contents.files:
        file = archived.file
        metadata = PortableFile(
            id=file.id,
            category=file.category,
            original_name=file.original_name,
            file_format=file.file_format,
            size_bytes=file.size_bytes,
            created_at=file.created_at,
            schedule_id=file.schedule_id,
            job_id=file.job_id,
            content="",
        ).model_dump(mode="json", exclude={"content"})
        object_id = graph.include(archived.read_content(), json_file=file.file_format == "json")
        files.append(dict(metadata, object_id=object_id))
    root = graph.add({"type": "manifest", "state": state, "files": files})
    return graph.serialize(root)


_REFERENCES = {
    "subject_id": "subjects",
    "group_id": "groups",
    "subgroup_id": "subgroups",
    "stream_id": "streams",
    "teacher_id": "teachers",
    "room_id": "rooms",
    "workload_id": "workloads",
}
_SCOPES = {"GROUP": "groups", "SUBGROUP": "subgroups", "STREAM": "streams", "WORKLOAD": "workloads"}


class ArchiveIds:
    def __init__(self, archive: Archive, ids: IdGenerator):
        self.ids = ids
        self.by_kind = {kind: {} for kind in (*OPERATIONS, "jobs", "schedules", "entries", "files")}
        self.historical_ids = {kind: {} for kind in self.by_kind}
        for kind in OPERATIONS:
            mapping = self.by_kind[kind]
            for index, row in enumerate(getattr(archive, kind), 1):
                try:
                    original = UUID(str(row.get("id")))
                except ValueError:
                    raise InvalidValue("Нужен UUID записи", field=f"{kind}.{index}.id") from None
                if original in mapping:
                    raise InvalidValue("Повторяющийся идентификатор", field=f"{kind}.{index}.id")
                mapping[original] = ids.new_id()
        if archive.version == 2:
            for job in archive.jobs:
                self.register("jobs", job.job.id)
            for schedule in archive.schedules:
                if not {"id", "source", "job_id"} <= schedule.model_fields_set:
                    raise InvalidValue("Не указано происхождение расписания", field="schedules")
                self.register("schedules", schedule.id)
                for entry in schedule.entries:
                    self.register("entries", entry.get("id"))
            for file in archive.files:
                self.register("files", file.id)

    def register(self, kind, value):
        try:
            original = UUID(str(value))
        except ValueError:
            raise InvalidValue("Нужен UUID записи", field=kind) from None
        if original in self.by_kind[kind]:
            raise InvalidValue("Повторяющийся идентификатор", field=kind)
        self.by_kind[kind][original] = self.ids.new_id()

    def lookup(self, kind, value, field, *, historical=False, optional=False):
        if value is None:
            return None
        try:
            original = UUID(str(value))
        except ValueError:
            raise InvalidValue("Некорректная ссылка", field=field) from None
        mapping = self.by_kind[kind]
        if original not in mapping:
            if optional:
                return None
            if not historical:
                raise InvalidValue("В архиве отсутствует связанный ресурс", field=field)
            missing = self.historical_ids[kind]
            if original not in missing:
                missing[original] = self.ids.new_id()
            return str(missing[original])
        return str(mapping[original])

    def remap(self, row, *, historical=False, optional=False):
        if isinstance(row, list):
            return [self.remap(item, historical=historical, optional=optional) for item in row]
        if not isinstance(row, dict):
            return row
        result = {}
        for key, value in row.items():
            if key in _REFERENCES:
                result[key] = self.lookup(
                    _REFERENCES[key], value, key, historical=historical, optional=optional
                )
            elif key == "group_ids" and isinstance(value, list):
                result[key] = [
                    self.lookup("groups", item, key, historical=historical) for item in value
                ]
            elif key == "scope" and isinstance(value, dict) and value.get("id") is not None:
                kind = (
                    _SCOPES.get(value.get("type")) if isinstance(value.get("type"), str) else None
                )
                if kind is None:
                    raise InvalidValue("Неизвестная область ограничения", field="scope")
                result[key] = dict(value, id=self.lookup(kind, value["id"], "scope.id"))
            else:
                result[key] = self.remap(value, historical=historical, optional=optional)
        return result


def prepare_project(
    content: bytes, ids: IdGenerator, destination: ProjectId, user: UserId
) -> ProjectRestore:
    try:
        document, graph = decode_archive_document(content)
        archive = Archive.model_validate(document)
        validate_archive_history(file.size_bytes for file in archive.files)
        if archive.version == 2 and not {"jobs", "files"} <= archive.model_fields_set:
            raise InvalidValue("В архиве отсутствует история проекта", field="file")
        if archive.version == 1 and (archive.jobs or archive.files):
            raise InvalidValue("История поддерживается архивом версии 2", field="version")
        if archive.project.model_fields_set != set(CreateProjectRequest.model_fields):
            raise InvalidValue("В архиве нужны все настройки проекта", field="project")
        check_storage_values(archive.project.model_dump())
        mapping = ArchiveIds(archive, ids)
        resources = []
        for kind in OPERATIONS:
            for number, row in enumerate(getattr(archive, kind), 1):
                check_nesting(row, kind)
                old = UUID(str(row["id"]))
                values = mapping.remap({k: v for k, v in row.items() if k != "id"})
                resources.append(
                    ArchivedResource(
                        mapping.by_kind[kind][old], number, resource_change(kind, values, None)
                    )
                )
        jobs = [restore_job(record, mapping, destination) for record in archive.jobs]
        schedules = []
        for source in archive.schedules:
            entries = []
            for row in source.entries:
                check_nesting(row, "entries")
                check_storage_values(row)
                imported = source.source is ScheduleSource.IMPORTED
                entry = ImportedEntry.model_validate(
                    mapping.remap(row, historical=not imported, optional=imported)
                ).to_entry(
                    ScheduleEntryId(UUID(mapping.lookup("entries", row["id"], "entries.id")))
                    if archive.version == 2
                    else ScheduleEntryId(ids.new_id())
                )
                entries.append(entry)
            scores = source.criterion_scores
            validate_scores(scores)
            if archive.version == 1 and (
                source.source is not ScheduleSource.IMPORTED or source.job_id is not None
            ):
                raise InvalidValue("Происхождение поддерживается архивом версии 2", field="version")
            schedules.append(
                Schedule(
                    id=ScheduleId(UUID(mapping.lookup("schedules", source.id, "schedules.id")))
                    if archive.version == 2
                    else ScheduleId(ids.new_id()),
                    project_id=destination,
                    source=source.source,
                    job_id=JobId(UUID(mapping.lookup("jobs", source.job_id, "job_id")))
                    if source.job_id is not None
                    else None,
                    created_at=source.created_at,
                    result_index=source.result_index,
                    entries=tuple(entries),
                    criterion_scores=None
                    if scores is None
                    else tuple(CriterionScore(k, v) for k, v in scores.items()),
                )
            )
        jobs_by_id = {record.job.id: record.job for record in jobs}
        variants = set()
        for schedule in schedules:
            if schedule.job_id is None:
                continue
            if jobs_by_id[schedule.job_id].status is not JobStatus.COMPLETED:
                raise InvalidValue("Расписание связано с незавершённым заданием", field="job_id")
            variant = (schedule.job_id, schedule.result_index)
            if variant in variants:
                raise InvalidValue("Повторяющийся вариант задания", field="result_index")
            variants.add(variant)
        files = [
            restore_file(record, mapping, destination, user, graph) for record in archive.files
        ]
        return ProjectRestore(
            archive.project.name,
            archive.project.settings_changes(),
            resources,
            tuple(c.to_domain() for c in archive.criteria),
            schedules,
            jobs,
            files,
        )
    except ValidationError as error:
        first = error.errors()[0]
        raise InvalidValue(first["msg"], field=".".join(map(str, first["loc"])) or "file") from None
    except RecursionError:
        raise InvalidValue("Слишком глубокая структура JSON", field="file") from None
