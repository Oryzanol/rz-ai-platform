#!/usr/bin/env bash
# 生产：创建 DCIM 接入所需 topic
#   - ems-config-space-rz / device-rz / point-rz：分区 3，保留 30 天（元数据，量小，便于重放/补数）
#   - ems-real-data-rz / ems-alarm-data-rz：阶段二再建（最少 3 分区，每 100 万点位 3 个、按 3 的倍数递增）
#
# 用法（在部署 Kafka 的机器上执行）：
#   bash deploy/kafka-prod/create_topics.sh [bootstrap] [--container <容器名>]
#     默认 bootstrap=localhost:9094、容器名 rz-dcim-kafka
set -euo pipefail

BOOTSTRAP="localhost:9094"
CONTAINER="rz-dcim-kafka"
for arg in "$@"; do
  case "$arg" in
    --container) shift; CONTAINER="$1" ;;
    --container=*) CONTAINER="${arg#*=}" ;;
    *) BOOTSTRAP="$arg" ;;
  esac
done

PARTITIONS=3
RETENTION_MS=$((30 * 24 * 3600 * 1000))   # 30 天
CONF="/etc/kafka/secrets/client.properties"
TOPICS=(ems-config-space-rz ems-config-device-rz ems-config-point-rz)

run() { docker exec "$CONTAINER" "$@"; }

for t in "${TOPICS[@]}"; do
  echo "== 创建 topic: $t (partitions=$PARTITIONS, retention=30d)"
  run /opt/kafka/bin/kafka-topics.sh \
    --bootstrap-server "$BOOTSTRAP" --command-config "$CONF" \
    --create --if-not-exists --topic "$t" \
    --partitions "$PARTITIONS" --replication-factor 1 \
    --config "retention.ms=${RETENTION_MS}"
done

echo "== 当前 topic 与保留期 =="
run /opt/kafka/bin/kafka-topics.sh --bootstrap-server "$BOOTSTRAP" --command-config "$CONF" --list
run /opt/kafka/bin/kafka-configs.sh --bootstrap-server "$BOOTSTRAP" --command-config "$CONF" \
  --describe --entity-type topics | grep -E 'Topic:|retention.ms' || true
