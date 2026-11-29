"""Run the API, compiled frontend, dispatcher, Worker and browser on the demo stack."""

import os
import socket
import subprocess
import sys
import time
from contextlib import ExitStack
from functools import partial
from pathlib import Path
from urllib.request import urlopen

from confluent_kafka import KafkaError, KafkaException
from confluent_kafka.admin import AdminClient, NewTopic

root = Path(__file__).resolve().parents[2]
scripts = Path(__file__).resolve().parent
backend = Path(os.environ.get("PERF_BACKEND_DIR", root / "backend")).resolve()
work = root / ".venv" / "perf-demo"
env = os.environ | {
    "APP_ENV": "development",
    "REFRESH_COOKIE_SECURE": "false",
    "DATABASE_URL": "postgresql+psycopg://perf:perf-local@127.0.0.1:15432/perf",
    "REDIS_URL": "redis://127.0.0.1:16379/0",
    "KAFKA_BOOTSTRAP_SERVERS": "127.0.0.1:19092",
    "MINIO_ENDPOINT": "127.0.0.1:19000",
    "MINIO_ACCESS_KEY": "perf-local",
    "MINIO_SECRET_KEY": "perf-local-minio",
    "PERF_DEMO_DIR": str(work),
    "PYTHONPATH": str(backend),
    "PYTHONIOENCODING": "utf-8",
}


def wait_for(label, check, processes=()):
    deadline = time.monotonic() + 30
    while time.monotonic() < deadline:
        for service, process in processes:
            if process.poll() is not None:
                raise RuntimeError(
                    f"{label}: {service} exited with {process.returncode}"
                )
        try:
            if check():
                return
        except OSError:
            pass
        time.sleep(0.1)
    raise TimeoutError(f"{label} did not become ready")


def tcp_ready(port):
    with socket.create_connection(("127.0.0.1", port), timeout=1):
        return True


def http_ready(url):
    with urlopen(url, timeout=1) as response:
        return response.status == 200


def stop(process):
    if process.poll() is None:
        process.terminate()
        try:
            process.wait(timeout=5)
        except subprocess.TimeoutExpired:
            process.kill()
            process.wait()


def ensure_topic():
    name = "schedule.jobs"
    client = AdminClient({"bootstrap.servers": env["KAFKA_BOOTSTRAP_SERVERS"]})
    try:
        client.create_topics([NewTopic(name, num_partitions=1, replication_factor=1)])[
            name
        ].result(timeout=15)
    except KafkaException as error:
        if error.args[0].code() != KafkaError.TOPIC_ALREADY_EXISTS:
            raise


def main():
    work.mkdir(parents=True, exist_ok=True)
    (work / "phase.txt").write_text("none", encoding="ascii")
    (work / "events.jsonl").write_text("", encoding="utf-8")
    for port in (15432, 16379, 19092, 19000):
        wait_for(f"TCP {port}", partial(tcp_ready, port))
    ensure_topic()
    subprocess.run(
        [sys.executable, "-m", "alembic", "upgrade", "head"],
        cwd=backend,
        env=env,
        check=True,
    )
    with ExitStack() as stack:
        processes = []
        for label, args in (
            ("api", [sys.executable, str(scripts / "probe.py"), "api"]),
            ("frontend", ["node", str(scripts / "serve.mjs")]),
            ("delivery", [sys.executable, "-m", "app.bootstrap.delivery"]),
            ("worker", [sys.executable, str(scripts / "probe.py"), "worker"]),
        ):
            log = stack.enter_context((work / f"{label}.log").open("wb"))
            process = subprocess.Popen(
                args, cwd=backend, env=env, stdout=log, stderr=subprocess.STDOUT
            )
            processes.append((label, process))
            stack.callback(stop, process)
        wait_for("API", lambda: http_ready("http://127.0.0.1:58000/health"), processes)
        wait_for("frontend", lambda: http_ready("http://127.0.0.1:55173"), processes)
        subprocess.run(
            ["node", str(scripts / "measure.mjs"), *sys.argv[1:]],
            cwd=root,
            env=env,
            check=True,
        )


if __name__ == "__main__":
    main()
