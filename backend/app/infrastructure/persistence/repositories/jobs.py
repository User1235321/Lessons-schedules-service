from sqlalchemy import select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session, defer

from app.domain.scheduling.job import Job, JobStatus
from app.domain.scheduling.problem import ScheduleProblem
from app.domain.shared.errors import AlreadyExists, NotFound
from app.domain.shared.ids import JobId, ProjectId, UserId
from app.infrastructure.persistence.errors import violated_constraint
from app.infrastructure.persistence.mappers.jobs import (
    job_to_domain,
    job_to_row,
    job_update_values,
    problem_codec,
)
from app.infrastructure.persistence.models import ProjectRow
from app.infrastructure.persistence.models.jobs import JobProblemRow, JobRow


class SqlJobRepository:
    def __init__(self, session: Session) -> None:
        self._session = session

    def has_in_project(self, project_id: ProjectId) -> bool:
        query = select(JobRow.id).where(JobRow.project_id == project_id).exists()
        return bool(self._session.scalar(select(query)))

    def list_in_project(self, project_id: ProjectId) -> list[Job]:
        rows = self._session.scalars(
            select(JobRow)
            .where(JobRow.project_id == project_id)
            .order_by(JobRow.created_at, JobRow.id)
        )
        return [job_to_domain(row) for row in rows]

    def get_problem(self, job_id: JobId) -> ScheduleProblem | None:
        row = self._session.get(JobProblemRow, job_id)
        return problem_codec.validate_python(row.problem) if row is not None else None

    def add(self, job: Job) -> None:
        self._session.add(job_to_row(job))
        try:
            self._session.flush()
        except IntegrityError as error:
            if violated_constraint(error) in ("pk_schedule_jobs", "uq_schedule_jobs_project_id"):
                raise AlreadyExists("Задание уже существует", job_id=str(job.id)) from error
            raise

    def get(self, project_id: ProjectId, job_id: JobId) -> Job | None:
        row = self._session.scalar(
            select(JobRow).where(JobRow.id == job_id, JobRow.project_id == project_id)
        )
        return job_to_domain(row) if row else None

    def add_problem(self, job_id: JobId, problem: ScheduleProblem) -> None:
        self._session.add(
            JobProblemRow(job_id=job_id, problem=problem_codec.dump_python(problem, mode="json"))
        )

    def get_for_update(self, project_id: ProjectId, job_id: JobId) -> Job | None:
        row = self._session.scalar(
            select(JobRow)
            .where(JobRow.id == job_id, JobRow.project_id == project_id)
            .with_for_update()
        )
        return job_to_domain(row) if row else None

    def lock_running_for_result(self, project_id: ProjectId, job_id: JobId) -> bool:
        return self._session.scalar(
            select(JobRow.id)
            .where(
                JobRow.id == job_id,
                JobRow.project_id == project_id,
                JobRow.status == JobStatus.RUNNING.value,
            )
            .with_for_update(read=True, key_share=True)
        ) is not None

    def get_owned(self, job_id: JobId, owner_id: UserId) -> Job | None:
        return self._get_owned(job_id, owner_id, for_update=False)

    def get_owned_for_update(self, job_id: JobId, owner_id: UserId) -> Job | None:
        return self._get_owned(job_id, owner_id, for_update=True)

    def _get_owned(self, job_id: JobId, owner_id: UserId, *, for_update: bool) -> Job | None:
        query = (
            select(JobRow)
            .options(defer(JobRow.existing_input))
            .join(ProjectRow, JobRow.project_id == ProjectRow.id)
            .where(JobRow.id == job_id, ProjectRow.owner_id == owner_id)
        )
        if for_update:
            # NO KEY UPDATE позволяет запросить отмену, пока Worker пишет варианты
            # и удерживает KEY SHARE для внешних ключей.
            query = query.with_for_update(of=JobRow, key_share=True)
        row = self._session.scalar(query)
        return job_to_domain(row, include_input=False) if row else None

    def save(self, job: Job) -> None:
        updated = self._session.scalar(
            update(JobRow)
            .where(JobRow.id == job.id, JobRow.project_id == job.project_id)
            .values(job_update_values(job))
            .returning(JobRow.id)
        )
        if updated is None:
            raise NotFound("Задание не найдено", job_id=str(job.id))
