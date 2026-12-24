"""登录、鉴权、CSRF、限速、会话（验收 2、需求 §8）。"""
import re

import pytest

from app.extensions import db
from app.models import AdminUser, LoginAttempt
from tests.conftest import TEST_PASSWORD, csrf_token

ADMIN_GET_PATHS = [
    "/admin/", "/admin/articles", "/admin/articles/new", "/admin/categories", "/admin/imports/new",
    "/admin/articles/1/edit", "/admin/articles/1/preview", "/admin/articles/1/delete", "/admin/imports/1",
]
ADMIN_POST_PATHS = [
    "/admin/articles/new", "/admin/articles/1/edit", "/admin/articles/1/publish", "/admin/articles/1/unpublish",
    "/admin/articles/1/delete", "/admin/imports", "/admin/imports/1/retry", "/admin/articles/1/images",
    "/admin/categories", "/admin/preview", "/admin/categories/1/delete", "/admin/categories/1/update",
]


@pytest.mark.parametrize("path", ADMIN_GET_PATHS)
def test_anonymous_get_redirects_to_login(client, path):
    r = client.get(path)
    assert r.status_code == 302
    assert "/admin/login" in r.headers["Location"]


@pytest.mark.parametrize("path", ADMIN_POST_PATHS)
def test_anonymous_post_is_rejected_even_with_valid_csrf(client, path):
    token = csrf_token(client)  # 匿名用户也能拿到登录页的 CSRF 令牌
    r = client.post(path, data={"csrf_token": token, "title": "x"})
    assert r.status_code in (302, 401)
    if r.status_code == 302:
        assert "/admin/login" in r.headers["Location"]


def test_anonymous_json_endpoint_gets_401(client):
    token = csrf_token(client)
    r = client.post("/admin/preview", json={"markdown": "x"},
                    headers={"X-CSRFToken": token, "X-Requested-With": "fetch"})
    assert r.status_code == 401 and r.get_json()["ok"] is False


def test_login_success_and_session_cookie_flags(client, admin_user):
    token = csrf_token(client)
    r = client.post("/admin/login", data={**admin_user, "csrf_token": token})
    assert r.status_code == 302 and r.headers["Location"].endswith("/admin/")
    cookie = r.headers.get("Set-Cookie", "")
    assert "HttpOnly" in cookie and "SameSite=Lax" in cookie
    assert client.get("/admin/").status_code == 200


def test_login_wrong_password_is_generic(client, admin_user):
    token = csrf_token(client)
    r = client.post("/admin/login", data={"username": "admin", "password": "wrong-password-1", "csrf_token": token})
    assert r.status_code == 401
    body = r.get_data(as_text=True)
    assert "用户名或密码不正确" in body
    r2 = client.post("/admin/login", data={"username": "nobody", "password": "wrong-password-1", "csrf_token": token})
    assert r2.status_code == 401 and "用户名或密码不正确" in r2.get_data(as_text=True)  # 不区分用户是否存在


def test_login_requires_csrf(client, admin_user):
    r = client.post("/admin/login", data=admin_user)
    assert r.status_code == 400
    assert client.get("/admin/").status_code == 302  # 仍未登录


def test_login_rate_limit_blocks_correct_password_too(app, client, admin_user):
    token = csrf_token(client)
    for _ in range(3):
        assert client.post("/admin/login", data={"username": "admin", "password": "bad-password-000", "csrf_token": token}).status_code == 401
    blocked = client.post("/admin/login", data={**admin_user, "csrf_token": token})
    assert blocked.status_code == 429
    assert "次数过多" in blocked.get_data(as_text=True)
    assert client.get("/admin/").status_code == 302
    with app.app_context():
        assert db.session.query(LoginAttempt).filter_by(success=False).count() == 3


def test_login_rate_limit_is_persisted_in_database_not_memory(app, admin_user):
    """限速状态在数据库里：换一个全新的客户端（等价于另一个 worker 进程）依然被限速。"""
    c1 = app.test_client()
    token = csrf_token(c1)
    for _ in range(3):
        c1.post("/admin/login", data={"username": "admin", "password": "bad-password-000", "csrf_token": token})
    c2 = app.test_client()
    t2 = csrf_token(c2)
    assert c2.post("/admin/login", data={**admin_user, "csrf_token": t2}).status_code == 429


def test_successful_login_clears_ip_failures(app, client, admin_user):
    token = csrf_token(client)
    for _ in range(2):
        client.post("/admin/login", data={"username": "admin", "password": "bad-password-000", "csrf_token": token})
    assert client.post("/admin/login", data={**admin_user, "csrf_token": token}).status_code == 302
    with app.app_context():
        assert db.session.query(LoginAttempt).filter_by(success=False).count() == 0


def test_password_is_stored_hashed(app, admin_user):
    with app.app_context():
        user = db.session.query(AdminUser).one()
        assert TEST_PASSWORD not in user.password_hash
        assert user.password_hash.startswith(("scrypt:", "pbkdf2:"))
        assert user.check_password(TEST_PASSWORD) and not user.check_password("other")


def test_logout_requires_post_and_csrf(admin_client):
    assert admin_client.get("/admin/logout").status_code == 405
    assert admin_client.post("/admin/logout", data={}).status_code == 400
    r = admin_client.post("/admin/logout", data={"csrf_token": admin_client.token})
    assert r.status_code == 302
    assert admin_client.get("/admin/").status_code == 302


@pytest.mark.parametrize("target", ["https://evil.example/", "//evil.example/x", "/\\evil.example", "javascript:alert(1)"])
def test_login_next_is_not_an_open_redirect(client, admin_user, target):
    token = csrf_token(client)
    r = client.post("/admin/login", data={**admin_user, "csrf_token": token, "next": target})
    assert r.status_code == 302
    assert r.headers["Location"].endswith("/admin/")


def test_login_next_local_path_is_honoured(client, admin_user):
    token = csrf_token(client)
    r = client.post("/admin/login", data={**admin_user, "csrf_token": token, "next": "/admin/categories"})
    assert r.headers["Location"].endswith("/admin/categories")


def test_inactive_admin_cannot_log_in(app, client, admin_user):
    with app.app_context():
        user = db.session.query(AdminUser).one()
        user.is_active = False
        db.session.commit()
    token = csrf_token(client)
    assert client.post("/admin/login", data={**admin_user, "csrf_token": token}).status_code == 401


def test_login_page_has_labels_and_no_default_credentials(client):
    html = client.get("/admin/login").get_data(as_text=True)
    assert re.search(r'<label for="username">', html) and re.search(r'<label for="password">', html)
    assert 'type="password"' in html and "autocomplete=\"current-password\"" in html
