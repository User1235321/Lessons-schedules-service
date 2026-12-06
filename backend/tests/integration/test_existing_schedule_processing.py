import json
from dataclasses import replace
from unittest.mock import Mock
from uuid import UUID, uuid4

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import Engine

from app.bootstrap.container import Container
from app.domain.scheduling.job import EntryPinField, JobMessage, ScheduleEntryPin
from app.infrastructure.persistence.job_lock import PostgresJobExecutionLock
from app.infrastructure.persistence.mappers.jobs import job_to_domain, job_to_row
from tests.api_calls import created, new_project, sign_in


def upload(api, owner, project, rows):
    return api.post(
        f"/projects/{project}/imports",
        headers=owner,
        data={"import_mode": "SCHEDULE"},
        files={"file": ("расписание.json", json.dumps({"entries": rows}), "application/json")},
    )


def lesson(hour):
    return {
        "week": "ODD",
        "weekday": "MONDAY",
        "start_time": f"{hour:02}:00",
        "end_time": f"{hour + 1:02}:40",
        "participant_label": "Группа без справочника",
        "teachers": [{"display_name": "Исходная подпись"}],
    }


@pytest.fixture
def storage(monkeypatch, container):
    client = Mock()
    monkeypatch.setattr(container, "object_storage", lambda: client)
    return client


def test_import_ambiguous_workload_and_explicit_id(api, storage):
    owner = sign_in(api)
    project = new_project(api, owner)
    base = f"/projects/{project}"
    group = created(api, base + "/groups", owner, {"name": "П-101", "student_count": 20})
    subject = created(api, base + "/subjects", owner, {"name": "Физика"})
    common = {
        "subject_id": subject["id"],
        "group_id": group["id"],
        "lesson_type": "LECTURE",
        "occurrences_per_cycle": 1,
        "required_teacher_count": 1,
    }
    onsite = created(api, base + "/workloads", owner, {**common, "lesson_format": "ONSITE"})
    remote = created(api, base + "/workloads", owner, {**common, "lesson_format": "REMOTE"})
    original = dict(
        lesson(9), subject_name=subject["name"], participant_label=group["name"],
        lesson_type="LECTURE", teachers=[],
    )

    response = upload(api, owner, project, [original])
    assert response.status_code == 200, response.text
    result = response.json()
    conflicts = result["validation"]["conflicts"]
    assert {item["code"] for item in conflicts} == {"WORKLOAD_AMBIGUOUS", "TEACHER_COUNT"}
    conflict = next(item for item in conflicts if item["code"] == "WORKLOAD_AMBIGUOUS")
    assert set(conflict["details"]["workload_ids"]) == {onsite["id"], remote["id"]}
    path = "/schedules/" + result["schedule_ids"][0]
    (saved,) = api.get(path, headers=owner).json()["entries"]
    assert saved["workload_id"] is None
    assert api.post(path + "/validate", headers=owner).json() == result["validation"]

    linked = dict(original, workload_id=onsite["id"], lesson_format="ONSITE")
    response = upload(api, owner, project, [linked])
    assert response.status_code == 200, response.text
    result = response.json()
    assert result["errors"] == []
    path = "/schedules/" + result["schedule_ids"][0]
    (saved,) = api.get(path, headers=owner).json()["entries"]
    assert saved["workload_id"] == onsite["id"]
    edited = api.patch(
        f"{path}/entries/{saved['id']}", headers=owner, json={"lesson_format": "REMOTE"},
    )
    assert edited.status_code == 200, edited.text
    assert edited.json()["entry"]["workload_id"] == onsite["id"]
    assert not any(
        item["code"] in {"WORKLOAD_AMBIGUOUS", "WORKLOAD_ID_MISMATCH"}
        for item in edited.json()["conflicts"]
    )

    incompatible = dict(linked, lesson_type="PRACTICE")
    response = upload(api, owner, project, [incompatible])
    assert response.status_code == 200, response.text
    result = response.json()
    assert result["imported_count"] == 1
    (issue,) = result["errors"]
    assert issue["field"] == "workload_id"
    path = "/schedules/" + result["schedule_ids"][0]
    (saved,) = api.get(path, headers=owner).json()["entries"]
    assert saved["workload_id"] is None


@pytest.mark.parametrize("legacy", [False, True])
@pytest.mark.parametrize("competing", [False, True])
def test_imported_workload_link_survives_format_edit(
    api, container, storage, monkeypatch, migrated_engine, legacy, competing,
):
    state = Mock()
    state.is_cancel_requested.return_value = False
    state.get_progress.return_value = None
    monkeypatch.setattr(container, "job_state", lambda: state)
    owner = sign_in(api)
    project = new_project(api, owner)
    base = f"/projects/{project}"
    group = created(api, base + "/groups", owner, {"name": "П-101", "student_count": 20})
    subject = created(api, base + "/subjects", owner, {"name": "Физика"})
    capability = {"subject_id": subject["id"], "lesson_type": "LECTURE"}
    teacher = created(api, base + "/teachers", owner, {
        "full_name": "Преподаватель",
        "capabilities": [capability],
        "availability": [
            {"week": week, "weekday": "MONDAY", "start_time": "09:00", "end_time": "14:00"}
            for week in ("ODD", "EVEN")
        ],
    })
    room = created(api, base + "/rooms", owner, {
        "name": "101",
        "room_type": "LECTURE",
        "capacity": 30,
        "availability": [
            {"week": week, "weekday": "MONDAY", "start_time": "09:00", "end_time": "14:00"}
            for week in ("ODD", "EVEN")
        ],
    })
    common = {
        **capability,
        "group_id": group["id"],
        "occurrences_per_cycle": 1,
        "required_teacher_count": 1,
    }
    remote = created(api, base + "/workloads", owner, {**common, "lesson_format": "REMOTE"})
    original = dict(
        lesson(9), subject_name=subject["name"], participant_label=group["name"],
        lesson_type="LECTURE", lesson_format="REMOTE",
        teachers=[{"teacher_id": teacher["id"], "display_name": teacher["full_name"]}],
    )
    rows = [original]
    if competing:
        onsite = created(api, base + "/workloads", owner, {**common, "lesson_format": "ONSITE"})
        rows.append(dict(
            original, start_time="11:00", end_time="12:40",
            lesson_format="ONSITE", room_id=room["id"], room_name=room["name"],
        ))
    response = upload(api, owner, project, rows)
    assert response.status_code == 200, response.text
    result = response.json()
    assert result["errors"] == []
    assert result["validation"]["status"] == "valid"
    schedule_id = UUID(result["schedule_ids"][0])
    path = f"/schedules/{schedule_id}"
    entries = api.get(path, headers=owner).json()["entries"]
    first = entries[0]
    assert first["workload_id"] == remote["id"]
    if competing:
        assert entries[1]["workload_id"] == onsite["id"]

    if legacy:
        with container.uow() as uow:
            saved = uow.schedules.get(UUID(project), schedule_id)
            assert saved is not None
            uow.schedules.save(replace(
                saved, entries=(replace(saved.entries[0], workload_id=None), *saved.entries[1:]),
            ))
            uow.commit()
        assert api.get(path, headers=owner).json()["entries"][0]["workload_id"] is None

    edited = api.patch(
        f"{path}/entries/{first['id']}", headers=owner,
        json={"lesson_format": "ONSITE", "room_id": room["id"]},
    )
    assert edited.status_code == 200, edited.text
    assert edited.json()["entry"]["lesson_format"] == "ONSITE"
    assert edited.json()["entry"]["workload_id"] == remote["id"]
    assert edited.json()["conflicts"] == []
    persisted = api.get(path, headers=owner).json()["entries"][0]
    assert persisted["workload_id"] == remote["id"]
    assert persisted["lesson_format"] == "ONSITE"
    assert api.post(path + "/validate", headers=owner).json()["status"] == "valid"

    queued = api.post(path + "/reoptimize", headers=owner, json={"mode": "MIN_CHANGES"})
    assert queued.status_code == 202, queued.text
    job_id = UUID(queued.json()["job_id"])
    with container.uow() as uow:
        job = uow.jobs.get(UUID(project), job_id)
        assert job is not None and job.existing is not None
        assert job.existing.schedule.entries[0].workload_id == UUID(remote["id"])
        message = uow.job_outbox.get_pending_for_update()
        assert message is not None
    worker = container.process_job()
    worker.lock = PostgresJobExecutionLock(migrated_engine)
    assert worker.execute(message)
    (variant,) = api.get(f"/generation-jobs/{job_id}/schedules", headers=owner).json()
    assert variant["entries"][0]["workload_id"] == remote["id"]
    assert variant["entries"][0]["lesson_format"] == "ONSITE"
    if competing:
        assert variant["entries"][1]["workload_id"] == onsite["id"]


def test_import_and_validation_report_incomplete_subgroup_split(api, storage):
    owner = sign_in(api)
    project = new_project(api, owner)
    base = f"/projects/{project}"
    group = created(api, base + "/groups", owner, {"name": "Группа", "student_count": 20})
    created(api, base + "/subgroups", owner, {
        "name": "1", "student_count": 10, "group_id": group["id"],
    })
    data = upload(api, owner, project, [lesson(9)]).json()
    assert data["imported_count"] == 1
    assert data["validation"]["status"] == "invalid"
    (conflict,) = data["validation"]["conflicts"]
    assert conflict["code"] == "INCOMPLETE_SUBGROUP_SPLIT"
    assert conflict["details"] == {"group_id": group["id"]}
    path = "/schedules/" + data["schedule_ids"][0]
    assert len(api.get(path, headers=owner).json()["entries"]) == 1
    assert api.post(path + "/validate", headers=owner).json() == data["validation"]

    created(api, base + "/subgroups", owner, {
        "name": "2", "student_count": 10, "group_id": group["id"],
    })
    assert api.post(path + "/validate", headers=owner).json()["status"] == "valid"


def test_partial_import_returns_conflicts_and_preserves_original(api, container, storage):
    owner = sign_in(api)
    project = new_project(api, owner)
    response = upload(api, owner, project, [dict(lesson(9), weekday="SUNDAY"), {"week": "ODD"}])
    assert response.status_code == 200, response.text
    data = response.json()
    assert data["imported_count"] == 1
    assert {issue["row"] for issue in data["errors"]} == {2}
    assert data["validation"]["status"] == "invalid"
    assert [c["code"] for c in data["validation"]["conflicts"]] == ["NON_STUDY_DAY"]
    path = "/schedules/" + data["schedule_ids"][0]
    saved = api.get(path, headers=owner).json()
    assert saved["source"] == "IMPORTED" and saved["job_id"] is None
    assert saved["entries"][0]["teachers"] == [
        {"teacher_id": None, "display_name": "Исходная подпись"}
    ]
    assert api.post(path + "/validate", headers=owner).json() == data["validation"]
    assert (
        api.patch(
            path + "/entries/" + saved["entries"][0]["id"],
            headers=owner,
            json={"weekday": "MONDAY"},
        ).json()["conflicts"]
        == []
    )
    with container.uow() as uow:
        file = uow.files.get(UUID(project), UUID(data["file"]["id"]))
        assert file.schedule_id == UUID(saved["id"])
        assert storage.put.call_args.args[0] == file.object_key


@pytest.mark.parametrize(
    ("suffix", "body", "kind"),
    [
        ("auto-repair", {}, "AUTO_REPAIR"),
        ("auto-repair", {"pins": [{"fields": ["DAY", "TIME"]}]}, "AUTO_REPAIR"),
        ("reoptimize", {"mode": "FULL"}, "REOPTIMIZE_FULL"),
        ("reoptimize", {"mode": "MIN_CHANGES"}, "REOPTIMIZE_MIN_CHANGES"),
    ],
)
def test_processing_uses_queued_snapshot_and_returns_owned_result(
    api: TestClient,
    container: Container,
    storage,
    monkeypatch,
    migrated_engine: Engine,
    suffix,
    body,
    kind,
):
    state = Mock()
    state.is_cancel_requested.return_value = False
    state.get_progress.return_value = None
    monkeypatch.setattr(container, "job_state", lambda: state)
    owner = sign_in(api)
    outsider = sign_in(api, "other-schedule-user@example.org")
    project = new_project(api, owner)
    base = f"/projects/{project}"
    group = created(api, base + "/groups", owner, {
        "name": "Группа без справочника", "student_count": 12,
    })
    subject = created(api, base + "/subjects", owner, {"name": "Физика"})
    capability = {"subject_id": subject["id"], "lesson_type": "LECTURE"}
    teacher = created(api, base + "/teachers", owner, {
        "full_name": "Преподаватель",
        "capabilities": [capability],
        "availability": [
            {"week": week, "weekday": "MONDAY", "start_time": "09:00", "end_time": "14:00"}
            for week in ("ODD", "EVEN")
        ],
    })
    workload = created(api, base + "/workloads", owner, {
        **capability,
        "lesson_format": "REMOTE",
        "group_id": group["id"],
        "occurrences_per_cycle": 2,
        "required_teacher_count": 1,
    })
    first = dict(
        lesson(9),
        workload_id=workload["id"],
        subject_name=subject["name"],
        lesson_type="LECTURE",
        lesson_format="REMOTE",
        teachers=[{"teacher_id": teacher["id"], "display_name": teacher["full_name"]}],
    )
    result = upload(api, owner, project, [first, first]).json()
    path = "/schedules/" + result["schedule_ids"][0]
    initial = api.get(path, headers=owner).json()
    fixed = initial["entries"][0]["id"]
    entry_url = path + "/entries/" + fixed
    pinned_time = {"start_time": first["start_time"], "end_time": first["end_time"]}
    selective_pin = "pins" in body
    if selective_pin:
        body = {"pins": [dict(body["pins"][0], entry_id=fixed)]}
        pinned_time = {"start_time": "11:00", "end_time": "12:40"}
        patched = api.patch(entry_url, headers=owner, json=pinned_time)
        assert patched.status_code == 200, patched.text
    elif suffix == "auto-repair":
        body = {"fixed_entry_ids": [fixed]}
    assert api.post(path + "/" + suffix, json=body).status_code == 401
    assert api.post(path + "/" + suffix, json=body, headers=outsider).status_code == 404
    queued = api.post(path + "/" + suffix, json=body, headers=owner)
    assert queued.status_code == 202, queued.text
    job_id = UUID(queued.json()["job_id"])
    job_url = f"/generation-jobs/{job_id}"
    assert api.get(job_url, headers=owner).json()["job_type"] == kind
    assert api.get(job_url, headers=outsider).status_code == 404
    assert api.get(job_url + "/schedules", headers=outsider).status_code == 404
    with container.uow() as uow:
        job = uow.jobs.get(UUID(project), job_id)
        assert job is not None and job.existing is not None
        message = uow.job_outbox.get_pending_for_update()
        assert message == JobMessage(job_id, job.project_id, job.job_type)
        if selective_pin:
            assert job.existing.pins == (
                ScheduleEntryPin(UUID(fixed), (EntryPinField.DAY, EntryPinField.TIME)),
            )
        elif suffix == "auto-repair":
            old_row = job_to_row(job)
            assert old_row.existing_input is not None
            old_row.existing_input.pop("pins")
            assert job_to_domain(old_row).existing == job.existing
    edited = api.patch(
        entry_url,
        headers=owner,
        json={
            "subject_name": "После запуска",
            "start_time": first["start_time"],
            "end_time": first["end_time"],
        },
    )
    assert edited.status_code == 200, edited.text
    worker = container.process_job()
    worker.lock = PostgresJobExecutionLock(migrated_engine)
    assert worker.execute(message)
    assert worker.execute(message)
    assert api.get(job_url, headers=owner).json()["status"] == "COMPLETED"
    (variant,) = api.get(job_url + "/schedules", headers=owner).json()
    assert variant["id"] != initial["id"]
    assert variant["source"] == "GENERATED"
    assert variant["entries"][0]["subject_name"] == "Физика"
    assert all(entry["workload_id"] == workload["id"] for entry in variant["entries"])
    assert len(variant["entries"]) == 2
    assert (
        api.post("/schedules/" + variant["id"] + "/validate", headers=owner).json()["status"]
        == "valid"
    )
    if suffix == "auto-repair":
        expected = {"week": first["week"], "weekday": first["weekday"], **pinned_time}
        assert all(
            variant["entries"][0][field] == value
            for field, value in expected.items()
        )
    assert api.post(path + "/validate", headers=owner).json()["status"] == "invalid"


def test_invalid_requests_do_not_create_jobs_or_access_other_projects(api, storage, container):
    owner = sign_in(api)
    project = new_project(api, owner)
    outsider = sign_in(api, "other-import-user@example.org")
    assert upload(api, outsider, project, [lesson(9)]).status_code == 404
    storage.put.assert_not_called()
    path = "/schedules/" + upload(api, owner, project, [lesson(9)]).json()["schedule_ids"][0]
    other_path = "/schedules/" + upload(api, owner, project, [lesson(9)]).json()["schedule_ids"][0]
    entry_id = api.get(path, headers=owner).json()["entries"][0]["id"]
    other_id = api.get(other_path, headers=owner).json()["entries"][0]["id"]
    day_pin = {"entry_id": entry_id, "fields": ["DAY"]}
    for suffix, body in [
        ("auto-repair", {"fixed_entry_ids": [str(uuid4())]}),
        ("auto-repair", {}),
        ("auto-repair", {"pins": [{"entry_id": other_id, "fields": ["DAY"]}]}),
        ("auto-repair", {"pins": [day_pin, {"entry_id": entry_id, "fields": ["TIME"]}]}),
        ("auto-repair", {"pins": [day_pin], "fixed_entry_ids": [entry_id]}),
        ("auto-repair", {"pins": [dict(day_pin, fields=["DAY", "DAY"])]}),
        ("auto-repair", {"pins": [dict(day_pin, fields=[])]}),
        ("auto-repair", {"pins": [dict(day_pin, fields=["ROOM"])]}),
        ("reoptimize", {"mode": "unknown"}),
    ]:
        assert api.post(path + "/" + suffix, headers=owner, json=body).status_code == 422
    with container.uow() as uow:
        assert uow.job_outbox.get_pending_for_update() is None


@pytest.mark.parametrize("mode", ["FULL", "MIN_CHANGES"])
def test_processing_without_workloads(
    api, container, storage, monkeypatch, migrated_engine, mode
):
    state = Mock()
    state.is_cancel_requested.return_value = False
    state.get_progress.return_value = None
    monkeypatch.setattr(container, "job_state", lambda: state)
    owner = sign_in(api)
    project = new_project(api, owner)
    saved = upload(api, owner, project, [lesson(9)]).json()
    path = "/schedules/" + saved["schedule_ids"][0]
    queued = api.post(path + "/reoptimize", headers=owner, json={"mode": mode})
    assert queued.status_code == 202
    with container.uow() as uow:
        message = uow.job_outbox.get_pending_for_update()
    worker = container.process_job()
    worker.lock = PostgresJobExecutionLock(migrated_engine)
    assert worker.execute(message)
    job_url = "/generation-jobs/" + queued.json()["job_id"]
    result = api.get(job_url, headers=owner).json()
    assert result["status"] == "COMPLETED"
    variants = api.get(job_url + "/schedules", headers=owner).json()
    if mode == "FULL":
        assert not result["diagnostics"]
        (variant,) = variants
        assert variant["entries"] == []
        assert variant["source"] == "GENERATED"
    else:
        assert result["diagnostics"]
        assert variants == []
    assert api.get(path, headers=owner).json()["source"] == "IMPORTED"


def test_text_only_resources_report_overlaps(api, storage):
    owner = sign_in(api)
    project = new_project(api, owner)
    entry = dict(lesson(9), room_name="101", lesson_format="ONSITE")
    data = upload(api, owner, project, [entry, entry]).json()
    assert data["imported_count"] == 2
    assert {item["code"] for item in data["validation"]["conflicts"]} == {
        "GROUP_OVERLAP", "ROOM_OVERLAP", "TEACHER_OVERLAP",
    }


def test_import_removes_foreign_references_and_preserves_labels(api, storage):
    owner = sign_in(api)
    project = new_project(api, owner)
    outsider = sign_in(api, "foreign-resources@example.org")
    foreign = new_project(api, outsider)
    base = f"/projects/{foreign}"
    subject = created(api, base + "/subjects", outsider, {"name": "Физика"})
    group = created(api, base + "/groups", outsider, {"name": "Группа", "student_count": 12})
    capability = {"subject_id": subject["id"], "lesson_type": "LECTURE"}
    teacher = created(api, base + "/teachers", outsider, {
        "full_name": "Чужой преподаватель",
        "capabilities": [capability],
        "availability": [
            {"week": week, "weekday": "MONDAY", "start_time": "09:00", "end_time": "14:00"}
            for week in ("ODD", "EVEN")
        ],
    })
    room = created(api, base + "/rooms", outsider, {
        "name": "Чужая аудитория",
        "room_type": "LECTURE",
        "capacity": 30,
        "availability": [
            {"week": week, "weekday": "MONDAY", "start_time": "09:00", "end_time": "14:00"}
            for week in ("ODD", "EVEN")
        ],
    })
    workload = created(api, base + "/workloads", outsider, {
        **capability,
        "lesson_format": "ONSITE",
        "group_id": group["id"],
        "occurrences_per_cycle": 1,
        "required_teacher_count": 1,
    })
    original = dict(
        lesson(9),
        workload_id=workload["id"],
        lesson_format="ONSITE",
        room_id=room["id"],
        room_name="Аудитория из файла",
        teachers=[{"teacher_id": teacher["id"], "display_name": "Имя из файла"}],
    )
    response = upload(api, owner, project, [original])
    assert response.status_code == 200, response.text
    data = response.json()
    assert data["imported_count"] == 1
    saved = api.get("/schedules/" + data["schedule_ids"][0], headers=owner).json()["entries"][0]
    assert saved["workload_id"] is None
    assert saved["room_id"] is None
    assert saved["room_name"] == original["room_name"]
    assert saved["teachers"] == [{"teacher_id": None, "display_name": "Имя из файла"}]

    response = upload(api, outsider, foreign, [original])
    assert response.status_code == 200, response.text
    data = response.json()
    saved = api.get("/schedules/" + data["schedule_ids"][0], headers=outsider).json()["entries"][0]
    assert saved["workload_id"] == workload["id"]
    assert saved["room_id"] == room["id"]
    assert saved["room_name"] == room["name"]
    assert saved["teachers"] == [
        {"teacher_id": teacher["id"], "display_name": teacher["full_name"]}
    ]


def test_csv_error_preserves_valid_rows_and_original(api, storage):
    owner = sign_in(api)
    project = new_project(api, owner)
    content = (
        b"week,weekday,start_time,end_time\n"
        b"ODD,MONDAY,09:00,10:40\n"
        b"ODD,MONDAY,11:00,invalid\n"
        b'ODD,MONDAY,12:00,"unterminated\n'
    )
    response = api.post(
        f"/projects/{project}/imports",
        headers=owner,
        data={"import_mode": "SCHEDULE"},
        files={"file": ("schedule.csv", content, "text/csv")},
    )
    assert response.status_code == 200, response.text
    data = response.json()
    assert data["imported_count"] == 1
    assert {issue["row"] for issue in data["errors"]} == {3, 4}
    saved = api.get("/schedules/" + data["schedule_ids"][0], headers=owner).json()
    assert len(saved["entries"]) == 1
    assert storage.put.call_args.args[1] == content
