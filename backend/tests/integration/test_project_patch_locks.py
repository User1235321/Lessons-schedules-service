import time
from collections.abc import Iterator
from concurrent.futures import Future, ThreadPoolExecutor
from dataclasses import replace
from threading import Event
from typing import Any
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient
from httpx2 import Response
from sqlalchemy import Engine, delete, event, text
from sqlalchemy.orm import Session, sessionmaker

from app.bootstrap.api import create_app
from app.bootstrap.container import build_container
from app.bootstrap.settings import Settings
from app.infrastructure.persistence.database import create_session_factory
from app.infrastructure.persistence.models import UserRow
from tests.api_calls import created, sign_in

type PatchApi = tuple[TestClient, sessionmaker[Session], dict[str, str]]


@pytest.fixture
def patch_api(migrated_engine: Engine) -> Iterator[PatchApi]:
    sessions = create_session_factory(migrated_engine)
    container = replace(build_container(Settings()), session_factory=sessions)
    email = f"project-patch-{uuid4()}@example.org"
    with TestClient(create_app(container)) as api:
        owner = sign_in(api, email)
        try:
            yield api, sessions, owner
        finally:
            with migrated_engine.begin() as connection:
                connection.execute(delete(UserRow).where(UserRow.email == email))


def wait_for_blocked_patch(sessions: sessionmaker[Session], blocker_pid: int) -> None:
    query = text(
        "SELECT EXISTS (SELECT 1 FROM pg_stat_activity "
        "WHERE :blocker_pid = ANY(pg_blocking_pids(pid)))"
    )
    deadline = time.monotonic() + 10
    with sessions() as observer:
        while time.monotonic() < deadline:
            if observer.scalar(query, {"blocker_pid": blocker_pid}):
                return
            observer.rollback()
            time.sleep(0.02)
    raise AssertionError("Второй PATCH не дождался блокировки первой транзакции")


def concurrent_patches(
    api: TestClient,
    sessions: sessionmaker[Session],
    path: str,
    owner: dict[str, str],
    first_changes: dict[str, Any],
    second_changes: dict[str, Any],
) -> tuple[Response, Response]:
    first_pid: Future[int] = Future()
    allow_commit = Event()

    def pause_first_commit(session: Session) -> None:
        if not first_pid.done():
            first_pid.set_result(session.execute(text("SELECT pg_backend_pid()")).scalar_one())
            assert allow_commit.wait(timeout=30), "Первый PATCH не получил сигнал на commit"

    # Останавливаем первый PATCH после UPDATE, пока его транзакция держит строку.
    event.listen(sessions, "before_commit", pause_first_commit)
    try:
        with ThreadPoolExecutor(max_workers=2) as workers:
            first = workers.submit(api.patch, path, json=first_changes, headers=owner)
            try:
                blocker_pid = first_pid.result(timeout=10)
                second = workers.submit(api.patch, path, json=second_changes, headers=owner)
                wait_for_blocked_patch(sessions, blocker_pid)
            finally:
                allow_commit.set()
            return first.result(timeout=10), second.result(timeout=10)
    finally:
        event.remove(sessions, "before_commit", pause_first_commit)


def test_concurrent_project_patches_preserve_both_changes(patch_api: PatchApi) -> None:
    api, sessions, owner = patch_api
    project = created(api, "/projects", owner, {"name": "Осень"})
    path = f"/projects/{project['id']}"
    rename = {"name": "Весна"}
    weekdays = {"odd_week_days": ["FRIDAY"]}

    first, second = concurrent_patches(api, sessions, path, owner, rename, weekdays)

    assert first.status_code == second.status_code == 200
    reopened = api.get(path, headers=owner)
    assert reopened.status_code == 200
    project = reopened.json()
    expected = rename | weekdays
    assert {field: project[field] for field in expected} == expected


@pytest.mark.parametrize(
    ("mode_field", "minutes_field", "active_mode", "minutes", "inactive_mode", "new_minutes"),
    [
        ("time_mode", "time_step_minutes", "STEP", 30, "HOUR_START", 45),
        ("duration_mode", "duration_minutes", "UNIFORM", 100, "INDIVIDUAL", 95),
    ],
    ids=["time-step", "duration"],
)
def test_concurrent_project_patch_validates_minutes_against_committed_mode(
    patch_api: PatchApi,
    mode_field: str,
    minutes_field: str,
    active_mode: str,
    minutes: int,
    inactive_mode: str,
    new_minutes: int,
) -> None:
    api, sessions, owner = patch_api
    project = created(
        api, "/projects", owner, {"name": "Осень", mode_field: active_mode, minutes_field: minutes}
    )
    path = f"/projects/{project['id']}"

    first, second = concurrent_patches(
        api,
        sessions,
        path,
        owner,
        {mode_field: inactive_mode, minutes_field: None},
        {minutes_field: new_minutes},
    )

    assert first.status_code == 200
    reopened = api.get(path, headers=owner)
    assert reopened.status_code == 200
    project = reopened.json()
    assert (second.status_code, project[mode_field], project[minutes_field]) == (
        422,
        inactive_mode,
        None,
    )
    assert second.json()["details"]["field"] == minutes_field
