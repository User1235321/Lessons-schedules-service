from datetime import timedelta

from sqlalchemy import delete, func, insert, select, update
from sqlalchemy.orm import Session

from app.application.import_export.ports import ObjectKey
from app.domain.shared.ids import ProjectId
from app.infrastructure.persistence.models.files import ObjectDeletionRow, StoredFileRow

RETRY_DELAY = timedelta(seconds=5)


class SqlObjectDeletionQueue:
    def __init__(self, session: Session) -> None:
        self._session = session

    def enqueue_project_files(self, project_id: ProjectId) -> None:
        keys = select(StoredFileRow.object_key).where(StoredFileRow.project_id == project_id)
        self._session.execute(insert(ObjectDeletionRow).from_select(["object_key"], keys))

    def get_ready_for_update(self) -> ObjectKey | None:
        key = self._session.scalar(
            select(ObjectDeletionRow.object_key)
            .where(ObjectDeletionRow.ready_at <= func.now())
            .order_by(ObjectDeletionRow.ready_at, ObjectDeletionRow.object_key)
            .limit(1)
            .with_for_update(skip_locked=True)
        )
        return ObjectKey(key) if key is not None else None

    def retry_later(self, key: ObjectKey) -> None:
        self._session.execute(
            update(ObjectDeletionRow)
            .where(ObjectDeletionRow.object_key == key)
            .values(ready_at=func.clock_timestamp() + RETRY_DELAY)
        )

    def acknowledge(self, key: ObjectKey) -> None:
        self._session.execute(delete(ObjectDeletionRow).where(ObjectDeletionRow.object_key == key))
