import json
from base64 import b64encode
from copy import deepcopy
from dataclasses import replace
from urllib.parse import quote
from uuid import UUID, uuid4

import pytest

from app.api.routers import imports
from app.api.schemas import archive_graph
from app.api.schemas.archive_graph import decode_archive_document
from app.application.scheduling.validation_data import load_validation_data
from app.domain import files as file_policy
from app.domain.scheduling.job import (
    EntryPinField,
    ExistingScheduleInput,
    Job,
    JobStatus,
    JobType,
    ResultMode,
    ResultOptions,
    ScheduleEntryPin,
)
from app.domain.scheduling.schedule import CriterionScore, ScheduleSource
from app.domain.scheduling.solver import SolverDiagnostic
from tests.api_calls import created, new_project, sign_in


@pytest.fixture
def objects(container, monkeypatch):
    class MemoryObjects(dict):
        def put(self, key, data, *, content_type):
            self[key] = data

        def delete(self, key):
            self.pop(key, None)

    storage = MemoryObjects()
    monkeypatch.setattr(container, "object_storage", lambda: storage)
    return storage


def archive_document(content):
    document, graph = decode_archive_document(content)
    if graph is not None:
        for file in document["files"]:
            file["content"] = b64encode(graph.materialize(file["content"])).decode("ascii")
    return document


def upload(api, owner, project, mode, name, content, **fields):
    return api.post(
        f"/projects/{project}/imports",
        headers=owner,
        data={"import_mode": mode, **fields},
        files={"file": (name, content)},
    )


def export(api, owner, project, **body):
    result = api.post(f"/projects/{project}/exports", headers=owner, json=body)
    assert result.status_code == 201, result.text
    file = result.json()
    assert file["category"] == "EXPORT" and file["project_id"] == project
    response = api.get("/files/" + file["id"], headers=owner)
    assert response.status_code == 200
    assert response.headers["content-disposition"].endswith(quote(file["original_name"]))
    assert len(response.content) == file["size_bytes"]
    return file, response.content


@pytest.mark.parametrize("extension", ["xlsx", "ods", "csv", "json"])
def test_schedule_formats_preserve_text_and_teachers_and_check_file_ownership(
    api, objects, extension
):
    owner, other = sign_in(api), sign_in(api, "outsider@example.org")
    project = new_project(api, owner)
    entry = {
        "week": "ODD",
        "weekday": "MONDAY",
        "start_time": "09:00",
        "end_time": "10:40",
        "subject_name": "=Физика, часть 2",
        "participant_label": "Группа «Ёж»",
        "teachers": [{"display_name": "Иванов"}, {"display_name": "Петрова"}],
    }
    original = json.dumps([entry], ensure_ascii=False).encode()
    saved = upload(api, owner, project, "SCHEDULE", "русский.json", original).json()
    schedule = saved["schedule_ids"][0]
    file, content = export(
        api, owner, project, scope="SCHEDULE", file_format=extension, schedule_id=schedule
    )
    if extension == "csv":
        assert "'=Физика, часть 2" in content.decode("utf-8-sig")
    listing = f"/projects/{project}/files"
    assert api.get(listing, headers=other).status_code == 404
    assert api.get(listing, headers=owner, params={"category": "UPLOAD"}).json() == [saved["file"]]
    assert api.get(listing, headers=owner, params={"category": "EXPORT"}).json() == [file]
    path = "/files/" + file["id"]
    assert api.get(path).status_code == 401
    assert api.get(path, headers=other).status_code == 404
    assert api.delete(path, headers=other).status_code == 404
    assert api.get(path, headers=owner).content == content
    again = upload(api, owner, project, "SCHEDULE", "повтор." + extension, content).json()
    assert again["errors"] == [] and again["imported_count"] == 1
    restored = api.get("/schedules/" + again["schedule_ids"][0], headers=owner).json()["entries"][0]
    assert (
        restored["subject_name"] == entry["subject_name"]
        and restored["participant_label"] == entry["participant_label"]
    )
    assert [t["display_name"] for t in restored["teachers"]] == ["Иванов", "Петрова"]
    assert api.delete(path, headers=owner).status_code == 204
    assert api.get(path, headers=owner).status_code == 404
    assert not any(file["id"] in key for key in objects)
    assert api.get("/schedules/" + schedule, headers=owner).status_code == 200
    another = new_project(api, owner, "Другой проект")
    assert (
        api.post(
            f"/projects/{another}/exports",
            headers=owner,
            json={"scope": "SCHEDULE", "schedule_id": schedule, "file_format": extension},
        ).status_code
        == 404
    )


@pytest.mark.parametrize("include_source_ids", [False, True], ids=["no-source-ids", "source-ids"])
def test_schedule_import_persists_entry_ids_from_generator(
    api, container, objects, monkeypatch, include_source_ids
):
    owner = sign_in(api)
    project = new_project(api, owner)
    base = f"/projects/{project}"
    subject = created(api, base + "/subjects", owner, {"name": "Физика"})
    teacher = created(
        api,
        base + "/teachers",
        owner,
        {
            "full_name": "Петрова",
            "capabilities": [{"subject_id": subject["id"], "lesson_type": "LECTURE"}],
            "availability": [
                {"week": "ODD", "weekday": "MONDAY", "start_time": "09:00", "end_time": "12:00"}
            ],
        },
    )
    shared = {"teacher_id": teacher["id"], "display_name": "Имя из файла"}
    guest = {"display_name": "Приглашённый преподаватель"}
    first = {
        "week": "ODD",
        "weekday": "MONDAY",
        "start_time": "10:00",
        "end_time": "11:40",
        "subject_name": "Физика",
        "teachers": [shared],
    }
    broken = first | {"subject_name": "Ошибочная строка", "end_time": "08:00"}
    second = first | {
        "start_time": "09:00",
        "end_time": "10:40",
        "subject_name": "Химия",
        "teachers": [shared, guest],
    }
    if include_source_ids:
        first["id"] = second["id"] = str(UUID(int=99))

    file_id, first_id, second_id, schedule_id = (UUID(int=n) for n in range(1, 5))
    scheduled_ids = iter((file_id, first_id, second_id, schedule_id))

    class FixedIds:
        def new_id(self) -> UUID:
            return next(scheduled_ids)

    monkeypatch.setattr(container, "ids", FixedIds())
    response = upload(
        api, owner, project, "SCHEDULE", "schedule.json", json.dumps([first, broken, second]).encode()
    )

    assert response.status_code == 200, response.text
    imported = response.json()
    assert imported["imported_count"] == 2
    assert imported["errors"] == [
        {"row": 2, "field": "end_time", "message": "Окончание должно быть позже начала"}
    ]
    assert imported["file"]["id"] == str(file_id)
    schedule_url = f"/schedules/{imported['schedule_ids'][0]}"
    persisted = api.get(schedule_url, headers=owner)
    assert persisted.status_code == 200
    entries = {entry["subject_name"]: entry for entry in persisted.json()["entries"]}
    assert {name: entry["id"] for name, entry in entries.items()} == {
        "Физика": str(first_id),
        "Химия": str(second_id),
    }
    normalized = {"teacher_id": teacher["id"], "display_name": "Петрова"}
    assert entries["Физика"]["teachers"] == [normalized]
    assert entries["Химия"]["teachers"] == [normalized, {**guest, "teacher_id": None}]
    assert imported["schedule_ids"] == [str(schedule_id)]
    assert persisted.json()["id"] == str(schedule_id)
    assert imported["file"]["schedule_id"] == str(schedule_id)
    assert api.get(base + "/files", headers=owner, params={"category": "UPLOAD"}).json() == [
        imported["file"]
    ]

    validation = imported["validation"]
    assert validation["status"] == "invalid"
    overlaps = [conflict for conflict in validation["conflicts"] if conflict["code"] == "TEACHER_OVERLAP"]
    assert len(overlaps) == 1
    assert set(overlaps[0]["entry_ids"]) == {str(first_id), str(second_id)}
    assert api.post(schedule_url + "/validate", headers=owner).json() == validation


def test_selected_fields_partial_rows_and_update_scope(api, objects):
    owner, other = sign_in(api), sign_in(api, "other@example.org")
    project = new_project(api, owner)
    outsider = new_project(api, other)
    foreign = created(
        api, f"/projects/{outsider}/groups", other, {"name": "Чужая", "student_count": 4}
    )
    path = f"/projects/{project}/groups"
    group = created(api, path, owner, {"name": "Первая", "student_count": 12})
    content = (
        "id;Название;Размер;Лишнее\n"
        f"{group['id']};Новая;;ничего\n"
        ";Вторая;5;пропустить\n;Брак;-1;пропустить\n"
        f"{foreign['id']};Чужая правка;;пропустить\n"
        ";Вторая;5;дубликат\n;Последняя;3;после ошибки БД\n"
    ).encode()
    data = upload(
        api,
        owner,
        project,
        "RESOURCE",
        "группы.csv",
        content,
        resource="groups",
        mapping=json.dumps({"Название": "name", "Размер": "student_count"}),
    ).json()
    assert data["imported_count"] == 3, data
    assert {issue["row"] for issue in data["errors"]} == {4, 5, 6}
    groups = {x["name"]: x["student_count"] for x in api.get(path, headers=owner).json()}
    assert groups == {"Новая": 12, "Вторая": 5, "Последняя": 3}
    assert api.get("/files/" + data["file"]["id"], headers=owner).content == content
    assert api.get(f"/projects/{outsider}/groups", headers=other).json()[0]["name"] == "Чужая"


def test_project_archive_restores_new_ids_references_settings_and_scores(api, container, objects):
    owner = sign_in(api)
    source = new_project(api, owner, "Осень — физика")
    base = "/projects/" + source
    subject = created(api, base + "/subjects", owner, {"name": "Физика"})
    group = created(api, base + "/groups", owner, {"name": "Группа", "student_count": 12})
    subgroup = created(
        api,
        base + "/subgroups",
        owner,
        {"name": "Подгруппа", "student_count": 6, "group_id": group["id"]},
    )
    created(api, base + "/streams", owner, {"name": "Поток", "group_ids": [group["id"]]})
    cap = {"subject_id": subject["id"], "lesson_type": "LECTURE"}
    teacher = created(
        api,
        base + "/teachers",
        owner,
        {
            "full_name": "Петрова",
            "capabilities": [cap],
            "availability": [
                {"week": week, "weekday": "MONDAY", "start_time": "09:00", "end_time": "15:00"}
                for week in ("ODD", "EVEN")
            ],
        },
    )
    room = created(
        api,
        base + "/rooms",
        owner,
        {
            "name": "Аудитория",
            "capacity": 30,
            "room_type": "PRACTICE_SPECIALIZED",
            "availability": [
                {"week": week, "weekday": "MONDAY", "start_time": "09:00", "end_time": "15:00"}
                for week in ("ODD", "EVEN")
            ],
            "capabilities": [cap],
        },
    )
    work = created(
        api,
        base + "/workloads",
        owner,
        {
            **cap,
            "subgroup_id": subgroup["id"],
            "lesson_format": "ONSITE",
            "occurrences_per_cycle": 1,
            "required_teacher_count": 1,
        },
    )
    created(
        api,
        base + "/constraints",
        owner,
        {
            "constraint_type": "MIN_START_TIME",
            "scope": {"type": "GROUP", "id": group["id"]},
            "parameters": {"time": "09:00"},
        },
    )
    criteria = [{"criterion_type": "STUDENT_GAPS", "is_active": True, "priority": 1}]
    assert (
        api.put(
            base + "/optimization-criteria", headers=owner, json={"criteria": criteria}
        ).status_code
        == 200
    )
    entry = {
        "week": "ODD",
        "weekday": "MONDAY",
        "start_time": "10:00",
        "end_time": "11:40",
        "lesson_format": "ONSITE",
        "workload_id": work["id"],
        "room_id": room["id"],
        "subject_name": "Физика",
        "teachers": [{"teacher_id": teacher["id"], "display_name": "Петрова"}],
    }
    saved = upload(
        api, owner, source, "SCHEDULE", "занятия.json", json.dumps([entry]).encode()
    ).json()
    sid = saved["schedule_ids"][0]
    with container.uow() as uow:
        schedule = uow.schedules.get(UUID(source), UUID(sid))
        job_id = uuid4()
        uow.jobs.add(
            Job(
                id=job_id,
                project_id=UUID(source),
                job_type=JobType.GENERATE,
                status=JobStatus.COMPLETED,
                result_options=ResultOptions(ResultMode.TOP_N, 2),
                created_at=schedule.created_at,
                started_at=schedule.created_at,
                finished_at=schedule.created_at,
            )
        )
        uow.schedules.add(
            replace(
                schedule,
                job_id=job_id,
                source=ScheduleSource.GENERATED,
                id=uuid4(),
                entries=tuple(replace(e, id=uuid4()) for e in schedule.entries),
                result_index=2,
                criterion_scores=(CriterionScore("STUDENT_GAPS", 12.5),),
            )
        )
        generated_id = uuid4()
        uow.schedules.add(
            replace(
                schedule,
                job_id=job_id,
                source=ScheduleSource.GENERATED,
                id=generated_id,
                entries=tuple(replace(e, id=uuid4()) for e in schedule.entries),
                result_index=1,
                criterion_scores=(CriterionScore("STUDENT_GAPS", 5.0),),
            )
        )
        source_file = uow.files.get(UUID(source), UUID(saved["file"]["id"]))
        source_project = uow.projects.get_owned(UUID(source), source_file.user_id)
        uow.jobs.add_problem(job_id, load_validation_data(uow, source_project, for_processing=True))
        uow.commit()
    _, exported_schedule = export(
        api, owner, source, scope="SCHEDULE", file_format="xlsx", schedule_id=str(generated_id)
    )
    _, content = export(api, owner, source, scope="PROJECT", file_format="json")
    target = new_project(api, owner, "Пустой")
    dst = "/projects/" + target
    restored = upload(api, owner, target, "PROJECT", "архив.json", content).json()
    assert restored["errors"] == [], restored
    assert len(restored["schedule_ids"]) == 3 and sid not in restored["schedule_ids"]
    assert api.get(dst, headers=owner).json()["name"] == "Осень — физика"
    _, roundtrip = export(api, owner, target, scope="PROJECT", file_format="json")
    a, b = archive_document(content), archive_document(roundtrip)
    ids = {}
    for kind in (
        "subjects",
        "groups",
        "subgroups",
        "teachers",
        "rooms",
        "streams",
        "workloads",
        "constraints",
    ):
        ids[a[kind][0]["id"]] = b[kind][0]["id"]
    for doc in (a, b):
        doc["schedules"].sort(key=lambda s: s["result_index"] or 0)
    for old, new in zip(a["schedules"], b["schedules"]):
        ids[old["id"]] = new["id"]
        for old_entry, new_entry in zip(old["entries"], new["entries"]):
            ids[old_entry["id"]] = new_entry["id"]
    ids[a["jobs"][0]["job"]["id"]] = b["jobs"][0]["job"]["id"]
    ids[source] = target
    assert all(old != new for old, new in ids.items())
    original_files = a.pop("files")
    restored_files = b.pop("files")
    text = json.dumps(a, ensure_ascii=False)
    for old, new in ids.items():
        text = text.replace(old, new)
    assert json.loads(text) == b
    assert any(s["criterion_scores"] == {"STUDENT_GAPS": 12.5} for s in b["schedules"])
    generated = [s for s in b["schedules"] if s["source"] == "GENERATED"]
    assert {s["job_id"] for s in generated} == {b["jobs"][0]["job"]["id"]}
    assert len(generated) == 2
    for original in original_files:
        copied = next(f for f in restored_files if f["original_name"] == original["original_name"])
        assert copied["id"] != original["id"]
        assert copied["content"] == original["content"]
        assert copied["schedule_id"] == ids[original["schedule_id"]]
        assert copied["job_id"] == ids.get(original["job_id"])
        downloaded = api.get("/files/" + copied["id"], headers=owner)
        assert downloaded.status_code == 200
        if original["file_format"] == "xlsx":
            assert downloaded.content == exported_schedule
    with container.uow() as uow:
        assert uow.job_outbox.get_pending_for_update() is None
    refused = upload(api, owner, target, "PROJECT", "архив.json", content).json()
    assert refused["errors"] and refused["imported_count"] == 0
    assert len(api.get(dst + "/groups", headers=owner).json()) == 1
    # Ошибка возникает уже после создания групп, при записи следующего справочника.
    bad = archive_document(content)
    bad["subgroups"][0]["student_count"] = 25
    empty = new_project(api, owner, "Пустой после ошибки")
    failed = upload(api, owner, empty, "PROJECT", "ошибка.json", json.dumps(bad)).json()
    assert failed["imported_count"] == 0 and failed["errors"], failed
    assert api.get(f"/projects/{empty}/subjects", headers=owner).json() == []
    assert api.get(f"/projects/{empty}", headers=owner).json()["name"] == "Пустой после ошибки"
    assert api.get("/files/" + failed["file"]["id"], headers=owner).status_code == 200


@pytest.mark.parametrize("extension", ["xlsx", "ods", "csv", "json"])
def test_resource_mapping_across_file_formats(api, objects, extension):
    owner = sign_in(api)
    project = new_project(api, owner)
    label = "Прикладная математика"
    if extension == "json":
        content = json.dumps({"rows": [{"дисциплина": label, "лишнее": "игнор"}]}).encode()
        column = "дисциплина"
    else:
        entry = {
            "week": "ODD",
            "weekday": "MONDAY",
            "start_time": "09:00",
            "end_time": "10:40",
            "subject_name": label,
        }
        saved = upload(api, owner, project, "SCHEDULE", "занятия.json", json.dumps([entry])).json()
        _, content = export(
            api,
            owner,
            project,
            scope="SCHEDULE",
            file_format=extension,
            schedule_id=saved["schedule_ids"][0],
        )
        column = "subject_name"
    data = upload(
        api,
        owner,
        project,
        "RESOURCE",
        "данные." + extension,
        content,
        resource="subjects",
        mapping=json.dumps({column: "name"}),
    ).json()
    assert data["errors"] == [] and data["imported_count"] == 1
    assert api.get(f"/projects/{project}/subjects", headers=owner).json()[0]["name"] == label


def test_invalid_archive_is_retained_and_foreign_project_is_hidden(api, objects):
    owner, other = sign_in(api), sign_in(api, "another-owner@example.org")
    project = new_project(api, owner)
    body = {"scope": "PROJECT", "file_format": "json"}
    path = f"/projects/{project}/exports"
    assert api.post(path, headers=other, json=body).status_code == 404
    assert api.post(path, headers=owner, json=dict(body, file_format="csv")).status_code == 415
    assert (
        api.post(path, headers=owner, json=dict(body, schedule_id=str(uuid4()))).status_code == 422
    )
    _, content = export(api, owner, project, **body)
    corrupted = json.loads(content)
    corrupted["version"] = 1000
    data = upload(api, owner, project, "PROJECT", "версия.json", json.dumps(corrupted)).json()
    assert data["imported_count"] == 0 and data["errors"][0]["field"] == "version"
    assert api.get("/files/" + data["file"]["id"], headers=owner).status_code == 200
    assert upload(api, other, project, "PROJECT", "архив.json", content).status_code == 404


def test_commit_failure_preserves_file_and_does_not_leak_export(
    api, container, objects, monkeypatch
):
    from app.infrastructure.persistence.uow import SqlUnitOfWork

    owner = sign_in(api)
    project = new_project(api, owner)
    file, original = export(api, owner, project, scope="PROJECT", file_format="json")
    before = dict(objects)

    def fail_commit(self):
        raise RuntimeError("test-commit-error")

    with monkeypatch.context() as change:
        change.setattr(SqlUnitOfWork, "commit", fail_commit)
        with pytest.raises(RuntimeError, match="test-commit-error"):
            api.delete("/files/" + file["id"], headers=owner)
        with pytest.raises(RuntimeError, match="test-commit-error"):
            api.post(
                f"/projects/{project}/exports",
                headers=owner,
                json={"scope": "PROJECT", "file_format": "json"},
            )
    assert dict(objects) == before
    assert api.get("/files/" + file["id"], headers=owner).content == original
    assert api.get(f"/projects/{project}/files", headers=owner).json() == [file]


@pytest.mark.parametrize(
    ("header", "row", "column"),
    [
        ('"Название; дисциплина",Количество', "Математика,25", "Название; дисциплина"),
        ('"Название, дисциплина";Количество', "Математика;25", "Название, дисциплина"),
        ('"Название;\nдисциплина",Количество', "Математика,25", "Название;\nдисциплина"),
        ("Название, дисциплина;Количество", "Математика;25", "Название, дисциплина"),
        ("Название; дисциплина,Количество", "Математика,25", "Название; дисциплина"),
    ],
)
def test_csv_delimiter_respects_quoted_headers(api, objects, header, row, column):
    owner = sign_in(api)
    project = new_project(api, owner)
    data = upload(
        api,
        owner,
        project,
        "RESOURCE",
        "данные.csv",
        f"{header}\n{row}\n".encode(),
        resource="subjects",
        mapping=json.dumps({column: "name"}),
    ).json()
    assert data["errors"] == [] and data["imported_count"] == 1
    assert api.get(f"/projects/{project}/subjects", headers=owner).json()[0]["name"] == "Математика"


@pytest.mark.parametrize("depth", [70, 1100])
@pytest.mark.parametrize("mode", ["RESOURCE", "SCHEDULE"])
def test_deep_json_cell_is_reported_without_losing_valid_rows(api, objects, depth, mode):
    owner = sign_in(api)
    project = new_project(api, owner)
    nested = "[" * depth + "]" * depth
    if mode == "RESOURCE":
        content = (
            f"name,student_count,availability\nПервая,2,[]\nБрак,2,{nested}\n"
            "Последняя,3,[]\n"
        )
        fields = {"resource": "groups"}
        field = "availability"
    else:
        content = (
            "week,weekday,start_time,end_time,teachers\n"
            f"ODD,MONDAY,09:00,10:40,[]\nODD,TUESDAY,09:00,10:40,{nested}\n"
            "ODD,WEDNESDAY,09:00,10:40,[]\n"
        )
        fields = {}
        field = "teachers"
    data = upload(
        api, owner, project, mode, "данные.csv", content.encode(), **fields
    ).json()
    assert data["imported_count"] == 2, data
    assert [(issue["row"], issue["field"]) for issue in data["errors"]] == [(3, field)]
    assert api.get("/files/" + data["file"]["id"], headers=owner).content == content.encode()


@pytest.mark.parametrize(
    ("mode", "parser", "fields"),
    [
        ("RESOURCE", "resource_rows", {"resource": "groups"}),
        ("SCHEDULE", "parse_schedule", {}),
        ("PROJECT", "prepare_project", {}),
    ],
)
def test_upload_is_committed_before_parser_runs(
    api, container, objects, monkeypatch, mode, parser, fields
):
    from app.api.routers import imports

    owner = sign_in(api)
    project = new_project(api, owner)
    content = b"[]"
    group_path = f"/projects/{project}/groups"
    if mode != "PROJECT":
        created(api, group_path, owner, {"name": "Сохранённая", "student_count": 3})
    before = api.get(group_path, headers=owner).json()

    def fail_parse(*args):
        with container.uow() as uow:
            files = uow.files.list_in_project(UUID(project))
            assert len(files) == 1
            assert objects[files[0].object_key] == content
        raise RuntimeError("test-parser-error")

    monkeypatch.setattr(imports, parser, fail_parse)
    with pytest.raises(RuntimeError, match="test-parser-error"):
        upload(api, owner, project, mode, "данные.json", content, **fields)
    history = api.get(f"/projects/{project}/files", headers=owner).json()
    assert len(history) == 1 and history[0]["schedule_id"] is None
    assert api.get("/files/" + history[0]["id"], headers=owner).content == content
    assert api.get(group_path, headers=owner).json() == before


def test_resource_changes_rollback_after_unexpected_parser_failure(
    api, objects, monkeypatch
):
    from app.api.routers import imports

    owner = sign_in(api)
    project = new_project(api, owner)
    group_path = f"/projects/{project}/groups"
    created(api, group_path, owner, {"name": "Сохранённая", "student_count": 3})
    before = api.get(group_path, headers=owner).json()
    content = b'[{"name":"new","student_count":2}]'
    original_rows = imports.resource_rows

    def fail_after_row(*args):
        yield from original_rows(*args)
        raise RuntimeError("test-parser-error")

    monkeypatch.setattr(imports, "resource_rows", fail_after_row)
    with pytest.raises(RuntimeError, match="test-parser-error"):
        upload(api, owner, project, "RESOURCE", "данные.json", content, resource="groups")

    assert api.get(group_path, headers=owner).json() == before
    history = api.get(f"/projects/{project}/files", headers=owner).json()
    assert len(history) == 1
    assert api.get("/files/" + history[0]["id"], headers=owner).content == content


def test_schedule_mapping_is_explicit_and_rejects_duplicate_targets(api, objects):
    owner = sign_in(api)
    project = new_project(api, owner)
    content = json.dumps([{
        "Неделя": "ODD", "День": "MONDAY", "Начало": "09:00", "Конец": "10:40",
        "Название": "Верное", "subject_name": "Неверное",
    }])
    mapping = {
        "Неделя": "week", "День": "weekday", "Начало": "start_time", "Конец": "end_time",
        "Название": "subject_name",
    }
    result = upload(
        api, owner, project, "SCHEDULE", "данные.json", content, mapping=json.dumps(mapping)
    ).json()
    assert result["errors"] == [] and result["imported_count"] == 1
    schedule = api.get("/schedules/" + result["schedule_ids"][0], headers=owner).json()
    assert schedule["entries"][0]["subject_name"] == "Верное"
    mapping["subject_name"] = "subject_name"
    response = upload(
        api, owner, project, "SCHEDULE", "данные.json", content, mapping=json.dumps(mapping)
    )
    assert response.status_code == 422


def test_invalid_criterion_score_key_returns_import_error(api, objects):
    owner = sign_in(api)
    project = new_project(api, owner)
    _, content = export(api, owner, project, scope="PROJECT", file_format="json")
    document = archive_document(content)
    document["schedules"].append({
        "id": str(uuid4()), "source": "IMPORTED", "job_id": None,
        "created_at": "2026-01-01T10:00:00Z", "result_index": None,
        "criterion_scores": {"STUDENT_GAPS\x00": 1.0}, "entries": [],
    })
    target = new_project(api, owner)
    result = upload(api, owner, target, "PROJECT", "архив.json", json.dumps(document)).json()
    assert result["imported_count"] == 0
    assert result["errors"][0]["field"] == "criterion_scores"
    assert api.get("/files/" + result["file"]["id"], headers=owner).status_code == 200


def test_project_archive_rollback_removes_restored_objects_but_keeps_upload(
    api, objects, monkeypatch
):
    owner = sign_in(api)
    source = new_project(api, owner)
    for name in ("Первая", "Вторая"):
        data = upload(
            api,
            owner,
            source,
            "RESOURCE",
            name + ".json",
            json.dumps([{"name": name, "student_count": 2}]),
            resource="groups",
        ).json()
        assert data["errors"] == []
    _, content = export(api, owner, source, scope="PROJECT", file_format="json")
    target = new_project(api, owner)
    before = dict(objects)
    put = objects.put
    attempts = 0

    def fail_restore(key, data, *, content_type):
        nonlocal attempts
        attempts += 1
        if attempts == 3:
            raise RuntimeError("test-restore-file-error")
        put(key, data, content_type=content_type)

    monkeypatch.setattr(objects, "put", fail_restore)
    with pytest.raises(RuntimeError, match="test-restore-file-error"):
        upload(api, owner, target, "PROJECT", "архив.json", content)

    assert api.get(f"/projects/{target}/groups", headers=owner).json() == []
    files = api.get(f"/projects/{target}/files", headers=owner).json()
    assert len(files) == 1
    assert api.get("/files/" + files[0]["id"], headers=owner).content == content
    assert len(objects) == len(before) + 1
    assert all(objects[key] == value for key, value in before.items())


def test_legacy_project_archive_is_still_supported(api, objects):
    owner = sign_in(api)
    source = new_project(api, owner)
    _, content = export(api, owner, source, scope="PROJECT", file_format="json")
    document = archive_document(content)
    document["version"] = 1
    del document["jobs"]
    del document["files"]
    document["schedules"].append({
        "created_at": "2026-01-01T10:00:00Z",
        "result_index": None,
        "criterion_scores": None,
        "entries": [],
    })
    target = new_project(api, owner)
    result = upload(api, owner, target, "PROJECT", "архив.json", json.dumps(document)).json()
    assert result["errors"] == [] and len(result["schedule_ids"]) == 1
    schedule = api.get("/schedules/" + result["schedule_ids"][0], headers=owner).json()
    assert schedule["source"] == "IMPORTED" and schedule["job_id"] is None


def test_project_export_rejects_active_jobs(api, container, objects):
    owner = sign_in(api)
    project = new_project(api, owner)
    with container.uow() as uow:
        uow.jobs.add(
            Job(
                id=uuid4(),
                project_id=UUID(project),
                job_type=JobType.GENERATE,
                status=JobStatus.QUEUED,
                result_options=ResultOptions(),
                created_at=container.clock.now(),
            )
        )
        uow.commit()
    response = api.post(
        f"/projects/{project}/exports",
        headers=owner,
        json={"scope": "PROJECT", "file_format": "json"},
    )
    assert response.status_code == 409
    assert objects == {}


@pytest.mark.parametrize("top_n", [True, "2", 2.0, 2, 0, -1, 2_147_483_648])
def test_project_archive_requires_strict_integer_top_n(api, container, objects, top_n):
    owner = sign_in(api)
    source = new_project(api, owner)
    now = container.clock.now()
    with container.uow() as uow:
        uow.jobs.add(
            Job(
                id=uuid4(),
                project_id=UUID(source),
                job_type=JobType.GENERATE,
                status=JobStatus.FAILED,
                result_options=ResultOptions(ResultMode.TOP_N, 2),
                created_at=now,
                finished_at=now,
                error_message="Ошибка расчёта",
            )
        )
        uow.commit()
    _, content = export(api, owner, source, scope="PROJECT", file_format="json")
    document = archive_document(content)
    document["jobs"][0]["job"]["result_options"]["top_n"] = top_n
    target = new_project(api, owner)

    result = upload(api, owner, target, "PROJECT", "архив.json", json.dumps(document)).json()
    with container.uow() as uow:
        jobs = uow.jobs.list_in_project(UUID(target))
        if type(top_n) is int and top_n == 2:
            assert result["errors"] == []
            (job,) = jobs
            assert job.result_options == ResultOptions(ResultMode.TOP_N, 2)
        else:
            assert result["errors"]
            assert result["imported_count"] == 0
            assert not jobs


def _job_archive(api, container, pin_fields):
    owner = sign_in(api)
    source = new_project(api, owner)
    original = json.dumps([{
        "week": "ODD", "weekday": "MONDAY", "start_time": "09:00", "end_time": "10:40",
        "subject_name": "Алгебра",
    }]).encode()
    saved = upload(api, owner, source, "SCHEDULE", "занятия.json", original).json()
    sid = UUID(saved["schedule_ids"][0])
    orphan = uuid4()
    with container.uow() as uow:
        schedule = uow.schedules.get(UUID(source), sid)
        entry = replace(schedule.entries[0], workload_id=orphan)
        historical = replace(entry, id=uuid4(), week="EVEN")
        snapshot = replace(schedule, entries=(entry, historical))
        job = Job(
            id=uuid4(),
            project_id=UUID(source),
            job_type=JobType.AUTO_REPAIR,
            status=JobStatus.FAILED,
            result_options=ResultOptions(),
            created_at=schedule.created_at,
            finished_at=schedule.created_at,
            error_message="Ошибка расчёта",
            existing=ExistingScheduleInput(
                schedule=snapshot,
                fixed_entry_ids=(historical.id,) if pin_fields else (entry.id, historical.id),
                pins=(ScheduleEntryPin(entry.id, pin_fields),) if pin_fields else (),
            ),
            diagnostics=(SolverDiagnostic("Удалённая нагрузка", workload_ids=(orphan,)),),
        )
        uow.jobs.add(job)
        uow.commit()
    _, content = export(api, owner, source, scope="PROJECT", file_format="json")
    return owner, original, job, content


@pytest.mark.parametrize("pin_fields", [
    (), (EntryPinField.DAY,), (EntryPinField.TIME,), (EntryPinField.DAY, EntryPinField.TIME),
])
@pytest.mark.parametrize("archive_version", [2, 3])
def test_project_archive_restores_job_input_and_diagnostics_for_new_owner(
    api, container, objects, pin_fields, archive_version
):
    owner, original, source_job, content = _job_archive(api, container, pin_fields)
    recipient = sign_in(api, "recipient@example.org")
    entry_id, historical_id = (entry.id for entry in source_job.existing.schedule.entries)
    if archive_version == 2:
        content = json.dumps(archive_document(content)).encode()
    target = new_project(api, recipient)
    result = upload(api, recipient, target, "PROJECT", "архив.json", content).json()
    assert result["errors"] == []
    with container.uow() as uow:
        (job,) = uow.jobs.list_in_project(UUID(target))
        assert job.id != source_job.id
        assert job.status is JobStatus.FAILED and job.error_message == "Ошибка расчёта"
        assert job.existing.schedule.id == UUID(result["schedule_ids"][0])
        assert job.existing.schedule.project_id == UUID(target)
        entry, historical = job.existing.schedule.entries
        live = uow.schedules.get(UUID(target), job.existing.schedule.id)
        assert (entry.id,) == tuple(item.id for item in live.entries)
        assert entry.id != entry_id and historical.id != historical_id
        assert historical.id != entry.id
        if pin_fields:
            assert job.existing.pins == (ScheduleEntryPin(entry.id, pin_fields),)
            assert job.existing.fixed_entry_ids == (historical.id,)
        else:
            assert job.existing.fixed_entry_ids == (entry.id, historical.id)
            assert job.existing.pins == ()
        assert entry.workload_id is not None
        assert entry.workload_id != source_job.diagnostics[0].workload_ids[0]
        assert job.diagnostics[0].workload_ids == (entry.workload_id,)
        assert historical.workload_id == entry.workload_id
        assert uow.job_outbox.get_pending_for_update() is None
    files = api.get(f"/projects/{target}/files", headers=recipient).json()
    copied = next(file for file in files if file["original_name"] == "занятия.json")
    assert copied["schedule_id"] == result["schedule_ids"][0]
    assert api.get("/files/" + copied["id"], headers=recipient).content == original
    assert api.get("/files/" + copied["id"], headers=owner).status_code == 404


@pytest.mark.parametrize("field", ["fixed_entry_ids", "pins"])
@pytest.mark.parametrize("foreign_snapshot", [False, True])
def test_project_archive_rejects_pin_outside_snapshot(
    api, container, objects, field, foreign_snapshot
):
    owner, _, _, content = _job_archive(api, container, (EntryPinField.DAY,))
    document = archive_document(content)
    record = document["jobs"][0]
    existing = record["job"]["existing"]
    foreign_id = str(uuid4())
    if foreign_snapshot:
        other = deepcopy(record)
        other["job"]["id"] = str(uuid4())
        other_input = other["job"]["existing"]
        other_input["schedule"]["id"] = str(uuid4())
        other_input["schedule"]["entries"] = [
            dict(existing["schedule"]["entries"][0], id=foreign_id)
        ]
        other_input["fixed_entry_ids"] = []
        other_input["pins"] = []
        document["jobs"].insert(0, other)
    if field == "pins":
        existing[field] = [{"entry_id": foreign_id, "fields": ["TIME"]}]
    else:
        existing[field] = [foreign_id]
    target = new_project(api, owner)
    result = upload(api, owner, target, "PROJECT", "архив.json", json.dumps(document)).json()
    assert result["imported_count"] == 0
    assert result["schedule_ids"] == []
    assert result["errors"][0]["field"] == f"jobs.existing.{field}"
    with container.uow() as uow:
        assert not uow.jobs.list_in_project(UUID(target))
        assert not uow.schedules.list_in_project(UUID(target))


def test_archive_imported_schedule_drops_missing_live_references(api, objects):
    owner = sign_in(api)
    source = new_project(api, owner)
    original = [{
        "week": "ODD", "weekday": "MONDAY", "start_time": "09:00", "end_time": "10:40",
        "subject_name": "Алгебра", "room_name": "101",
        "teachers": [{"display_name": "Иванов"}],
    }]
    saved = upload(api, owner, source, "SCHEDULE", "занятия.json", json.dumps(original)).json()
    assert saved["errors"] == []
    _, content = export(api, owner, source, scope="PROJECT", file_format="json")
    document = archive_document(content)
    entry = document["schedules"][0]["entries"][0]
    entry["workload_id"] = str(uuid4())
    entry["room_id"] = str(uuid4())
    entry["teachers"][0]["teacher_id"] = str(uuid4())

    target = new_project(api, owner)
    result = upload(api, owner, target, "PROJECT", "архив.json", json.dumps(document)).json()
    assert result["errors"] == []
    restored = api.get("/schedules/" + result["schedule_ids"][0], headers=owner).json()
    (entry,) = restored["entries"]
    assert entry["workload_id"] is None
    assert entry["room_id"] is None and entry["room_name"] == "101"
    assert entry["teachers"] == [{"teacher_id": None, "display_name": "Иванов"}]
    assert entry["subject_name"] == "Алгебра"


def test_repeated_project_exports_share_content_and_restore_every_file(api, objects):
    owner = sign_in(api)
    project = new_project(api, owner)
    original = json.dumps([{"name": "Математика" + "а" * 100, "student_count": 2}]).encode()
    uploaded = upload(
        api, owner, project, "RESOURCE", "данные.json", original, resource="groups"
    ).json()
    assert uploaded["errors"] == []
    history = []
    for _ in range(30):
        file, content = export(api, owner, project, scope="PROJECT", file_format="json")
        history.append((file, content))
    last = history[-1][1]
    document = json.loads(last)
    assert document["version"] == 3
    nodes = list(document["objects"].values())
    assert sum(node["type"] == "state" for node in nodes) == 1
    assert sum(node["type"] == "blob" for node in nodes) == 1
    assert sum(node["type"] == "manifest" for node in nodes) == 30
    assert len(last) < 1024 * 1024
    target = new_project(api, owner)
    restored = upload(api, owner, target, "PROJECT", "архив.json", last).json()
    assert restored["errors"] == [], restored
    files = api.get(f"/projects/{target}/files", headers=owner).json()
    exports = [file for file in files if file["category"] == "EXPORT"]
    assert len(exports) == 29
    recovered = {
        api.get("/files/" + file["id"], headers=owner).content for file in exports
    }
    assert recovered == {content for _, content in history[:-1]}
    copied = next(file for file in files if file["original_name"] == "данные.json")
    assert api.get("/files/" + copied["id"], headers=owner).content == original
    _, again = export(api, owner, target, scope="PROJECT", file_format="json")
    assert len(again) < 2 * len(last)


def test_archive_object_checksum_failure_preserves_original(api, objects):
    owner = sign_in(api)
    source = new_project(api, owner)
    _, content = export(api, owner, source, scope="PROJECT", file_format="json")
    document = json.loads(content)
    document["objects"][document["root"]]["files"].append({"object_id": "missing"})
    target = new_project(api, owner)
    corrupt = json.dumps(document).encode()
    result = upload(api, owner, target, "PROJECT", "архив.json", corrupt).json()
    assert result["imported_count"] == 0 and result["errors"][0]["field"] == "file"
    assert api.get("/files/" + result["file"]["id"], headers=owner).content == corrupt


@pytest.mark.parametrize("sizes", [(13,), (13, 5)])
def test_large_project_archives_restore_original_bytes_and_links(api, objects, sizes):
    owner = sign_in(api)
    source = new_project(api, owner)
    originals = {}
    for index, size in enumerate(sizes):
        subject = f"Дисциплина {index}"
        entry = {
            "week": "ODD",
            "weekday": "MONDAY",
            "start_time": "09:00",
            "end_time": "10:40",
            "subject_name": subject,
            "participant_label": "Группа",
            "teachers": [{"display_name": "Преподаватель"}],
        }
        original = json.dumps([entry], ensure_ascii=False).encode().ljust(size * 1024**2, b" ")
        name = f"расписание-{index}.json"
        response = upload(api, owner, source, "SCHEDULE", name, original)
        assert response.status_code == 200
        saved = response.json()
        assert saved["errors"] == [] and len(saved["schedule_ids"]) == 1
        assert saved["file"]["schedule_id"] == saved["schedule_ids"][0]
        originals[name] = (saved["file"], original, subject)

    _, archive = export(api, owner, source, scope="PROJECT", file_format="json")
    assert len(archive) > 16 * 1024**2
    for iteration in range(2):
        target = new_project(api, owner, f"Восстановление {iteration}")
        response = upload(api, owner, target, "PROJECT", "архив.json", archive)
        assert response.status_code == 200
        restored = response.json()
        assert restored["errors"] == [], restored
        assert len(restored["schedule_ids"]) == len(sizes)
        assert api.get("/files/" + restored["file"]["id"], headers=owner).content == archive
        files = api.get(f"/projects/{target}/files", headers=owner).json()
        for name, (old, original, subject) in originals.items():
            copied = next(file for file in files if file["original_name"] == name)
            assert copied["id"] != old["id"]
            assert copied["schedule_id"] in restored["schedule_ids"]
            assert copied["schedule_id"] != old["schedule_id"]
            assert copied["size_bytes"] == old["size_bytes"]
            assert api.get("/files/" + copied["id"], headers=owner).content == original
            schedule = api.get("/schedules/" + copied["schedule_id"], headers=owner).json()
            assert schedule["entries"][0]["subject_name"] == subject
        if iteration == 0:
            previous_archive = archive
            _, archive = export(api, owner, target, scope="PROJECT", file_format="json")
        else:
            assert any(
                api.get("/files/" + file["id"], headers=owner).content == previous_archive
                for file in files
                if file["original_name"] == "архив.json"
            )


def test_ordinary_import_still_rejects_files_over_16_mib(api, objects):
    owner = sign_in(api)
    project = new_project(api, owner)
    response = upload(api, owner, project, "SCHEDULE", "large.json", b" " * (16 * 1024**2 + 1))
    assert response.status_code == 413
    assert response.json()["code"] == "FILE_TOO_LARGE"
    assert api.get(f"/projects/{project}/files", headers=owner).json() == []


def test_project_archive_upload_limit_is_checked_before_saving(api, objects, monkeypatch):
    monkeypatch.setattr(imports, "MAX_PROJECT_ARCHIVE_BYTES", 1024)
    owner = sign_in(api)
    project = new_project(api, owner)
    accepted = upload(api, owner, project, "PROJECT", "limit.json", b" " * 1024)
    assert accepted.status_code == 200
    assert accepted.json()["errors"]
    before = dict(objects)
    rejected = upload(api, owner, project, "PROJECT", "large.json", b" " * 1025)
    assert rejected.status_code == 413
    assert rejected.json()["code"] == "FILE_TOO_LARGE"
    assert objects == before


def test_export_over_archive_budget_creates_no_file(api, objects, monkeypatch):
    owner = sign_in(api)
    project = new_project(api, owner)
    _, content = export(api, owner, project, scope="PROJECT", file_format="json")
    before = dict(objects)
    monkeypatch.setattr(archive_graph, "MAX_PROJECT_ARCHIVE_BYTES", len(content))
    result = api.post(
        f"/projects/{project}/exports",
        headers=owner,
        json={"scope": "PROJECT", "file_format": "json"},
    )
    assert result.status_code == 422
    assert objects == before


def test_history_budget_is_shared_by_export_and_restore(api, objects, monkeypatch):
    owner = sign_in(api)
    source = new_project(api, owner)
    original = b'[{"name":"Group","student_count":2}]'
    for name in ("first.json", "second.json"):
        saved = upload(api, owner, source, "RESOURCE", name, original, resource="groups")
        assert saved.status_code == 200
    _, archive = export(api, owner, source, scope="PROJECT", file_format="json")
    monkeypatch.setattr(file_policy, "MAX_PROJECT_HISTORY_BYTES", len(original))
    before = dict(objects)
    refused = api.post(
        f"/projects/{source}/exports",
        headers=owner,
        json={"scope": "PROJECT", "file_format": "json"},
    )
    assert refused.status_code == 422
    assert objects == before
    target = new_project(api, owner, "Empty")
    response = upload(api, owner, target, "PROJECT", "archive.json", archive)
    assert response.status_code == 200
    result = response.json()
    assert result["imported_count"] == 0
    assert result["errors"][0]["field"] == "files"
    assert api.get(f"/projects/{target}/groups", headers=owner).json() == []
    assert api.get(f"/projects/{target}/files", headers=owner).json() == [result["file"]]
    assert api.get("/files/" + result["file"]["id"], headers=owner).content == archive


@pytest.mark.parametrize("extension", ["json", "csv", "xlsx", "ods"])
def test_import_preserves_unknown_and_explicitly_empty_assignments(api, objects, extension):
    owner = sign_in(api)
    project = new_project(api, owner)
    row = {
        "week": "ODD",
        "weekday": "MONDAY",
        "start_time": "09:00",
        "end_time": "10:40",
        "lesson_type": "LECTURE",
        "lesson_format": "ONSITE",
    }
    rows = [row, dict(row, weekday="TUESDAY", room_name=None, teachers=[])]
    first = upload(
        api, owner, project, "SCHEDULE", "schedule.json", json.dumps(rows).encode()
    ).json()
    sid = first["schedule_ids"][0]

    def check_validation(result):
        assert result["status"] == "invalid"
        assert sorted(c["code"] for c in result["conflicts"]) == ["ROOM_REQUIRED", "TEACHER_COUNT"]
        assert len({c["entry_ids"][0] for c in result["conflicts"]}) == 1

    check_validation(first["validation"])
    check_validation(api.post(f"/schedules/{sid}/validate", headers=owner).json())
    _, content = export(
        api, owner, project, scope="SCHEDULE", file_format=extension, schedule_id=sid
    )
    copied = upload(api, owner, project, "SCHEDULE", f"copy.{extension}", content).json()
    check_validation(copied["validation"])
    _, archive = export(api, owner, project, scope="PROJECT", file_format="json")
    restored = upload(api, owner, new_project(api, owner), "PROJECT", "copy.json", archive).json()
    assert not restored["errors"]
    for restored_id in restored["schedule_ids"]:
        check_validation(api.post(f"/schedules/{restored_id}/validate", headers=owner).json())


def test_archive_distinguishes_lost_result_from_infeasible_job(api, container, objects):
    owner = sign_in(api)
    project = new_project(api, owner)
    now = container.clock.now()
    job = Job(
        id=uuid4(),
        project_id=UUID(project),
        job_type=JobType.GENERATE,
        status=JobStatus.COMPLETED,
        result_options=ResultOptions(),
        created_at=now,
        started_at=now,
        finished_at=now,
        diagnostics=(SolverDiagnostic("Нет решения"),),
    )
    with container.uow() as uow:
        uow.jobs.add(job)
        uow.commit()
    _, content = export(api, owner, project, scope="PROJECT", file_format="json")
    target = new_project(api, owner)
    assert not upload(api, owner, target, "PROJECT", "valid.json", content).json()["errors"]
    doc = archive_document(content)
    doc["jobs"][0]["job"]["diagnostics"] = []
    bad = upload(
        api, owner, new_project(api, owner), "PROJECT", "bad.json", json.dumps(doc).encode()
    )
    assert bad.json()["errors"][0]["field"] == "jobs"
    with container.uow() as uow:
        uow.jobs.save(replace(job, diagnostics=()))
        uow.commit()
    response = api.post(
        f"/projects/{project}/exports",
        headers=owner,
        json={"scope": "PROJECT", "file_format": "json"},
    )
    assert response.status_code == 409


def test_remote_lesson_with_room_survives_import_and_can_be_corrected(api, objects):
    owner = sign_in(api)
    project = new_project(api, owner)
    row = {
        "week": "ODD",
        "weekday": "MONDAY",
        "start_time": "09:00",
        "end_time": "10:40",
        "lesson_format": "REMOTE",
        "room_name": "101",
    }
    imported = upload(
        api, owner, project, "SCHEDULE", "remote.json", json.dumps([row]).encode()
    ).json()
    assert not imported["errors"]
    assert [c["code"] for c in imported["validation"]["conflicts"]] == ["REMOTE_ROOM"]
    path = "/schedules/" + imported["schedule_ids"][0]
    assert api.post(path + "/validate", headers=owner).json() == imported["validation"]
    entry = api.get(path, headers=owner).json()["entries"][0]
    correction = api.patch(
        path + "/entries/" + entry["id"], json={"room_name": None}, headers=owner
    )
    assert correction.status_code == 200 and correction.json()["conflicts"] == []


def test_export_uses_one_snapshot_when_worker_finishes_between_reads(
    scheduling_context, objects, monkeypatch
):
    from app.api.schemas.project_archive import encode_project
    from app.domain.scheduling.schedule import Schedule
    from app.domain.shared.errors import Conflict
    from app.infrastructure.persistence.repositories.schedules import SqlScheduleRepository

    container, owner, project = scheduling_context
    monkeypatch.setattr(container, "object_storage", lambda: objects)
    now = container.clock.now()
    job = Job(
        id=uuid4(),
        project_id=project.id,
        job_type=JobType.GENERATE,
        status=JobStatus.RUNNING,
        result_options=ResultOptions(),
        created_at=now,
        started_at=now,
    )
    with container.uow() as uow:
        uow.jobs.add(job)
        uow.commit()

    read_schedules = SqlScheduleRepository.list_in_project

    def finish_after_read(repo, project_id):
        schedules = read_schedules(repo, project_id)
        with container.uow() as worker:
            worker.schedules.add(
                Schedule(
                    id=uuid4(),
                    project_id=project.id,
                    job_id=job.id,
                    source=ScheduleSource.GENERATED,
                    created_at=now,
                    result_index=1,
                    entries=(),
                    criterion_scores=(),
                )
            )
            worker.jobs.save(job.finish(JobStatus.COMPLETED, now))
            worker.commit()
        return schedules

    with monkeypatch.context() as patch:
        patch.setattr(SqlScheduleRepository, "list_in_project", finish_after_read)
        with pytest.raises(Conflict, match="активные расчёты"):
            container.export_project().execute(owner.id, project.id, encode_project)
    result = container.export_project().execute(owner.id, project.id, encode_project)
    document = archive_document(objects[result.object_key])
    assert document["jobs"][0]["job"]["status"] == "COMPLETED"
    assert document["schedules"][0]["job_id"] == str(job.id)
