# 备份、恢复与升级

备份**必须同时包含 MySQL 数据和 `STORAGE_ROOT/files`（原文件与图片）**。只备份其一，恢复后会出现“有记录没文件”或“有文件没记录”。备份含私密资料（原文件、草稿、密码哈希），访问权限必须受限（脚本会把备份目录设为 700、文件设为 600）。

## 备份

脚本：`scripts/backup.sh`（包装示例见 `deploy/backup.sh.example`）。

一致性流程：停止 web 与 worker → `mysqldump --single-transaction` 导出数据库 → 打包 `files/` → 写入 `SHA256SUMS` 与 `MANIFEST` → 恢复服务 → 清理超期备份。任何一步失败：删除不完整备份，并**仍然执行恢复服务命令**，不会让站点一直停着。

```bash
# 手动执行示例
export DATABASE_URL='mysql+pymysql://...'   # 或 set -a; . /etc/study-dezo/env; set +a
export STORAGE_ROOT=/var/lib/study-dezo/storage
export BACKUP_DIR=/mnt/backup-disk/study-dezo        # 建议另一块盘或另一台机器
export STOP_CMD="systemctl stop study-dezo-worker study-dezo-web"
export START_CMD="systemctl start study-dezo-web study-dezo-worker"
KEEP_DAYS=7 /opt/study-dezo/app/scripts/backup.sh
```

数据库密码通过环境变量 `MYSQL_PWD` 传给 mysqldump，不会出现在进程参数里。

**建议策略**：每日备份，保留 7 天（`KEEP_DAYS` 可配）；备份目的地与保留周期待你确认（需求文档第 10 节）。维护窗口约为备份耗时（小站通常几秒到几十秒），建议放在凌晨。备份目录与数据盘在同一块盘上只能防误删，不能防磁盘损坏，请尽量异地/异盘保存，并定期把最新备份拷到另一台机器。

## 恢复

脚本：`scripts/restore.sh`。

```bash
# 先停止 web 与 worker
sudo systemctl stop study-dezo-web study-dezo-worker

DATABASE_URL='<目标库连接串>' STORAGE_ROOT=<目标存储目录> \
  /opt/study-dezo/app/scripts/restore.sh /var/backups/study-dezo/study-dezo-20261119T103440Z

sudo systemctl start study-dezo-web study-dezo-worker
```

保护措施：先校验 `SHA256SUMS`，不通过就中止；目标库已有表或目标存储已有文件时**拒绝执行**，只有显式加 `--force` 才会先清空再恢复。

恢复后必须验证：启动应用 → 管理员登录 → 打开一篇含图片的已发布文章 → 图片显示。可用 `scripts/restore_drill.py` 自动完成这些检查：

```bash
DRILL_ADMIN_PASSWORD='<管理员密码>' python scripts/restore_drill.py http://127.0.0.1:8123 admin <文章slug> <图片sha256>
```

## 恢复演练记录

单有备份脚本不算验证完成，上线前必须在测试环境演练。已完成的演练（本地开发环境，MySQL 8.4.7 / Linux，**不是生产服务器**）：

| 项目 | 结果 |
| --- | --- |
| 造数据 | 经真实流程：登录 → 上传 `drill.md` + `drill.png` → worker 子进程转换 → 发布，得到 1 篇含图片的已发布文章 |
| 备份 | `backup.sh` 成功；产物 `db.sql.gz`（2500 B）、`storage.tar.gz`（569 B）、`SHA256SUMS`、`MANIFEST`（files_count=2）；目录权限 700、文件权限 600 |
| 覆盖保护 | 对非空目标执行 `restore.sh`，被拒绝并提示 `--force` |
| 恢复 | 恢复到**另一个库** `study_dezo_restore_test` 与**另一个目录**：校验和 OK，表 7 张，文件 2 个 |
| 重复恢复 | 再次恢复到已有数据的目标，被拒绝 |
| 启动并验证 | 用 Waitress 在 127.0.0.1:8123 启动恢复后的站点；`restore_drill.py` 6 项检查全部通过：healthz、首页、文章可读、文章含 1 张图、图片取回且 sha256 与备份前一致、管理员可登录 |
| 失败路径 | 故意使用错误数据库密码：备份失败，不完整备份目录被删除（备份目录数不变），`START_CMD` 仍被执行 |
| 成功路径钩子 | `STOP_CMD` → 备份 → `START_CMD` 按顺序执行 |

未覆盖：在 Linux 生产服务器上以 systemd 停启服务的真实演练；大体量数据下的耗时；跨机器备份拷贝。首次部署后请重做一次并追加记录。

## 升级与回滚

见 [deployment.md](deployment.md) 第 9 节。要点：升级前先备份；阅读并审阅迁移再执行；回滚以“恢复升级前备份 + 回退代码”为准，不承诺所有迁移可自动逆向。
