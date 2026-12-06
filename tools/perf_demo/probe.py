"""Measurement-only entry points for the real API and Scheduler Worker."""

import json
import os
import sys
import time
from pathlib import Path

from sqlalchemy import create_engine, event, text

from app.application.scheduling.processing import JobSolverControl, ProcessJob
from app.bootstrap.worker import main as run_worker
from app.domain.scheduling.job import JobStatus
from app.domain.scheduling.solver import SolverStatus
from app.infrastructure import solver_process
from app.infrastructure.job_state import RedisJobStateStore
from app.infrastructure.persistence.job_problem import SqlJobProblemSource
from app.infrastructure.persistence.repositories.jobs import SqlJobRepository
from app.infrastructure.persistence.uow import SqlUnitOfWork

directory = Path(os.environ["PERF_DEMO_DIR"])
active_job = None
acted = set()
real_child_run = solver_process._run
trace_codes = {
    ProcessJob._calculate.__code__: "calculate",
    ProcessJob._finish.__code__: "finish",
}


def record(event, job_id, **details):
    line = json.dumps(
        {
            "event": event,
            "job_id": str(job_id),
            "ms": time.time_ns() / 1_000_000,
            **details,
        }
    )
    # Each process opens in append mode and writes one line per event.
    with (directory / "events.jsonl").open("a", encoding="utf-8") as output:
        output.write(line + "\n")


def requested_phase():
    return (directory / "phase.txt").read_text(encoding="ascii").strip()


def gate(job_id, phase, session=None):
    if requested_phase() != phase:
        return
    record("phase", job_id, phase=phase)
    release = directory / f"release-{job_id}"
    deadline = time.monotonic() + 20
    lock_pid = (
        session.execute(text("SELECT pg_backend_pid()")).scalar_one()
        if session
        else None
    )
    observer = (
        create_engine(os.environ["DATABASE_URL"]) if lock_pid is not None else None
    )
    observed = False
    try:
        while not release.exists():
            if time.monotonic() >= deadline:
                raise TimeoutError(
                    f"Measurement gate {phase} was not released for {job_id}"
                )
            if observer and not observed:
                with observer.connect() as connection:
                    observed = connection.scalar(
                        text(
                            "SELECT EXISTS (SELECT FROM pg_stat_activity "
                            "WHERE :pid = ANY(pg_blocking_pids(pid)))"
                        ),
                        {"pid": lock_pid},
                    )
                if observed:
                    record("postgres_lock_wait", job_id, phase=phase)
            time.sleep(0.005)
    finally:
        if observer:
            observer.dispose()


def action(job_id, kind):
    if job_id not in acted:
        acted.add(job_id)
        record("worker_action", job_id, kind=kind)


def traced_worker_exit(frame, event, unused):
    if event == "call":
        if frame.f_code in trace_codes:
            return traced_worker_exit
        return None
    if event == "line":
        current = frame.f_locals
        job = current["job"]
        if trace_codes[frame.f_code] == "calculate":
            result = current.get("result")
            if result is not None and result.status is SolverStatus.CANCELLED:
                action(job.id, "select_cancelled_result")
        elif current.get("status") is JobStatus.CANCELLED:
            action(job.id, "discard_uncommitted_result")
    return traced_worker_exit


def child_with_search_probe(solver, inputs, progress, stop, output):
    job_id = os.environ["PERF_PROBE_JOB"]
    original = solver_process._ChildControl.is_cancel_requested
    search_phase = requested_phase() == "search"
    entered = False

    def check(control):
        nonlocal entered
        caller = sys._getframe(1)
        if (
            search_phase
            and not entered
            and caller.f_globals["__name__"] == "app.scheduling.candidates"
            and caller.f_back.f_globals["__name__"] == "app.scheduling.search"
        ):
            entered = True
            gate(job_id, "search")
        return original(control)

    solver_process._ChildControl.is_cancel_requested = check
    real_child_run(solver, inputs, progress, stop, output)


def worker_probes():
    original_execute = ProcessJob.execute
    original_start = ProcessJob._start
    original_load = SqlJobProblemSource.load
    original_stop = JobSolverControl.stop
    original_receive = solver_process.SupervisedSolver._receive
    original_finish = ProcessJob._finish
    original_save = ProcessJob._save_variants
    original_commit = SqlUnitOfWork.commit

    def execute(self, message):
        global active_job
        active_job = message.job_id
        os.environ["PERF_PROBE_JOB"] = str(active_job)
        sys.settrace(traced_worker_exit)
        try:
            return original_execute(self, message)
        finally:
            sys.settrace(None)
            acted.discard(message.job_id)
            active_job = None
            del os.environ["PERF_PROBE_JOB"]

    def start(self, message):
        gate(message.job_id, "prepare")
        return original_start(self, message)

    def load(self, job):
        if requested_phase() != "snapshot":
            return original_load(self, job)
        engine = self._session_factory.kw["bind"]

        def after_select(connection, cursor, statement, parameters, context, many):
            if "schedule_job_inputs" in statement:
                gate(job.id, "snapshot")

        event.listen(engine, "after_cursor_execute", after_select)
        try:
            return original_load(self, job)
        finally:
            event.remove(engine, "after_cursor_execute", after_select)

    def stop(self):
        caller = sys._getframe(1)
        first = not self.is_cancel_requested()
        original_stop(self)
        if first and caller.f_code is ProcessJob._await_result.__code__:
            action(self.job_id, "stop_from_cancel_poll")

    def receive(pipe):
        value = original_receive(pipe)
        gate(active_job, "receive")
        return value

    def finish(self, job, status, **kwargs):
        gate(job.id, "finalize")
        if requested_phase() == "lock_wait":
            with self.uow:
                self.uow.jobs.get_for_update(job.project_id, job.id)
                gate(job.id, "lock_wait", self.uow._session)
        return original_finish(self, job, status, **kwargs)

    def save(self, job, result):
        gate(job.id, "save_result", self.uow._session)
        return original_save(self, job, result)

    def commit(self):
        frame = sys._getframe(1)
        finished = frame.f_locals.get("finished")
        result = original_commit(self)
        if (
            self._savepoint is None
            and finished is not None
            and isinstance(getattr(finished, "status", None), JobStatus)
        ):
            record("terminal_commit", finished.id, status=finished.status.value)
        return result

    ProcessJob.execute = execute
    ProcessJob._start = start
    SqlJobProblemSource.load = load
    JobSolverControl.stop = stop
    solver_process.SupervisedSolver._receive = staticmethod(receive)
    ProcessJob._finish = finish
    ProcessJob._save_variants = save
    SqlUnitOfWork.commit = commit
    solver_process._run = child_with_search_probe


def api_probes():
    original_request = RedisJobStateStore.request_cancel
    original_get = SqlJobRepository.get_owned_for_update

    def request(self, job_id):
        original_request(self, job_id)
        record("redis_flag", job_id)

    def get(self, job_id, owner_id):
        record("cancel_lock_enter", job_id)
        result = original_get(self, job_id, owner_id)
        record(
            "cancel_lock_return", job_id, status=result.status.value if result else None
        )
        return result

    RedisJobStateStore.request_cancel = request
    SqlJobRepository.get_owned_for_update = get


if __name__ == "__main__":
    if sys.argv[1] == "worker":
        worker_probes()
        run_worker()
    else:
        import uvicorn

        api_probes()
        uvicorn.run("app.main:app", host="127.0.0.1", port=58000)
