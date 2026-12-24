# Linux 部署指南

> 状态：已按本指南在 Ubuntu 26.04 / 24.04（Python 3.12、MySQL 8.4 / 8.0、Nginx 1.24+）上完成部署并通过基础验证（测试、systemd、Nginx、HTTPS、管理员登录、崩溃自愈等）。
> 在新服务器上部署请按第 10 节逐项检查；想省事可直接用 `deploy/portable/deploy.sh`（见 README“一键部署”）。
> 实际执行与本指南的差异（用 uv 安装 Python 3.12、`http2 on;`、默认站点返回 444、静态目录读取权限）见 README 与 CHANGELOG.md。

链路：浏览器 → Nginx（HTTPS） → Gunicorn（127.0.0.1:8000） → Flask → MySQL；独立 worker 进程处理文件转换。

## 0. 前置决定（需要你提供，开发阶段不阻塞）

域名、云服务商与服务器规格、预算、备案情况、备份目的地与保留周期。建议初始单机（2 核 / 4 GB 内存 / 40 GB 磁盘起步，实际按测试结果定）。**使用中国大陆服务器并对外提供网站前，需先确认并完成 ICP 备案**；域名、服务器、证书账号由你提供或另行授权办理，本项目不会自行购买任何资源。

## 1. 系统与用户

Ubuntu 22.04/24.04 示例（其他发行版请对应调整）：

```bash
sudo apt update
sudo apt install -y nginx mysql-server python3-venv python3-dev build-essential pkg-config
# Python 3.12：Ubuntu 24.04 自带；22.04 可用 deadsnakes PPA 或 uv（https://docs.astral.sh/uv/）安装；
# 26.04 自带的是 3.14（项目未在 3.14 上验证），需用 uv 另装 3.12，例如：
#   curl -LsSf https://astral.sh/uv/install.sh | sudo env UV_INSTALL_DIR=/usr/local/bin INSTALLER_NO_MODIFY_PATH=1 sh
#   sudo env UV_PYTHON_INSTALL_DIR=/opt/python uv python install 3.12 && sudo chmod -R a+rX /opt/python
#   然后用 /opt/python/cpython-3.12-linux-x86_64-gnu/bin/python3.12 创建 venv（见第 3 节）
sudo useradd --system --create-home --home-dir /opt/study-dezo --shell /usr/sbin/nologin studydezo
sudo mkdir -p /opt/study-dezo/app /var/lib/study-dezo/storage /etc/study-dezo
sudo chown -R studydezo:studydezo /opt/study-dezo /var/lib/study-dezo
sudo chmod 700 /var/lib/study-dezo /var/lib/study-dezo/storage
```

## 2. 数据库与最小权限账号

MySQL 只监听 127.0.0.1（`bind-address = 127.0.0.1`），**不要把 3306 对公网开放**（云安全组也不放行）。

```sql
CREATE DATABASE study_dezo CHARACTER SET utf8mb4 COLLATE utf8mb4_0900_ai_ci;
CREATE USER 'study_dezo'@'127.0.0.1' IDENTIFIED BY '<强密码>';
GRANT SELECT, INSERT, UPDATE, DELETE, CREATE, ALTER, DROP, INDEX, REFERENCES ON study_dezo.* TO 'study_dezo'@'127.0.0.1';
```

迁移需要 DDL 权限；日常运行不需要，若想进一步收紧，可用单独的迁移账号执行 `db upgrade`，应用账号只授予 SELECT/INSERT/UPDATE/DELETE。备份使用 `mysqldump --single-transaction --no-tablespaces`，只需要对该库的 SELECT（以及 TRIGGER、SHOW VIEW、EVENT 等导出对象所需的只读权限）；上面的应用账号已满足。

## 3. 代码、依赖、配置

```bash
# 把代码放到 /opt/study-dezo/app（git clone 或 rsync；不要带上 .env、instance、var）
sudo -u studydezo python3.12 -m venv /opt/study-dezo/venv
sudo -u studydezo /opt/study-dezo/venv/bin/pip install -r /opt/study-dezo/app/requirements.txt

sudo cp /opt/study-dezo/app/deploy/env.production.example /etc/study-dezo/env
sudo chown root:studydezo /etc/study-dezo/env && sudo chmod 640 /etc/study-dezo/env
sudoedit /etc/study-dezo/env      # 填写 SECRET_KEY、DATABASE_URL（密码需 URL 编码）
```

环境变量说明见 `deploy/env.production.example` 与 `.env.example`。**生产启动校验**：`APP_ENV=production` 时，若 `SECRET_KEY` 少于 32 位或是占位值、`SESSION_COOKIE_SECURE` 不是 true、`DATABASE_URL` 仍含 `CHANGE_ME`、开启了 `FLASK_DEBUG`，应用会拒绝启动并说明原因。

## 4. 迁移与管理员

```bash
cd /opt/study-dezo/app
sudo -u studydezo bash -c 'set -a; . /etc/study-dezo/env; set +a; /opt/study-dezo/venv/bin/flask --app wsgi:app db upgrade'
sudo -u studydezo bash -c 'set -a; . /etc/study-dezo/env; set +a; /opt/study-dezo/venv/bin/flask --app wsgi:app create-admin'   # 交互输入密码
```

## 5. systemd 服务

```bash
sudo cp deploy/study-dezo-web.service.example    /etc/systemd/system/study-dezo-web.service
sudo cp deploy/study-dezo-worker.service.example /etc/systemd/system/study-dezo-worker.service
sudo systemctl daemon-reload
sudo systemctl enable --now study-dezo-web study-dezo-worker
systemctl status study-dezo-web study-dezo-worker
journalctl -u study-dezo-worker -f
```

Gunicorn 以 2 个 worker 为起点，按内存与实际访问量调整；文件转换只在 worker 服务的子进程里进行，不占用 web worker。worker 服务带有内存与进程数限制（`MemoryMax`、`TasksMax`），转换子进程另有 `IMPORT_MEMORY_MB` 地址空间上限与超时。

## 6. Nginx 与 HTTPS

```bash
sudo cp deploy/nginx.conf.example /etc/nginx/sites-available/study-dezo   # 替换域名、证书路径、静态目录
# 同时创建 /etc/nginx/study-dezo-proxy.conf（内容见示例文件末尾注释）
sudo ln -s /etc/nginx/sites-available/study-dezo /etc/nginx/sites-enabled/
sudo nginx -t && sudo systemctl reload nginx
```

要点：

- `/static/` 只映射到代码里的 `app/static`；**绝不要把 `/var/lib/study-dezo` 配成 alias/root**。图片由 `/media/<id>` 经权限检查返回，Nginx 不缓存它。
- **静态目录的读取权限**：`studydezo` 的家目录（`/opt/study-dezo`）默认为 700，Nginx 的 `www-data` 读不到其中的 `/static/`，现象是页面能打开但样式、脚本丢失（`/static/...` 返回 403）。只放开这条路径即可，不要放开整个目录：

  ```bash
  sudo chmod o+x /opt/study-dezo /opt/study-dezo/app /opt/study-dezo/app/app     # 仅可穿越，不可列目录
  sudo chmod -R o+rX /opt/study-dezo/app/app/static
  ```

  每次覆盖代码（第 9 节升级）后都要重做一次，因为从 Windows 打的包文件权限可能是 700。
- Nginx 1.25.1 及以上请写 `listen 443 ssl;` 加单独一行 `http2 on;`（已在 1.28 上验证）；旧版本不认 `http2 on;`，见示例文件里的注释。
- `client_max_body_size` 要略高于应用单次请求上限（默认 ≈121 MiB，示例配置为 125m）；应用仍逐文件校验。
- HTTP 自动跳转 HTTPS；证书可用 certbot（`sudo certbot --nginx -d 你的域名`）或云厂商证书。证书续期是你需要持续关注的事项。
- 代理头：Nginx 用 `$remote_addr` **覆盖**客户端传来的 `X-Forwarded-For`，应用通过 `TRUSTED_PROXY_COUNT=1` 只信任这一层。**直连 Gunicorn 时必须保持 0**，否则客户端可伪造 IP 绕过登录限速。
- 登录接口在 Nginx 层另有限速，应用内另有基于数据库的失败次数限速。

## 7. 防火墙

仅放行 22（建议限制来源）、80、443。数据库与 Gunicorn 端口不对外。

## 8. 备份

见 [backup-restore.md](backup-restore.md)。上线前必须至少完成一次恢复演练。

## 9. 升级

```bash
# 1) 先备份  2) 取新代码  3) 安装依赖  4) 审阅迁移  5) 迁移  6) 重启
sudo /usr/local/sbin/study-dezo-backup
cd /opt/study-dezo/app && git pull          # 或 rsync 新版本
sudo -u studydezo /opt/study-dezo/venv/bin/pip install -r requirements.txt
ls migrations/versions && sed -n '1,200p' migrations/versions/<新迁移>.py       # 阅读将执行的 DDL
sudo systemctl stop study-dezo-worker
sudo -u studydezo bash -c 'set -a; . /etc/study-dezo/env; set +a; /opt/study-dezo/venv/bin/flask --app wsgi:app db upgrade'
sudo systemctl restart study-dezo-web study-dezo-worker
```

**回滚**需同时考虑代码和数据库 schema：迁移不保证自动可逆（有些 `downgrade` 会丢数据）。最稳妥的回滚是“恢复升级前的备份 + 回退代码”，不要依赖 `db downgrade`。

## 10. 上线后检查清单

1. `curl -I https://域名/healthz` 返回 200；HTTP 访问自动 301 到 HTTPS。
2. 浏览器查看证书有效；响应头含 `Strict-Transport-Security`、`Content-Security-Policy`。
3. 首页、搜索、一篇已发布文章可访问；手机（安卓浏览器）打开正常。
4. 登录后台，上传三种格式各一份，确认转换成功并可发布；取消发布后原地址 404。
5. 用 `curl -I https://域名/static/../../etc/passwd`、`https://域名/media/<草稿图片 id>`（匿名）确认被拒绝。
6. 登录连续输错超过限制后被限速（429）。
7. `sudo systemctl restart study-dezo-web study-dezo-worker` 后站点恢复；`kill -9` worker 进程后 systemd 自动拉起；检查 `journalctl` 无密码、令牌或文档正文。
8. Cookie 带 `Secure; HttpOnly; SameSite=Lax`。
9. 执行一次完整备份与恢复演练并记录。

只有完成上面检查并记录结果后，才能说“已上线”。
