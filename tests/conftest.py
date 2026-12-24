"""测试基础设施。

- 必须使用真实 MySQL：通过环境变量 TEST_DATABASE_URL 指定，库名必须以 _test 结尾。
- 每个测试前清空所有业务表（保留 alembic_version），不触碰其他数据库。
- schema 由 Alembic 迁移创建，因此迁移本身也被每次测试运行验证。
"""
from __future__ import annotations

import os
import re
import shutil
from pathlib import Path

import pytest
from sqlalchemy import text

from app import create_app
from app.extensions import db

PROJECT_ROOT = Path(__file__).resolve().parents[1]
TEST_PASSWORD = "Test-Passw0rd-Local"


def _require_test_url() -> str:
    url = os.environ.get("TEST_DATABASE_URL", "").strip()
    if not url:
        pytest.exit("未设置 TEST_DATABASE_URL。请指向一个专用的 MySQL 测试库（库名以 _test 结尾）。", returncode=2)
    name = url.split("?", 1)[0].rsplit("/", 1)[-1]
    if not name.endswith("_test"):
        pytest.exit(f"TEST_DATABASE_URL 的库名 {name!r} 不以 _test 结尾，拒绝运行（会清空该库）。", returncode=2)
    return url


@pytest.fixture(scope="session")
def storage_root(tmp_path_factory):
    return tmp_path_factory.mktemp("storage")


@pytest.fixture(scope="session")
def app(storage_root):
    url = _require_test_url()
    flask_app = create_app(
        {
            "APP_ENV": "testing",
            "SECRET_KEY": "test-secret-key-0123456789abcdef0123456789abcdef",
            "DATABASE_URL": url,
            "STORAGE_ROOT": str(storage_root),
            "PER_PAGE": 5,
            "LOGIN_MAX_FAILURES": 3,
            "LOGIN_WINDOW_SECONDS": 600,
            "IMPORT_TIMEOUT_SECONDS": 30,
            "SITE_NAME": "测试笔记站",
        },
        use_environment=False,
    )
    from flask_migrate import upgrade

    with flask_app.app_context():
        with db.engine.begin() as conn:
            conn.execute(text("SET FOREIGN_KEY_CHECKS=0"))
            for (table,) in conn.execute(text("SHOW TABLES")).fetchall():
                conn.execute(text(f"DROP TABLE IF EXISTS `{table}`"))
            conn.execute(text("SET FOREIGN_KEY_CHECKS=1"))
        upgrade(directory=str(PROJECT_ROOT / "migrations"))
    return flask_app


@pytest.fixture(autouse=True)
def clean_state(app, storage_root):
    with app.app_context():
        db.session.remove()
        with db.engine.begin() as conn:
            conn.execute(text("SET FOREIGN_KEY_CHECKS=0"))
            for (table,) in conn.execute(text("SHOW TABLES")).fetchall():
                if table != "alembic_version":
                    conn.execute(text(f"TRUNCATE TABLE `{table}`"))
            conn.execute(text("SET FOREIGN_KEY_CHECKS=1"))
    for sub in ("files", "tmp", "work"):
        shutil.rmtree(storage_root / sub, ignore_errors=True)
    app.extensions["storage"].ensure_dirs()
    # 恢复可能被个别测试修改的限制
    defaults = {
        "MAX_DOCUMENT_BYTES": 20 * 1024 * 1024,
        "MAX_IMAGE_BYTES": 5 * 1024 * 1024,
        "MAX_ZIP_UNCOMPRESSED_BYTES": 150 * 1024 * 1024,
        "MAX_PDF_PAGES": 200,
        "IMPORT_TIMEOUT_SECONDS": 30,
        "MAX_IMAGES_PER_IMPORT": 20,
        "MAX_IMAGE_PIXELS": 40_000_000,
    }
    original = {k: app.config[k] for k in defaults}
    app.config.update(defaults)
    yield
    app.config.update(original)
    with app.app_context():
        db.session.remove()


@pytest.fixture()
def client(app):
    return app.test_client()


@pytest.fixture()
def admin_user(app):
    from app.models import AdminUser

    with app.app_context():
        user = AdminUser(username="admin")
        user.set_password(TEST_PASSWORD)
        db.session.add(user)
        db.session.commit()
    return {"username": "admin", "password": TEST_PASSWORD}


def csrf_token(client, path="/admin/login") -> str:
    html = client.get(path, follow_redirects=True).get_data(as_text=True)
    match = re.search(r'name="csrf_token"[^>]*value="([^"]+)"', html) or re.search(
        r'name="csrf-token" content="([^"]+)"', html
    )
    assert match, f"页面 {path} 中没有 CSRF 令牌"
    return match.group(1)


@pytest.fixture()
def admin_client(app, admin_user):
    """已登录的管理员客户端；带 .token 属性（有效的 CSRF 令牌）。"""
    c = app.test_client()
    token = csrf_token(c)
    response = c.post(
        "/admin/login",
        data={"username": admin_user["username"], "password": admin_user["password"], "csrf_token": token},
    )
    assert response.status_code == 302, response.get_data(as_text=True)[:500]
    c.token = csrf_token(c, "/admin/")
    return c


@pytest.fixture()
def make_article(app):
    """直接在数据库创建文章，返回 id。"""
    from app.models import Article
    from app.models.content import STATUS_DRAFT, STATUS_PUBLISHED
    from app.services.publishing import create_draft
    from app.utils import utcnow

    def _make(title="示例文章", body="# 小节\n\n正文内容 hello", published=True, category_id=None, slug=None, summary=""):
        with app.app_context():
            article = create_draft(title, body_markdown=body, category_id=category_id, slug=slug, summary=summary)
            if published:
                article.status = STATUS_PUBLISHED
                article.published_at = utcnow()
            db.session.commit()
            return article.id

    return _make
