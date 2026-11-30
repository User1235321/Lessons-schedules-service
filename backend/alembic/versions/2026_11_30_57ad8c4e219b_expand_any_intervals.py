from alembic import op

revision = "57ad8c4e219b"
down_revision = "c6fd791ab2c8"
branch_labels = None
depends_on = None

_INTERVAL_TABLES = (
    ("teacher_availability", "teacher_id"),
    ("teacher_preferences", "teacher_id"),
    ("room_availability", "room_id"),
    ("group_availability", "group_id"),
    ("subgroup_availability", "subgroup_id"),
)


def upgrade() -> None:
    for table, owner in _INTERVAL_TABLES:
        op.execute(
            f"INSERT INTO {table} ({owner}, week, day, start_time, end_time) "
            f"SELECT source.{owner}, cycle.week, source.day, source.start_time, source.end_time "
            f"FROM {table} AS source CROSS JOIN (VALUES ('ODD'), ('EVEN')) AS cycle(week) "
            "WHERE source.week = 'ANY' ON CONFLICT DO NOTHING"
        )
        op.execute(f"DELETE FROM {table} WHERE week = 'ANY'")
        op.drop_constraint(op.f(f"ck_{table}_week_known"), table, type_="check")
        op.create_check_constraint(
            op.f(f"ck_{table}_week_known"), table, "week IN ('ODD', 'EVEN')"
        )


def downgrade() -> None:
    for table, _ in _INTERVAL_TABLES:
        op.drop_constraint(op.f(f"ck_{table}_week_known"), table, type_="check")
        op.create_check_constraint(
            op.f(f"ck_{table}_week_known"), table, "week IN ('ODD', 'EVEN', 'ANY')"
        )
