import json
from io import BytesIO

import pytest
from odf.opendocument import OpenDocumentSpreadsheet
from odf.table import Table, TableCell, TableRow
from odf.text import P
from openpyxl import Workbook

from tests.api_calls import new_project, sign_in


def tabular_file(extension):
    rows = [["Название", "Число"], ["Группа", "15"]]
    if extension == "csv":
        return "Название;Число\nГруппа;15\n".encode("utf-8-sig")
    if extension == "json":
        return json.dumps({"rows": [{"Название": "Группа"}, {"Число": 15}]}).encode()
    output = BytesIO()
    if extension == "xlsx":
        workbook = Workbook()
        for row in rows:
            workbook.active.append(row)
        other = workbook.create_sheet("Другой")
        other.append(["Лишний столбец"])
        workbook.active = other
        workbook.save(output)
    else:
        document = OpenDocumentSpreadsheet()
        for name, records in (("Ресурсы", rows), ("Другой", [["Лишний столбец"]])):
            table = Table(name=name)
            document.spreadsheet.addElement(table)
            for row in records:
                record = TableRow()
                for value in row:
                    cell = TableCell(valuetype="string")
                    cell.addElement(P(text=value))
                    record.addElement(cell)
                table.addElement(record)
        document.save(output)
    return output.getvalue()


@pytest.mark.parametrize("extension", ["csv", "json", "xlsx", "ods"])
def test_preview_reads_columns_and_schema_without_storing_file(api, extension):
    owner = sign_in(api)
    project = new_project(api, owner)
    base = f"/projects/{project}"
    response = api.post(
        base + "/imports/preview",
        headers=owner,
        data={"import_mode": "RESOURCE", "resource": "groups"},
        files={"file": (f"groups.{extension}", tabular_file(extension))},
    )
    assert response.status_code == 200, response.text
    result = response.json()
    assert result["columns"] == ["Название", "Число"]
    assert set(result["fields"]) == {"id", "name", "student_count", "availability"}
    assert set(result["required"]) == {"name", "student_count"}
    assert api.get(base + "/files", headers=owner).json() == []
    assert api.get(base + "/groups", headers=owner).json() == []


def test_preview_rejects_unauthorized_access_and_invalid_input(api):
    owner, other = sign_in(api), sign_in(api, "other@example.org")
    project = new_project(api, owner)
    path = f"/projects/{project}/imports/preview"
    data = {"import_mode": "SCHEDULE"}
    file = {"file": ("schedule.csv", b"week,weekday\nODD,MONDAY")}
    assert api.post(path, data=data, files=file).status_code == 401
    assert api.post(path, headers=other, data=data, files=file).status_code == 404
    response = api.post(
        path, headers=owner, data=data, files={"file": ("broken.json", b"{")}
    )
    assert response.status_code == 422
    response = api.post(
        path, headers=owner, data=data, files={"file": ("duplicate.csv", b"a,a\n1,2")}
    )
    assert response.status_code == 422
    response = api.post(
        path,
        headers=owner,
        data={"import_mode": "RESOURCE", "resource": "unknown"},
        files=file,
    )
    assert response.status_code == 422
    response = api.post(path, headers=owner, data=data, files=file)
    assert response.status_code == 200
    assert set(response.json()["required"]) == {"week", "weekday", "start_time", "end_time"}


def test_project_schedule_list_is_owned_and_does_not_depend_on_file_history(api, container, monkeypatch):
    class MemoryObjects(dict):
        def put(self, key, data, *, content_type):
            self[key] = data

        def delete(self, key):
            self.pop(key, None)

    storage = MemoryObjects()
    monkeypatch.setattr(container, "object_storage", lambda: storage)
    owner, other = sign_in(api), sign_in(api, "other@example.org")
    project = new_project(api, owner)
    another = new_project(api, owner, "Другой проект")
    base = f"/projects/{project}"
    response = api.post(
        base + "/imports",
        headers=owner,
        data={"import_mode": "SCHEDULE"},
        files={"file": ("schedule.json", json.dumps([{
            "week": "ODD", "weekday": "MONDAY", "start_time": "09:00", "end_time": "10:00"
        }]))},
    )
    assert response.status_code == 200, response.text
    imported = response.json()
    schedule_id = imported["schedule_ids"][0]
    assert api.delete("/files/" + imported["file"]["id"], headers=owner).status_code == 204
    path = base + "/schedules"
    assert api.get(path).status_code == 401
    assert api.get(path, headers=other).status_code == 404
    result = api.get(path, headers=owner)
    assert result.status_code == 200
    assert [item["id"] for item in result.json()] == [schedule_id]
    assert "entries" not in result.json()[0]
    assert api.get(f"/projects/{another}/schedules", headers=owner).json() == []
