# dezo学习小站 · study-dezo（测试001）

个人学习文档站点：管理员上传 **Word / PDF / Markdown**，转换为网页文章，在线预览修订后手动发布；读者无需登录即可浏览、搜索、按分类与标签查找。

前台是“**书架**首页 + 分类**知识地图**”（手写 SVG），用纸色、墨绿黑与赭石三色，只用系统字体，不加载任何外部资源。

**技术栈**：Python 3.12 · Flask · MySQL 8 · SQLAlchemy 2 / Alembic · Jinja2 服务端渲染 · markdown-it-py + nh3（白名单清理）· Gunicorn · Nginx · systemd

**许可证**：[MIT](LICENSE)

## 截图

截图由程序生成的合成数据渲染，不含真实文档，脚本见 `scripts/ui_preview.py`、`scripts/layout_check.py`。

| 首页：书架 | 分类页：知识地图 |
| --- | --- |
| ![首页](docs/screenshots/desktop-home.png) | ![分类页](docs/screenshots/desktop-category.png) |

| 文章页 | 搜索 | 标签 |
| --- | --- | --- |
| ![文章页](docs/screenshots/desktop-article.png) | ![搜索](docs/screenshots/desktop-search.png) | ![标签](docs/screenshots/desktop-tags.png) |

| 手机首页 | 管理后台：编辑（实时预览 + 工具栏） |
| --- | --- |
| ![手机首页](docs/screenshots/mobile-home.png) | ![后台编辑](docs/screenshots/desktop-admin-edit.png) |

## 功能

- **导入**：`.docx`、有文字层的 `.pdf`、UTF-8 `.md`（可附 PNG/JPEG/WebP 图片）；转换在独立子进程里运行，有超时、内存与压缩炸弹限制；上传后只生成**草稿**，不自动公开。失败可在后台查看原因并重试。
- **在线编辑**：Markdown + 实时预览；18 个按钮 + 3 个下拉的工具栏、快捷键（Ctrl+B/I/K）、列表回车续写、直接 **Ctrl+V 粘贴/拖入图片**上传（光标处插入）、句子缩进（最多 6 级）；支持彩色提示框 `::: 警告 [标题]`、荧光笔 `==重点==` / `==红:重点==`、彩色文字 `{红:文字}`；**回车即换行**，空一行分段，`<br>` 强制换行。
- **发布**：手动发布 / 取消发布 / 删除（二次确认）；乐观锁防止覆盖别人的修改；导入耗时过长的文档仍可手动编辑。
- **多级分类**（最多 8 级）：同一上级下不重名；可重命名、移动、排序；点上级分类包含全部下级文章。首页书架 = 一级分类，分类页地图 = 当前分类与子分类（文章越多圆越大，最多 6 个 + “还有 N 个”）。
- **标签**：每篇最多 10 个，按标签页查看同标签文章，标签云。
- **搜索**：中文关键词，多个关键词需同时出现；可限定在某个分类内；特殊字符按字面量匹配。
- **访问统计**：页脚“总访问量 / 今日访客 / 当前在线”，后台概览有最近 7 天表；**不保存真实 IP**，只存每天变化的 HMAC 哈希；阅读数同访客同日同文只计一次。
- **阅读体验**：文章目录、代码高亮（Pygments）、表格横向滚动、脚注、任务列表、图片点击放大（键盘 ←/→/Esc 可用）。
- **安全**：CSRF、登录失败限速（数据库持久化）、严格 CSP（无内联脚本/样式）、公开只读、原文件没有下载路由、草稿及其图片不对公众开放、`Secure` Cookie / HSTS、上传内容按真实格式校验并重新编码图片。
- **不做**：注册、评论、会员、点赞、多人协作、复杂角色；旧版 `.doc`（提示另存为 `.docx`）；扫描版 PDF（提示需要 OCR）；任意原始 HTML（只识别 `<br>`）。

## 架构

```text
浏览器 ──HTTPS──▶ Nginx (80/443) ──▶ Gunicorn (127.0.0.1:8000) ──▶ Flask ──▶ MySQL 8 (127.0.0.1:3306)
                                                                     │
                       import-worker（独立进程，转换在子进程里运行）◀──┘
                       私有存储目录 STORAGE_ROOT（原文件与图片，不被 Web 服务器直接映射）
```

数据分两处保存，**备份与恢复必须同时处理**：MySQL 库（文章、分类、发布状态、文件登记、导入任务、管理员）+ `STORAGE_ROOT` 目录（上传文件与图片的真实内容）。

## 一键部署（Ubuntu 22.04 / 24.04）

`deploy/portable/` 是一个自足的部署包：把代码 + 数据快照 + `deploy.sh` 打成一个 tar 包，上传到一台全新的 Ubuntu 服务器，**一条命令**装好 Nginx + Let's Encrypt 证书 + Gunicorn + systemd（web 与 worker）+ MySQL 8（只监听本机）+ Python 3.12 虚拟环境 + 每日自动备份。

```bash
# 在项目根目录构建部署包（需要 snapshots/latest 里有 db.sql.gz 和 files.tgz，见 deploy/portable/README.md）
bash deploy/portable/build-kit.sh                 # 生成 deploy/portable/dist/study-dezo-kit-YYYYMMDD.tgz

# 上传到服务器后（把 <IP> 和域名换成你的）
scp deploy/portable/dist/study-dezo-kit-*.tgz ubuntu@<IP>:/tmp/
ssh ubuntu@<IP> 'cd /tmp && tar xzf study-dezo-kit-*.tgz && cd study-dezo-kit-* && sudo DOMAIN=notes.example.com bash deploy.sh'
```

- 可用变量：`DOMAIN`（默认 `notes.example.com`）、`CERT_EMAIL`、`SKIP_CERT=1`（先只开 HTTP）、`SITE_NAME`、`SITE_DESCRIPTION`、`EMPTY_DB=1`（空库起步）。
- 部署脚本会现生成新的 `SECRET_KEY`、数据库密码与管理员密码；管理员初始密码写在包目录的 `admin-initial-password.txt`（root 600），登录后台后请立刻修改并删除。
- 每次重跑都会把数据恢复到包里那份并重置管理员密码，只在搬家/重新部署时使用。
- 详细说明见 [deploy/portable/README.md](deploy/portable/README.md)，手工分步部署见 [docs/deployment.md](docs/deployment.md)。

> 还没有在真正全新的服务器上端到端跑过 `deploy.sh`（只在本地模拟过校验、恢复校验与管理员初始化），第一次使用请先拿一台测试机走一遍。

## 本地开发

需要 Python 3.12 与 MySQL 8（8.0 / 8.4 均可）。

```bash
python3.12 -m venv .venv && . .venv/bin/activate
pip install -r requirements.txt          # 运行依赖（已锁定）；跑测试再装 requirements-dev.txt
cp .env.example .env                     # 填入随机 SECRET_KEY 和 DATABASE_URL（密码特殊字符需 URL 编码）
flask --app wsgi:app db upgrade          # 建表（Alembic 迁移）
flask --app wsgi:app create-admin        # 交互创建唯一管理员（无注册入口、无默认密码）
flask --app wsgi:app run --debug         # http://127.0.0.1:5000  后台 /admin/login
flask --app wsgi:app import-worker       # 另一个终端：文件转换 worker（不启动的话上传一直“排队中”）
```

数据库与账号（密码换成你自己的强密码）：

```sql
CREATE DATABASE study_dezo CHARACTER SET utf8mb4 COLLATE utf8mb4_0900_ai_ci;
CREATE DATABASE study_dezo_test CHARACTER SET utf8mb4 COLLATE utf8mb4_0900_ai_ci;  -- 仅测试
CREATE USER 'study_dezo'@'127.0.0.1' IDENTIFIED BY '<强密码>';
GRANT ALL ON study_dezo.* TO 'study_dezo'@'127.0.0.1';
GRANT ALL ON study_dezo_test.* TO 'study_dezo'@'127.0.0.1';
```

配置项都在 `.env.example` 里（导入大小/页数/超时上限、分页、登录限速、`SITE_NAME` 等）。缺少或使用占位配置时程序会给出中文提示后退出，不会带着不安全默认值运行。

**测试**必须用真实 MySQL，且 `TEST_DATABASE_URL` 的库名以 `_test` 结尾（测试会清空该库，库名不符会拒绝运行）：

```bash
TEST_DATABASE_URL='mysql+pymysql://study_dezo:<pwd>@127.0.0.1:3306/study_dezo_test?charset=utf8mb4' python -m pytest -q
```

当前基线 **444 项全部通过**（约 6 分钟）。浏览器测试需要 Playwright：`pip install playwright && python -m playwright install chromium`，然后 `python scripts/layout_check.py`（桌面/手机 28 页，检查溢出与点击目标）、`python tests/browser_upgrade.py`、`tests/browser_markdown.py`、`tests/browser_stats.py`、`tests/browser_paste.py`。合成测试样例由 `python -m tests.make_fixtures` 生成，不含真实文档。

## 目录结构

```text
app/
  __init__.py            应用工厂：蓝图、ProxyFix、安全响应头、/healthz、静态文件版本号 ?v=
  config.py              环境变量解析与生产环境校验（拒绝弱 SECRET_KEY、占位值等）
  security.py            CSP、X-Frame-Options、HSTS 等响应头
  cli.py                 create-admin / set-admin-password / rerender-articles / stats-prune / import-worker
  models/                Article、Category、Tag、StoredFile、ImportJob、AdminUser、访问统计、FriendLink
  services/              categories（分类树）、shelf（书架与地图版面）、queries、tags、stats、
                         rendering（Markdown → 安全 HTML + 目录 + 摘要）、publishing、uploads、
                         importers/（docx / pdf / markdown，转换子进程与 worker）
  public/ auth/ admin/   三个蓝图：公众只读 / 管理后台登录 / 后台管理
  templates/ static/     Jinja2 模板与本地 CSS/JS（无 CDN、无外部字体）
migrations/              Alembic 迁移（0001–0004）
tests/                   pytest（真实 MySQL）+ 浏览器脚本 + tests/fixtures 合成样例
scripts/                 backup.sh / restore.sh / restore_drill.py / layout_check.py / ui_preview.py
deploy/                  Nginx / systemd / 环境变量 / 备份示例（*.example）与 portable/ 通用部署包
docs/                    部署、备份恢复、监控搭建、设计稿（design/）与截图（screenshots/）
wsgi.py                  WSGI 入口（flask / gunicorn / waitress 共用）
```

## 文档

| 文档 | 内容 |
| --- | --- |
| [docs/deployment.md](docs/deployment.md) | Linux 手工部署指南（系统、数据库、systemd、Nginx、HTTPS、防火墙、升级与回滚、上线检查清单） |
| [docs/backup-restore.md](docs/backup-restore.md) | 备份、恢复与演练步骤 |
| [docs/monitoring-guide.md](docs/monitoring-guide.md) | 监控服务器搭建教程（Prometheus + Grafana + HTTPS） |
| [docs/design/README.md](docs/design/README.md) | 书架首页与知识地图分类页的设计稿（可直接打开 `home.html` / `category.html`）与设计取舍 |
| [docs/screenshots/](docs/screenshots) | 用合成数据渲染的桌面 / 手机截图 |
| [scripts/layout_check.py](scripts/layout_check.py) | 桌面 1280 / 手机 390 布局检查（横向溢出、点击目标、目录折叠） |

## 导入规则速查

| 项目 | 默认值（可在 .env 配置） |
| --- | --- |
| 单个文档 | 20 MiB（`MAX_DOCUMENT_BYTES`） |
| 单张图片 | 5 MiB（`MAX_IMAGE_BYTES`） |
| PDF 页数 | 200（`MAX_PDF_PAGES`） |
| 单次转换 | 120 秒（`IMPORT_TIMEOUT_SECONDS`） |
| 每篇文章的标签 | 最多 10 个，每个 ≤30 字 |

Markdown 图片匹配：只匹配本次一并上传的图片，按**文件名（忽略大小写）**匹配，`img/a.png` 与 `a.png` 都对应 `a.png`；绝对路径、含 `..`、`file:` / `data:` / `http(s):` 的引用不会被解析（外部图片只给警告，不会抓取）；同名图片须先重命名。

## 内容保护的边界

做到的：公众无写权限；原文件保存于 `static` 之外的私有目录，没有下载入口；图片经权限检查路由（`/media/<id>`）提供；草稿及已取消发布文章的图片不对外开放。
做不到的：公开网页无法彻底阻止复制、截图或保存图片；本系统不采用禁右键之类的手段，也不宣称绝对防下载。

## 已知限制

- PDF 只提取文字，不还原图片与复杂版式；DOCX 的标题识别依赖 Word 内置标题样式；扫描版 PDF 不支持（需要 OCR）。
- 搜索基于 `LIKE`，适合小规模笔记站。
- 单管理员；删除文章不可恢复，只能靠备份。
- 只有一篇管理员账号能通过命令行创建；网站没有注册入口。
- 文章页只换了配色与标题字体，没有单独的版式设计。

更早的验收记录与逐次更新说明见 [CHANGELOG.md](CHANGELOG.md)。

## 参与开发

见 [CONTRIBUTING.md](CONTRIBUTING.md)。提交前请跑 `python -m pytest -q`，保持全绿；**绝不要提交** `.env`、`var/`、`*.sql`、备份文件、真实数据或任何密钥。
