# 部署包（portable kit）：一条命令把 study-dezo 装到任意一台 Ubuntu 服务器

把“代码 + 数据快照 + 一键安装脚本”打成一个自足的 tar 包，拿到任何一台全新的 Ubuntu 服务器上，
一条命令装好：Nginx + HTTPS（Let's Encrypt）+ Gunicorn + systemd（web 与 worker）+ MySQL 8（只监听本机）+ Python 3.12 虚拟环境 + 每日备份。

## 包内容（`dist/study-dezo-kit-YYYYMMDD.tgz`，解压出一个同名目录）

| 文件 | 说明 |
| --- | --- |
| `deploy.sh` | 一键安装脚本（在目标服务器上以 root 运行） |
| `code.tgz` | 项目代码（本目录打包：app / migrations / deploy / requirements / wsgi.py …） |
| `db.sql.gz` | 数据库备份（mysqldump 输出，`.sql` 或 `.sql.gz` 均可） |
| `files.tgz` | 上传文件备份（`STORAGE_ROOT/files` 目录） |
| `README.md` | 本说明 |
| `SHA256SUMS` | 上面文件的校验值，`deploy.sh` 会先校验 |

kit 里**不含**任何 SECRET_KEY、数据库密码或 SSH 私钥——`deploy.sh` 每次都会现生成新的。

## 本地构建

需要一份数据快照（`db.sql.gz` + `files.tgz`）：

```bash
# 放进 snapshots/latest/（或传给 build-kit.sh 任意目录）
mkdir -p snapshots/latest
cp <你的备份>/db-*.sql.gz  snapshots/latest/db.sql.gz
cp <你的备份>/files-*.tgz snapshots/latest/files.tgz

bash deploy/portable/build-kit.sh          # 生成 deploy/portable/dist/study-dezo-kit-YYYYMMDD.tgz
```

没有数据、想空库起步：不用准备快照，部署时加 `EMPTY_DB=1`（`build-kit.sh` 仍需要一个快照目录；
可先 `EMPTY_DB=1` 部署后导入）。

## 部署步骤（在目标服务器上）

0. 目标机：Ubuntu 24.04 推荐（22.04 也行；系统 Python 不是 3.12 时会自动用 uv 装 3.12）。用 SSH 密钥登录，安全组放行 22 / 80 / 443（不要开 3306、8000）。
1. 域名 A 记录指向这台服务器（换域名时用到）。
2. 上传并执行：

   ```bash
   scp study-dezo-kit-YYYYMMDD.tgz ubuntu@<IP>:/tmp/
   ssh ubuntu@<IP> 'cd /tmp && tar xzf study-dezo-kit-*.tgz && cd study-dezo-kit-* && sudo DOMAIN=notes.example.com CERT_EMAIL=you@example.com bash deploy.sh'
   ```

   可用变量：`DOMAIN`（默认 notes.example.com）、`CERT_EMAIL`、`SKIP_CERT=1`（先只开 HTTP）、
   `SITE_NAME`、`SITE_DESCRIPTION`、`EMPTY_DB=1`。

3. 看输出的自检：`nginx mysql study-dezo-web study-dezo-worker` 都 active、`/healthz` 返回 `{"status":"ok"}`。
4. **管理员初始密码**在包目录的 `admin-initial-password.txt`（root 600）。登录 `https://<域名>/admin/login`（用户名 `admin`），
   登录后立刻改密码并删掉这个文件。
5. 开了 ufw 的话：`sudo ufw allow 22/tcp && sudo ufw allow 80/tcp && sudo ufw allow 443/tcp && sudo ufw enable`。

装完后的布局：`/opt/study-dezo/app`（代码）、`/opt/study-dezo/venv`、`/etc/study-dezo/env`（新随机 SECRET_KEY 与数据库密码）、
`/var/lib/study-dezo/storage`、`/var/backups/study-dezo`（每日 03:30 备份，保留 14 天）。

## 重跑 / 覆盖注意

- 每次运行都会：把数据库覆盖成 kit 里的 `db.sql.gz`、把上传文件覆盖成 `files.tgz`、重置管理员密码、更换 SECRET_KEY 与数据库密码。
  只在“重新部署 / 搬家”时用。
- `SKIP_CERT=1` 时会自动把 `SESSION_COOKIE_SECURE` 设为 `false`（只有 HTTP 时 Secure Cookie 发不出去，登录不了）；
  之后配好证书重跑会改回 `true`。`SKIP_CERT=1` 时别在公网用管理员登录。
- 数据包含管理员密码哈希与全部内容，是私密包，发到服务器后建议删除上传的 tar 包与解压目录。
