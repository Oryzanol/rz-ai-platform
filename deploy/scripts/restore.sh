#!/bin/bash
# 润泽AI平台 - 数据恢复脚本
# 用法: bash restore.sh 20260630

set -e
DATE="${1:?请指定备份日期，例如: bash restore.sh 20260630}"
BACKUP_ROOT=/mnt/backup_disk/backups
MONGO_USER="${MONGO_BACKUP_USER:-rzai_app}"
MONGO_PASS="${MONGO_BACKUP_PASS:?请设置 MONGO_BACKUP_PASS 环境变量}"
# 与 backup.sh 保持一致：用户建在 admin 库（config/mongodb_conn.py 的 authSource=admin）
MONGO_AUTH_DB="${MONGO_BACKUP_AUTH_DB:-admin}"

echo "========== 恢复备份 $DATE =========="
echo "警告: 将覆盖现有数据！"
read -p "确认恢复? (输入 yes 继续): " CONFIRM
if [ "$CONFIRM" != "yes" ]; then
  echo "已取消"
  exit 0
fi

# ---- 停止写入方 ----
# dcim-ingest 在另一个 compose 文件里（docker-compose.dcim-ingest.yaml），
# 恢复 dcim 库期间必须停掉，否则它会一边写一边被 --clean 删表
echo "[1/3] 停止后端与摄入服务..."
cd /opt/rz-ai/deploy
docker compose stop backend
docker stop rz-dcim-ingest 2>/dev/null || true

# ---- MongoDB 恢复 ----
MONGO_FILE="$BACKUP_ROOT/mongodb/mongo_${DATE}.archive.gz"
if [ -f "$MONGO_FILE" ]; then
  echo "[2/3] MongoDB 恢复..."
  docker cp "$MONGO_FILE" rz-mongodb:/tmp/restore.archive.gz
  docker exec rz-mongodb mongorestore \
    --username "$MONGO_USER" --password "$MONGO_PASS" \
    --authenticationDatabase "$MONGO_AUTH_DB" \
    --gzip --archive=/tmp/restore.archive.gz --drop
  docker exec rz-mongodb rm /tmp/restore.archive.gz
  echo "[2/3] MongoDB 恢复完成"
else
  echo "[2/3] MongoDB 备份文件不存在: $MONGO_FILE"
fi

# ---- PostgreSQL 恢复（两个库，自定义格式）----
# rz_ai_platform 是 Agent 会话/任务/权限；dcim 是 DCIM 配置与点位历史。
# 都要恢复：只回前者会让 DCIM 摄入层查不到空间/设备/点位定义。
for DB in rz_ai_platform dcim; do
  PG_FILE="$BACKUP_ROOT/postgres/pg_${DB}_${DATE}.dump"
  if [ -f "$PG_FILE" ]; then
    echo "[2/3] PostgreSQL 恢复 $DB ..."
    # 不加 --no-owner：dcim 的对象属主是角色 dcim，剥掉属主会让摄入进程失去权限
    docker exec -i rz-postgres pg_restore \
      -U rz_ai -d "$DB" --clean --if-exists < "$PG_FILE"
    echo "[2/3] PostgreSQL 恢复 $DB 完成"
  else
    echo "[2/3] PostgreSQL 备份文件不存在: $PG_FILE（跳过 $DB）"
  fi
done

# ---- 宿主目录：分析数据 / 用户上传 / 讲解视频产物 ----
# 这块不在命名卷里（见 docker-compose.yaml 的 backend_analysis 注释），恢复要单独做。
# 解到**父目录**即可原位还原（备份时就是按"父目录 + 最后一层目录名"打的包）。
# 与备份同理走容器：目录里混着容器以 root 建的目录/文件，宿主 shell 解不开（权限）。
ANALYSIS_DIR="${ANALYSIS_DATA_DIR:-/opt/rz-ai/data/analysis}"
HOST_DIR_PARENT="$(dirname "$ANALYSIS_DIR")"
HOST_TAR="$BACKUP_ROOT/host_dirs/analysis_${DATE}.tar.gz"
if [ -f "$HOST_TAR" ]; then
  echo "[2/3] 宿主目录恢复 $ANALYSIS_DIR ..."
  mkdir -p "$HOST_DIR_PARENT"
  docker run --rm \
    -v "$HOST_DIR_PARENT:/dst" \
    -v "$BACKUP_ROOT/host_dirs:/backup:ro" \
    alpine tar xzf "/backup/analysis_${DATE}.tar.gz" -C /dst
  echo "[2/3] 宿主目录恢复完成"
else
  echo "[2/3] 宿主目录备份文件不存在: $HOST_TAR（跳过；注意 rz-* 命名卷的备份本脚本不负责恢复）"
fi

# ---- 重启服务 ----
echo "[3/3] 启动服务..."
docker compose up -d
docker start rz-dcim-ingest 2>/dev/null || true
echo "========== 恢复完成 =========="
