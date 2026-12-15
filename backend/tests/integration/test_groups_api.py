from uuid import UUID, uuid4

import pytest
from fastapi.testclient import TestClient

from tests.api_calls import assert_schema_error, created, new_project, sign_in

ODD_MONDAY = {"week": "ODD", "weekday": "MONDAY", "start_time": "09:00", "end_time": "13:00"}
EVEN_TUESDAY = {"week": "EVEN", "weekday": "TUESDAY", "start_time": "10:00", "end_time": "15:00"}


@pytest.fixture
def group_body() -> dict:
    return {
        "name": "301",
        "student_count": 24,
        "availability": [ODD_MONDAY],
        "subgroups": [
            {"name": "301-1", "student_count": 10, "availability": [ODD_MONDAY]},
            {"name": "301-2", "student_count": 14, "availability": []},
        ],
    }


@pytest.fixture
def user(api: TestClient) -> dict[str, str]:
    return sign_in(api)


@pytest.fixture
def project(api: TestClient, user: dict[str, str]) -> str:
    return new_project(api, user)


def new_group(
    api: TestClient, user: dict[str, str], project: str, name: str = "301", students: int = 24
) -> dict:
    body = {"name": name, "student_count": students}
    return created(api, f"/projects/{project}/groups", user, body)


def new_subgroup(
    api: TestClient, user: dict[str, str], project: str, group_id: str, name: str, students: int
) -> dict:
    body = {"group_id": group_id, "name": name, "student_count": students}
    return created(api, f"/projects/{project}/subgroups", user, body)


def test_group_created_with_subgroups_round_trips(
    api: TestClient, user: dict[str, str], project: str, group_body: dict
) -> None:
    groups = f"/projects/{project}/groups"
    subgroups = f"/projects/{project}/subgroups"

    group = created(api, groups, user, group_body)

    assert len(group["subgroups"]) == 2
    first, second = group["subgroups"]
    assert len({UUID(group["id"]), UUID(first["id"]), UUID(second["id"])}) == 3
    assert group == {
        **group_body,
        "id": group["id"],
        "subgroups": [
            group_body["subgroups"][0] | {"id": first["id"]},
            group_body["subgroups"][1] | {"id": second["id"]},
        ],
    }
    assert api.get(f"{groups}/{group['id']}", headers=user).json() == group
    assert api.get(subgroups, params={"group_id": group["id"]}, headers=user).json() == [
        first | {"group_id": group["id"]},
        second | {"group_id": group["id"]},
    ]


def test_group_post_rejects_bad_nested_data_without_writing(
    api: TestClient, user: dict[str, str], project: str, group_body: dict
) -> None:
    groups = f"/projects/{project}/groups"
    first, second = group_body["subgroups"]
    cases = [
        (group_body | {"unexpected": True}, "unexpected", "Extra inputs are not permitted"),
        (
            group_body | {"subgroups": [first, second | {"student_count": 1.5}]},
            "subgroups.1.student_count",
            "Input should be a valid integer",
        ),
        (
            group_body | {"subgroups": [first, second | {"group_id": str(uuid4())}]},
            "subgroups.1.group_id",
            "Extra inputs are not permitted",
        ),
        (
            group_body
            | {"subgroups": [first, second | {"availability": [ODD_MONDAY | {"typo": 1}]}]},
            "subgroups.1.availability.0.typo",
            "Extra inputs are not permitted",
        ),
    ]
    for body, field, reason in cases:
        assert_schema_error(api.post(groups, json=body, headers=user), field, reason)
    assert api.get(groups, headers=user).json() == []
    assert api.get(f"/projects/{project}/subgroups", headers=user).json() == []


@pytest.mark.parametrize(
    ("second_changes", "status", "code", "field"),
    [
        ({"name": " 301-1 "}, 409, "SUBGROUP_NAME_TAKEN", "subgroups.1.name"),
        ({"student_count": 15}, 422, "SUBGROUPS_EXCEED_GROUP", "student_count"),
        ({"student_count": 0}, 422, "INVALID_VALUE", "subgroups.1.student_count"),
        (
            {"availability": [ODD_MONDAY | {"end_time": "08:00"}]},
            422,
            "INVALID_VALUE",
            "subgroups.1.availability.0.end_time",
        ),
    ],
)
def test_nested_group_creation_enforces_domain_rules(
    api: TestClient,
    user: dict[str, str],
    project: str,
    group_body: dict,
    second_changes: dict,
    status: int,
    code: str,
    field: str,
) -> None:
    path = f"/projects/{project}/groups"
    group_body["subgroups"][1].update(second_changes)

    response = api.post(path, json=group_body, headers=user)

    assert response.status_code == status
    assert response.json()["code"] == code
    assert response.json()["details"]["field"] == field
    assert api.get(path, headers=user).json() == []
    assert api.get(f"/projects/{project}/subgroups", headers=user).json() == []


def test_nested_duplicate_name_reports_original_request_index(
    api: TestClient, user: dict[str, str], project: str
) -> None:
    path = f"/projects/{project}/groups"
    body = {
        "name": "301",
        "student_count": 24,
        "subgroups": [
            {"name": "Z", "student_count": 8},
            {"name": "A", "student_count": 8},
            {"name": " z ", "student_count": 8},
        ],
    }

    response = api.post(path, json=body, headers=user)

    assert response.status_code == 409
    assert response.json()["code"] == "SUBGROUP_NAME_TAKEN"
    assert response.json()["details"] == {"field": "subgroups.2.name"}
    assert api.get(path, headers=user).json() == []
    assert api.get(f"/projects/{project}/subgroups", headers=user).json() == []


@pytest.mark.parametrize(
    ("count", "reason"),
    [
        (True, "Input should be a valid integer"),
        (False, "Input should be a valid integer"),
        ("12", "Input should be a valid integer"),
        (1.5, "Input should be a valid integer"),
        (12.0, "Input should be a valid integer"),
        (2**31, "Input should be less than or equal to 2147483647"),
    ],
)
def test_group_and_subgroup_student_count_is_a_json_integer(
    api: TestClient, user: dict[str, str], project: str, group_body: dict, count: object, reason: str
) -> None:
    groups = f"/projects/{project}/groups"
    subgroups = f"/projects/{project}/subgroups"
    group = created(api, groups, user, group_body)
    subgroup = group["subgroups"][0]
    group_url = f"{groups}/{group['id']}"
    subgroup_url = f"{subgroups}/{subgroup['id']}"

    assert_schema_error(
        api.post(groups, json={"name": "302", "student_count": count}, headers=user),
        "student_count",
        reason,
    )
    assert_schema_error(
        api.post(
            subgroups,
            json={"group_id": group["id"], "name": "301-3", "student_count": count},
            headers=user,
        ),
        "student_count",
        reason,
    )
    for url in (group_url, subgroup_url):
        assert_schema_error(
            api.patch(url, json={"name": "Новое имя", "student_count": count}, headers=user),
            "student_count",
            reason,
        )
    assert api.get(groups, headers=user).json() == [group]


def test_group_patch_rejects_subgroups_and_preserves_membership(
    api: TestClient, user: dict[str, str], project: str, group_body: dict
) -> None:
    groups = f"/projects/{project}/groups"
    subgroups = f"/projects/{project}/subgroups"
    group = created(api, groups, user, group_body)
    group_url = f"{groups}/{group['id']}"
    subgroup = group["subgroups"][0]
    subgroup_url = f"{subgroups}/{subgroup['id']}"

    for value in (None, [], {}, group_body["subgroups"], group["subgroups"]):
        response = api.patch(
            group_url, json={"name": "Новое имя", "subgroups": value}, headers=user
        )
        assert_schema_error(response, "subgroups", "Extra inputs are not permitted")
    for url in (group_url, subgroup_url):
        response = api.patch(url, json={"name": "Новое имя", "student_count": None}, headers=user)
        assert_schema_error(
            response, "student_count", "Value error, Число студентов не может быть null"
        )
    response = api.patch(
        subgroup_url, json={"name": "Новое имя", "group_id": str(uuid4())}, headers=user
    )
    assert_schema_error(response, "group_id", "Extra inputs are not permitted")
    assert api.get(group_url, headers=user).json() == group

    renamed = api.patch(group_url, json={"name": "Новое имя"}, headers=user)

    assert renamed.status_code == 200
    assert renamed.json() == group | {"name": "Новое имя"}
    assert api.get(subgroup_url, headers=user).json() == subgroup | {"group_id": group["id"]}


def test_group_lifecycle(api: TestClient, user: dict[str, str], project: str) -> None:  # F_Data_10
    path = f"/projects/{project}/groups"
    group = new_group(api, user, project, "302", 26)
    other = new_group(api, user, project, "301", 24)

    renamed = api.patch(f"{path}/{group['id']}", json={"name": "302а"}, headers=user).json()

    assert group == {
        "id": group["id"],
        "name": "302",
        "student_count": 26,
        "availability": [],
        "subgroups": [],
    }
    assert renamed == group | {"name": "302а"}
    assert api.get(path, headers=user).json() == [other, renamed]
    assert api.delete(f"{path}/{group['id']}", headers=user).status_code == 204
    assert api.get(f"{path}/{group['id']}", headers=user).status_code == 404


def test_group_name_is_unique_and_count_positive(
    api: TestClient, user: dict[str, str], project: str
) -> None:  # F_Valid_1
    new_group(api, user, project, "301а")
    path = f"/projects/{project}/groups"

    taken = api.post(path, json={"name": "301А", "student_count": 20}, headers=user)
    empty = api.post(path, json={"name": "302", "student_count": 0}, headers=user)

    assert (taken.status_code, taken.json()["code"]) == (409, "GROUP_NAME_TAKEN")
    assert (empty.status_code, empty.json()["details"]) == (422, {"field": "student_count"})


def test_subgroups_appear_inside_their_group(
    api: TestClient, user: dict[str, str], project: str
) -> None:  # F_Data_11
    group = new_group(api, user, project)
    second = new_subgroup(api, user, project, group["id"], "301-2", 12)
    first = new_subgroup(api, user, project, group["id"], "301-1", 12)

    reloaded = api.get(f"/projects/{project}/groups/{group['id']}", headers=user).json()

    assert first == {
        "id": first["id"],
        "group_id": group["id"],
        "name": "301-1",
        "student_count": 12,
        "availability": [],
    }
    assert reloaded["subgroups"] == [
        {"id": first["id"], "name": "301-1", "student_count": 12, "availability": []},
        {"id": second["id"], "name": "301-2", "student_count": 12, "availability": []},
    ]


def test_subgroups_cannot_outgrow_group(
    api: TestClient, user: dict[str, str], project: str
) -> None:
    group = new_group(api, user, project, students=24)
    first = new_subgroup(api, user, project, group["id"], "301-1", 12)
    path = f"/projects/{project}/subgroups"

    too_many = api.post(
        path, json={"group_id": group["id"], "name": "301-2", "student_count": 13}, headers=user
    )
    grown = api.patch(f"{path}/{first['id']}", json={"student_count": 25}, headers=user)
    shrunk = api.patch(
        f"/projects/{project}/groups/{group['id']}", json={"student_count": 11}, headers=user
    )

    assert too_many.status_code == grown.status_code == shrunk.status_code == 422  # F_Data_12
    assert too_many.json() == {
        "code": "SUBGROUPS_EXCEED_GROUP",
        "message": "В подгруппах 25 студентов, а в группе 24",
        "details": {
            "field": "student_count",
            "group_student_count": 24,
            "subgroups_student_count": 25,
        },
    }
    assert api.get(f"{path}/{first['id']}", headers=user).json()["student_count"] == 12


def test_subgroup_names_are_unique_in_group(
    api: TestClient, user: dict[str, str], project: str
) -> None:
    group, other = new_group(api, user, project, "301"), new_group(api, user, project, "302")
    new_subgroup(api, user, project, group["id"], "Первая", 10)
    new_subgroup(api, user, project, other["id"], "первая", 10)  # в другой группе можно

    response = api.post(
        f"/projects/{project}/subgroups",
        json={"group_id": group["id"], "name": "ПЕРВАЯ", "student_count": 5},
        headers=user,
    )

    assert (response.status_code, response.json()["code"]) == (409, "SUBGROUP_NAME_TAKEN")
    assert response.json()["details"] == {"field": "name"}


def test_subgroup_needs_existing_group_of_project(
    api: TestClient, user: dict[str, str], project: str
) -> None:
    foreign_group = new_group(api, user, new_project(api, user, "Другой"))

    for group_id in (str(uuid4()), foreign_group["id"]):
        response = api.post(
            f"/projects/{project}/subgroups",
            json={"group_id": group_id, "name": "301-1", "student_count": 10},
            headers=user,
        )
        assert response.status_code == 422
        assert response.json()["details"] == {"field": "group_id"}


def test_subgroups_are_listed_and_filtered_by_group(
    api: TestClient, user: dict[str, str], project: str
) -> None:
    g301, g302 = new_group(api, user, project, "301"), new_group(api, user, project, "302")
    a = new_subgroup(api, user, project, g302["id"], "302-1", 10)
    b = new_subgroup(api, user, project, g301["id"], "301-1", 10)
    path = f"/projects/{project}/subgroups"

    assert api.get(path, headers=user).json() == [b, a]
    assert api.get(path, params={"group_id": g302["id"]}, headers=user).json() == [a]
    assert api.get(path, params={"group_id": str(uuid4())}, headers=user).status_code == 404


def test_subgroup_is_changed_and_deleted(
    api: TestClient, user: dict[str, str], project: str
) -> None:  # F_Data_13
    group = new_group(api, user, project)
    subgroup = new_subgroup(api, user, project, group["id"], "301-1", 12)
    path = f"/projects/{project}/subgroups/{subgroup['id']}"

    changed = api.patch(path, json={"name": "301-1а"}, headers=user)

    assert changed.json() == subgroup | {"name": "301-1а"}
    assert api.delete(path, headers=user).status_code == 204
    assert api.get(path, headers=user).status_code == 404
    group_now = api.get(f"/projects/{project}/groups/{group['id']}", headers=user).json()
    assert group_now["subgroups"] == []


def test_deleted_group_takes_subgroups_along(
    api: TestClient, user: dict[str, str], project: str
) -> None:
    group = new_group(api, user, project)
    subgroup = new_subgroup(api, user, project, group["id"], "301-1", 12)

    api.delete(f"/projects/{project}/groups/{group['id']}", headers=user)

    assert (
        api.get(f"/projects/{project}/subgroups/{subgroup['id']}", headers=user).status_code == 404
    )

def test_group_and_subgroup_availability_crud(
    api: TestClient, user: dict[str, str], project: str
) -> None:
    group_path = f"/projects/{project}/groups"
    subgroup_path = f"/projects/{project}/subgroups"
    group = created(
        api, group_path, user,
        {"name": "301", "student_count": 24, "availability": [EVEN_TUESDAY, ODD_MONDAY]},
    )
    subgroup = created(
        api, subgroup_path, user,
        {
            "group_id": group["id"],
            "name": "301-1",
            "student_count": 12,
            "availability": [ODD_MONDAY],
        },
    )
    other = new_subgroup(api, user, project, group["id"], "301-2", 12)

    assert group["availability"] == [ODD_MONDAY, EVEN_TUESDAY]
    assert subgroup["availability"] == [ODD_MONDAY]

    updated = api.patch(
        f"{subgroup_path}/{subgroup['id']}",
        json={"availability": [EVEN_TUESDAY]},
        headers=user,
    ).json()
    assert updated["availability"] == [EVEN_TUESDAY]

    renamed = api.patch(
        f"{group_path}/{group['id']}", json={"name": "301-А"}, headers=user
    ).json()
    assert renamed["availability"] == [ODD_MONDAY, EVEN_TUESDAY]
    assert renamed["subgroups"] == [
        {
            "id": subgroup["id"],
            "name": "301-1",
            "student_count": 12,
            "availability": [EVEN_TUESDAY],
        },
        {"id": other["id"], "name": "301-2", "student_count": 12, "availability": []},
    ]
    assert api.get(f"{subgroup_path}/{subgroup['id']}", headers=user).json()["availability"] == [
        EVEN_TUESDAY
    ]

    cleared = api.patch(
        f"{group_path}/{group['id']}", json={"availability": []}, headers=user
    ).json()
    assert cleared["availability"] == []
    assert cleared["subgroups"][0]["availability"] == [EVEN_TUESDAY]
    assert api.get(group_path, headers=user).json()[0]["availability"] == []

    assert api.patch(
        f"{subgroup_path}/{subgroup['id']}", json={"availability": []}, headers=user
    ).json()["availability"] == []
    assert api.get(f"{subgroup_path}/{other['id']}", headers=user).json()["availability"] == []


def test_availability_rejects_invalid_interval_and_keeps_existing_data(
    api: TestClient, user: dict[str, str], project: str
) -> None:
    group = created(
        api,
        f"/projects/{project}/groups",
        user,
        {"name": "301", "student_count": 24, "availability": [ODD_MONDAY]},
    )
    path = f"/projects/{project}/groups/{group['id']}"
    invalid = ODD_MONDAY | {"end_time": "08:00"}

    response = api.patch(path, json={"availability": [invalid]}, headers=user)

    assert response.status_code == 422
    assert response.json()["details"]["field"] == "availability.0.end_time"
    assert api.get(path, headers=user).json()["availability"] == [ODD_MONDAY]

    subgroup = new_subgroup(api, user, project, group["id"], "301-1", 12)
    response = api.patch(
        f"/projects/{project}/subgroups/{subgroup['id']}",
        json={"availability": [invalid]},
        headers=user,
    )
    assert response.status_code == 422
    assert response.json()["details"]["field"] == "availability.0.end_time"
    assert api.get(
        f"/projects/{project}/subgroups/{subgroup['id']}", headers=user
    ).json()["availability"] == []


def test_availability_is_scoped_to_project(
    api: TestClient, user: dict[str, str], project: str
) -> None:
    foreign = new_project(api, user, "Другой")
    group = new_group(api, user, foreign)
    subgroup = new_subgroup(api, user, foreign, group["id"], "301-1", 12)

    assert api.patch(
        f"/projects/{project}/groups/{group['id']}",
        json={"availability": [ODD_MONDAY]}, headers=user,
    ).status_code == 404
    assert api.patch(
        f"/projects/{project}/subgroups/{subgroup['id']}",
        json={"availability": [ODD_MONDAY]}, headers=user,
    ).status_code == 404
