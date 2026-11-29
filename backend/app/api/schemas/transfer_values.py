import json
from math import isfinite

from app.domain.shared.errors import InvalidValue

MAX_NESTING_DEPTH = 64


def check_nesting(value, field: str = "file", depth: int = 0) -> None:
    if depth > MAX_NESTING_DEPTH:
        raise InvalidValue("Слишком глубокая структура JSON", field=field)
    if isinstance(value, dict):
        for item in value.values():
            check_nesting(item, field, depth + 1)
    elif isinstance(value, (list, tuple)):
        for item in value:
            check_nesting(item, field, depth + 1)


def parse_nested_json(value: str, field: str):
    try:
        data = json.loads(value)
    except RecursionError:
        raise InvalidValue("Слишком глубокая структура JSON", field=field) from None
    except ValueError:
        raise InvalidValue("Ожидается JSON в ячейке", field=field) from None
    check_nesting(data, field)
    return data


def check_storage_values(value, field: str = "file") -> None:
    """PostgreSQL хранит UTF-8 без NUL и 32-битные целые для числовых полей проекта."""
    if isinstance(value, dict):
        for name, item in value.items():
            check_storage_values(name, field)
            check_storage_values(item, str(name))
    elif isinstance(value, (list, tuple)):
        for item in value:
            check_storage_values(item, field)
    elif isinstance(value, str):
        if "\x00" in value:
            raise InvalidValue("Текст содержит нулевой символ", field=field)
        try:
            value.encode("utf-8")
        except UnicodeEncodeError:
            raise InvalidValue("Некорректный символ Unicode", field=field) from None
    elif isinstance(value, float) and not isfinite(value):
        raise InvalidValue("Ожидается конечное число", field=field)
    elif isinstance(value, int) and not -(2**31) <= value < 2**31:
        raise InvalidValue("Значение выходит за диапазон целого числа", field=field)
