# 参与开发

## 环境

- Python 3.12（依赖锁定基于 3.12，其他版本未验证）、MySQL 8.0 / 8.4。
- 按 README“本地开发”一节建虚拟环境、建 `study_dezo` 与 `study_dezo_test` 两个库、复制 `.env.example` 为 `.env`。

## 测试

```bash
pip install -r requirements-dev.txt
TEST_DATABASE_URL='mysql+pymysql://…/study_dezo_test?charset=utf8mb4' python -m pytest -q
```

- `TEST_DATABASE_URL` 的库名必须以 `_test` 结尾（会清空该库，不符会拒绝运行）。
- 浏览器测试（可选，需 `pip install playwright && python -m playwright install chromium`）：
  `python scripts/layout_check.py`、`python tests/browser_upgrade.py`、`tests/browser_markdown.py`、`tests/browser_stats.py`、`tests/browser_paste.py`。
- 改动前先跑一遍确认基线全绿。

## 约定

- 提交前 `python -m pytest -q` 保持全绿。
- 数据库结构变更**只能新增迁移**，不要修改已提交的迁移文件；升级到服务器前先读一遍将执行的 DDL。
- 修改 `app/services/rendering.py` 的渲染规则后，需要运行 `flask --app wsgi:app rerender-articles --dry-run` 看影响范围，再 `rerender-articles`。
- 依赖：修改 `requirements.in` / `requirements-dev.in` 后按文件头注释的命令重新锁定 `requirements*.txt`，一起提交。
- 前端只用本地 CSS/JS（无 CDN、无外部字体）；严格 CSP 不允许内联 `<script>` 与 `style=` 属性——需要动态样式时用 class 或 SVG 属性。
- 修改导入限制、配置项或部署方式时，同步更新 README、`.env.example`、`docs/` 与相应测试。
- 提交信息建议写成“动词 + 对象”，例如 `Add tag cloud page`、`Fix pagination on search`。

## 绝不能提交

`.env`、`.env.*`（`.env.example` 除外）、`instance/`、`var/`、`*.sql`、`*.sql.gz`、`*.tar.gz`、`*.tgz`、`backups/`、`snapshots/`、真实文章数据或图片、任何密码 / SECRET_KEY / SSH 私钥。`.gitignore` 已覆盖这些；提交前确认 `git status` 里没有它们。**一旦误提交了密钥，仅删除文件不够（历史里仍在），应立即更换该密钥。**

## 问题反馈

提 issue 时请说明：操作系统与 Python / MySQL 版本、复现步骤、实际与预期结果、相关日志（**先去掉敏感信息**）。
