from pathlib import PurePath
from typing import Annotated, Literal
from uuid import UUID
from zipfile import BadZipFile

from fastapi import APIRouter, Form, UploadFile
from pydantic import BaseModel, TypeAdapter, ValidationError
from python_calamine import CalamineError

from app.api.deps import CurrentUserDep, UseCasesDep
from app.api.schemas.column_mapping import validate_mapping
from app.api.schemas.project_archive import prepare_project
from app.api.schemas.resource_import import SCHEMAS, resource_rows
from app.api.schemas.schedule_import import ImportedEntry, ScheduleImportResponse, parse_schedule
from app.api.schemas.table_rows import table_columns
from app.application.import_export.files import CONTENT_TYPES, Upload
from app.domain.files import (
    MAX_PROJECT_ARCHIVE_BYTES,
    MAX_UPLOAD_BYTES,
    FileTooLarge,
    UnsupportedFileFormat,
)
from app.domain.shared.errors import InvalidValue
from app.domain.shared.ids import ProjectId

router = APIRouter(tags=["imports"])


class ImportPreviewResponse(BaseModel):
    columns: list[str]
    fields: list[str]
    required: list[str]


def read_upload(file: UploadFile) -> tuple[str, str, bytes]:
    name = file.filename or ""
    extension = PurePath(name).suffix.lower().lstrip(".")
    if extension not in CONTENT_TYPES:
        raise UnsupportedFileFormat("Поддерживаются JSON, CSV, XLSX и ODS")
    content = file.file.read(MAX_UPLOAD_BYTES + 1)
    if len(content) > MAX_UPLOAD_BYTES:
        raise FileTooLarge("Размер файла превышает 16 МиБ")
    return name, extension, content


def read_project_archive(file: UploadFile) -> tuple[str, str, bytes]:
    name = file.filename or ""
    if PurePath(name).suffix.lower() != ".json":
        raise UnsupportedFileFormat("Для переноса проекта нужен JSON")
    content = file.file.read(MAX_PROJECT_ARCHIVE_BYTES + 1)
    if len(content) > MAX_PROJECT_ARCHIVE_BYTES:
        raise FileTooLarge("Размер архива проекта превышает 64 МиБ")
    return name, "json", content


@router.post("/projects/{project_id}/imports/preview")
def preview_import(
    project_id: UUID,
    file: UploadFile,
    import_mode: Annotated[Literal["SCHEDULE", "RESOURCE"], Form()],
    user_id: CurrentUserDep,
    use_cases: UseCasesDep,
    resource: Annotated[str | None, Form()] = None,
) -> ImportPreviewResponse:
    use_cases.get_project().execute(user_id, ProjectId(project_id))
    if (import_mode == "RESOURCE") != (resource is not None) or (
        resource is not None and resource not in SCHEMAS
    ):
        raise InvalidValue("Укажите поддерживаемый тип ресурса", field="resource")
    _, extension, content = read_upload(file)
    try:
        columns = table_columns(content, extension, "rows" if resource else "entries")
    except (ValueError, CalamineError, BadZipFile, RecursionError, OverflowError) as error:
        raise InvalidValue(str(error), field="file") from error
    if resource is None:
        fields = list(ImportedEntry.model_fields)
        required = [name for name, field in ImportedEntry.model_fields.items() if field.is_required()]
    else:
        create, update = SCHEMAS[resource]
        fields = ["id", *dict.fromkeys([*create.model_fields, *update.model_fields])]
        required = [name for name, field in create.model_fields.items() if field.is_required()]
    return ImportPreviewResponse(columns=columns, fields=fields, required=required)


@router.post("/projects/{project_id}/imports")
def import_schedule(
    project_id: UUID,
    file: UploadFile,
    import_mode: Annotated[Literal["SCHEDULE", "RESOURCE", "PROJECT"], Form()],
    user_id: CurrentUserDep,
    use_cases: UseCasesDep,
    mapping: Annotated[str | None, Form()] = None,
    resource: Annotated[str | None, Form()] = None,
) -> ScheduleImportResponse:
    project = ProjectId(project_id)
    if import_mode == "PROJECT":
        name, extension, content = read_project_archive(file)
    else:
        name, extension, content = read_upload(file)
    if (import_mode == "RESOURCE") != (resource is not None):
        raise InvalidValue("Тип ресурса задаётся только при RESOURCE", field="resource")
    if import_mode == "PROJECT" and mapping is not None:
        raise InvalidValue("Архив проекта использует фиксированную схему", field="mapping")
    try:
        columns = TypeAdapter(dict[str, str]).validate_json(mapping) if mapping is not None else {}
    except ValidationError as error:
        raise InvalidValue(
            "Ожидается JSON-объект сопоставления столбцов", field="mapping"
        ) from error
    validate_mapping(columns)
    mime = file.content_type or "application/octet-stream"
    upload = Upload(name, extension, content, mime)
    if import_mode == "PROJECT":
        result = use_cases.import_project().execute(
            user_id,
            project,
            upload,
            lambda ids, destination: prepare_project(content, ids, destination, user_id),
        )
    elif resource is not None:
        result = use_cases.import_resources().execute(
            user_id,
            project,
            upload,
            resource,
            lambda: resource_rows(content, extension, resource, columns),
        )
    else:
        schedule = use_cases.import_schedule().execute(
            user_id,
            project,
            name,
            extension,
            content,
            mime,
            lambda: parse_schedule(content, extension, columns),
        )
        return ScheduleImportResponse.of(schedule)
    return ScheduleImportResponse.model_validate(result, from_attributes=True)
