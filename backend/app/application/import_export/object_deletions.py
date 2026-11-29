import logging
from dataclasses import dataclass

from app.application.import_export.ports import ObjectStorage, ObjectStorageError
from app.application.shared.uow import UnitOfWork

logger = logging.getLogger(__name__)


@dataclass
class DeletePendingObject:
    uow: UnitOfWork
    storage: ObjectStorage

    def execute(self) -> bool:
        with self.uow:
            queue = self.uow.object_deletions
            key = queue.get_ready_for_update()
            if key is None:
                return False
            try:
                self.storage.delete(key)
            except ObjectStorageError:
                logger.warning(
                    "Удаление объекта будет повторено: %s",
                    key,
                    extra={"event": "object_deletion.retry"},
                )
                queue.retry_later(key)
            else:
                queue.acknowledge(key)
            self.uow.commit()
        return True
