from app.domain.shared.errors import InvalidValue


def validate_mapping(mapping: dict[str, str]) -> None:
    if len(set(mapping.values())) != len(mapping):
        raise InvalidValue("Два столбца сопоставлены одному полю", field="mapping")


def mapped_columns(raw: dict, mapping: dict[str, str]) -> dict:
    if not mapping:
        return dict(raw)
    return {mapping[key]: value for key, value in raw.items() if key in mapping}
