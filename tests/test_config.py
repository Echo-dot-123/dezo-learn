"""配置校验：缺少配置时给出清晰错误；正式环境拒绝不安全默认值。"""
import os
import subprocess
import sys
from pathlib import Path

import pytest

from app.config import ConfigError, build_config

ROOT = Path(__file__).resolve().parents[1]
GOOD = {
    "APP_ENV": "development",
    "SECRET_KEY": "k" * 40,
    "DATABASE_URL": "mysql+pymysql://u:p@127.0.0.1:3306/study_dezo?charset=utf8mb4",
}


def cfg(**extra):
    return build_config({**GOOD, **extra}, env={})


def test_valid_config_defaults_match_requirements():
    c = cfg()
    assert c["MAX_DOCUMENT_BYTES"] == 20 * 1024 * 1024
    assert c["MAX_IMAGE_BYTES"] == 5 * 1024 * 1024
    assert c["MAX_PDF_PAGES"] == 200
    assert c["IMPORT_TIMEOUT_SECONDS"] == 120
    assert c["SESSION_COOKIE_HTTPONLY"] is True and c["SESSION_COOKIE_SAMESITE"] == "Lax"


def test_site_name_defaults_to_dezo_xuexi_xiaozhan_and_can_be_overridden():
    assert cfg()["SITE_NAME"] == "dezo学习小站"
    assert cfg(SITE_NAME="   ")["SITE_NAME"] == "dezo学习小站"
    assert cfg(SITE_NAME="我的站")["SITE_NAME"] == "我的站"


def test_missing_secret_key():
    with pytest.raises(ConfigError, match="SECRET_KEY"):
        build_config({**GOOD, "SECRET_KEY": ""}, env={})


@pytest.mark.parametrize("value", ["replace-with-a-random-secret", "changeme", "secret"])
def test_placeholder_secret_rejected_in_every_env(value):
    with pytest.raises(ConfigError, match="SECRET_KEY"):
        cfg(SECRET_KEY=value)


def test_missing_database_url():
    with pytest.raises(ConfigError, match="DATABASE_URL"):
        build_config({**GOOD, "DATABASE_URL": ""}, env={})


def test_sqlite_is_rejected():
    with pytest.raises(ConfigError, match="MySQL"):
        cfg(DATABASE_URL="sqlite:///x.db")


def test_non_integer_limit_is_reported():
    with pytest.raises(ConfigError, match="MAX_PDF_PAGES"):
        cfg(MAX_PDF_PAGES="abc")


def test_production_requires_strong_secure_settings():
    with pytest.raises(ConfigError) as exc:
        cfg(APP_ENV="production", SECRET_KEY="short", SESSION_COOKIE_SECURE="false")
    text = str(exc.value)
    assert "SECRET_KEY" in text and "SESSION_COOKIE_SECURE" in text


def test_production_rejects_placeholder_db_password_and_debug():
    with pytest.raises(ConfigError, match="CHANGE_ME"):
        cfg(APP_ENV="production", SESSION_COOKIE_SECURE="true",
            DATABASE_URL="mysql+pymysql://u:CHANGE_ME@127.0.0.1/study_dezo")
    with pytest.raises(ConfigError, match="DEBUG"):
        cfg(APP_ENV="production", SESSION_COOKIE_SECURE="true", FLASK_DEBUG="1")


def test_production_ok_when_secure():
    c = cfg(APP_ENV="production", SESSION_COOKIE_SECURE="true")
    assert c["SESSION_COOKIE_SECURE"] is True


def test_testing_env_refuses_non_test_database():
    with pytest.raises(ConfigError, match="_test"):
        cfg(APP_ENV="testing")
    cfg(APP_ENV="testing", DATABASE_URL="mysql+pymysql://u:p@127.0.0.1/study_dezo_test")


def test_storage_root_cannot_be_inside_static():
    with pytest.raises(ConfigError, match="static"):
        cfg(STORAGE_ROOT=str(ROOT / "app" / "static" / "uploads"))


def test_storage_root_default_is_outside_app():
    c = cfg()
    assert ROOT / "app" not in c["STORAGE_ROOT"].parents


def test_invalid_env_name():
    with pytest.raises(ConfigError, match="APP_ENV"):
        cfg(APP_ENV="staging")


def test_wsgi_import_without_config_prints_clear_message(tmp_path):
    env = {k: v for k, v in os.environ.items()
           if k not in {"SECRET_KEY", "DATABASE_URL", "APP_ENV", "STUDY_DEZO_ENV_FILE"}}
    env["STUDY_DEZO_ENV_FILE"] = str(tmp_path / "does-not-exist.env")
    result = subprocess.run([sys.executable, "-c", "import wsgi"], cwd=ROOT, env=env, capture_output=True, text=True)
    assert result.returncode == 2
    assert "配置错误" in result.stderr and "SECRET_KEY" in result.stderr
    assert "Traceback" not in result.stderr
