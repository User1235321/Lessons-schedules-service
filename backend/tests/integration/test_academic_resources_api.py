from uuid import uuid4

import pytest
from fastapi.testclient import TestClient

from tests.api_calls import assert_schema_error, created, new_project, sign_in

MAX_INTEGER = 2**31 - 1


def path(project_id: str, resource: str) -> str:
    return f"/projects/{project_id}/{resource}"


def subject(api: TestClient, user: dict[str, str], project_id: str) -> dict:
    return created(api, path(project_id, "subjects"), user, {"name": "Физика"})


def group(api: TestClient, user: dict[str, str], project_id: str, name: str) -> dict:
    return created(
        api,
        path(project_id, "groups"),
        user,
        {"name": name, "student_count": 20},
    )


def room_payload(subject_id: str | None = None) -> dict:
    return {
        "name": "Аудитория 1",
        "capacity": 60,
        "room_type": "PRACTICE_SPECIALIZED" if subject_id else "LECTURE",
        "availability": [
            {"week": "ODD", "weekday": "MONDAY", "start_time": "09:00", "end_time": "12:00"}
        ],
        "capabilities": (
            [{"subject_id": subject_id, "lesson_type": "PRACTICE"}] if subject_id else []
        ),
    }


def workload_payload(subject_id: str, target_key: str, target_id: str) -> dict:
    return {
        "subject_id": subject_id,
        "lesson_type": "LECTURE",
        "lesson_format": "ONSITE",
        "occurrences_per_cycle": 2,
        "duration_minutes": None,
        "required_teacher_count": 1,
        target_key: target_id,
    }


def test_rooms_lifecycle_and_capabilities(api: TestClient) -> None:
    user = sign_in(api)
    project_id = new_project(api, user)
    physics = subject(api, user, project_id)
    endpoint = path(project_id, "rooms")
    room = created(api, endpoint, user, room_payload(physics["id"]))

    assert room["room_type"] == "PRACTICE_SPECIALIZED"
    assert len(room["capabilities"]) == 1
    assert room["availability"][0]["weekday"] == "MONDAY"
    assert api.get(endpoint, headers=user).json() == [room]
    assert api.get(f"{endpoint}/{room['id']}", headers=user).json() == room

    updated = api.patch(
        f"{endpoint}/{room['id']}",
        json={"room_type": "LABORATORY", "capacity": 30},
        headers=user,
    )
    assert updated.status_code == 200
    assert updated.json()["capacity"] == 30
    assert updated.json()["capabilities"] == room["capabilities"]

    cleared = api.patch(
        f"{endpoint}/{room['id']}",
        json={"room_type": "LECTURE", "capabilities": []},
        headers=user,
    )
    assert cleared.status_code == 200
    assert cleared.json()["capabilities"] == []
    assert api.delete(f"{endpoint}/{room['id']}", headers=user).status_code == 204
    assert api.get(f"{endpoint}/{room['id']}", headers=user).status_code == 404


def test_room_patch_rejects_null_capacity_and_preserves_omitted_capacity(api: TestClient) -> None:
    user = sign_in(api)
    project_id = new_project(api, user)
    endpoint = path(project_id, "rooms")
    room = created(api, endpoint, user, room_payload())
    url = f"{endpoint}/{room['id']}"

    updated = api.patch(url, json={"name": "Аудитория 2"}, headers=user)
    assert updated.status_code == 200
    expected = room | {"name": "Аудитория 2"}
    assert updated.json() == expected
    assert api.get(url, headers=user).json() == expected

    for changes in ({"capacity": None}, {"capacity": None, "name": "Аудитория 3"}):
        rejected = api.patch(url, json=changes, headers=user)
        assert_schema_error(rejected, "capacity", "Value error, Поле не может быть null")
        assert api.get(url, headers=user).json() == expected


def test_rooms_reject_invalid_values_and_duplicate_names(api: TestClient) -> None:
    user = sign_in(api)
    project_id = new_project(api, user)
    endpoint = path(project_id, "rooms")
    created(api, endpoint, user, room_payload())

    duplicate = api.post(endpoint, json={**room_payload(), "name": "аУдИтОрИя 1"}, headers=user)
    invalid_interval = api.post(
        endpoint,
        json={
            **room_payload(),
            "availability": [
                {
                    "week": "EVEN",
                    "weekday": "MONDAY",
                    "start_time": "12:00",
                    "end_time": "09:00",
                }
            ],
        },
        headers=user,
    )
    invalid_capabilities = api.post(
        endpoint,
        json={
            **room_payload(),
            "capabilities": [{"subject_id": str(uuid4()), "lesson_type": "LECTURE"}],
        },
        headers=user,
    )
    unknown_property = api.post(
        endpoint, json={**room_payload(), "unexpected": True}, headers=user
    )

    assert duplicate.status_code == 409
    assert duplicate.json()["code"] == "ROOM_NAME_TAKEN"
    assert invalid_interval.status_code == 422
    assert invalid_interval.json()["details"]["field"] == "availability.0.end_time"
    assert invalid_capabilities.status_code == 422
    assert invalid_capabilities.json()["details"]["field"] == "capabilities.0.subject_id"
    assert unknown_property.status_code == 422
    assert unknown_property.json()["details"]["fields"][0]["field"] == "unexpected"


def test_streams_lifecycle_and_group_membership(api: TestClient) -> None:
    user = sign_in(api)
    project_id = new_project(api, user)
    first = group(api, user, project_id, "301")
    second = group(api, user, project_id, "302")
    endpoint = path(project_id, "streams")
    stream = created(
        api, endpoint, user, {"name": "Поток 1", "group_ids": [first["id"]]}
    )
    assert stream["group_ids"] == [first["id"]]
    assert api.get(endpoint, headers=user).json() == [stream]

    updated = api.patch(
        f"{endpoint}/{stream['id']}",
        json={"group_ids": [second["id"], first["id"], first["id"]]},
        headers=user,
    )
    assert updated.status_code == 200
    assert set(updated.json()["group_ids"]) == {first["id"], second["id"]}
    assert len(updated.json()["group_ids"]) == 2

    unknown = api.patch(
        f"{endpoint}/{stream['id']}",
        json={"group_ids": [str(uuid4())]},
        headers=user,
    )
    empty = api.patch(
        f"{endpoint}/{stream['id']}", json={"group_ids": []}, headers=user
    )
    assert unknown.status_code == 422
    assert unknown.json()["details"]["field"] == "group_ids.0"
    assert empty.status_code == 422
    assert empty.json()["details"]["field"] == "group_ids"

    assert api.delete(f"{endpoint}/{stream['id']}", headers=user).status_code == 204
    assert api.get(f"{endpoint}/{stream['id']}", headers=user).status_code == 404


def test_workloads_support_all_targets_formats_and_duration(api: TestClient) -> None:
    user = sign_in(api)
    project_id = new_project(api, user)
    physics = subject(api, user, project_id)
    students = group(api, user, project_id, "301")
    subgroup = created(
        api,
        path(project_id, "subgroups"),
        user,
        {"group_id": students["id"], "name": "301-1", "student_count": 10},
    )
    stream = created(
        api,
        path(project_id, "streams"),
        user,
        {"name": "Поток", "group_ids": [students["id"]]},
    )
    endpoint = path(project_id, "workloads")
    first = created(
        api, endpoint, user, workload_payload(physics["id"], "group_id", students["id"])
    )
    second = created(
        api, endpoint, user, workload_payload(physics["id"], "subgroup_id", subgroup["id"])
    )
    third = created(
        api,
        endpoint,
        user,
        {
            **workload_payload(physics["id"], "stream_id", stream["id"]),
            "lesson_type": "LAB",
            "lesson_format": "REMOTE",
            "required_teacher_count": 3,
            "duration_minutes": 85,
        },
    )

    assert len(api.get(endpoint, headers=user).json()) == 3
    assert first["group_id"] == students["id"]
    assert second["subgroup_id"] == subgroup["id"]
    assert third["stream_id"] == stream["id"]
    assert third["lesson_format"] == "REMOTE"
    assert third["required_teacher_count"] == 3
    assert third["duration_minutes"] == 85

    updated = api.patch(
        f"{endpoint}/{first['id']}",
        json={"subgroup_id": subgroup["id"], "duration_minutes": 90},
        headers=user,
    )
    assert updated.status_code == 200
    assert updated.json()["group_id"] is None
    assert updated.json()["subgroup_id"] == subgroup["id"]
    assert updated.json()["duration_minutes"] == 90

    omitted = api.patch(
        f"{endpoint}/{first['id']}", json={"lesson_format": "REMOTE"}, headers=user
    )
    assert omitted.status_code == 200
    assert api.get(f"{endpoint}/{first['id']}", headers=user).json()["duration_minutes"] == 90

    cleared = api.patch(
        f"{endpoint}/{first['id']}", json={"duration_minutes": None}, headers=user
    )
    assert cleared.status_code == 200
    assert cleared.json()["duration_minutes"] is None
    assert api.get(f"{endpoint}/{first['id']}", headers=user).json() == cleared.json()
    assert api.delete(f"{endpoint}/{third['id']}", headers=user).status_code == 204


def test_group_patch_keeps_workload_reference_to_nested_subgroup(api: TestClient) -> None:
    user = sign_in(api)
    project_id = new_project(api, user)
    physics = subject(api, user, project_id)
    students = created(
        api,
        path(project_id, "groups"),
        user,
        {
            "name": "301",
            "student_count": 20,
            "subgroups": [{"name": "301-1", "student_count": 10}],
        },
    )
    subgroup = students["subgroups"][0]
    workloads = path(project_id, "workloads")
    workload = created(
        api, workloads, user, workload_payload(physics["id"], "subgroup_id", subgroup["id"])
    )
    group_url = f"{path(project_id, 'groups')}/{students['id']}"

    rejected = api.patch(group_url, json={"name": "302", "subgroups": []}, headers=user)

    assert_schema_error(rejected, "subgroups", "Extra inputs are not permitted")
    assert api.get(group_url, headers=user).json() == students
    updated = api.patch(group_url, json={"name": "302"}, headers=user)
    assert updated.status_code == 200
    assert updated.json() == students | {"name": "302"}
    assert api.get(f"{workloads}/{workload['id']}", headers=user).json() == workload


@pytest.mark.parametrize(
    ("resource", "field"),
    [
        ("rooms", "capacity"),
        ("workloads", "occurrences_per_cycle"),
        ("workloads", "duration_minutes"),
        ("workloads", "required_teacher_count"),
    ],
)
def test_academic_resources_respect_integer_bounds(
    api: TestClient, resource: str, field: str
) -> None:
    user = sign_in(api)
    project_id = new_project(api, user)
    endpoint = path(project_id, resource)
    if resource == "rooms":
        body = room_payload()
        other_values = {"name": "Аудитория 2"}
        patch_values = {"name": "Аудитория 3"}
    else:
        physics = subject(api, user, project_id)
        students = group(api, user, project_id, "301")
        body = workload_payload(physics["id"], "group_id", students["id"]) | {"lesson_type": "LAB"}
        other_values = {}
        patch_values = {"lesson_format": "REMOTE"}

    smallest = created(api, endpoint, user, body | {field: 1})
    largest = created(api, endpoint, user, body | other_values | {field: MAX_INTEGER})
    url = f"{endpoint}/{smallest['id']}"
    assert smallest[field] == 1
    assert largest[field] == MAX_INTEGER
    assert api.get(url, headers=user).json() == smallest
    assert api.get(f"{endpoint}/{largest['id']}", headers=user).json() == largest

    for value in (MAX_INTEGER, 1):
        updated = api.patch(url, json={field: value}, headers=user)
        assert updated.status_code == 200
        assert updated.json()[field] == value
        assert api.get(url, headers=user).json() == updated.json()

    for value, reason in (
        (-1, "Input should be greater than or equal to 1"),
        (0, "Input should be greater than or equal to 1"),
        (MAX_INTEGER + 1, "Input should be less than or equal to 2147483647"),
        (True, "Input should be a valid integer"),
        (False, "Input should be a valid integer"),
        ("2", "Input should be a valid integer"),
        (1.5, "Input should be a valid integer"),
        (2.0, "Input should be a valid integer"),
    ):
        rejected_post = api.post(endpoint, json=body | patch_values | {field: value}, headers=user)
        rejected_patch = api.patch(url, json=patch_values | {field: value}, headers=user)
        for response in (rejected_post, rejected_patch):
            assert response.status_code == 422
            assert response.json()["details"]["fields"] == [{"field": field, "reason": reason}]
        assert api.get(url, headers=user).json() == updated.json()
    assert len(api.get(endpoint, headers=user).json()) == 2


@pytest.mark.parametrize("lesson_type", ["LECTURE", "PRACTICE"])
def test_only_lab_can_require_multiple_teachers(api: TestClient, lesson_type: str) -> None:
    user = sign_in(api)
    project_id = new_project(api, user)
    physics = subject(api, user, project_id)
    students = group(api, user, project_id, "301")
    endpoint = path(project_id, "workloads")
    body = workload_payload(physics["id"], "group_id", students["id"]) | {"lesson_type": lesson_type}
    single = created(api, endpoint, user, body)
    url = f"{endpoint}/{single['id']}"
    assert api.get(url, headers=user).json()["required_teacher_count"] == 1

    for response in (
        api.post(endpoint, json=body | {"required_teacher_count": 2}, headers=user),
        api.patch(url, json={"required_teacher_count": 2}, headers=user),
    ):
        assert response.status_code == 422
        assert response.json()["details"] == {"field": "required_teacher_count"}
        assert response.json()["message"] == "На лекции и практике ровно один преподаватель"
    assert api.get(url, headers=user).json() == single

    lab = created(api, endpoint, user, body | {"lesson_type": "LAB", "required_teacher_count": 2})
    lab_url = f"{endpoint}/{lab['id']}"
    rejected = api.patch(lab_url, json={"lesson_type": lesson_type}, headers=user)
    assert rejected.status_code == 422
    assert rejected.json()["details"] == {"field": "required_teacher_count"}
    assert api.get(lab_url, headers=user).json() == lab

    changed = api.patch(
        lab_url, json={"lesson_type": lesson_type, "required_teacher_count": 1}, headers=user
    )
    assert changed.status_code == 200
    assert api.get(lab_url, headers=user).json() == lab | {
        "lesson_type": lesson_type,
        "required_teacher_count": 1,
    }


def test_workloads_reject_invalid_targets_and_references(api: TestClient) -> None:
    user = sign_in(api)
    project_id = new_project(api, user)
    physics = subject(api, user, project_id)
    students = group(api, user, project_id, "301")
    endpoint = path(project_id, "workloads")
    body = workload_payload(physics["id"], "group_id", students["id"])

    conflicting = api.post(
        endpoint, json={**body, "stream_id": str(uuid4())}, headers=user
    )
    unknown_subject = api.post(
        endpoint, json={**body, "subject_id": str(uuid4())}, headers=user
    )
    unknown_target = api.post(
        endpoint, json={**body, "group_id": str(uuid4())}, headers=user
    )
    assert conflicting.status_code == 422
    assert unknown_subject.json()["details"]["field"] == "subject_id"
    assert unknown_target.json()["details"]["field"] == "group_id"


def test_referenced_stream_cannot_be_deleted(api: TestClient) -> None:
    user = sign_in(api)
    project_id = new_project(api, user)
    physics = subject(api, user, project_id)
    students = group(api, user, project_id, "301")
    streams = path(project_id, "streams")
    stream = created(
        api, streams, user, {"name": "Поток", "group_ids": [students["id"]]}
    )
    created(
        api,
        path(project_id, "workloads"),
        user,
        workload_payload(physics["id"], "stream_id", stream["id"]),
    )

    result = api.delete(f"{streams}/{stream['id']}", headers=user)
    assert result.status_code == 409
    assert result.json()["code"] == "STREAM_IN_USE"
    assert len(result.json()["details"]["workloads"]) == 1


@pytest.mark.parametrize("resource", ["rooms", "streams", "workloads"])
def test_new_resources_require_auth_and_hide_other_projects(
    api: TestClient, resource: str
) -> None:
    owner = sign_in(api, "owner@university.test")
    outsider = sign_in(api, "outsider@university.test")
    project_id = new_project(api, owner)
    endpoint = path(project_id, resource)

    assert api.get(endpoint).status_code == 401
    response = api.get(endpoint, headers=outsider)
    assert response.status_code == 404
    assert response.json()["code"] == "NOT_FOUND"


def test_cross_project_links_are_rejected(api: TestClient) -> None:
    user = sign_in(api)
    first = new_project(api, user, "Проект 1")
    second = new_project(api, user, "Проект 2")
    other_subject = subject(api, user, second)
    other_group = group(api, user, second, "301")

    room = api.post(
        path(first, "rooms"), json=room_payload(other_subject["id"]), headers=user
    )
    stream = api.post(
        path(first, "streams"),
        json={"name": "Поток", "group_ids": [other_group["id"]]},
        headers=user,
    )
    workload = api.post(
        path(first, "workloads"),
        json=workload_payload(other_subject["id"], "group_id", other_group["id"]),
        headers=user,
    )

    assert room.status_code == 422
    assert room.json()["details"]["field"] == "capabilities.0.subject_id"
    assert stream.status_code == 422
    assert stream.json()["details"]["field"] == "group_ids.0"
    assert workload.status_code == 422
    assert workload.json()["details"]["field"] == "subject_id"


@pytest.mark.parametrize("target_key", ["group_id", "subgroup_id", "stream_id"])
def test_workload_rejects_foreign_project_targets(
    api: TestClient, target_key: str
) -> None:
    user = sign_in(api)
    first_project = new_project(api, user, "Первый")
    other_project = new_project(api, user, "Второй")
    first_subject = subject(api, user, first_project)
    other_group = group(api, user, other_project, "303")
    subgroup = created(
        api,
        path(other_project, "subgroups"),
        user,
        {"group_id": other_group["id"], "name": "303-1", "student_count": 10},
    )
    stream = created(
        api,
        path(other_project, "streams"),
        user,
        {"name": "Чужой поток", "group_ids": [other_group["id"]]},
    )
    targets = {
        "group_id": other_group["id"],
        "subgroup_id": subgroup["id"],
        "stream_id": stream["id"],
    }
    response = api.post(
        path(first_project, "workloads"),
        json=workload_payload(first_subject["id"], target_key, targets[target_key]),
        headers=user,
    )
    assert response.status_code == 422
    assert response.json()["details"]["field"] == target_key

def test_project_editor_resources_round_trip_with_real_database(api: TestClient) -> None:
    user = sign_in(api)
    project_id = new_project(api, user)
    project_url = f"/projects/{project_id}"
    settings = {
        "odd_week_days": ["MONDAY", "WEDNESDAY"],
        "even_week_days": ["TUESDAY", "THURSDAY"],
        "time_mode": "STEP",
        "time_step_minutes": 15,
        "duration_mode": "INDIVIDUAL",
        "duration_minutes": None,
    }
    saved_settings = api.patch(project_url, json=settings, headers=user)
    assert saved_settings.status_code == 200

    physics = subject(api, user, project_id)
    students = group(api, user, project_id, "301")
    subgroup = created(
        api,
        path(project_id, "subgroups"),
        user,
        {"group_id": students["id"], "name": "301-1", "student_count": 10},
    )
    second_group = group(api, user, project_id, "302")
    rooms_url = path(project_id, "rooms")
    streams_url = path(project_id, "streams")
    workloads_url = path(project_id, "workloads")
    room = created(api, rooms_url, user, room_payload(physics["id"]))
    stream = created(
        api,
        streams_url,
        user,
        {"name": "Первый курс", "group_ids": [students["id"]]},
    )
    workload = created(
        api,
        workloads_url,
        user,
        {
            **workload_payload(physics["id"], "stream_id", stream["id"]),
            "lesson_type": "LAB",
            "lesson_format": "REMOTE",
            "duration_minutes": 90,
            "required_teacher_count": 2,
        },
    )

    edited_room = api.patch(
        f"{rooms_url}/{room['id']}",
        json={"room_type": "LABORATORY", "capacity": 30},
        headers=user,
    )
    edited_stream = api.patch(
        f"{streams_url}/{stream['id']}",
        json={"group_ids": [students["id"], second_group["id"]]},
        headers=user,
    )
    edited_workload = api.patch(
        f"{workloads_url}/{workload['id']}",
        json={
            "group_id": None,
            "subgroup_id": subgroup["id"],
            "stream_id": None,
            "lesson_format": "ONSITE",
            "duration_minutes": 75,
        },
        headers=user,
    )
    assert edited_room.status_code == 200
    assert edited_stream.status_code == 200
    assert edited_workload.status_code == 200

    reopened_project = api.get(project_url, headers=user).json()
    reopened_room = api.get(f"{rooms_url}/{room['id']}", headers=user).json()
    reopened_stream = api.get(f"{streams_url}/{stream['id']}", headers=user).json()
    reopened_workload = api.get(f"{workloads_url}/{workload['id']}", headers=user).json()

    assert all(reopened_project[key] == value for key, value in settings.items())
    assert reopened_room["capacity"] == 30
    assert reopened_room["room_type"] == "LABORATORY"
    assert reopened_room["availability"] == room["availability"]
    assert set(reopened_stream["group_ids"]) == {students["id"], second_group["id"]}
    assert reopened_workload["group_id"] is None
    assert reopened_workload["subgroup_id"] == subgroup["id"]
    assert reopened_workload["stream_id"] is None
    assert reopened_workload["lesson_format"] == "ONSITE"
    assert reopened_workload["duration_minutes"] == 75
    assert reopened_workload["required_teacher_count"] == 2

    assert api.delete(f"{workloads_url}/{workload['id']}", headers=user).status_code == 204
    assert api.delete(f"{streams_url}/{stream['id']}", headers=user).status_code == 204
    assert api.delete(f"{rooms_url}/{room['id']}", headers=user).status_code == 204
    for endpoint in (rooms_url, streams_url, workloads_url):
        assert api.get(endpoint, headers=user).json() == []
