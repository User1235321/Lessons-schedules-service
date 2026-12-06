#!/bin/sh
set -eu

case "${1:-}" in
  start)
    # Set PERF_MINIO_IMAGE to use an already available MinIO image.
    if [ -z "${PERF_MINIO_IMAGE:-}" ]; then
      PERF_MINIO_IMAGE=lessons-schedules-perf-minio:local
      docker build -t "$PERF_MINIO_IMAGE" infra/minio
    fi
    docker run -d --name codex-perf-pg -p 127.0.0.1:15432:5432 \
      -e POSTGRES_DB=perf -e POSTGRES_USER=perf -e POSTGRES_PASSWORD=perf-local postgres:17-alpine
    docker run -d --name codex-perf-redis -p 127.0.0.1:16379:6379 redis:7-alpine
    docker run -d --name codex-perf-kafka -p 127.0.0.1:19092:9092 \
      -e CLUSTER_ID=MkU3OEVBNTcwNTJENDM2Qk -e KAFKA_NODE_ID=1 \
      -e KAFKA_PROCESS_ROLES=broker,controller \
      -e KAFKA_LISTENERS=CLIENT://:9092,INTERNAL://:29092,CONTROLLER://:9093 \
      -e KAFKA_ADVERTISED_LISTENERS=CLIENT://127.0.0.1:19092,INTERNAL://127.0.0.1:29092 \
      -e KAFKA_INTER_BROKER_LISTENER_NAME=INTERNAL -e KAFKA_CONTROLLER_LISTENER_NAMES=CONTROLLER \
      -e KAFKA_LISTENER_SECURITY_PROTOCOL_MAP=CLIENT:PLAINTEXT,INTERNAL:PLAINTEXT,CONTROLLER:PLAINTEXT \
      -e KAFKA_CONTROLLER_QUORUM_VOTERS=1@localhost:9093 \
      -e KAFKA_OFFSETS_TOPIC_REPLICATION_FACTOR=1 -e KAFKA_TRANSACTION_STATE_LOG_MIN_ISR=1 \
      -e KAFKA_TRANSACTION_STATE_LOG_REPLICATION_FACTOR=1 \
      -e KAFKA_GROUP_INITIAL_REBALANCE_DELAY_MS=0 apache/kafka:3.9.1
    docker run -d --name codex-perf-minio -p 127.0.0.1:19000:9000 \
      -e MINIO_ROOT_USER=perf-local -e MINIO_ROOT_PASSWORD=perf-local-minio \
      "$PERF_MINIO_IMAGE" server /data
    ;;
  stop)
    docker rm -f -v codex-perf-pg codex-perf-redis codex-perf-kafka codex-perf-minio
    ;;
  *)
    echo "Usage: sh tools/perf_demo/infra.sh start|stop" >&2
    exit 2
    ;;
esac
