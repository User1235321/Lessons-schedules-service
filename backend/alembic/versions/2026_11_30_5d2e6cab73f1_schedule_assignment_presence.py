import sqlalchemy as sa
from alembic import op

revision = "5d2e6cab73f1"
down_revision = "810ef5a3b7c2"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.drop_constraint(
        op.f("ck_schedule_entries_remote_has_no_room"), "schedule_entries", type_="check"
    )
    op.execute("""
        CREATE FUNCTION check_generated_entry_room() RETURNS trigger LANGUAGE plpgsql AS $$
        BEGIN
            IF EXISTS (SELECT 1 FROM schedules WHERE id = NEW.schedule_id AND source = 'GENERATED') THEN
                RAISE check_violation USING MESSAGE = 'Remote generated lesson cannot occupy a room';
            END IF;
            RETURN NEW;
        END;
        $$
    """)
    op.execute("""
        CREATE TRIGGER check_generated_entry_room BEFORE INSERT OR UPDATE ON schedule_entries
        FOR EACH ROW WHEN (NEW.lesson_format = 'REMOTE' AND
                           (NEW.historical_room_id IS NOT NULL OR NEW.room_name IS NOT NULL))
        EXECUTE FUNCTION check_generated_entry_room()
    """)
    for name in ("room_assignment_known", "teacher_assignments_known"):
        op.add_column(
            "schedule_entries",
            sa.Column(name, sa.Boolean(), nullable=False, server_default=sa.false()),
        )


def downgrade() -> None:
    op.create_check_constraint(
        op.f("ck_schedule_entries_remote_has_no_room"),
        "schedule_entries",
        "lesson_format <> 'REMOTE' OR (historical_room_id IS NULL AND room_name IS NULL)",
    )
    op.execute("DROP TRIGGER check_generated_entry_room ON schedule_entries")
    op.execute("DROP FUNCTION check_generated_entry_room()")
    op.drop_column("schedule_entries", "teacher_assignments_known")
    op.drop_column("schedule_entries", "room_assignment_known")
