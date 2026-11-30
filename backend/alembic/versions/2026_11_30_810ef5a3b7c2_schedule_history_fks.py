import sqlalchemy as sa
from alembic import op

revision = "810ef5a3b7c2"
down_revision = "57ad8c4e219b"
branch_labels = None
depends_on = None

_REFERENCES = (
    ("schedule_entries", "workload", "workloads"),
    ("schedule_entries", "room", "rooms"),
    ("schedule_entry_teachers", "teacher", "teachers"),
)
_ENTRIES = "schedule_entries"
_TEACHERS = "schedule_entry_teachers"


def upgrade() -> None:
    for table in (_ENTRIES, _TEACHERS):
        op.add_column(table, sa.Column("project_id", sa.Uuid(), nullable=True))
    op.execute(
        "UPDATE schedule_entries e SET project_id = s.project_id "
        "FROM schedules s WHERE e.schedule_id = s.id"
    )
    op.execute(
        "UPDATE schedule_entry_teachers t SET project_id = e.project_id "
        "FROM schedule_entries e WHERE t.entry_id = e.id"
    )
    for table in (_ENTRIES, _TEACHERS):
        op.alter_column(table, "project_id", nullable=False)
    for table, resource, target in _REFERENCES:
        column = f"{resource}_id"
        history = f"historical_{column}"
        op.add_column(table, sa.Column(history, sa.Uuid(), nullable=True))
        op.execute(f"UPDATE {table} SET {history} = {column}")
        op.execute(
            f"UPDATE {table} e SET {column} = NULL WHERE {column} IS NOT NULL "
            f"AND NOT EXISTS (SELECT 1 FROM {target} r "
            f"WHERE r.project_id = e.project_id AND r.id = e.{column})"
        )
        op.create_foreign_key(
            f"fk_{table}_{resource}", table, target,
            ["project_id", column], ["project_id", "id"],
            ondelete=f"SET NULL ({column})",
        )
        op.create_check_constraint(
            op.f(f"ck_{table}_{resource}_matches_history"), table,
            f"{column} IS NULL OR {column} IS NOT DISTINCT FROM {history}",
        )
        op.create_index(f"ix_{table}_project_{resource}", table, ["project_id", column])
    op.create_unique_constraint("uq_schedules_project_id", "schedules", ["project_id", "id"])
    op.create_unique_constraint("uq_schedule_entries_project_id", _ENTRIES, ["project_id", "id"])
    op.drop_constraint("fk_schedule_entries_schedule_id_schedules", _ENTRIES, type_="foreignkey")
    op.create_foreign_key(
        "fk_schedule_entries_schedule", _ENTRIES, "schedules",
        ["project_id", "schedule_id"], ["project_id", "id"], ondelete="CASCADE",
    )
    op.drop_constraint(
        "fk_schedule_entry_teachers_entry_id_schedule_entries", _TEACHERS, type_="foreignkey"
    )
    op.create_foreign_key(
        "fk_schedule_entry_teachers_entry", _TEACHERS, _ENTRIES,
        ["project_id", "entry_id"], ["project_id", "id"], ondelete="CASCADE",
    )
    op.drop_constraint("uq_schedule_entry_teachers_entry_id", _TEACHERS, type_="unique")
    op.create_unique_constraint(
        "uq_schedule_entry_teachers_entry_id", _TEACHERS, ["entry_id", "historical_teacher_id"]
    )
    op.drop_constraint(op.f("ck_schedule_entries_remote_has_no_room"), _ENTRIES, type_="check")
    op.create_check_constraint(
        op.f("ck_schedule_entries_remote_has_no_room"), _ENTRIES,
        "lesson_format <> 'REMOTE' OR (historical_room_id IS NULL AND room_name IS NULL)",
    )


def downgrade() -> None:
    op.drop_constraint(op.f("ck_schedule_entries_remote_has_no_room"), _ENTRIES, type_="check")
    op.drop_constraint("uq_schedule_entry_teachers_entry_id", _TEACHERS, type_="unique")
    for table, resource, _ in _REFERENCES:
        column = f"{resource}_id"
        history = f"historical_{column}"
        op.drop_constraint(f"fk_{table}_{resource}", table, type_="foreignkey")
        op.drop_constraint(op.f(f"ck_{table}_{resource}_matches_history"), table, type_="check")
        op.drop_index(f"ix_{table}_project_{resource}", table_name=table)
        op.execute(f"UPDATE {table} SET {column} = {history}")
        op.drop_column(table, history)
    op.create_unique_constraint(
        "uq_schedule_entry_teachers_entry_id", _TEACHERS, ["entry_id", "teacher_id"]
    )
    op.create_check_constraint(
        op.f("ck_schedule_entries_remote_has_no_room"), _ENTRIES,
        "lesson_format <> 'REMOTE' OR (room_id IS NULL AND room_name IS NULL)",
    )
    op.drop_constraint("fk_schedule_entry_teachers_entry", _TEACHERS, type_="foreignkey")
    op.drop_constraint("fk_schedule_entries_schedule", _ENTRIES, type_="foreignkey")
    op.create_foreign_key(
        "fk_schedule_entry_teachers_entry_id_schedule_entries", _TEACHERS, _ENTRIES,
        ["entry_id"], ["id"], ondelete="CASCADE",
    )
    op.create_foreign_key(
        "fk_schedule_entries_schedule_id_schedules", _ENTRIES, "schedules",
        ["schedule_id"], ["id"], ondelete="CASCADE",
    )
    op.drop_constraint("uq_schedule_entries_project_id", _ENTRIES, type_="unique")
    op.drop_constraint("uq_schedules_project_id", "schedules", type_="unique")
    for table in (_TEACHERS, _ENTRIES):
        op.drop_column(table, "project_id")
