#!/usr/bin/env bash
# study-dezo 联合备份：MySQL 数据 + 私有存储文件（原文件与图片）。
#
# 一致性流程：停止后台写入与转换 → 导出数据库并打包文件 → 恢复服务。
#
# 必需环境变量：
#   DATABASE_URL   与应用相同的连接串（通常来自 /etc/study-dezo/env，可 `set -a; . /etc/study-dezo/env; set +a`）
#   STORAGE_ROOT   私有存储目录（绝对路径）
#   BACKUP_DIR     备份输出目录（应位于另一块盘/另一台机器；目录权限会被设为 700）
# 可选：
#   KEEP_DAYS=7                      保留天数（超过的旧备份会被删除）
#   STOP_CMD / START_CMD             停止/启动写入方的命令，例如
#                                    STOP_CMD="systemctl stop study-dezo-worker study-dezo-web"
#                                    START_CMD="systemctl start study-dezo-web study-dezo-worker"
#   MYSQL_BIN_DIR                    mysqldump 所在目录（默认从 PATH 查找）
#   PYTHON                           python 解释器（默认 python3）
set -euo pipefail
umask 077

: "${DATABASE_URL:?需要 DATABASE_URL}"
: "${STORAGE_ROOT:?需要 STORAGE_ROOT}"
: "${BACKUP_DIR:?需要 BACKUP_DIR}"
KEEP_DAYS="${KEEP_DAYS:-7}"
PYTHON="${PYTHON:-python3}"
BIN="${MYSQL_BIN_DIR:+$MYSQL_BIN_DIR/}"
HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"

[ -d "$STORAGE_ROOT/files" ] || { echo "错误：$STORAGE_ROOT/files 不存在，STORAGE_ROOT 是否正确？" >&2; exit 1; }
eval "$("$PYTHON" "$HERE/dburl.py" "$DATABASE_URL")"

STAMP="$(date -u +%Y%m%dT%H%M%SZ)"
DEST="$BACKUP_DIR/study-dezo-$STAMP"
mkdir -p "$BACKUP_DIR"; chmod 700 "$BACKUP_DIR"
mkdir "$DEST"

restart() {
  if [ -n "${START_CMD:-}" ]; then echo "[backup] 恢复服务: $START_CMD"; bash -c "$START_CMD" || echo "[backup] 警告：服务启动命令失败，请立即手动检查！" >&2; fi
}
cleanup_on_error() { rc=$?; if [ $rc -ne 0 ]; then echo "[backup] 失败（退出码 $rc），删除不完整备份 $DEST" >&2; rm -rf "$DEST"; fi; restart; exit $rc; }
trap cleanup_on_error EXIT

if [ -n "${STOP_CMD:-}" ]; then echo "[backup] 停止写入方: $STOP_CMD"; bash -c "$STOP_CMD"; fi

echo "[backup] 导出数据库 $DB_NAME"
"${BIN}mysqldump" --host="$DB_HOST" --port="$DB_PORT" --user="$DB_USER" \
  --single-transaction --routines --triggers --default-character-set=utf8mb4 \
  --set-gtid-purged=OFF --no-tablespaces "$DB_NAME" | gzip -9 > "$DEST/db.sql.gz"

echo "[backup] 打包存储文件（不含 tmp/work 临时目录）"
tar -C "$STORAGE_ROOT" -czf "$DEST/storage.tar.gz" files

( cd "$DEST" && sha256sum db.sql.gz storage.tar.gz > SHA256SUMS )
{
  echo "created_utc=$STAMP"
  echo "database=$DB_NAME"
  echo "files_count=$(find "$STORAGE_ROOT/files" -type f | wc -l)"
  echo "db_bytes=$(stat -c %s "$DEST/db.sql.gz")"
  echo "storage_bytes=$(stat -c %s "$DEST/storage.tar.gz")"
} > "$DEST/MANIFEST"

trap - EXIT
restart

echo "[backup] 清理 ${KEEP_DAYS} 天前的备份"
find "$BACKUP_DIR" -maxdepth 1 -type d -name 'study-dezo-*' -mtime "+$KEEP_DAYS" -print -exec rm -rf {} +

echo "[backup] 完成: $DEST"
cat "$DEST/MANIFEST"
