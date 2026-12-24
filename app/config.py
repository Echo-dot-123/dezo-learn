"""配置加载与校验。

所有配置来自环境变量（可由 .env 文件补充）。缺少必需项或存在明显不安全配置时，
抛出 ConfigError，并给出可操作的中文提示。
"""
from __future__ import annotations

import os
from pathlib import Path
from typing import Mapping

PROJECT_ROOT = Path(__file__).resolve().parent.parent

SECRET_PLACEHOLDERS = {
    "",
    "replace-with-a-random-secret",
    "changeme",
    "change-me",
    "secret",
    "dev",
    "development",
}

VALID_ENVS = {"development", "production", "testing"}


class ConfigError(RuntimeError):
    """配置缺失或不安全。"""


def load_env_files() -> list[Path]:
    """加载 instance/.env 与 .env（不覆盖已有环境变量）。返回实际加载的文件。"""
    try:
        from dotenv import load_dotenv
    except ImportError:  # pragma: no cover
        return []
    loaded = []
    explicit = os.environ.get("STUDY_DEZO_ENV_FILE")
    candidates = [Path(explicit)] if explicit else [PROJECT_ROOT / "instance" / ".env", PROJECT_ROOT / ".env"]
    for path in candidates:
        if path.is_file():
            load_dotenv(path, override=False, encoding="utf-8")
            loaded.append(path)
    return loaded


def _get_int(env: Mapping[str, str], key: str, default: int, minimum: int = 0) -> int:
    raw = env.get(key)
    if raw is None or raw.strip() == "":
        return default
    try:
        value = int(raw.strip())
    except ValueError:
        raise ConfigError(f"环境变量 {key} 必须是整数，当前值：{raw!r}") from None
    if value < minimum:
        raise ConfigError(f"环境变量 {key} 不能小于 {minimum}，当前值：{value}")
    return value


def _get_bool(env: Mapping[str, str], key: str, default: bool) -> bool:
    raw = env.get(key)
    if raw is None or raw.strip() == "":
        return default
    value = raw.strip().lower()
    if value in {"1", "true", "yes", "on"}:
        return True
    if value in {"0", "false", "no", "off"}:
        return False
    raise ConfigError(f"环境变量 {key} 必须是 true 或 false，当前值：{raw!r}")


def build_config(overrides: Mapping[str, object] | None = None, env: Mapping[str, str] | None = None) -> dict:
    """根据环境变量（及可选覆盖项）生成配置字典并校验。"""
    source: dict[str, str] = dict(os.environ if env is None else env)
    if overrides:
        source.update({k: str(v) for k, v in overrides.items() if v is not None})

    app_env = source.get("APP_ENV", "development").strip().lower()
    if app_env not in VALID_ENVS:
        raise ConfigError(f"APP_ENV 只能是 {', '.join(sorted(VALID_ENVS))}，当前值：{app_env!r}")

    secret = source.get("SECRET_KEY", "").strip()
    if secret.lower() in SECRET_PLACEHOLDERS:
        raise ConfigError(
            "未设置有效的 SECRET_KEY。请生成随机密钥并写入 .env：\n"
            '  python -c "import secrets; print(secrets.token_hex(32))"'
        )

    database_url = source.get("DATABASE_URL", "").strip()
    if not database_url:
        raise ConfigError(
            "未设置 DATABASE_URL。请复制 .env.example 为 .env 并填写 MySQL 连接串，例如：\n"
            "  mysql+pymysql://用户:密码@127.0.0.1:3306/study_dezo?charset=utf8mb4"
        )
    if not database_url.startswith("mysql+pymysql://"):
        raise ConfigError("DATABASE_URL 必须以 mysql+pymysql:// 开头（本项目仅支持 MySQL）。")

    storage_raw = source.get("STORAGE_ROOT", "./var/storage").strip() or "./var/storage"
    storage_root = Path(storage_raw)
    if not storage_root.is_absolute():
        storage_root = PROJECT_ROOT / storage_root
    storage_root = storage_root.resolve()
    static_dir = (PROJECT_ROOT / "app" / "static").resolve()
    if storage_root == static_dir or static_dir in storage_root.parents:
        raise ConfigError("STORAGE_ROOT 不能位于 app/static 之内，否则上传文件可能被公开访问。")

    cookie_secure = _get_bool(source, "SESSION_COOKIE_SECURE", False)

    if app_env == "production":
        problems = []
        if len(secret) < 32:
            problems.append("SECRET_KEY 长度至少 32 个字符")
        if not cookie_secure:
            problems.append("SESSION_COOKIE_SECURE 必须为 true（正式环境使用 HTTPS）")
        if "CHANGE_ME" in database_url:
            problems.append("DATABASE_URL 仍包含占位密码 CHANGE_ME")
        if _get_bool(source, "FLASK_DEBUG", False):
            problems.append("正式环境禁止开启 FLASK_DEBUG")
        if problems:
            raise ConfigError("正式环境配置不安全：\n  - " + "\n  - ".join(problems))

    if app_env == "testing":
        db_name = database_url.split("?", 1)[0].rsplit("/", 1)[-1]
        if not db_name.endswith("_test"):
            raise ConfigError(f"测试环境的数据库名必须以 _test 结尾，当前：{db_name!r}。拒绝操作以防误清库。")

    max_document = _get_int(source, "MAX_DOCUMENT_BYTES", 20 * 1024 * 1024, 1024)
    max_image = _get_int(source, "MAX_IMAGE_BYTES", 5 * 1024 * 1024, 1024)
    max_images_per_import = _get_int(source, "MAX_IMAGES_PER_IMPORT", 20, 0)

    return {
        "APP_ENV": app_env,
        "SECRET_KEY": secret,
        "SQLALCHEMY_DATABASE_URI": database_url,
        "SQLALCHEMY_ENGINE_OPTIONS": {"pool_pre_ping": True, "pool_recycle": 1800},
        "SQLALCHEMY_TRACK_MODIFICATIONS": False,
        "STORAGE_ROOT": storage_root,
        "MAX_DOCUMENT_BYTES": max_document,
        "MAX_IMAGE_BYTES": max_image,
        "MAX_PDF_PAGES": _get_int(source, "MAX_PDF_PAGES", 200, 1),
        "IMPORT_TIMEOUT_SECONDS": _get_int(source, "IMPORT_TIMEOUT_SECONDS", 120, 1),
        "MAX_IMAGES_PER_IMPORT": max_images_per_import,
        "MAX_IMAGE_PIXELS": _get_int(source, "MAX_IMAGE_PIXELS", 40_000_000, 1000),
        "MAX_ZIP_ENTRIES": _get_int(source, "MAX_ZIP_ENTRIES", 2000, 1),
        "MAX_ZIP_UNCOMPRESSED_BYTES": _get_int(source, "MAX_ZIP_UNCOMPRESSED_BYTES", 150 * 1024 * 1024, 1024),
        "MAX_ZIP_RATIO": _get_int(source, "MAX_ZIP_RATIO", 100, 1),
        "IMPORT_MEMORY_MB": _get_int(source, "IMPORT_MEMORY_MB", 1024, 0),
        "MAX_BODY_CHARS": _get_int(source, "MAX_BODY_CHARS", 2_000_000, 1000),
        # 一次请求可能含 1 个文档 + 若干图片，整体上限据此推算，逐文件再单独检查。
        "MAX_CONTENT_LENGTH": max_document + max_image * max_images_per_import + 1024 * 1024,
        "SITE_NAME": source.get("SITE_NAME", "dezo学习小站").strip() or "dezo学习小站",
        "SITE_DESCRIPTION": source.get("SITE_DESCRIPTION", "个人学习文档整理").strip(),
        "PER_PAGE": _get_int(source, "PER_PAGE", 10, 1),
        # 访问统计：在线窗口（秒）、“一次访问”的间隔（秒）、是否排除管理员/搜索引擎爬虫、是否在页脚公开显示
        "STATS_ONLINE_SECONDS": _get_int(source, "STATS_ONLINE_SECONDS", 300, 30),
        "STATS_VISIT_GAP_SECONDS": _get_int(source, "STATS_VISIT_GAP_SECONDS", 1800, 60),
        "STATS_EXCLUDE_ADMINS": _get_bool(source, "STATS_EXCLUDE_ADMINS", False),
        "STATS_EXCLUDE_BOTS": _get_bool(source, "STATS_EXCLUDE_BOTS", False),
        "STATS_PUBLIC": _get_bool(source, "STATS_PUBLIC", True),
        "LOGIN_MAX_FAILURES": _get_int(source, "LOGIN_MAX_FAILURES", 5, 1),
        "LOGIN_WINDOW_SECONDS": _get_int(source, "LOGIN_WINDOW_SECONDS", 900, 1),
        "TRUSTED_PROXY_COUNT": _get_int(source, "TRUSTED_PROXY_COUNT", 0, 0),
        "SESSION_COOKIE_SECURE": cookie_secure,
        "SESSION_COOKIE_HTTPONLY": True,
        "SESSION_COOKIE_SAMESITE": "Lax",
        "PERMANENT_SESSION_LIFETIME": _get_int(source, "SESSION_LIFETIME_HOURS", 12, 1) * 3600,
        "WTF_CSRF_TIME_LIMIT": 8 * 3600,
        "JSON_AS_ASCII": False,
        "WORKER_POLL_SECONDS": _get_int(source, "WORKER_POLL_SECONDS", 2, 1),
    }
