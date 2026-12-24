#!/usr/bin/env bash
# study-dezo（dezo学习小站）通用部署脚本：把项目部署到一台全新的 Ubuntu 服务器。
#
# 支持 Ubuntu 24.04（推荐）与 22.04；需要 root（sudo bash deploy.sh）。
# 用法：把发布包（kit）整个放到服务器任意目录，cd 进去后执行：
#     sudo bash deploy.sh
# 可选环境变量：
#     DOMAIN=notes.example.com     站点域名（DNS 的 A 记录要先指向这台服务器；换域名就改这里）
#     CERT_EMAIL=you@example.com  证书到期提醒邮箱（可空，则不带邮箱注册 Let's Encrypt）
#     SKIP_CERT=1               先不申请证书（只开 HTTP；之后不带 SKIP_CERT 重跑本脚本补上）
#     SITE_NAME=dezo学习小站     站点名
#     SITE_DESCRIPTION=个人学习文档整理
#     EMPTY_DB=1                不恢复备份数据，空库起步（仍会建库、跑迁移、建管理员）
# 输入文件（与 deploy.sh 同目录，缺省由 kit 的 SHA256SUMS 校验）：
#     code.tgz   项目代码（本地项目目录打包，含 wsgi.py / requirements.txt / app / migrations）
#     db.sql.gz  数据库备份（mysqldump 的 .sql 或 .sql.gz；没有则空库）
#     files.tgz  上传文件备份（storage 的 files 目录）
set -euo pipefail

KIT="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
DOMAIN="${DOMAIN:-notes.example.com}"
CERT_EMAIL="${CERT_EMAIL:-}"
SITE_NAME="${SITE_NAME:-dezo学习小站}"
SITE_DESCRIPTION="${SITE_DESCRIPTION:-个人学习文档整理}"
CODE_TGZ="${CODE_TGZ:-$KIT/code.tgz}"
DB_DUMP="${DB_DUMP:-$KIT/db.sql.gz}"
FILES_TGZ="${FILES_TGZ:-$KIT/files.tgz}"
APP=/opt/study-dezo
export DEBIAN_FRONTEND=noninteractive

say() { printf '\n\033[1m== %s\033[0m\n' "$*"; }
die() { printf '\n\033[31m失败：%s\033[0m\n' "$*" >&2; exit 1; }

[ "$(id -u)" = 0 ] || die "请用 root 运行：sudo bash $0"
[ -s "$CODE_TGZ" ] || die "缺少代码包：$CODE_TGZ"
if [ "${EMPTY_DB:-0}" != 1 ]; then
  for f in "$DB_DUMP" "$FILES_TGZ"; do [ -s "$f" ] || die "缺少数据备份：$f（要空库部署请加 EMPTY_DB=1）"; done
fi
if [ -f "$KIT/SHA256SUMS" ]; then
  say "0/11 校验发布包完整性"
  (cd "$KIT" && sha256sum -c SHA256SUMS) || die "发布包文件校验失败，请重新上传"
fi

say "1/11 安装系统软件"
apt-get update -qq
apt-get install -y -qq nginx mysql-server python3-venv python3-dev build-essential pkg-config \
  certbot curl ca-certificates rsync openssl gzip >/dev/null

say "2/11 准备 Python 3.12"
if python3 -c 'import sys; sys.exit(0 if sys.version_info[:2]==(3,12) else 1)' 2>/dev/null; then
  PY=python3
else
  echo "系统自带的不是 Python 3.12（项目只在 3.12 上验证过），改用 uv 安装。"
  if ! command -v uv >/dev/null; then curl -LsSf https://astral.sh/uv/install.sh | env UV_INSTALL_DIR=/usr/local/bin INSTALLER_NO_MODIFY_PATH=1 sh >/dev/null; fi
  env UV_PYTHON_INSTALL_DIR=/opt/python uv python install 3.12 >/dev/null
  chmod -R a+rX /opt/python
  PY="$(ls /opt/python/cpython-3.12*/bin/python3.12 | head -1)"
fi
echo "使用：$($PY --version)"

say "3/11 创建专用用户与目录"
systemctl stop study-dezo-web study-dezo-worker 2>/dev/null || true
id studydezo >/dev/null 2>&1 || useradd --system --create-home --home-dir "$APP" --shell /usr/sbin/nologin studydezo
mkdir -p "$APP" /var/lib/study-dezo/storage /etc/study-dezo /var/www/certbot
chown -R studydezo:studydezo "$APP" /var/lib/study-dezo
chmod 700 /var/lib/study-dezo /var/lib/study-dezo/storage

say "4/11 MySQL：只监听本机，建库与最小权限账号（随机新密码）"
cat > /etc/mysql/mysql.conf.d/99-study-dezo.cnf <<'EOF'
[mysqld]
bind-address = 127.0.0.1
mysqlx-bind-address = 127.0.0.1
EOF
systemctl enable --now mysql >/dev/null 2>&1
systemctl restart mysql
DB_PASS="$(openssl rand -hex 16)"
mysql <<SQL
CREATE DATABASE IF NOT EXISTS study_dezo CHARACTER SET utf8mb4 COLLATE utf8mb4_0900_ai_ci;
CREATE USER IF NOT EXISTS 'study_dezo'@'127.0.0.1' IDENTIFIED BY '$DB_PASS';
ALTER USER 'study_dezo'@'127.0.0.1' IDENTIFIED BY '$DB_PASS';
GRANT SELECT, INSERT, UPDATE, DELETE, CREATE, ALTER, DROP, INDEX, REFERENCES ON study_dezo.* TO 'study_dezo'@'127.0.0.1';
SQL

say "5/11 部署代码与依赖"
rm -rf "$APP/app.new" && mkdir -p "$APP/app.new"
tar xzf "$CODE_TGZ" -C "$APP/app.new"
[ -f "$APP/app.new/wsgi.py" ] || die "code.tgz 里没有 wsgi.py，包不对"
rm -rf "$APP/app" && mv "$APP/app.new" "$APP/app"
chown -R studydezo:studydezo "$APP/app"
[ -x "$APP/venv/bin/python" ] || sudo -u studydezo "$PY" -m venv "$APP/venv"
sudo -u studydezo "$APP/venv/bin/pip" install -q --upgrade pip
sudo -u studydezo "$APP/venv/bin/pip" install -q -r "$APP/app/requirements.txt"
sudo -u studydezo "$APP/venv/bin/pip" check

say "6/11 生成密钥与配置 /etc/study-dezo/env"
if [ "${SKIP_CERT:-0}" = 1 ]; then COOKIE_SECURE=false; else COOKIE_SECURE=true; fi  # 只有 HTTP 时必须关掉，否则登录 Cookie 发不出去
cat > /etc/study-dezo/env <<EOF
APP_ENV=production
SECRET_KEY=$(openssl rand -hex 32)
DATABASE_URL=mysql+pymysql://study_dezo:$DB_PASS@127.0.0.1:3306/study_dezo?charset=utf8mb4
STORAGE_ROOT=/var/lib/study-dezo/storage
MAX_DOCUMENT_BYTES=20971520
MAX_IMAGE_BYTES=5242880
MAX_PDF_PAGES=200
IMPORT_TIMEOUT_SECONDS=120
SESSION_COOKIE_SECURE=$COOKIE_SECURE
TRUSTED_PROXY_COUNT=1
SITE_NAME=$SITE_NAME
SITE_DESCRIPTION=$SITE_DESCRIPTION
EOF
chown root:studydezo /etc/study-dezo/env; chmod 640 /etc/study-dezo/env
flask_cli() { sudo -u studydezo bash -c "set -a; . /etc/study-dezo/env; set +a; cd $APP/app; $APP/venv/bin/flask --app wsgi:app $*"; }

say "7/11 初始化数据库与上传文件"
if [ "${EMPTY_DB:-0}" = 1 ] || [ ! -s "$DB_DUMP" ]; then
  echo "空库起步：执行迁移"
  flask_cli "db upgrade" 2>&1 | grep -E 'Running|Error' || true
  mkdir -p /var/lib/study-dezo/storage/tmp /var/lib/study-dezo/storage/work
  chown -R studydezo:studydezo /var/lib/study-dezo
else
  if [ "${DB_DUMP%.gz}" != "$DB_DUMP" ]; then gunzip -c "$DB_DUMP" | mysql study_dezo; else mysql study_dezo < "$DB_DUMP"; fi
  flask_cli "db upgrade" 2>&1 | grep -E 'Running|Error' || true
  rm -rf /var/lib/study-dezo/storage/files
  tar xzf "$FILES_TGZ" -C /var/lib/study-dezo/storage
  mkdir -p /var/lib/study-dezo/storage/tmp /var/lib/study-dezo/storage/work
  chown -R studydezo:studydezo /var/lib/study-dezo
  chmod 700 /var/lib/study-dezo /var/lib/study-dezo/storage
  cat > /tmp/verify_restore.py <<'EOF'
import hashlib, os
from app import create_app
from app.extensions import db
from app.models import StoredFile, Article
app = create_app()
root = app.config["STORAGE_ROOT"]
with app.app_context():
    files = db.session.query(StoredFile).all()
    bad = [f.id for f in files
           if not os.path.isfile(os.path.join(root, "files", f.storage_key[:2], f.storage_key))
           or hashlib.sha256(open(os.path.join(root, "files", f.storage_key[:2], f.storage_key), "rb").read()).hexdigest() != f.sha256]
    print("文章", db.session.query(Article).count(), "篇；文件", len(files), "个；校验不通过", len(bad), "个", bad[:10])
    raise SystemExit(1 if bad else 0)
EOF
  chmod 644 /tmp/verify_restore.py
  sudo -u studydezo bash -c "set -a; . /etc/study-dezo/env; set +a; cd $APP/app; PYTHONPATH=$APP/app $APP/venv/bin/python /tmp/verify_restore.py" || die "上传文件与数据库登记的哈希不一致，请检查备份"
  rm -f /tmp/verify_restore.py
  flask_cli "rerender-articles" 2>&1 | grep -v alembic || true
fi

say "8/11 管理员：设为新的随机密码（旧密码作废）"
ADMIN_PW="$(openssl rand -base64 18 | tr -d '/+=' | cut -c1-20)"
cat > /tmp/init_admin.py <<'EOF'
import os
from app import create_app
from app.extensions import db
from app.models import AdminUser
app = create_app()
with app.app_context():
    users = db.session.query(AdminUser).all()
    if not users:
        u = AdminUser(username="admin"); u.set_password(os.environ["NEW_ADMIN_PW"]); db.session.add(u); db.session.commit()
        print("管理员已创建：", u.username)
    elif len(users) == 1:
        users[0].set_password(os.environ["NEW_ADMIN_PW"]); db.session.commit()
        print("管理员密码已重置：", users[0].username)
    else:
        print("管理员账号数量异常：", len(users)); raise SystemExit(1)
EOF
chmod 644 /tmp/init_admin.py
sudo -u studydezo env NEW_ADMIN_PW="$ADMIN_PW" bash -c "set -a; . /etc/study-dezo/env; set +a; cd $APP/app; PYTHONPATH=$APP/app $APP/venv/bin/python /tmp/init_admin.py" || die "设置管理员密码失败"
rm -f /tmp/init_admin.py
umask 077; printf '%s\n' "$ADMIN_PW" > "$KIT/admin-initial-password.txt"; umask 022
chmod 600 "$KIT/admin-initial-password.txt"

say "9/11 systemd 服务"
install -m 644 "$APP/app/deploy/study-dezo-web.service.example" /etc/systemd/system/study-dezo-web.service
install -m 644 "$APP/app/deploy/study-dezo-worker.service.example" /etc/systemd/system/study-dezo-worker.service
systemctl daemon-reload
systemctl enable --now study-dezo-web study-dezo-worker >/dev/null 2>&1
systemctl restart study-dezo-web study-dezo-worker
sleep 4
curl -fsS http://127.0.0.1:8000/healthz >/dev/null || die "网站程序没有起来：journalctl -u study-dezo-web -n 50"
chmod o+x "$APP" "$APP/app" "$APP/app/app"
chmod -R o+rX "$APP/app/app/static"

say "10/11 Nginx 与 HTTPS 证书（域名 $DOMAIN）"
rm -f /etc/nginx/sites-enabled/default
cat > /etc/nginx/study-dezo-proxy.conf <<'EOF'
proxy_pass http://127.0.0.1:8000;
proxy_set_header Host              $http_host;
proxy_set_header X-Real-IP         $remote_addr;
proxy_set_header X-Forwarded-For   $remote_addr;
proxy_set_header X-Forwarded-Proto $scheme;
proxy_set_header X-Forwarded-Host  $http_host;
proxy_redirect off;
EOF
NGINX_VER="$(nginx -v 2>&1 | sed -E 's/.*nginx\/([0-9.]+).*/\1/')"
if [ "$(printf '%s\n1.25.1\n' "$NGINX_VER" | sort -V | head -1)" = "1.25.1" ]; then
  LISTEN_443='listen 443 ssl;
    listen [::]:443 ssl;
    http2 on;'
else
  LISTEN_443='listen 443 ssl http2;
    listen [::]:443 ssl http2;'
fi
write_site() { # $1 = http | https
  {
    echo "limit_req_zone \$binary_remote_addr zone=dezo_login:10m rate=10r/m;"
    echo "server {"
    echo "    listen 80; listen [::]:80; server_name $DOMAIN;"
    echo "    location /.well-known/acme-challenge/ { root /var/www/certbot; }"
    if [ "$1" = https ]; then echo '    location / { return 301 https://$host$request_uri; }'; else echo '    location / { include /etc/nginx/study-dezo-proxy.conf; }'; fi
    echo "}"
    echo "server { listen 80 default_server; listen [::]:80 default_server; server_name _; return 444; }"
    if [ "$1" = https ]; then
      cat <<EOF
server {
    $LISTEN_443
    server_name _;
    ssl_certificate     /etc/letsencrypt/live/$DOMAIN/fullchain.pem;
    ssl_certificate_key /etc/letsencrypt/live/$DOMAIN/privkey.pem;
    return 444;
}
server {
    $LISTEN_443
    server_name $DOMAIN;
    ssl_certificate     /etc/letsencrypt/live/$DOMAIN/fullchain.pem;
    ssl_certificate_key /etc/letsencrypt/live/$DOMAIN/privkey.pem;
    ssl_protocols TLSv1.2 TLSv1.3;
    ssl_session_timeout 1d;
    ssl_session_cache shared:SSL:10m;
    server_tokens off;
    client_max_body_size 125m;
    client_body_timeout 120s;
    proxy_read_timeout 60s;
    proxy_send_timeout 120s;
    location /static/ {
        alias $APP/app/app/static/;
        expires 7d;
        add_header Cache-Control "public";
        add_header X-Content-Type-Options nosniff;
    }
    location = /admin/login {
        limit_req zone=dezo_login burst=10 nodelay;
        include /etc/nginx/study-dezo-proxy.conf;
    }
    location / { include /etc/nginx/study-dezo-proxy.conf; }
}
EOF
    fi
  } > /etc/nginx/sites-available/study-dezo
  ln -sf /etc/nginx/sites-available/study-dezo /etc/nginx/sites-enabled/study-dezo
  nginx -t
}
write_site http
systemctl enable --now nginx >/dev/null 2>&1
systemctl reload nginx
if [ "${SKIP_CERT:-0}" = 1 ]; then
  echo "已跳过证书（SKIP_CERT=1）。网站目前只有 HTTP；申请证书后重新运行本脚本。"
else
  MY_IP="$(curl -fsS --max-time 8 https://ifconfig.me || true)"
  DNS_IP="$(getent hosts "$DOMAIN" | awk '{print $1; exit}')"
  echo "本机公网 IP：${MY_IP:-未知}；$DOMAIN 解析到：${DNS_IP:-无}"
  [ -n "$MY_IP" ] && [ "$MY_IP" = "$DNS_IP" ] || die "域名还没有解析到这台服务器，申请证书会失败。请先把 $DOMAIN 的 A 记录指向 $MY_IP（或 SKIP_CERT=1 先跳过）。"
  if [ ! -d "/etc/letsencrypt/live/$DOMAIN" ]; then
    EMAIL_ARG="--register-unsafely-without-email"; [ -n "$CERT_EMAIL" ] && EMAIL_ARG="--email $CERT_EMAIL"
    certbot certonly --webroot -w /var/www/certbot -d "$DOMAIN" --non-interactive --agree-tos $EMAIL_ARG
  fi
  mkdir -p /etc/letsencrypt/renewal-hooks/deploy
  printf '#!/bin/sh\nsystemctl reload nginx\n' > /etc/letsencrypt/renewal-hooks/deploy/reload-nginx.sh
  chmod 755 /etc/letsencrypt/renewal-hooks/deploy/reload-nginx.sh
  write_site https
  systemctl reload nginx
  certbot renew --dry-run --no-random-sleep-on-renew >/dev/null 2>&1 && echo "证书自动续期演练通过" || echo "警告：证书续期演练失败，请检查 certbot renew --dry-run"
fi

say "11/11 每日自动备份（本机，保留 14 天）"
mkdir -p /var/backups/study-dezo; chmod 700 /var/backups/study-dezo
cat > /usr/local/sbin/study-dezo-backup <<'EOF'
#!/bin/sh
set -e
D=/var/backups/study-dezo; TS=$(date +%Y%m%d-%H%M%S)
mysqldump --single-transaction --routines --no-tablespaces study_dezo | gzip > "$D/db-$TS.sql.gz"
tar czf "$D/files-$TS.tgz" -C /var/lib/study-dezo/storage files
find "$D" -type f -mtime +14 -delete
EOF
chmod 700 /usr/local/sbin/study-dezo-backup
printf '30 3 * * * root /usr/local/sbin/study-dezo-backup >/var/log/study-dezo-backup.log 2>&1\n' > /etc/cron.d/study-dezo-backup
chmod 644 /etc/cron.d/study-dezo-backup

say "完成。最终自检"
systemctl is-active nginx mysql study-dezo-web study-dezo-worker
curl -fsS http://127.0.0.1:8000/healthz; echo
if [ "${SKIP_CERT:-0}" != 1 ]; then
  curl -fsS -o /dev/null -w "HTTPS 本机访问：%{http_code}\n" --resolve "$DOMAIN:443:127.0.0.1" "https://$DOMAIN/healthz" || true
  echo | openssl s_client -connect 127.0.0.1:443 -servername "$DOMAIN" 2>/dev/null | openssl x509 -noout -subject -dates || true
fi
ss -ltn | awk 'NR==1 || /:(22|80|443|3306|8000) /{print $4}'
echo
echo "管理员初始密码在：$KIT/admin-initial-password.txt（root 600；登录后台后请立刻修改，并删除该文件）"
echo "如果服务器开了 ufw / 云安全组：请放行 22、80、443，并确认 3306、8000 没有对公网开放。"
echo "每天 03:30 自动备份到 /var/backups/study-dezo（仅本机，建议另配异地下载，见 deploy/backup-pull/）。"
