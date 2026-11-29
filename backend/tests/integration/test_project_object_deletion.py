import os
import subprocess
import sys
import time
from collections.abc import Iterator
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from dataclasses import dataclass, replace
from pathlib import Path
from threading import Event
from typing import Any
from uuid import UUID, uuid4

import pytest
from fastapi.testclient import TestClient
from httpx2 import Response
from minio import Minio
from sqlalchemy import Engine, delete, event, select
from sqlalchemy.orm import Session
from testcontainers.core.container import DockerContainer
from testcontainers.core.image import DockerImage
from testcontainers.core.wait_strategies import HttpWaitStrategy
from urllib3.exceptions import NewConnectionError

from app.application.import_export.ports import ObjectKey
from app.bootstrap.api import create_app
from app.bootstrap.container import Container, build_container
from app.bootstrap.settings import Settings
from app.infrastructure.object_storage import MinioObjectStorage
from app.infrastructure.persistence.database import create_session_factory
from app.infrastructure.persistence.models import (
    ObjectDeletionRow,
    ProjectRow,
    StoredFileRow,
    UserRow,
)
from tests.api_calls import created, new_project, sign_in
from tests.database import BACKEND_DIR, wait_for_lock_waiters

MINIO_USER = "deletion-test"
MINIO_PASSWORD = "deletion-test-minio-local"
SCHEDULE = b"""[{
    "week": "ODD", "weekday": "MONDAY", "start_time": "09:00", "end_time": "10:40",
    "subject_name": "Math", "participant_label": "Group"
}]"""

type FileStates = dict[ObjectKey, tuple[dict[str, Any], bytes]]


@pytest.fixture(scope="module")
def minio_endpoint(migrated_engine: Engine) -> Iterator[str]:
    with (
        DockerImage(
            path=BACKEND_DIR.parent / "infra" / "minio",
            tag=f"lessons-minio-test:{uuid4().hex}",
            docker_client_kw={"timeout": 600},
        ) as image,
        DockerContainer(str(image))
        .with_env("MINIO_ROOT_USER", MINIO_USER)
        .with_env("MINIO_ROOT_PASSWORD", MINIO_PASSWORD)
        .with_command("server /data")
        .with_exposed_ports(9000)
        .waiting_for(HttpWaitStrategy(9000, "/minio/health/ready")) as minio,
    ):
        yield f"{minio.get_container_host_ip()}:{minio.get_exposed_port(9000)}"


@dataclass
class CleanupContext:
    api: TestClient
    container: Container
    engine: Engine
    storage: MinioObjectStorage
    owner: dict[str, str]
    target: str
    archive: bytes

    def pending(self) -> set[str]:
        with self.engine.connect() as connection:
            return set(connection.scalars(select(ObjectDeletionRow.object_key)))

    def objects(self, project_id: str) -> set[str]:
        return {
            item.object_name
            for item in self.storage.client.list_objects(
                self.storage.bucket, prefix=f"projects/{project_id}/", recursive=True
            )
        }

    def assert_deleted(self, files: set[str], metadata: FileStates) -> None:
        response = self.api.get(f"/projects/{self.target}", headers=self.owner)
        assert response.status_code == 404
        with self.engine.connect() as connection:
            assert (
                connection.scalar(
                    select(StoredFileRow.id).where(StoredFileRow.project_id == UUID(self.target))
                )
                is None
            )
        for item, _ in metadata.values():
            assert self.api.get(f"/files/{item['id']}", headers=self.owner).status_code == 404
        assert not self.pending()
        assert all(self.storage.get(ObjectKey(key)) is None for key in files)


def import_file(
    api: TestClient, owner: dict[str, str], project: str, mode: str, content: bytes
) -> Response:
    return api.post(
        f"/projects/{project}/imports",
        headers=owner,
        data={"import_mode": mode},
        files={"file": ("input.json", content)},
    )


def import_schedule(api: TestClient, owner: dict[str, str], project: str) -> str:
    response = import_file(api, owner, project, "SCHEDULE", SCHEDULE)
    assert response.status_code == 200 and response.json()["errors"] == [], response.text
    return response.json()["schedule_ids"][0]


def populate(api: TestClient, owner: dict[str, str], project: str) -> bytes:
    schedule = import_schedule(api, owner, project)
    path = f"/projects/{project}/exports"
    created(api, path, owner, {"scope": "SCHEDULE", "file_format": "json", "schedule_id": schedule})
    archive = created(api, path, owner, {"scope": "PROJECT", "file_format": "json"})
    response = api.get(f"/files/{archive['id']}", headers=owner)
    assert response.status_code == 200
    return response.content


def files_of(context: CleanupContext, project: str, owner: dict[str, str]) -> FileStates:
    response = context.api.get(f"/projects/{project}/files", headers=owner)
    assert response.status_code == 200
    with context.engine.connect() as connection:
        keys = dict(
            connection.execute(
                select(StoredFileRow.id, StoredFileRow.object_key).where(
                    StoredFileRow.project_id == UUID(project)
                )
            ).all()
        )
    files = {}
    for item in response.json():
        key = ObjectKey(keys[UUID(item["id"])])
        download = context.api.get(f"/files/{item['id']}", headers=owner)
        assert download.status_code == 200
        assert context.storage.get(key) == download.content
        files[key] = (item, download.content)
    assert len(files) == len(keys)
    return files


@pytest.fixture
def cleanup_context(migrated_engine: Engine, minio_endpoint: str) -> Iterator[CleanupContext]:
    settings = Settings(
        app_env="development",
        database_url=migrated_engine.url.render_as_string(hide_password=False),
        minio_endpoint=minio_endpoint,
        minio_access_key=MINIO_USER,
        minio_secret_key=MINIO_PASSWORD,
        minio_bucket=f"test-{uuid4()}",
    )
    client = Minio(minio_endpoint, access_key=MINIO_USER, secret_key=MINIO_PASSWORD, secure=False)
    client.make_bucket(settings.minio_bucket)
    storage = MinioObjectStorage(client, settings.minio_bucket)
    container = replace(
        build_container(settings), session_factory=create_session_factory(migrated_engine)
    )
    emails = [f"project-cleanup-{uuid4()}@mail.test" for _ in range(2)]
    projects: list[str] = []
    try:
        with TestClient(create_app(container), base_url="https://testserver") as api:
            owner, other = (sign_in(api, address) for address in emails)
            target, control, foreign = (
                new_project(api, headers) for headers in (owner, owner, other)
            )
            projects = [target, control, foreign]
            archive = populate(api, owner, control)
            populate(api, other, foreign)
            context = CleanupContext(
                api, container, migrated_engine, storage, owner, target, archive
            )
            control_files, foreign_files = (
                files_of(context, project, headers)
                for project, headers in ((control, owner), (foreign, other))
            )
            assert api.delete(f"/projects/{target}", headers=other).status_code == 404
            yield context
            assert api.delete(f"/projects/{foreign}", headers=owner).status_code == 404
            assert api.delete(f"/projects/{control}", headers=other).status_code == 404
            assert files_of(context, control, owner) == control_files
            assert files_of(context, foreign, other) == foreign_files
            assert not context.pending()
    finally:
        with migrated_engine.begin() as connection:
            for project in projects:
                connection.execute(
                    delete(ObjectDeletionRow).where(
                        ObjectDeletionRow.object_key.startswith(f"projects/{project}/")
                    )
                )
            connection.execute(delete(UserRow).where(UserRow.email.in_(emails)))
        for item in client.list_objects(settings.minio_bucket, recursive=True):
            client.remove_object(settings.minio_bucket, item.object_name)
        client.remove_bucket(settings.minio_bucket)


@contextmanager
def dispatcher(
    context: CleanupContext, log: Path, *, crash_before_acknowledgement: bool = False
) -> Iterator[subprocess.Popen]:
    settings = context.container.settings
    env = os.environ | {
        "APP_ENV": "development",
        "DATABASE_URL": settings.database_url,
        "KAFKA_BOOTSTRAP_SERVERS": "127.0.0.1:1",
        "MINIO_ENDPOINT": settings.minio_endpoint,
        "MINIO_ACCESS_KEY": settings.minio_access_key,
        "MINIO_SECRET_KEY": settings.minio_secret_key,
        "MINIO_BUCKET": settings.minio_bucket,
    }
    args = ["-m", "app.bootstrap.delivery"]
    if crash_before_acknowledgement:
        command = (
            "import os\n"
            "from app.bootstrap.delivery import main\n"
            "from app.infrastructure.persistence.repositories.object_deletions "
            "import SqlObjectDeletionQueue\n"
            "SqlObjectDeletionQueue.acknowledge = lambda *args: os._exit(73)\n"
            "main()"
        )
        args = ["-c", command]
    with (
        log.open("wb") as output,
        subprocess.Popen(
            [sys.executable, *args],
            cwd=BACKEND_DIR,
            env=env,
            stdout=output,
            stderr=subprocess.STDOUT,
        ) as process,
    ):
        try:
            yield process
        finally:
            if process.poll() is None:
                process.terminate()
                try:
                    process.wait(timeout=10)
                except subprocess.TimeoutExpired:
                    process.kill()
                    process.wait()


def drain_with_dispatcher(context: CleanupContext, log: Path) -> None:
    with dispatcher(context, log) as process:
        deadline = time.monotonic() + 20
        while time.monotonic() < deadline and process.poll() is None:
            if not context.pending():
                return
            time.sleep(0.05)
        pytest.fail(log.read_text(encoding="utf-8", errors="replace"))


def delete_target(context: CleanupContext) -> None:
    response = context.api.delete(f"/projects/{context.target}", headers=context.owner)
    assert response.status_code == 204 and not response.content, response.text


def test_project_deletion_dispatches_only_registered_keys(cleanup_context, tmp_path):
    context = cleanup_context
    populate(context.api, context.owner, context.target)
    files = files_of(context, context.target, context.owner)
    assert {metadata["category"] for metadata, _ in files.values()} == {"UPLOAD", "EXPORT"}
    extra = ObjectKey(f"projects/{context.target}/uploads/unregistered")
    context.storage.put(extra, b"unregistered", content_type="application/octet-stream")

    delete_target(context)

    assert context.pending() == set(files)
    assert all(context.storage.get(key) == content for key, (_, content) in files.items())
    drain_with_dispatcher(context, tmp_path / "dispatcher.log")
    context.assert_deleted(set(files), files)
    assert context.storage.get(extra) == b"unregistered"


def test_rollback_discards_project_deletion_and_queued_keys(cleanup_context):
    context = cleanup_context
    populate(context.api, context.owner, context.target)
    files = files_of(context, context.target, context.owner)

    def fail_commit(session: Session) -> None:
        assert set(session.scalars(select(ObjectDeletionRow.object_key))) == set(files)
        assert session.get(ProjectRow, UUID(context.target)) is None
        raise RuntimeError("forced SQL rollback")

    sessions = context.container.session_factory
    event.listen(sessions, "before_commit", fail_commit)
    try:
        with pytest.raises(RuntimeError, match="forced SQL rollback"):
            context.api.delete(f"/projects/{context.target}", headers=context.owner)
    finally:
        event.remove(sessions, "before_commit", fail_commit)

    assert not context.pending()
    assert not context.container.delete_pending_object().execute()
    assert context.api.get(f"/projects/{context.target}", headers=context.owner).status_code == 200
    assert files_of(context, context.target, context.owner) == files


def test_dispatcher_resumes_batch_after_minio_outage(cleanup_context, monkeypatch, tmp_path):
    context = cleanup_context
    populate(context.api, context.owner, context.target)
    files = files_of(context, context.target, context.owner)
    delete_target(context)
    handler = context.container.delete_pending_object()
    assert handler.execute()
    pending = context.pending()
    assert len(pending) == len(files) - 1
    assert all(context.storage.get(key) is None for key in set(files) - pending)
    assert isinstance(handler.storage, MinioObjectStorage)

    def offline(*args) -> None:
        raise NewConnectionError(None, "forced MinIO outage")

    with monkeypatch.context() as fault:
        fault.setattr(handler.storage.client, "remove_object", offline)
        assert handler.execute()
    assert context.pending() == pending
    assert all(context.storage.get(key) == files[key][1] for key in pending)

    drain_with_dispatcher(context, tmp_path / "restarted.log")
    context.assert_deleted(set(files), files)


def test_dispatcher_retries_missing_object_after_process_crash(cleanup_context, tmp_path):
    context = cleanup_context
    populate(context.api, context.owner, context.target)
    files = files_of(context, context.target, context.owner)
    delete_target(context)

    log = tmp_path / "crashed.log"
    with dispatcher(context, log, crash_before_acknowledgement=True) as process:
        assert process.wait(timeout=20) == 73, log.read_text(encoding="utf-8", errors="replace")
    assert context.pending() == set(files)
    assert sum(context.storage.get(key) is None for key in files) == 1

    drain_with_dispatcher(context, tmp_path / "restarted.log")
    context.assert_deleted(set(files), files)


@pytest.mark.parametrize("operation", ["schedule-export", "project-export", "restore-history"])
def test_project_deletion_waits_for_file_creation(cleanup_context, operation, monkeypatch):
    context = cleanup_context
    api, owner, target = context.api, context.owner, context.target
    schedule = import_schedule(api, owner, target) if operation == "schedule-export" else None
    stored = Event()
    resume = Event()
    original_put = MinioObjectStorage.put
    new_keys = []

    def pause_after_put(self, key, content, *, content_type):
        original_put(self, key, content, content_type=content_type)
        if key.startswith(f"projects/{target}/exports/") and not stored.is_set():
            new_keys.append(key)
            stored.set()
            assert resume.wait(timeout=20)

    def create_file():
        if operation == "restore-history":
            return import_file(api, owner, target, "PROJECT", context.archive)
        request = (
            {"scope": "SCHEDULE", "schedule_id": schedule} if schedule else {"scope": "PROJECT"}
        )
        return api.post(
            f"/projects/{target}/exports", headers=owner, json={"file_format": "json", **request}
        )

    monkeypatch.setattr(MinioObjectStorage, "put", pause_after_put)
    with ThreadPoolExecutor(max_workers=2) as pool:
        writer = pool.submit(create_file)
        try:
            assert stored.wait(timeout=10)
            deletion = pool.submit(api.delete, f"/projects/{target}", headers=owner)
            wait_for_lock_waiters(context.engine, count=1)
            assert not context.pending()
        finally:
            resume.set()
        written = writer.result(timeout=10)
        assert written.status_code == (200 if operation == "restore-history" else 201), written.text
        if operation == "restore-history":
            assert not written.json()["errors"]
        assert deletion.result(timeout=10).status_code == 204

    objects = context.objects(target)
    assert context.pending() == objects and new_keys[0] in objects
    handler = context.container.delete_pending_object()
    for _ in objects:
        assert handler.execute()
    context.assert_deleted(objects, {})


def test_project_export_does_not_write_after_deletion_starts(cleanup_context, tmp_path):
    context = cleanup_context
    populate(context.api, context.owner, context.target)
    files = files_of(context, context.target, context.owner)
    deleting = Event()
    commit = Event()

    def pause_before_commit(session: Session) -> None:
        if not deleting.is_set():
            deleting.set()
            assert commit.wait(timeout=20)

    sessions = context.container.session_factory
    event.listen(sessions, "before_commit", pause_before_commit)
    try:
        with ThreadPoolExecutor(max_workers=2) as pool:
            deletion = pool.submit(delete_target, context)
            try:
                assert deleting.wait(timeout=10)
                export = pool.submit(
                    context.api.post,
                    f"/projects/{context.target}/exports",
                    headers=context.owner,
                    json={"scope": "PROJECT", "file_format": "json"},
                )
                wait_for_lock_waiters(context.engine, count=1)
                assert not context.pending()
                assert not context.container.delete_pending_object().execute()
            finally:
                commit.set()
            deletion.result(timeout=10)
            assert export.result(timeout=10).status_code == 404
    finally:
        event.remove(sessions, "before_commit", pause_before_commit)

    assert context.pending() == context.objects(context.target) == set(files)
    drain_with_dispatcher(context, tmp_path / "dispatcher.log")
    context.assert_deleted(set(files), files)
