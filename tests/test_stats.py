"""访问统计：当前在线、今日访客、累计访问。口径与隐私见 app/services/stats.py。"""
import re
import threading
from datetime import timedelta

import pytest
from sqlalchemy import text

from app.extensions import db
from app.models import DailyStat, VisitorDay
from app.services import stats
from app.utils import utcnow

UA = "Mozilla/5.0 (Windows NT 10.0) Chrome/120"


@pytest.fixture(autouse=True)
def fresh_cache():
    stats.reset_cache()
    yield
    stats.reset_cache()


def visit(app, path="/", ip="203.0.113.7", ua=UA, method="GET", headers=None):
    c = app.test_client()
    h = {"User-Agent": ua, **(headers or {})}
    return c.open(path, method=method, environ_base={"REMOTE_ADDR": ip}, headers=h)


def rows(app):
    with app.app_context():
        return [(r.day, r.visitor_hash, r.visits, r.page_views, r.first_seen, r.last_seen) for r in db.session.query(VisitorDay).all()]


def footer_numbers(html):
    def num(key):
        m = re.search(rf'data-stat="{key}">([\d,]+)<', html)
        return int(m.group(1).replace(",", "")) if m else None

    return {"total": num("total_visits"), "today": num("today"), "online": num("online")}


def snap(app, **kw):
    with app.app_context():
        return stats.snapshot(use_cache=False)


def age_rows(app, minutes):
    with app.app_context():
        db.session.execute(text("UPDATE visitor_days SET last_seen = :t"), {"t": utcnow() - timedelta(minutes=minutes)})
        db.session.commit()
    stats.reset_cache()


# ---------- 基本计数 ----------
def test_first_visit_counts_one_online_one_today_one_total(app):
    html = visit(app).get_data(as_text=True)
    assert footer_numbers(html) == {"total": 1, "today": 1, "online": 1}
    assert "总访问量" in html and "今日访客" in html and "当前在线" in html


def test_reloading_within_30_minutes_is_still_one_visit_but_counts_page_views(app):
    for _ in range(4):
        visit(app)
    (r,) = rows(app)
    assert r[2] == 1 and r[3] == 4  # visits=1, page_views=4
    assert footer_numbers(visit(app).get_data(as_text=True))["total"] == 1


def test_returning_after_the_gap_is_a_new_visit_but_same_visitor_today(app):
    visit(app)
    age_rows(app, 31)
    html = visit(app).get_data(as_text=True)
    assert footer_numbers(html) == {"total": 2, "today": 1, "online": 1}


def test_different_ip_or_browser_are_different_visitors(app):
    visit(app, ip="203.0.113.7")
    visit(app, ip="203.0.113.8")
    html = visit(app, ip="203.0.113.7", ua="Mozilla/5.0 (iPhone) Safari").get_data(as_text=True)
    assert footer_numbers(html) == {"total": 3, "today": 3, "online": 3}


def test_online_means_active_in_the_last_five_minutes(app):
    visit(app)
    age_rows(app, 4)
    assert footer_numbers(visit(app, ip="198.51.100.1").get_data(as_text=True))["online"] == 2
    age_rows(app, 6)
    s = snap(app)
    assert s["online"] == 0 and s["today"] == 2  # 超过 5 分钟不在线，但仍是今日访客


def test_yesterdays_visitors_are_not_today_but_stay_in_the_total(app):
    visit(app)
    with app.app_context():
        db.session.execute(text("UPDATE visitor_days SET day = :d"), {"d": stats.local_today() - timedelta(days=1)})
        db.session.commit()
    s = snap(app)
    assert s["today"] == 0 and s["total_visits"] == 1


def test_numbers_are_formatted_with_thousands_separator(app):
    with app.app_context():
        db.session.add(DailyStat(day=stats.local_today() - timedelta(days=3), visitors=1000, visits=326900, page_views=500000))
        db.session.commit()
    html = visit(app).get_data(as_text=True)
    assert "326,901" in html and footer_numbers(html)["total"] == 326901


# ---------- 哪些请求算 ----------
@pytest.mark.parametrize("path", ["/search?q=abc", "/articles/pub"])
def test_reader_pages_are_counted(app, make_article, path):
    make_article(title="公开", slug="pub")
    assert visit(app, path).status_code == 200
    assert len(rows(app)) == 1


@pytest.mark.parametrize("path", ["/healthz", "/static/css/site.css", "/nonexistent", "/articles/missing", "/admin/login", "/media/" + "a" * 32, "/stats/ping"])
def test_other_requests_are_not_counted(app, path):
    visit(app, path)
    assert rows(app) == []


def test_only_successful_get_is_counted(app):
    visit(app, "/", method="POST")
    visit(app, "/", method="HEAD")
    visit(app, "/", headers={"Sec-Purpose": "prefetch"})
    assert rows(app) == []


def test_draft_article_404_is_not_counted(app, make_article):
    make_article(title="草稿", slug="d", published=False)
    assert visit(app, "/articles/d").status_code == 404 and rows(app) == []


def test_admin_pages_never_count_and_have_no_public_footer(app, admin_client):
    admin_client.get("/admin/")
    admin_client.get("/admin/articles")
    html = admin_client.get("/admin/articles/new").get_data(as_text=True)
    assert rows(app) == [] and "site-stats" not in html


def test_login_page_and_error_pages_have_no_stats_footer(app, client):
    assert "site-stats" not in client.get("/admin/login").get_data(as_text=True)
    assert "site-stats" not in client.get("/nonexistent").get_data(as_text=True)


# ---------- 隐私 ----------
def test_real_ip_and_user_agent_are_never_stored(app):
    visit(app, ip="203.0.113.77", ua="UniqueAgent/9.9 secret-token")
    with app.app_context():
        dump = db.session.execute(text("SELECT CONCAT_WS('|', day, visitor_hash, first_seen, last_seen, visits, page_views) FROM visitor_days")).scalar()
        cols = [c[0] for c in db.session.execute(text("SHOW COLUMNS FROM visitor_days")).fetchall()]
    assert "203.0.113.77" not in dump and "UniqueAgent" not in dump
    assert not any("ip" == c or "agent" in c for c in cols)
    (r,) = rows(app)
    assert re.fullmatch(r"[0-9a-f]{64}", r[1])


def test_hash_changes_every_day_and_depends_on_the_secret():
    from datetime import date

    a = stats.visitor_hash("k" * 40, date(2026, 11, 25), "1.2.3.4", UA)
    assert a != stats.visitor_hash("k" * 40, date(2026, 11, 26), "1.2.3.4", UA)  # 不同日期不可关联
    assert a != stats.visitor_hash("j" * 40, date(2026, 11, 25), "1.2.3.4", UA)  # 没有密钥算不出
    assert a == stats.visitor_hash("k" * 40, date(2026, 11, 25), "1.2.3.4", UA)


def test_ipv6_addresses_in_the_same_64_are_one_visitor():
    from datetime import date

    d = date(2026, 11, 25)
    a = stats.visitor_hash("k" * 40, d, "2001:db8:1:2:aaaa:bbbb:cccc:dddd", UA)
    assert a == stats.visitor_hash("k" * 40, d, "2001:db8:1:2:1111:2222:3333:4444", UA)
    assert a != stats.visitor_hash("k" * 40, d, "2001:db8:1:3::1", UA)


def test_forwarded_header_cannot_forge_visitors_without_trusted_proxy(app):
    visit(app, headers={"X-Forwarded-For": "1.1.1.1"})
    visit(app, headers={"X-Forwarded-For": "2.2.2.2"})
    assert len(rows(app)) == 1  # TRUSTED_PROXY_COUNT=0：伪造的转发头被忽略


# ---------- 心跳 ----------
def test_ping_keeps_visitor_online_without_adding_page_views(app):
    visit(app)
    age_rows(app, 4)
    before = rows(app)[0]
    r = visit(app, "/stats/ping", method="POST")
    assert r.status_code == 200 and r.headers["Cache-Control"] == "no-store"
    data = r.get_json()
    assert data == {"online": 1, "today": 1, "total_visits": 1, "total_page_views": 1, "total_visitors": 1}
    after = rows(app)[0]
    assert after[3] == before[3] and after[5] > before[5]  # 页面浏览不变，最近活动时间更新


def test_ping_without_prior_visit_creates_a_visitor(app):
    r = visit(app, "/stats/ping", method="POST")
    assert r.get_json()["online"] == 1
    (row,) = rows(app)
    assert row[3] == 0  # 0 次页面浏览


def test_ping_needs_no_csrf_token_but_only_accepts_post(app, client):
    assert client.post("/stats/ping").status_code == 200
    assert client.get("/stats/ping").status_code == 405


def test_cross_site_ping_is_ignored(app):
    r = visit(app, "/stats/ping", method="POST", headers={"Sec-Fetch-Site": "cross-site"})
    assert r.status_code == 204 and rows(app) == []


def test_ping_after_the_gap_counts_a_new_visit(app):
    visit(app)
    age_rows(app, 40)
    visit(app, "/stats/ping", method="POST")
    assert rows(app)[0][2] == 2


# ---------- 配置开关 ----------
def test_stats_can_be_hidden_from_readers(app):
    app.config["STATS_PUBLIC"] = False
    try:
        html = visit(app).get_data(as_text=True)
        assert "site-stats" not in html and len(rows(app)) == 1  # 仍在后台记录
        assert visit(app, "/stats/ping", method="POST").status_code == 204
    finally:
        app.config["STATS_PUBLIC"] = True


def test_bots_and_admins_can_be_excluded(app, admin_client):
    app.config["STATS_EXCLUDE_BOTS"] = True
    app.config["STATS_EXCLUDE_ADMINS"] = True
    try:
        visit(app, ua="Mozilla/5.0 (compatible; Baiduspider/2.0)")
        visit(app, ua="")
        visit(app, ua="curl/8.0")
        assert rows(app) == []
        admin_client.get("/")
        assert rows(app) == []
        visit(app)
        assert len(rows(app)) == 1
    finally:
        app.config["STATS_EXCLUDE_BOTS"] = False
        app.config["STATS_EXCLUDE_ADMINS"] = False


def test_default_counts_everything_including_bots_and_admins(app, admin_client):
    visit(app, ua="Baiduspider/2.0")
    admin_client.get("/")
    assert len(rows(app)) == 2


# ---------- 稳健性 ----------
def test_stats_failure_never_breaks_pages(app, monkeypatch, make_article):
    make_article(title="公开", slug="pub")

    def boom(*a, **k):
        raise RuntimeError("db down SECRET-xyz")

    monkeypatch.setattr(stats, "_write", boom)
    r = visit(app, "/articles/pub")
    assert r.status_code == 200 and "SECRET-xyz" not in r.get_data(as_text=True)


def test_snapshot_failure_hides_the_footer_line(app, monkeypatch):
    monkeypatch.setattr(stats, "snapshot", lambda **k: None)
    html = visit(app).get_data(as_text=True)
    assert "site-stats" not in html and "内容仅供阅读" in html


def test_concurrent_visits_of_one_visitor_make_one_row(app):
    errors = []

    def hit():
        try:
            visit(app)
        except Exception as exc:  # noqa: BLE001
            errors.append(exc)

    threads = [threading.Thread(target=hit) for _ in range(12)]
    [t.start() for t in threads]
    [t.join() for t in threads]
    assert not errors
    (r,) = rows(app)
    assert r[2] == 1 and r[3] == 12


# ---------- 归档 ----------
def test_prune_archives_old_days_without_changing_totals(app):
    for i, ip in enumerate(("1.1.1.1", "1.1.1.2", "1.1.1.3")):
        visit(app, ip=ip)
    with app.app_context():
        db.session.execute(text("UPDATE visitor_days SET day = :d WHERE visitor_hash = (SELECT h FROM (SELECT MIN(visitor_hash) h FROM visitor_days) x)"), {"d": stats.local_today() - timedelta(days=90)})
        db.session.commit()
    before = snap(app)
    with app.app_context():
        dry = stats.prune(60, dry_run=True)
        db.session.remove()
        assert dry["rows"] == 1 and db.session.query(VisitorDay).count() == 3
        done = stats.prune(60)
        db.session.remove()
        assert done["rows"] == 1 and db.session.query(VisitorDay).count() == 2
        assert db.session.query(DailyStat).one().visits == 1
    after = snap(app)
    assert after["total_visits"] == before["total_visits"] == 3 and after["today"] == 2


def test_prune_cli(app):
    visit(app)
    runner = app.test_cli_runner()
    assert "已汇总 0 天" in runner.invoke(args=["stats-prune"]).output
    assert runner.invoke(args=["stats-prune", "--keep-days", "1"]).exit_code != 0  # 太小，拒绝


# ---------- 后台概览 ----------
def test_dashboard_shows_numbers_and_recent_days(app, admin_client):
    visit(app, ip="203.0.113.1")
    visit(app, ip="203.0.113.2")
    html = admin_client.get("/admin/").get_data(as_text=True)
    assert "访问统计" in html and "当前在线" in html and "累计访问" in html
    assert stats.local_today().strftime("%Y-%m-%d") in html
    with app.app_context():
        days = stats.recent_days(7)
    assert len(days) == 7 and days[0]["visitors"] == 2 and days[0]["visits"] == 2 and days[1]["visitors"] == 0


def test_dashboard_still_opens_when_stats_fail(app, admin_client, monkeypatch):
    monkeypatch.setattr(stats, "snapshot", lambda **k: None)
    monkeypatch.setattr(stats, "recent_days", lambda *a, **k: (_ for _ in ()).throw(RuntimeError("x")))
    r = admin_client.get("/admin/")
    assert r.status_code == 200 and "访问统计" not in r.get_data(as_text=True)


def test_migrations_reach_head_and_create_stats_tables(app):
    with app.app_context():
        tables = {t for (t,) in db.session.execute(text("SHOW TABLES")).fetchall()}
        assert {"visitor_days", "daily_stats"} <= tables
        version = db.session.execute(text("SELECT version_num FROM alembic_version")).scalar()
    assert version == "0004"
