import json
import subprocess
from collections import Counter
from pathlib import Path
from uuid import UUID

from app.api.schemas.academic import GroupRequest, SubjectRequest, TeacherRequest
from app.api.schemas.academic_resources import RoomRequest, WorkloadRequest
from app.api.schemas.projects import CreateProjectRequest
from app.api.schemas.schedule_import import parse_schedule
from app.domain.projects.settings import ProjectSettings


def test_demo_seed_matches_backend_contract():
    script = '''
import { randomUUID } from "node:crypto";
import { seed } from "./seed.mjs";
const requests = [];
await seed(async (path, { data, form, expected = 201 }) => {
  const id = randomUUID();
  if (form) {
    const file = form.get("file");
    const entries = JSON.parse(await file.text());
    requests.push({ path, mode: form.get("import_mode"), entries, expected });
    return { imported_count: entries.length, schedule_ids: [id] };
  }
  requests.push({ path, data, id, expected });
  return { ...data, id };
});
console.log(JSON.stringify(requests));
'''
    result = subprocess.run(
        ["node", "--input-type=module", "-e", script],
        cwd=Path(__file__).resolve().parent,
        capture_output=True,
        text=True,
        check=True,
    )
    requests = json.loads(result.stdout)
    settings = ProjectSettings.default()
    expected_availability = {
        (week, day.value, "08:00", "18:00")
        for week, days in (
            ("ODD", settings.cycle.odd_week_days),
            ("EVEN", settings.cycle.even_week_days),
        )
        for day in days
    }
    projects = set()
    groups = {}
    subjects = {}
    counts = Counter()
    for request in requests:
        resource = request["path"].split("/")[-1]
        counts[resource] += 1
        if resource == "projects":
            CreateProjectRequest.model_validate(request["data"])
            projects.add(UUID(request["id"]))
            continue

        project_id = UUID(request["path"].split("/")[2])
        assert project_id in projects
        if resource == "imports":
            assert request["mode"] == "SCHEDULE"
            assert request["expected"] == 200
            entries, issues = parse_schedule(json.dumps(request["entries"]).encode(), "json", {})
            assert not issues
            assert len(entries) == 120
        elif resource == "groups":
            GroupRequest.model_validate(request["data"]).to_availability()
            groups[UUID(request["id"])] = project_id
        elif resource == "subjects":
            SubjectRequest.model_validate(request["data"])
            subjects[UUID(request["id"])] = project_id
        elif resource == "workloads":
            workload = WorkloadRequest.model_validate(request["data"])
            workload.to_draft()
            assert groups[workload.group_id] == subjects[workload.subject_id] == project_id
        else:
            if resource == "rooms":
                model = RoomRequest.model_validate(request["data"])
            else:
                assert resource == "teachers"
                model = TeacherRequest.model_validate(request["data"])
                assert all(
                    subjects[item.subject_id] == project_id for item in model.capabilities
                )
            model.to_draft()
            assert len(model.availability) == len(expected_availability) == 12
            assert {
                (
                    item.week,
                    item.weekday.value,
                    item.start_time.strftime("%H:%M"),
                    item.end_time.strftime("%H:%M"),
                )
                for item in model.availability
            } == expected_availability
    assert counts == {
        "projects": 12, "rooms": 7, "groups": 13, "subjects": 13,
        "teachers": 13, "workloads": 13, "imports": 4,
    }
