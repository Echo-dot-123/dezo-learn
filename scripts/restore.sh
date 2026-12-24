#!/usr/bin/env bash
# study-dezo 恢复：把 backup.sh 产生的备份恢复到目标数据库与目标存储目录。
#
# 用法：
#   DATABASE_URL=<目标库连接串> STORAGE_ROOT=<目标存储目录> scripts/restore.sh <备份目录> [--force]
#
# 安全保护：
#   - 先校验 SHA256SUMS，不通过则中止；
#   - 目标库已有表、或目标存储已有文件时拒绝执行，除非显式 --force（--force 会先清空）；
#   - 恢复前请确保 web 与 worker 已停止，恢复后再启动。
set -euo pipefail
umask 077

SRC="${1:-}"; FORCE="${2:-}"
[ -n "$SRC" ] && [ -d "$SRC" ] || { echo "用法: restore.sh <备份目录> [--force]" >&2; exit 2; }
: "${DATABASE_URL:?需要目标 DATABASE_URL}"
: "${STORAGE_ROOT:?需要目标 STORAGE_ROOT}"
PYTHON="${PYTHON:-python3}"
BIN="${MYSQL_BIN_DIR:+$MYSQL_BIN_DIR/}"
HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
eval "$("$PYTHON" "$HERE/dburl.py" "$DATABASE_URL")"
MYSQL=("${BIN}mysql" --host="$DB_HOST" --port="$DB_PORT" --user="$DB_USER" --default-character-set=utf8mb4)

echo "[restore] 校验备份完整性"
( cd "$SRC" && sha256sum -c SHA256SUMS )

TABLES="$("${MYSQL[@]}" -N -e "SELECT COUNT(*) FROM information_schema.tables WHERE table_schema='$DB_NAME'")"
EXISTING_FILES=0
[ -d "$STORAGE_ROOT/files" ] && EXISTING_FILES="$(find "$STORAGE_ROOT/files" -type f | wc -l)"
if { [ "$TABLES" -gt 0 ] || [ "$EXISTING_FILES" -gt 0 ]; } && [ "$FORCE" != "--force" ]; then
  echo "拒绝执行：目标库 $DB_NAME 已有 $TABLES 张表，目标存储已有 $EXISTING_FILES 个文件。" >&2
  echo "确认要覆盖请加 --force（会先清空目标库与 files 目录）。" >&2
  exit 3
fi

if [ "$FORCE" = "--force" ]; then
  echo "[restore] --force：清空目标库与存储"
  "${MYSQL[@]}" -e "DROP DATABASE IF EXISTS \`$DB_NAME\`; CREATE DATABASE \`$DB_NAME\` CHARACTER SET utf8mb4 COLLATE utf8mb4_0900_ai_ci"
  rm -rf "$STORAGE_ROOT/files"
fi

echo "[restore] 恢复数据库 $DB_NAME"
gunzip -c "$SRC/db.sql.gz" | "${MYSQL[@]}" "$DB_NAME"

echo "[restore] 恢复存储文件到 $STORAGE_ROOT"
mkdir -p "$STORAGE_ROOT"; chmod 700 "$STORAGE_ROOT"
tar -C "$STORAGE_ROOT" -xzf "$SRC/storage.tar.gz"
mkdir -p "$STORAGE_ROOT/tmp" "$STORAGE_ROOT/work"

echo "[restore] 完成。表数量: $("${MYSQL[@]}" -N -e "SELECT COUNT(*) FROM information_schema.tables WHERE table_schema='$DB_NAME'")，文件数量: $(find "$STORAGE_ROOT/files" -type f | wc -l)"
echo "[restore] 下一步：启动 web 与 worker，登录后台并打开一篇含图片的文章验证。"
