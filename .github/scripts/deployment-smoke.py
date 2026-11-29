import json
import re
from http.cookies import SimpleCookie
from time import monotonic, sleep
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen
from uuid import uuid4


ORIGIN = "http://localhost:5173"


def request(path, *, method="GET", body=None, token=None, cookie=None, expected=200):
    headers = {"Accept": "application/json"}
    if body is not None:
        headers["Content-Type"] = "application/json"
    if token:
        headers["Authorization"] = f"Bearer {token}"
    if cookie:
        headers["Cookie"] = cookie
    data = json.dumps(body).encode() if body is not None else None
    try:
        http_request = Request(ORIGIN + path, data=data, headers=headers, method=method)
        with urlopen(http_request, timeout=10) as response:
            content = response.read().decode()
            assert response.status == expected, (path, response.status, content)
            if response.headers.get_content_type() == "application/json":
                content = json.loads(content)
            return content, response.headers
    except HTTPError as error:
        raise AssertionError(f"{method} {path}: {error.code} {error.read().decode()}") from error


def wait_for_api():
    deadline = monotonic() + 120
    while monotonic() < deadline:
        try:
            health, _ = request("/api/health")
        except (URLError, TimeoutError, AssertionError):
            sleep(1)
            continue
        if health == {"status": "ok"}:
            return
        sleep(1)
    raise AssertionError("Compose API did not become ready")


def register():
    body, headers = request(
        "/api/auth/register",
        method="POST",
        body={"email": f"compose-{uuid4().hex}@example.com", "password": "ComposeSmoke123"},
        expected=201,
    )
    assert body["access_token"]
    cookies = SimpleCookie(headers["Set-Cookie"])
    refresh = cookies["refresh_token"]
    assert refresh["path"] == "/api/auth"
    assert refresh["httponly"]
    assert refresh["secure"]
    refreshed, _ = request(
        "/api/auth/refresh", method="POST", cookie=f"refresh_token={refresh.value}"
    )
    return refreshed["access_token"]


def create(path, body, token, *, expected=201):
    result, _ = request(path, method="POST", body=body, token=token, expected=expected)
    return result


def prepare_project(token):
    project = create(
        "/api/projects",
        {
            "name": "Compose smoke",
            "odd_week_days": ["MONDAY"],
            "even_week_days": ["MONDAY"],
            "time_mode": "HOUR_START",
            "duration_mode": "UNIFORM",
            "duration_minutes": 60,
        },
        token,
    )
    base = f"/api/projects/{project['id']}"
    subject = create(f"{base}/subjects", {"name": "Mathematics"}, token)
    availability = [
        {"week": week, "weekday": "MONDAY", "start_time": "09:00", "end_time": "10:00"}
        for week in ("ODD", "EVEN")
    ]
    group = create(
        f"{base}/groups",
        {"name": "Group 1", "student_count": 20, "availability": availability},
        token,
    )
    create(
        f"{base}/teachers",
        {
            "full_name": "Test Teacher",
            "capabilities": [{"subject_id": subject["id"], "lesson_type": "LECTURE"}],
            "availability": availability,
        },
        token,
    )
    workload = create(
        f"{base}/workloads",
        {
            "subject_id": subject["id"],
            "group_id": group["id"],
            "lesson_type": "LECTURE",
            "lesson_format": "REMOTE",
            "occurrences_per_cycle": 1,
            "required_teacher_count": 1,
        },
        token,
    )
    return base, workload["id"]


def wait_for_result(job_id, token):
    deadline = monotonic() + 120
    while monotonic() < deadline:
        job, _ = request(f"/api/generation-jobs/{job_id}", token=token)
        if job["status"] == "COMPLETED":
            return
        assert job["status"] in {"QUEUED", "RUNNING"}, job
        sleep(1)
    raise AssertionError(f"Generation job {job_id} did not complete")


def verify_schedule(job_id, workload_id, token):
    schedules, _ = request(f"/api/generation-jobs/{job_id}/schedules", token=token)
    assert len(schedules) == 1, schedules
    schedule = schedules[0]
    assert schedule["source"] == "GENERATED", schedule
    assert schedule["job_id"] == job_id, schedule
    assert len(schedule["entries"]) == 1, schedule
    assert schedule["entries"][0]["workload_id"] == workload_id, schedule
    stored, _ = request(f"/api/schedules/{schedule['id']}", token=token)
    assert stored["id"] == schedule["id"], stored
    assert stored["entries"] == schedule["entries"], stored


def main():
    wait_for_api()
    index, _ = request("/")
    assert '<div id="root"></div>' in index
    script = re.search(r'src="(/assets/[^" ]+\.js)"', index)
    assert script, "Built JavaScript asset not found"
    asset, headers = request(script.group(1))
    assert asset and headers.get_content_type() in {"application/javascript", "text/javascript"}
    route, _ = request("/projects")
    assert route == index
    token = register()
    base, workload_id = prepare_project(token)
    job = create(f"{base}/generation-jobs", {"result_mode": "SINGLE"}, token, expected=202)
    wait_for_result(job["job_id"], token)
    verify_schedule(job["job_id"], workload_id, token)
    print(f"Compose generation chain succeeded: {job['job_id']}")


if __name__ == "__main__":
    main()
