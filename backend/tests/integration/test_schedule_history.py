from uuid import UUID, uuid4

import pytest
from alembic import command
from sqlalchemy import text
from sqlalchemy.exc import IntegrityError

from app.domain.scheduling.schedule import LessonFormat, TeacherAssignment
from tests.api_calls import created, new_project, sign_in
from tests.database import alembic_config
from tests.integration.test_schedules_api import imported_entry, save_imported


def resources(api, owner, project):
    base = f"/projects/{project}"
    availability = [
        {"week": "ODD", "weekday": "MONDAY", "start_time": "09:00", "end_time": "18:00"}
    ]
    subject = created(api, base + "/subjects", owner, {"name": "Физика"})
    group = created(api, base + "/groups", owner, {"name": "Группа", "student_count": 12})
    cap = {"subject_id": subject["id"], "lesson_type": "LECTURE"}
    teacher = created(api, base + "/teachers", owner, {
        "full_name": "Иванов", "capabilities": [cap], "availability": availability,
    })
    room = created(api, base + "/rooms", owner, {
        "name": "101", "room_type": "LECTURE", "capacity": 30, "availability": availability,
    })
    workload = created(api, base + "/workloads", owner, {
        **cap, "group_id": group["id"], "lesson_format": "ONSITE",
        "occurrences_per_cycle": 1, "required_teacher_count": 1,
    })
    return workload, room, teacher


def references(connection, entry_id):
    return connection.execute(
        text(
            "SELECT e.workload_id, e.room_id, t.teacher_id, "
            "e.historical_workload_id, e.historical_room_id, t.historical_teacher_id "
            "FROM schedule_entries e JOIN schedule_entry_teachers t ON t.entry_id = e.id "
            "WHERE e.id = :id"
        ),
        {"id": entry_id},
    ).one()


def test_resource_deletion_preserves_history_and_project_scope(api, container, db_connection):
    owner = sign_in(api)
    project = new_project(api, owner)
    workload, room, teacher = resources(api, owner, project)
    ids = tuple(UUID(item["id"]) for item in (workload, room, teacher))
    entry = imported_entry(
        9, workload_id=ids[0], room_id=ids[1], room_name=room["name"],
        lesson_format=LessonFormat.ONSITE,
        teachers=(TeacherAssignment(teacher["full_name"], ids[2]),),
    )
    schedule = save_imported(container, project, entry)
    path = f"/schedules/{schedule.id}"
    before = api.get(path, headers=owner).json()
    assert tuple(references(db_connection, entry.id)) == ids + ids

    other = new_project(api, owner)
    foreign = resources(api, owner, other)
    for table, field, key, foreign_resource in (
        ("schedule_entries", "workload_id", "id", foreign[0]),
        ("schedule_entries", "room_id", "id", foreign[1]),
        ("schedule_entry_teachers", "teacher_id", "entry_id", foreign[2]),
    ):
        with pytest.raises(IntegrityError), db_connection.begin_nested():
            db_connection.execute(
                text(f"UPDATE {table} SET {field} = :resource, historical_{field} = :resource "
                     f"WHERE {key} = :entry"),
                {"resource": UUID(foreign_resource["id"]), "entry": entry.id},
            )

    for kind, resource in zip(("workloads", "rooms", "teachers"), (workload, room, teacher)):
        assert api.delete(f"/projects/{project}/{kind}/{resource['id']}", headers=owner).status_code == 204

    assert tuple(references(db_connection, entry.id)) == (None, None, None) + ids
    assert api.get(path, headers=owner).json() == before
    edited = api.patch(f"{path}/entries/{entry.id}", json={"week": "EVEN"}, headers=owner)
    assert edited.status_code == 200
    assert edited.json()["entry"] == before["entries"][0] | {"week": "EVEN"}
    assert tuple(references(db_connection, entry.id)) == (None, None, None) + ids


def test_history_migration_backfills_live_and_missing_resources(api, db_connection):
    owner = sign_in(api)
    project = new_project(api, owner)
    workload, room, teacher = resources(api, owner, project)
    ids = tuple(UUID(item["id"]) for item in (workload, room, teacher))
    missing = uuid4()
    schedule_id, entry_id = uuid4(), uuid4()
    config = alembic_config(db_connection)
    command.downgrade(config, "57ad8c4e219b")
    db_connection.execute(
        text(
            "INSERT INTO schedules (id, project_id, source, created_at) "
            "VALUES (:id, :project, 'IMPORTED', now())"
        ),
        {"id": schedule_id, "project": UUID(project)},
    )
    db_connection.execute(
        text(
            "INSERT INTO schedule_entries "
            "(id, schedule_id, position, workload_id, room_id, room_name, week, weekday, "
            "start_time, end_time) VALUES "
            "(:id, :schedule, 0, :workload, :room, '101', 'ODD', 'MONDAY', '09:00', '10:00')"
        ),
        {"id": entry_id, "schedule": schedule_id, "workload": ids[0], "room": missing},
    )
    db_connection.execute(
        text(
            "INSERT INTO schedule_entry_teachers (entry_id, position, teacher_id, display_name) "
            "VALUES (:entry, 0, :teacher, 'Иванов')"
        ),
        {"entry": entry_id, "teacher": ids[2]},
    )
    command.upgrade(config, "head")
    assert tuple(references(db_connection, entry_id)) == (
        ids[0], None, ids[2], ids[0], missing, ids[2]
    )
    command.downgrade(config, "57ad8c4e219b")
    restored = db_connection.execute(
        text("SELECT workload_id, room_id FROM schedule_entries WHERE id = :id"),
        {"id": entry_id},
    ).one()
    assert tuple(restored) == (ids[0], missing)
    command.upgrade(config, "head")
