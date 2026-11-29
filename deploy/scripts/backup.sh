#!/bin/bash
# 润泽AI平台 - 数据备份脚本
# crontab: 0 3 * * * /opt/rz-ai/deploy/scripts/backup.sh >> /var/log/rz-backup.log 2>&1

set -e
DATE=$(date +%Y%m%d)
BACKUP_ROOT=/mnt/backup_disk/backups
MONGO_USER="${MONGO_BACKUP_USER:-rzai_app}"
MONGO_PASS="${MONGO_BACKUP_PASS:?请设置 MONGO_BACKUP_PASS 环境变量}"
# 用户建在 **admin** 库（见 config/mongodb_conn.py 的 authSource=admin）。
# 这里曾默认 rz_ai_platform → mongodump 报 Authentication failed，而 set -e 让后面
# 所有段落（PG / 宿主目录 / 卷）一次都没跑过 —— 2026-07 到 2026-10 期间等于零备份。
MONGO_AUTH_DB="${MONGO_BACKUP_AUTH_DB:-admin}"

# 失败时标出是哪一段挂的：trap 只在退出前多打一行，工具自己的报错仍原样留在日志里
trap 'echo "[失败] 第 $LINENO 行，备份未完成 $(date)"' ERR

mkdir -p "$BACKUP_ROOT/mongodb" "$BACKUP_ROOT/docker_volumes"

echo "========== 备份开始 $(date) =========="

# ---- MongoDB ----
MONGO_FILE="mongo_${DATE}.archive.gz"
echo "[MongoDB] 导出..."
docker exec rz-mongodb mongodump \
  --username "$MONGO_USER" --password "$MONGO_PASS" \
  --authenticationDatabase "$MONGO_AUTH_DB" \
  --gzip --archive="/tmp/$MONGO_FILE"
# 自检：archive 能读出来才算备份可用（只验证可读性，不写数据）。
# 必须在容器里那份删掉之前跑，且是对容器内的路径做校验。
docker exec rz-mongodb mongorestore \
  --username "$MONGO_USER" --password "$MONGO_PASS" \
  --authenticationDatabase "$MONGO_AUTH_DB" \
  --gzip --archive="/tmp/$MONGO_FILE" --dryRun > /dev/null 2>&1 || {
    echo "[MongoDB] 自检失败：archive 不可读"; exit 1; }
docker cp "rz-mongodb:/tmp/$MONGO_FILE" "$BACKUP_ROOT/mongodb/$MONGO_FILE"
docker exec rz-mongodb rm "/tmp/$MONGO_FILE"
echo "[MongoDB] 完成: $BACKUP_ROOT/mongodb/$MONGO_FILE ($(du -h $BACKUP_ROOT/mongodb/$MONGO_FILE | cut -f1))"

# ---- Docker Volumes (本机) ----
# 只打命名卷；2026-10-21 起 PG 数据已改 bind mount 到 /data/rz-ai/postgres，
# 由下面 PostgreSQL 段的 pg_dump 负责 —— 不要对运行中的数据目录做 tar（快照不一致、恢复不回来）。
echo "[Docker Volumes] 备份..."
docker run --rm \
  -v "/var/lib/docker/volumes:/volumes:ro" \
  -v "$BACKUP_ROOT/docker_volumes:/backup" \
  alpine sh -c "cd /volumes && tar czf /backup/volumes_${DATE}.tar.gz rz-* 2>/dev/null" || true

# ---- 宿主目录：分析数据 / 用户上传 / 讲解视频产物 ----
# 这块**不在命名卷里**（`backend_analysis` 已改成宿主目录挂载，见 docker-compose.yaml），
# 上面的 `rz-*` 卷打包覆盖不到它——漏了这段，用户上传的 PPT、分析数据集、全部视频产物
# 就都没有备份。
#
# **必须用容器（root）打包，不能用宿主 shell 的 tar**：这个目录里混着**容器以 root 创建**的
# 文件（LibreOffice profile 的 `.cache` 等），宿主用户读不了 → `tar` 直接报 permission denied，
# 而本脚本有 `set -e` → **每天的定时备份会静默失败**（实测同源的构建失败就是这么暴露的）。
# 用 alpine 以 root 读宿主目录（:`ro`），与上面的卷备份同一套路。
ANALYSIS_DIR="${ANALYSIS_DATA_DIR:-/opt/rz-ai/data/analysis}"
echo "[宿主目录] 备份 $ANALYSIS_DIR ..."
if [ -d "$ANALYSIS_DIR" ]; then
  mkdir -p "$BACKUP_ROOT/host_dirs"
  docker run --rm \
    -v "$(dirname "$ANALYSIS_DIR"):/src:ro" \
    -v "$BACKUP_ROOT/host_dirs:/backup" \
    alpine tar czf "/backup/analysis_${DATE}.tar.gz" -C /src "$(basename "$ANALYSIS_DIR")"
  echo "[宿主目录] 完成: $BACKUP_ROOT/host_dirs/analysis_${DATE}.tar.gz ($(du -h "$BACKUP_ROOT/host_dirs/analysis_${DATE}.tar.gz" | cut -f1))"
else
  echo "[宿主目录] 跳过：$ANALYSIS_DIR 不存在"
fi

# ---- PostgreSQL ----
# **两个库都要**：rz_ai_platform（Agent 会话/定时任务/权限，约 137 MB）与
# dcim（DCIM 配置与点位历史，约 14 GB）。此前只倒前者，最大、最容易撑盘的那个库
# 从未进过备份。用自定义格式（-Fc）：自带压缩，且 pg_restore 可选择性恢复。
mkdir -p "$BACKUP_ROOT/postgres"
for DB in rz_ai_platform dcim; do
  PG_FILE="pg_${DB}_${DATE}.dump"
  echo "[PostgreSQL] 导出 $DB ..."
  docker exec rz-postgres pg_dump -U rz_ai -Fc "$DB" > "$BACKUP_ROOT/postgres/$PG_FILE"
  # 自检：能从 dump 里列出目录才说明文件没写坏
  docker run --rm -v "$BACKUP_ROOT/postgres:/b:ro" postgres:16-alpine \
    pg_restore -l "/b/$PG_FILE" > /dev/null || {
      echo "[PostgreSQL] 自检失败：$PG_FILE 不可读"; exit 1; }
  echo "[PostgreSQL] 完成: $PG_FILE ($(du -h "$BACKUP_ROOT/postgres/$PG_FILE" | cut -f1))"
done

# ---- 清理过期备份 ----
MONGO_RETENTION=7
VOLUME_RETENTION=3
PG_AI_RETENTION=7         # 小库，留久一点
PG_DCIM_RETENTION=3       # 14 GB 全量，3 份足够；DCIM 定义数据可从上游重推
echo "[清理] Mongo ${MONGO_RETENTION} 天, Docker 卷 ${VOLUME_RETENTION} 天," \
     "rz_ai_platform ${PG_AI_RETENTION} 天, dcim ${PG_DCIM_RETENTION} 天..."
find "$BACKUP_ROOT/mongodb" -name "mongo_*.archive*" -mtime "+${MONGO_RETENTION}" -delete
find "$BACKUP_ROOT/docker_volumes" -name "*.tar.gz" -mtime "+${VOLUME_RETENTION}" -delete
find "$BACKUP_ROOT/host_dirs" -name "*.tar.gz" -mtime "+${VOLUME_RETENTION}" -delete
find "$BACKUP_ROOT/postgres" -name "pg_rz_ai_platform_*.dump" -mtime "+${PG_AI_RETENTION}" -delete
find "$BACKUP_ROOT/postgres" -name "pg_dcim_*.dump" -mtime "+${PG_DCIM_RETENTION}" -delete

echo "========== 备份完成 $(date) =========="
echo ""
