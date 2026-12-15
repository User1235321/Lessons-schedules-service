from uuid import UUID

from pydantic import TypeAdapter, ValidationError

from app.api.schemas import academic, academic_resources
from app.api.schemas.column_mapping import mapped_columns
from app.api.schemas.constraints import CreateConstraintRequest, UpdateConstraintRequest
from app.api.schemas.table_rows import import_rows
from app.api.schemas.transfer_values import check_nesting, check_storage_values, parse_nested_json
from app.application.import_export.resources import ResourceChange
from app.application.import_export.schedules import ImportIssue
from app.domain.shared.errors import InvalidValue

SCHEMAS = {
    "subjects": (academic.SubjectRequest, academic.SubjectUpdateRequest),
    # В импорте ресурсов группы и подгруппы идут отдельными строками.
    "groups": (academic.StudentGroupFields, academic.GroupUpdateRequest),
    "subgroups": (academic.SubgroupRequest, academic.SubgroupUpdateRequest),
    "teachers": (academic.TeacherRequest, academic.TeacherUpdateRequest),
    "rooms": (academic_resources.RoomRequest, academic_resources.RoomUpdateRequest),
    "streams": (academic_resources.StreamRequest, academic_resources.StreamUpdateRequest),
    "workloads": (academic_resources.WorkloadRequest, academic_resources.WorkloadUpdateRequest),
    "constraints": (CreateConstraintRequest, UpdateConstraintRequest),
}

_NESTED = {"capabilities", "availability", "preferences", "group_ids", "scope", "parameters"}
_INTERVAL_FIELDS = {"day": "weekday", "start": "start_time", "end": "end_time"}
_TABLE_INTEGER = TypeAdapter(int)


def _legacy_intervals(items: list) -> list:
    normalized = []
    for item in items:
        if not isinstance(item, dict):
            normalized.append(item)
            continue
        interval = dict(item)
        if _INTERVAL_FIELDS.keys() <= interval.keys() and not (
            set(_INTERVAL_FIELDS.values()) & interval.keys()
        ):
            for old, new in _INTERVAL_FIELDS.items():
                interval[new] = interval.pop(old)
        if interval.get("week") == "ANY":
            normalized.extend(dict(interval, week=week) for week in ("ODD", "EVEN"))
        else:
            normalized.append(interval)
    return normalized


def _normalize_resource_intervals(data: dict) -> dict:
    return {
        key: _legacy_intervals(value)
        if key in ("availability", "preferences") and isinstance(value, list)
        else value
        for key, value in data.items()
    }


def resource_change(resource: str, data: dict, existing_id: UUID | None) -> ResourceChange:
    create, update = SCHEMAS[resource]
    schema = update if existing_id is not None else create
    unknown = data.keys() - schema.model_fields.keys()
    if unknown:
        raise InvalidValue("Неизвестное поле ресурса", field=str(next(iter(unknown))))
    if not data:
        raise InvalidValue("Нет выбранных полей", field="mapping")
    check_nesting(data, "row")
    body = schema.model_validate(_normalize_resource_intervals(data))
    check_storage_values(body.model_dump(exclude_unset=True))
    if resource == "subjects":
        args = (body.name,)
    elif resource in ("groups", "subgroups"):
        args = (body.name, body.student_count, body.to_availability())
        if resource == "subgroups" and existing_id is None:
            args = (body.group_id, *args)
    else:
        args = (body.to_changes() if existing_id is not None else body.to_draft(),)
    return ResourceChange(resource, existing_id, args)


def resource_rows(content, extension, resource, mapping):
    for number, raw in import_rows(content, extension, "rows"):
        if isinstance(raw, ImportIssue):
            yield number, raw
            continue
        try:
            if not isinstance(raw, dict):
                raise InvalidValue("Ожидается объект с полями ресурса", field="row")
            values = mapped_columns(raw, mapping)
            identifier = values.pop("id", raw.get("id"))
            try:
                existing = UUID(str(identifier)) if identifier not in (None, "") else None
            except ValueError:
                raise InvalidValue("Некорректный UUID", field="id") from None
            if extension != "json":
                values = {k: v for k, v in values.items() if v not in ("", None)}
                if resource in ("groups", "subgroups") and "student_count" in values:
                    try:
                        values["student_count"] = _TABLE_INTEGER.validate_python(
                            values["student_count"]
                        )
                    except ValidationError as error:
                        raise InvalidValue(
                            error.errors()[0]["msg"], field="student_count"
                        ) from error
                for key in values.keys() & _NESTED:
                    if isinstance(values[key], str):
                        values[key] = parse_nested_json(values[key], key)
            yield number, resource_change(resource, values, existing)
        except ValidationError as error:
            for item in error.errors():
                yield number, ImportIssue(number, ".".join(map(str, item["loc"])), item["msg"])
        except InvalidValue as error:
            yield number, ImportIssue(number, error.field, error.message)
