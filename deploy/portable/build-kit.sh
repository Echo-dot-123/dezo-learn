#!/usr/bin/env bash
# 在本机（项目根目录）构建可迁移的部署包 kit。
# 用法：bash deploy/portable/build-kit.sh [数据快照目录] [输出目录]
#   数据快照目录默认 snapshots/latest（里面要有 db.sql.gz 和 files.tgz）；
#   输出目录默认 deploy/portable/dist/。
# 需要在项目根目录运行（或任意目录，脚本自动定位项目根）。
set -euo pipefail
HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
ROOT="$(cd "$HERE/../.." && pwd)"
SNAP="${1:-$ROOT/snapshots/latest}"
OUT="${2:-$HERE/dist}"
[ -d "$SNAP" ] || { echo "找不到数据快照目录：$SNAP" >&2; exit 2; }
[ -s "$SNAP/db.sql.gz" ] || { echo "快照里缺 db.sql.gz：$SNAP" >&2; exit 2; }
[ -s "$SNAP/files.tgz" ] || { echo "快照里缺 files.tgz：$SNAP" >&2; exit 2; }
STAMP="$(date +%Y%m%d)"
KIT="$OUT/study-dezo-kit-$STAMP"
rm -rf "$KIT" "$OUT/study-dezo-kit-$STAMP.tgz" && mkdir -p "$KIT"
echo "[kit] 打包代码 code.tgz ..."
tar -czf "$KIT/code.tgz" -C "$ROOT" \
  --exclude='./snapshots' --exclude='./var' --exclude='./deploy/portable/dist' \
  --exclude='__pycache__' --exclude='*.pyc' --exclude='.pytest_cache' --exclude='./.env' \
  .
cp "$SNAP/db.sql.gz" "$SNAP/files.tgz" "$KIT/"
cp "$HERE/deploy.sh" "$KIT/deploy.sh"
cp "$HERE/README.md" "$KIT/README.md"
chmod +x "$KIT/deploy.sh"
echo "[kit] 写 SHA256SUMS ..."
( cd "$KIT" && sha256sum code.tgz db.sql.gz files.tgz deploy.sh README.md > SHA256SUMS )
( cd "$OUT" && tar -czf "study-dezo-kit-$STAMP.tgz" "study-dezo-kit-$STAMP" )
cat "$KIT/SHA256SUMS"
rm -rf "$KIT"
echo "[kit] 完成：$OUT/study-dezo-kit-$STAMP.tgz"
ls -la "$OUT/study-dezo-kit-$STAMP.tgz"
