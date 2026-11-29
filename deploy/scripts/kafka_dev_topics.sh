#!/usr/bin/env bash
# 本地 dev：创建 DCIM 接入所需的 topic（分区 3，保留 24h）
#
# 用法：
#   bash deploy/scripts/kafka_dev_topics.sh [bootstrap] [--sasl]
#     bootstrap 默认 localhost:9092（PLAINTEXT）；SASL 验收用 localhost:9094 --sasl
#
# 对应文档：ems-config-space-rz / ems-config-device-rz / ems-config-point-rz 各 3 分区；
#          ems-real-data-rz、ems-alarm-data-rz 阶段二再建。
set -euo pipefail

BOOTSTRAP="localhost:9092"
USE_SASL=0
for arg in "$@"; do
  case "$arg" in
    --sasl) USE_SASL=1 ;;
    *) BOOTSTRAP="$arg" ;;
  esac
done

CONTAINER="dcim-kafka-dev"
PARTITIONS=3
# 三类配置数据是**元数据**：量小、变化少 → 保留 30 天（远长于文档的 24h），便于重放/补数。
# 阶段二的 ems-real-data（实时数据）仍按 24h（量大）。
RETENTION_MS=$((30 * 24 * 3600 * 1000))
CLIENT_CONF="deploy/kafka-dev/sasl-client.properties"
CONF_ARGS=()

if [[ "$USE_SASL" == "1" ]]; then
  echo "== 使用 SASL_PLAINTEXT 连接（${BOOTSTRAP}）"
  if docker ps --format '{{.Names}}' | grep -qx "$CONTAINER"; then
    docker cp "$CLIENT_CONF" "$CONTAINER:/tmp/sasl-client.properties" >/dev/null
    CONF_ARGS=(--command-config /tmp/sasl-client.properties)
  else
    CONF_ARGS=(--command-config "$CLIENT_CONF")
  fi
fi

run() {
  if docker ps --format '{{.Names}}' | grep -qx "$CONTAINER"; then
    docker exec "$CONTAINER" "$@"
  else
    "$@"
  fi
}

TOPICS=(ems-config-space-rz ems-config-device-rz ems-config-point-rz)

for t in "${TOPICS[@]}"; do
  echo "== 创建 topic: $t (partitions=$PARTITIONS, retention=${RETENTION_MS}ms)"
  run /opt/kafka/bin/kafka-topics.sh \
    --bootstrap-server "$BOOTSTRAP" \
    "${CONF_ARGS[@]}" \
    --create --if-not-exists \
    --topic "$t" \
    --partitions "$PARTITIONS" \
    --replication-factor 1 \
    --config "retention.ms=${RETENTION_MS}"
done

# 阶段二（实时监控）预留，本阶段不创建：
#   ems-real-data：分区按“每 100 万点位 3 个分区、按 3 的倍数递增”

echo "== 当前 topic 列表 =="
run /opt/kafka/bin/kafka-topics.sh --bootstrap-server "$BOOTSTRAP" "${CONF_ARGS[@]}" --list
