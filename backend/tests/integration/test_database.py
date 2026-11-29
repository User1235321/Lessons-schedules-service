from uuid import uuid4

from alembic import command
from sqlalchemy import Connection, text
from sqlalchemy.orm import Session, sessionmaker

from app.infrastructure.persistence.models import TeacherRow
from tests.database import alembic_config
from tests.integration.test_academic_schema import a_project


def test_database_is_reachable(db_connection: Connection) -> None:
    assert db_connection.execute(text("SELECT 1")).scalar_one() == 1


def test_migrations_match_models(db_connection: Connection) -> None:
    # Падает, если модель изменили, а миграцию не написали (или наоборот).
    command.check(alembic_config(db_connection))


def test_migrations_roll_back_and_reapply(db_connection: Connection) -> None:
    # Каждая миграция обязана откатываться: до base и обратно до head.
    config = alembic_config(db_connection)
    command.downgrade(config, "base")
    command.upgrade(config, "head")


def test_any_migration_preserves_both_weeks_and_existing_rows(
    db_connection: Connection, session_factory: sessionmaker[Session]
) -> None:
    config = alembic_config(db_connection)
    command.downgrade(config, "c6fd791ab2c8")
    teacher_id = uuid4()
    with session_factory() as session:
        session.add(TeacherRow(id=teacher_id, project_id=a_project(session), full_name="Петрова"))
        session.commit()
    db_connection.execute(
        text(
            "INSERT INTO teacher_availability (teacher_id, week, day, start_time, end_time) "
            "VALUES (:id, 'ANY', 'MONDAY', '09:00', '12:00'), "
            "(:id, 'ODD', 'MONDAY', '09:00', '12:00'), "
            "(:id, 'EVEN', 'TUESDAY', '10:00', '13:00')"
        ),
        {"id": teacher_id},
    )
    command.upgrade(config, "head")
    rows = db_connection.execute(
        text(
            "SELECT week, day FROM teacher_availability "
            "WHERE teacher_id = :id ORDER BY week, day"
        ),
        {"id": teacher_id},
    ).all()
    assert rows == [("EVEN", "MONDAY"), ("EVEN", "TUESDAY"), ("ODD", "MONDAY")]
