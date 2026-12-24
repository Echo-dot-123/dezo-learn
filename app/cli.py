"""Flask CLI 命令：create-admin、set-admin-password、rerender-articles、stats-prune、import-worker。

管理员只能在服务器上通过 CLI 创建；密码通过隐藏输入读取，不接受命令行参数，也不写入日志。
"""
from __future__ import annotations

import re

import click
from sqlalchemy import func, select

from app.extensions import db
from app.models import AdminUser
from app.models.user import MIN_PASSWORD_LENGTH

USERNAME_RE = re.compile(r"^[A-Za-z0-9_.-]{3,40}$")


def _prompt_password() -> str:
    while True:
        password = click.prompt("密码（输入不会显示）", hide_input=True, confirmation_prompt="再次输入密码")
        if len(password) < MIN_PASSWORD_LENGTH:
            click.echo(f"密码长度至少 {MIN_PASSWORD_LENGTH} 位，请重新输入。", err=True)
            continue
        return password


def register(app) -> None:
    @app.cli.command("create-admin")
    @click.option("--username", default="admin", show_default=True, help="管理员用户名（3-40 位字母、数字、._-）")
    def create_admin(username: str):
        """创建管理员账户（初始版本仅支持一个管理员）。"""
        if not USERNAME_RE.match(username):
            raise click.ClickException("用户名只能包含字母、数字、点、下划线和连字符，长度 3-40。")
        existing = db.session.scalar(select(func.count(AdminUser.id)))
        if existing:
            raise click.ClickException("管理员已存在。如需重置密码请使用：flask --app wsgi:app set-admin-password")
        password = _prompt_password()
        user = AdminUser(username=username)
        user.set_password(password)
        db.session.add(user)
        db.session.commit()
        click.echo(f"管理员「{username}」已创建。")

    @app.cli.command("set-admin-password")
    @click.option("--username", default="admin", show_default=True)
    def set_admin_password(username: str):
        """重置管理员密码。"""
        user = db.session.scalar(select(AdminUser).where(AdminUser.username == username))
        if user is None:
            raise click.ClickException(f"找不到管理员「{username}」。")
        user.set_password(_prompt_password())
        db.session.commit()
        click.echo("密码已更新。")

    @app.cli.command("rerender-articles")
    @click.option("--dry-run", is_flag=True, help="只统计哪些文章的渲染结果会变化，不写入数据库")
    def rerender_articles(dry_run: bool):
        """用当前渲染器重新生成所有文章的 HTML 缓存（升级 Markdown 渲染规则后执行一次）。

        只更新 body_html，不改标题、正文、更新时间和版本号，所以不会打断正在编辑的页面，也不会改变文章顺序。
        """
        from sqlalchemy import text

        from app.models import Article
        from app.services.rendering import render_markdown

        changed = []
        total = 0
        for article_id, markdown, old_html in db.session.execute(select(Article.id, Article.body_markdown, Article.body_html)).all():
            total += 1
            new_html = render_markdown(markdown or "")
            if new_html != (old_html or ""):
                changed.append(article_id)
                if not dry_run:
                    db.session.execute(text("UPDATE articles SET body_html = :html WHERE id = :id"), {"html": new_html, "id": article_id})
        if not dry_run:
            db.session.commit()
        verb = "将会变化" if dry_run else "已更新"
        click.echo(f"共 {total} 篇文章，{verb} {len(changed)} 篇" + (f"：id={changed}" if changed else "") + "。")

    @app.cli.command("stats-prune")
    @click.option("--keep-days", default=60, show_default=True, type=click.IntRange(2, 3650), help="保留最近多少天的访客明细")
    @click.option("--dry-run", is_flag=True, help="只统计会处理多少，不写入")
    def stats_prune(keep_days: int, dry_run: bool):
        """把较早的访客明细汇总成每日数字并删除明细（累计数字不变，访客哈希不再保留）。可定期执行，也可以不执行。"""
        from app.services import stats

        result = stats.prune(keep_days, dry_run=dry_run)
        verb = "将会汇总" if dry_run else "已汇总"
        click.echo(f"{verb} {result['days']} 天、{result['rows']} 条明细（早于 {result['cutoff']}）。")

    @app.cli.command("import-worker")
    @click.option("--once", is_flag=True, help="处理完当前排队任务后退出（测试/调试用）")
    def import_worker(once: bool):
        """运行文件转换 worker（第一版只运行一个）。"""
        from app.services.importers.runner import run_worker

        click.echo("导入 worker 已启动，Ctrl+C 停止。")
        count = run_worker(once=once)
        click.echo(f"已处理 {count} 个任务。")
