"""用接近线上的样例数据渲染前台各页并截图（开发辅助，不属于运行依赖）。

用法：TEST_DATABASE_URL=...study_dezo_test... python scripts/ui_preview.py [截图目录]
会清空测试库并写入样例分类/文章/标签/友情链接，在 1280 和 390 宽度下截图，并检查整页横向溢出、
点击目标高度（<24px 的可点元素）、控制台错误。退出码非 0 表示发现问题。
"""
from __future__ import annotations

import json
import logging
import os
import sys
import threading
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from sqlalchemy import text  # noqa: E402
from werkzeug.serving import make_server  # noqa: E402

from app import create_app  # noqa: E402
from app.extensions import db  # noqa: E402
from app.models import AdminUser, Category, FriendLink  # noqa: E402
from app.services import tags as tag_service  # noqa: E402
from app.services.publishing import create_draft  # noqa: E402
from app.utils import utcnow  # noqa: E402

TREE = [
    ("Linux学习笔记", "linux", []),
    ("MySql 学习笔记", "mysql", ["集群与代理技术", "数据库复制技术"]),
    ("Shell编程及自动化", "shell", []),
    ("监控部署test", "monitor", []),
    ("case", "case", []),
]
ARTICLES = [
    ("MyCat 双主双从（M-M-S-S）读写分离集群实验手册", "集群与代理技术", "用五台机器搭一套 MySQL 双主双从加 MyCat 读写分离，含拓扑、参数、验证与排错。", ["MySQL", "读写分离", "运维"]),
    ("Prometheus + Grafana 监控 Docker 容器", "监控部署test", "用 cAdvisor 与 Node Exporter 采集容器指标，在 Grafana 里搭监控面板。", ["Prometheus", "Grafana", "Docker"]),
    ("shell 脚本入门", "Shell编程及自动化", "从变量、管道到判断和循环，写运维脚本前必须会的几件事。", ["shell", "Linux"]),
    ("MySQL 主从复制原理与配置", "数据库复制技术", "binlog、relay log 与主从延迟排查。", ["MySQL", "复制"]),
    ("数据库备份与恢复：xtrabackup 实战", "数据库复制技术", "全量与增量备份、恢复演练和几个容易忽略的参数。", ["MySQL", "备份"]),
    ("Linux 软件 RAID 方案：mdadm 命令", "Linux学习笔记", "创建、查看、替换、重建软件 RAID 的常用命令和几处容易踩的坑。", ["Linux", "RAID"]),
    ("Linux 磁盘与 LVM", "Linux学习笔记", "分区、格式化、挂载与逻辑卷扩容。", ["Linux"]),
    ("Linux 网络排错清单", "Linux学习笔记", "ping、ss、tcpdump 的常用组合。", ["Linux", "运维"]),
    ("case 语句写法", "case", "case 的几种写法与坑。", ["shell"]),
    ("case 与 select", "case", "菜单脚本。", ["shell"]),
    ("Shell 函数与参数", "Shell编程及自动化", "函数、局部变量与返回值。", ["shell"]),
    ("告警规则怎么写", "监控部署test", "Prometheus 告警规则示例。", ["Prometheus", "运维"]),
]
BODY = "## 概述\n\n这是样例正文。\n\n## 步骤\n\n1. 第一步\n2. 第二步\n\n```bash\nsystemctl status nginx\n```\n\n> 提示一下。\n\n## 小结\n\n结束。\n"


def seed():
    with db.engine.begin() as conn:
        conn.execute(text("SET FOREIGN_KEY_CHECKS=0"))
        for (table,) in conn.execute(text("SHOW TABLES")).fetchall():
            if table != "alembic_version":
                conn.execute(text(f"TRUNCATE TABLE `{table}`"))
        conn.execute(text("SET FOREIGN_KEY_CHECKS=1"))
    user = AdminUser(username="admin")
    user.set_password("Preview-Passw0rd-1")
    db.session.add(user)
    ids = {}
    for order, (name, slug, kids) in enumerate(TREE):
        top = Category(name=name, slug=slug, sort_order=order)
        db.session.add(top)
        db.session.flush()
        ids[name] = top.id
        for j, kid in enumerate(kids):
            sub = Category(name=kid, slug=f"{slug}-{j}", parent_id=top.id, sort_order=j)
            db.session.add(sub)
            db.session.flush()
            ids[kid] = sub.id
    db.session.add_all([FriendLink(title="正则表达式可视化工具", url="https://example.com/a", sort_order=1),
                        FriendLink(title="数据结构可视化工具", url="https://example.com/b", sort_order=2)])
    first = None
    for i, (title, cat, summary, tags) in enumerate(ARTICLES):
        art = create_draft(title, category_id=ids[cat], body_markdown=BODY)
        art.summary = summary
        art.status, art.published_at = "published", utcnow()
        art.view_count = max(0, 9 - i)
        tag_service.set_article_tags(art, tags)
        first = first or art
    db.session.commit()
    return first.slug


def main() -> int:
    from playwright.sync_api import sync_playwright

    url = os.environ.get("TEST_DATABASE_URL")
    if not url:
        print("需要设置 TEST_DATABASE_URL（库名以 _test 结尾）")
        return 2
    out = Path(sys.argv[1] if len(sys.argv) > 1 else ROOT / "var" / "ui-preview")
    out.mkdir(parents=True, exist_ok=True)
    app = create_app({"APP_ENV": "testing", "SECRET_KEY": "ui-preview-secret-key-0123456789abcdef", "DATABASE_URL": url,
                      "STORAGE_ROOT": str(ROOT / "var" / "ui-preview-storage"), "PER_PAGE": 8,
                      "SITE_NAME": "dezo学习小站", "SITE_DESCRIPTION": "把做过的运维写成能照着做的笔记。"}, use_environment=False)
    with app.app_context():
        slug = seed()
    server = make_server("127.0.0.1", 0, app, threaded=True)
    logging.getLogger("werkzeug").setLevel(logging.ERROR)
    base = f"http://127.0.0.1:{server.server_port}"
    threading.Thread(target=server.serve_forever, daemon=True).start()
    pages = {"home": "/", "cat-mysql": "/?category=mysql", "cat-leaf": "/?category=linux", "cat-sub": "/?category=mysql-1",
             "search": "/search?q=MySQL", "tags": "/tags", "article": f"/articles/{slug}", "missing": "/?category=nope"}
    problems, report = [], []
    with sync_playwright() as p:
        browser = p.chromium.launch()
        for label, vp in (("desktop", {"width": 1280, "height": 800}), ("mobile", {"width": 390, "height": 844})):
            ctx = browser.new_context(viewport=vp, is_mobile=(label == "mobile"))
            page = ctx.new_page()
            errors = []
            page.on("pageerror", lambda e: errors.append(str(e)))
            page.on("console", lambda m: errors.append(m.text) if m.type == "error" else None)
            for name, path in pages.items():
                page.goto(base + path, wait_until="networkidle")
                m = page.evaluate("""() => ({sw: document.documentElement.scrollWidth, iw: innerWidth,
                    tiny: [...document.querySelectorAll('a, button, input')].filter(e => { const r = e.getBoundingClientRect(); const cs = getComputedStyle(e);
                        return r.width > 0 && r.height > 0 && r.height < 24 && cs.display !== 'inline' && !e.closest('.prose, svg'); }).map(e => e.textContent.trim().slice(0, 20))})""")
                report.append({"viewport": label, "page": name, **m})
                if m["sw"] > m["iw"] + 1:
                    problems.append(f"[{label}] {name}: 整页横向溢出 {m['sw']} > {m['iw']}")
                if m["tiny"]:
                    problems.append(f"[{label}] {name}: 点击目标不足 24px: {m['tiny'][:5]}")
                page.screenshot(path=str(out / f"{label}-{name}.png"), full_page=True)
            if errors:
                problems.append(f"[{label}] 控制台错误: {errors[:3]}")
            ctx.close()
        browser.close()
    server.shutdown()
    (out / "report.json").write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps({"checked": len(report), "problems": problems}, ensure_ascii=False, indent=2))
    return 1 if problems else 0


if __name__ == "__main__":
    sys.exit(main())
