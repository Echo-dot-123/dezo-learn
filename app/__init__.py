"""study-dezo 应用工厂。

注意：本模块顶层不导入 Flask 等重依赖，转换子进程（app.services.importers.child）
会导入 app 包，保持其启动轻量。
"""
from __future__ import annotations

import logging
import sys
from pathlib import Path


def create_app(overrides: dict | None = None, use_environment: bool = True):
    """创建应用。

    overrides：覆盖配置（测试使用）；use_environment=False 时完全忽略系统环境变量与 .env。
    """
    from flask import Flask

    from app.config import ConfigError, build_config, load_env_files  # noqa: F401

    if use_environment:
        load_env_files()
        config = build_config(overrides)
    else:
        config = build_config(overrides, env={})

    flask_app = Flask(__name__, instance_relative_config=False)
    flask_app.config.update(config)
    flask_app.config["TESTING"] = config["APP_ENV"] == "testing"
    flask_app.config["DEBUG"] = False  # 调试模式只通过 `flask run --debug` 在开发时开启

    _configure_logging(flask_app)

    if config["TRUSTED_PROXY_COUNT"] > 0:
        from werkzeug.middleware.proxy_fix import ProxyFix

        n = config["TRUSTED_PROXY_COUNT"]
        flask_app.wsgi_app = ProxyFix(flask_app.wsgi_app, x_for=n, x_proto=n, x_host=n)

    from app.extensions import csrf, db, login_manager, migrate
    from app.services.storage import Storage

    db.init_app(flask_app)
    migrate.init_app(flask_app, db, directory=str(_migrations_dir()))
    csrf.init_app(flask_app)
    login_manager.init_app(flask_app)
    login_manager.login_view = "auth.login"
    login_manager.session_protection = "strong"

    import app.models  # noqa: F401  注册模型

    storage = Storage(config["STORAGE_ROOT"])
    storage.ensure_dirs()
    flask_app.extensions["storage"] = storage

    from app import errors, security
    from app.admin import bp as admin_bp
    from app.auth import bp as auth_bp
    from app.public import bp as public_bp

    flask_app.register_blueprint(public_bp)
    flask_app.register_blueprint(auth_bp)
    flask_app.register_blueprint(admin_bp)
    errors.register(flask_app)
    security.register(flask_app)

    from app.utils import format_local

    flask_app.jinja_env.filters["local_dt"] = format_local

    @flask_app.url_defaults
    def add_static_version(endpoint, values):
        """给 /static/ 的地址加 ?v=<文件修改时间>：文件更新后 URL 随之变化，浏览器不会继续用缓存的旧脚本/样式。"""
        if endpoint != "static" or "v" in values or "filename" not in values:
            return
        try:
            target = Path(flask_app.static_folder) / values["filename"]
            values["v"] = int(target.stat().st_mtime)
        except (OSError, ValueError):
            pass

    @flask_app.context_processor
    def inject_site():
        return {
            "site_name": flask_app.config["SITE_NAME"],
            "site_description": flask_app.config["SITE_DESCRIPTION"],
        }

    @flask_app.context_processor
    def inject_stats():
        from flask import request

        from app.services import stats

        def site_stats():
            """页脚用：只在读者页面、且配置为公开时才取数；出错返回 None（页脚就不显示这一行）。"""
            if request.blueprint != "public" or not flask_app.config["STATS_PUBLIC"]:
                return None
            return stats.snapshot()

        return {"site_stats": site_stats}

    @flask_app.context_processor
    def inject_layout():
        """前台公共布局用的数据：导航里的分类、右侧栏、页脚友情链接。都按请求缓存；出错时给空数据，页面照常打开。"""
        from flask import g

        def cached(key, load, default):
            if not hasattr(g, key):
                try:
                    setattr(g, key, load())
                except Exception:  # noqa: BLE001
                    logging.getLogger(__name__).warning("加载布局数据失败：%s", key, exc_info=True)
                    from app.extensions import db

                    db.session.rollback()
                    setattr(g, key, default)
            return getattr(g, key)

        def nav_roots():
            from app.services import categories

            return cached("_nav_roots", lambda: categories.load_tree()[0], [])

        def sidebar():
            from app.services import queries, tags

            return cached(
                "_sidebar",
                lambda: {"latest": queries.latest_published(8), "hot": queries.hot_published(8), "cloud": tags.cloud(40)},
                {"latest": [], "hot": [], "cloud": []},
            )

        def friend_links():
            from sqlalchemy import select

            from app.extensions import db
            from app.models import FriendLink

            def load():
                rows = db.session.scalars(select(FriendLink).order_by(FriendLink.sort_order, FriendLink.id)).all()
                return [r for r in rows if r.url.startswith(("http://", "https://"))]

            return cached("_friend_links", load, [])

        return {"nav_roots": nav_roots, "sidebar": sidebar, "friend_links": friend_links}

    from app import cli

    cli.register(flask_app)
    return flask_app


def _migrations_dir():
    from pathlib import Path

    return Path(__file__).resolve().parent.parent / "migrations"


def _configure_logging(flask_app) -> None:
    if flask_app.config["APP_ENV"] == "testing":
        return
    root = logging.getLogger()
    if not root.handlers:
        handler = logging.StreamHandler(sys.stderr)
        handler.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(name)s: %(message)s"))
        root.addHandler(handler)
    root.setLevel(logging.INFO)
    # 不记录请求体、表单或凭据；werkzeug 访问日志只含方法与路径。
    flask_app.logger.setLevel(logging.INFO)
