from collections import defaultdict
from collections.abc import Callable, Iterable
from dataclasses import dataclass, field
from uuid import UUID

from app.application.auth.access import owned_project
from app.application.constraints.use_cases import ReplaceCriteria
from app.application.import_export.files import (
    CONTENT_TYPES,
    SaveUpload,
    Upload,
    cleanup_objects,
    lock_upload,
    store_and_commit,
)
from app.application.import_export.ports import ObjectKey, ObjectStorage
from app.application.import_export.resources import DataImportResult, ResourceChange
from app.application.import_export.schedules import ImportIssue
from app.application.projects.use_cases import SettingsChanges, UpdateProject
from app.application.shared.ports import Clock, IdGenerator
from app.application.shared.uow import UnitOfWork
from app.domain.academic.group import StudentGroup
from app.domain.academic.room import Room
from app.domain.academic.stream import Stream
from app.domain.academic.subject import Subject
from app.domain.academic.teacher import Teacher
from app.domain.academic.workload import Workload
from app.domain.files import StoredFile, StoredFileCategory, validate_archive_history
from app.domain.projects.project import Project
from app.domain.scheduling.constraints import ExtraConstraintSnapshot
from app.domain.scheduling.job import Job, JobStatus
from app.domain.scheduling.problem import OptimizationCriterionSnapshot, ScheduleProblem
from app.domain.scheduling.schedule import Schedule
from app.domain.shared.errors import Conflict, DomainError, InvalidValue
from app.domain.shared.ids import ProjectId, StoredFileId, UserId


@dataclass(frozen=True)
class ArchivedJob:
    job: Job
    problem: ScheduleProblem | None


def validate_job_results(jobs: Iterable[Job], schedules: Iterable[Schedule]) -> None:
    by_id = {job.id: job for job in jobs}
    indices = defaultdict(list)
    for schedule in schedules:
        if schedule.job_id is None:
            continue
        job = by_id.get(schedule.job_id)
        if (
            job is None
            or job.status is not JobStatus.COMPLETED
            or job.project_id != schedule.project_id
        ):
            raise InvalidValue(
                "У расписания отсутствует завершённое задание проекта", field="job_id"
            )
        indices[job.id].append(schedule.result_index)
    for job in by_id.values():
        if job.status is not JobStatus.COMPLETED:
            continue
        variants = sorted(indices[job.id])
        if not variants and not job.diagnostics:
            raise InvalidValue(
                "У завершённого задания отсутствуют результаты и диагностика", field="jobs"
            )
        if variants and job.diagnostics:
            raise InvalidValue(
                "У задания с диагностикой отсутствия решения есть варианты", field="jobs"
            )
        if len(variants) > job.result_options.limit or variants != list(
            range(1, len(variants) + 1)
        ):
            raise InvalidValue("Нарушена нумерация вариантов задания", field="result_index")


@dataclass(frozen=True)
class ArchivedFile:
    file: StoredFile
    content: bytes | Callable[[], bytes]

    def read_content(self) -> bytes:
        return self.content if isinstance(self.content, bytes) else self.content()


@dataclass
class ProjectContents:
    project: Project
    subjects: list[Subject]
    groups: list[StudentGroup]
    teachers: list[Teacher]
    rooms: list[Room]
    streams: list[Stream]
    workloads: list[Workload]
    constraints: list[ExtraConstraintSnapshot]
    criteria: list[OptimizationCriterionSnapshot]
    schedules: list[Schedule]
    jobs: list[ArchivedJob] = field(default_factory=list)
    files: Iterable[ArchivedFile] = field(default_factory=list)

    @classmethod
    def read(cls, uow: UnitOfWork, project: Project):
        key = project.id
        return cls(
            project,
            uow.subjects.list_in_project(key),
            uow.groups.list_in_project(key),
            uow.teachers.list_in_project(key),
            uow.rooms.list_in_project(key),
            uow.streams.list_in_project(key),
            uow.workloads.list_in_project(key),
            uow.constraints.list_in_project(key),
            uow.criteria.list_in_project(key),
            uow.schedules.list_in_project(key),
        )

    def read_history(self, uow: UnitOfWork, storage: ObjectStorage) -> None:
        jobs = uow.jobs.list_in_project(self.project.id)
        if any(not job.is_terminal for job in jobs):
            raise Conflict("Завершите активные расчёты перед экспортом проекта")
        try:
            validate_job_results(jobs, self.schedules)
        except InvalidValue as error:
            raise Conflict(error.message, field=error.field) from error
        self.jobs = [ArchivedJob(job, uow.jobs.get_problem(job.id)) for job in jobs]
        self.files = self._read_files(uow.files.list_in_project(self.project.id), storage)

    @staticmethod
    def _read_files(files: list[StoredFile], storage: ObjectStorage) -> Iterable[ArchivedFile]:
        validate_archive_history(file.size_bytes for file in files)
        for file in files:
            content = storage.get(ObjectKey(file.object_key))
            if content is None or len(content) != file.size_bytes:
                raise Conflict("Не удалось восстановить содержимое файла", file_id=str(file.id))
            yield ArchivedFile(file, content)

    def has_data(self) -> bool:
        return any(
            (
                self.subjects,
                self.groups,
                self.teachers,
                self.rooms,
                self.streams,
                self.workloads,
                self.constraints,
                self.criteria,
                self.schedules,
            )
        )


@dataclass(frozen=True)
class RestoreId:
    """ID уже выделен для восстановления ссылок между записями архива."""

    value: UUID

    def new_id(self) -> UUID:
        return self.value


@dataclass
class ArchivedResource:
    id: UUID
    row: int
    change: ResourceChange


@dataclass
class ProjectRestore:
    name: str
    settings: SettingsChanges
    resources: list[ArchivedResource]
    criteria: tuple[OptimizationCriterionSnapshot, ...]
    schedules: list[Schedule]
    jobs: list[ArchivedJob] = field(default_factory=list)
    files: list[ArchivedFile] = field(default_factory=list)


@dataclass
class ExportProject:
    snapshot: UnitOfWork
    uow: UnitOfWork
    storage: ObjectStorage
    ids: IdGenerator
    clock: Clock

    def execute(
        self, user: UserId, project_id: ProjectId, encode: Callable[[ProjectContents], bytes]
    ) -> StoredFile:
        with self.snapshot:
            project = owned_project(self.snapshot, project_id, user)
            contents = ProjectContents.read(self.snapshot, project)
            contents.read_history(self.snapshot, self.storage)
            content = encode(contents)

        # Повторяем проверку в новой транзакции, в которой будет записан результат.
        with self.uow:
            owned_project(self.uow, project_id, user, for_update=True)
            file_id = StoredFileId(self.ids.new_id())
            file = StoredFile(
                id=file_id,
                project_id=project_id,
                user_id=user,
                category=StoredFileCategory.EXPORT,
                original_name=f"Проект-{project_id}.json",
                file_format="json",
                object_key=f"projects/{project_id}/exports/{file_id}.json",
                size_bytes=len(content),
                created_at=self.clock.now(),
            )
            store_and_commit(self.uow, self.storage, file, content, "application/json")
            return file


@dataclass
class ImportProject:
    uow: UnitOfWork
    storage: ObjectStorage
    ids: IdGenerator
    clock: Clock

    def execute(
        self,
        user: UserId,
        project_id: ProjectId,
        upload: Upload,
        prepare: Callable[[IdGenerator, ProjectId], ProjectRestore],
    ) -> DataImportResult:
        file = SaveUpload(self.uow, self.storage, self.ids, self.clock).execute(
            user, project_id, upload
        )
        stored_keys: list[ObjectKey] = []
        try:
            with self.uow:
                project = owned_project(self.uow, project_id, user, for_update=True)
                lock_upload(self.uow, file)
                errors = []
                count = 0
                schedule_ids = []
                try:
                    if (
                        self.uow.jobs.has_in_project(project_id)
                        or ProjectContents.read(self.uow, project).has_data()
                    ):
                        raise InvalidValue(
                            "Для восстановления нужен пустой проект", field="project"
                        )
                    plan = prepare(self.ids, project_id)
                    with self.uow.nested() as tx:
                        UpdateProject(tx.nested(), self.clock).execute(
                            user, project_id, plan.name, plan.settings
                        )
                        for record in plan.resources:
                            try:
                                record.change.apply(
                                    tx, self.clock, RestoreId(record.id), user, project_id
                                )
                            except DomainError as error:
                                field = error.details.get("field")
                                location = record.change.resource + ("." + field if field else "")
                                raise InvalidValue(
                                    error.message, field=location, row=record.row
                                ) from error
                        ReplaceCriteria(tx.nested(), self.clock).execute(
                            user, project_id, plan.criteria
                        )
                        for archived in plan.jobs:
                            tx.jobs.add(archived.job)
                            if archived.problem is not None:
                                tx.jobs.add_problem(archived.job.id, archived.problem)
                        for schedule in plan.schedules:
                            tx.schedules.add(schedule)
                        self._restore_files(tx, plan.files, stored_keys)
                        tx.commit()
                    schedule_ids = [schedule.id for schedule in plan.schedules]
                    count = (
                        1
                        + len(plan.resources)
                        + len(plan.criteria)
                        + len(schedule_ids)
                        + len(plan.jobs)
                        + len(plan.files)
                    )
                except DomainError as error:
                    cleanup_objects(self.storage, stored_keys)
                    stored_keys.clear()
                    errors.append(
                        ImportIssue(
                            error.details.get("row"),
                            error.details.get("field", "project"),
                            error.message,
                        )
                    )
                self.uow.commit()
                return DataImportResult(file, count, schedule_ids, errors)
        except Exception:
            cleanup_objects(self.storage, stored_keys)
            raise

    def _restore_files(
        self, tx: UnitOfWork, files: list[ArchivedFile], stored_keys: list[ObjectKey]
    ) -> None:
        for archived in files:
            file = archived.file
            key = ObjectKey(file.object_key)
            stored_keys.append(key)
            self.storage.put(
                key, archived.read_content(), content_type=CONTENT_TYPES[file.file_format]
            )
            tx.files.add(file)
