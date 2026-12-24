"""CLI：create-admin / set-admin-password（验收 1）。"""
from app.extensions import db
from app.models import AdminUser


def run(app, args, password_lines):
    runner = app.test_cli_runner()
    return runner.invoke(args=args, input="\n".join(password_lines) + "\n")


def test_create_admin_via_prompt(app):
    result = run(app, ["create-admin"], ["A-long-password-1", "A-long-password-1"])
    assert result.exit_code == 0, result.output
    assert "已创建" in result.output
    assert "A-long-password-1" not in result.output
    with app.app_context():
        user = db.session.query(AdminUser).one()
        assert user.username == "admin" and user.check_password("A-long-password-1")


def test_create_admin_rejects_second_admin(app, admin_user):
    result = run(app, ["create-admin", "--username", "other"], ["A-long-password-1", "A-long-password-1"])
    assert result.exit_code != 0 and "已存在" in result.output
    with app.app_context():
        assert db.session.query(AdminUser).count() == 1


def test_create_admin_rejects_short_password_then_accepts(app):
    result = run(app, ["create-admin"], ["short", "short", "A-long-password-1", "A-long-password-1"])
    assert result.exit_code == 0
    assert "至少" in result.output


def test_create_admin_rejects_bad_username(app):
    result = run(app, ["create-admin", "--username", "a b"], [])
    assert result.exit_code != 0


def test_password_cannot_be_passed_as_argument(app):
    result = run(app, ["create-admin", "--password", "x"], [])
    assert result.exit_code != 0 and "No such option" in result.output


def test_set_admin_password(app, admin_user):
    result = run(app, ["set-admin-password"], ["Another-long-pass-2", "Another-long-pass-2"])
    assert result.exit_code == 0, result.output
    with app.app_context():
        user = db.session.query(AdminUser).one()
        assert user.check_password("Another-long-pass-2")


def test_set_admin_password_unknown_user(app):
    result = run(app, ["set-admin-password", "--username", "ghost"], [])
    assert result.exit_code != 0 and "找不到" in result.output


def test_rerender_articles_updates_cached_html_without_touching_version_or_dates(app, make_article):
    """渲染规则升级后，已发布文章缓存的旧 HTML 要能一键重新生成；不能改版本号（否则会打断正在编辑的页面）。"""
    from app.models import Article

    aid = make_article(title="旧文章", body="~~删除~~\n\n| a |\n| :-: |\n| b |\n", published=True)
    with app.app_context():
        art = db.session.get(Article, aid)
        stale = "<p>删除 旧渲染结果</p>"
        db.session.execute(db.text("UPDATE articles SET body_html=:h WHERE id=:i"), {"h": stale, "i": aid})
        db.session.commit()
        before = (db.session.get(Article, aid).version, db.session.get(Article, aid).updated_at)
    runner = app.test_cli_runner()
    dry = runner.invoke(args=["rerender-articles", "--dry-run"])
    assert dry.exit_code == 0 and "将会变化 1 篇" in dry.output
    with app.app_context():
        assert db.session.get(Article, aid).body_html == stale  # 干跑不写入
    real = runner.invoke(args=["rerender-articles"])
    assert real.exit_code == 0 and "已更新 1 篇" in real.output
    with app.app_context():
        art = db.session.get(Article, aid)
        assert "<s>删除</s>" in art.body_html and 'class="al-c"' in art.body_html
        assert (art.version, art.updated_at) == before
    assert "已更新 0 篇" in runner.invoke(args=["rerender-articles"]).output  # 再跑一次没有变化
