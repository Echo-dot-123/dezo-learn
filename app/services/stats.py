"""访问统计：当前在线、今日访客、累计访问。

口径：
- 访客 = HMAC(SECRET_KEY, 日期|IP|浏览器信息) 的哈希，每天不同；不保存真实 IP，无法还原，也无法跨天关联。
- 访问次数（人次）：同一访客 30 分钟（STATS_VISIT_GAP_SECONDS）内反复刷新只算 1 次；间隔更久再来算新的 1 次。
- 今日访客：站点本地日期（Asia/Shanghai）内的不同访客数。
- 当前在线：最近 5 分钟（STATS_ONLINE_SECONDS）内有页面访问或心跳的不同访客数；页面打开期间浏览器每分钟发一次心跳。
- 统计出任何问题都不能影响页面：写入与读取都吞掉异常（只记日志）。
"""
from __future__ import annotations

import hashlib
import hmac
import ipaddress
import logging
import re
import time
from datetime import timedelta

from flask import current_app
from sqlalchemy import func, select, text

from app.extensions import db
from app.models import DailyStat, VisitorDay
from app.utils import DISPLAY_TZ, to_local, utcnow

log = logging.getLogger(__name__)

BOT_RE = re.compile(
    r"bot|spider|crawl|slurp|baiduspider|sogou|360spider|bytespider|yisou|python-requests|curl/|wget/|go-http-client|headless|monitor|uptime|check",
    re.IGNORECASE,
)
_CACHE_SECONDS = 5
_cache: dict = {"at": 0.0, "value": None}


def reset_cache() -> None:
    _cache["at"] = 0.0
    _cache["value"] = None


def local_today(now=None):
    return to_local(now or utcnow()).date()


def _normalize_ip(ip: str) -> str:
    """IPv6 只取前 64 位（同一网段内的地址常是同一用户的隐私扩展地址轮换）。"""
    try:
        addr = ipaddress.ip_address((ip or "").strip())
    except ValueError:
        return (ip or "")[:64]
    if addr.version == 6:
        return str(ipaddress.ip_network(f"{addr}/64", strict=False).network_address)
    return str(addr)


def visitor_hash(secret: str, day, ip: str, user_agent: str) -> str:
    message = f"{day.isoformat()}|{_normalize_ip(ip)}|{(user_agent or '')[:200]}".encode("utf-8")
    return hmac.new(secret.encode("utf-8"), message, hashlib.sha256).hexdigest()


def is_bot(user_agent: str) -> bool:
    return not user_agent or bool(BOT_RE.search(user_agent))


def _write(day, key: str, now, gap, page_views: int) -> None:
    # 用独立连接，不碰请求的数据库会话；MySQL 按书写顺序计算赋值，所以 visits 要写在 last_seen 之前。
    with db.engine.begin() as conn:
        conn.execute(
            text(
                "INSERT INTO visitor_days (day, visitor_hash, first_seen, last_seen, visits, page_views) "
                "VALUES (:day, :h, :now, :now, 1, :pv) "
                "ON DUPLICATE KEY UPDATE visits = visits + IF(last_seen < :gap, 1, 0), "
                "page_views = page_views + :pv, last_seen = :now"
            ),
            {"day": day, "h": key, "now": now, "gap": gap, "pv": page_views},
        )


def record(ip: str, user_agent: str, *, page_view: bool = True, is_admin: bool = False) -> bool:
    """记录一次页面访问（page_view=True）或心跳（False）。返回是否写入。永不抛异常。"""
    try:
        cfg = current_app.config
        if (is_admin and cfg["STATS_EXCLUDE_ADMINS"]) or (cfg["STATS_EXCLUDE_BOTS"] and is_bot(user_agent)):
            return False
        now = utcnow()
        day = local_today(now)
        key = visitor_hash(cfg["SECRET_KEY"], day, ip, user_agent)
        gap = now - timedelta(seconds=cfg["STATS_VISIT_GAP_SECONDS"])
        _write(day, key, now, gap, 1 if page_view else 0)
        reset_cache()
        return True
    except Exception:  # noqa: BLE001 统计失败不能影响页面
        log.warning("访问统计写入失败", exc_info=True)
        return False


def record_article_view(article_id: int, ip: str, user_agent: str, *, is_admin: bool = False) -> bool:
    """文章阅读数 +1：同一访客（当天哈希）对同一篇文章每天只计一次。永不抛异常；返回是否计入。

    只用原生 SQL 自增 view_count，不改变文章的 version / updated_at，所以不会打断正在编辑的页面。
    """
    try:
        cfg = current_app.config
        if (is_admin and cfg["STATS_EXCLUDE_ADMINS"]) or (cfg["STATS_EXCLUDE_BOTS"] and is_bot(user_agent)):
            return False
        day = local_today()
        key = visitor_hash(cfg["SECRET_KEY"], day, ip, user_agent)
        with db.engine.begin() as conn:
            inserted = conn.execute(
                text("INSERT IGNORE INTO article_visitors (article_id, day, visitor_hash) VALUES (:a, :d, :h)"),
                {"a": article_id, "d": day, "h": key},
            ).rowcount
            if inserted:
                conn.execute(text("UPDATE articles SET view_count = view_count + 1 WHERE id = :a"), {"a": article_id})
        return bool(inserted)
    except Exception:  # noqa: BLE001
        log.warning("文章阅读数写入失败", exc_info=True)
        return False


def snapshot(*, use_cache: bool = True) -> dict | None:
    """{'online', 'today', 'total_visits', 'total_page_views', 'total_visitors'}；数据库出错时返回 None。"""
    if use_cache and _cache["value"] is not None and time.monotonic() - _cache["at"] < _CACHE_SECONDS:
        return _cache["value"]
    try:
        now = utcnow()
        cfg = current_app.config
        online_since = now - timedelta(seconds=cfg["STATS_ONLINE_SECONDS"])
        with db.engine.connect() as conn:
            online = conn.execute(select(func.count()).select_from(VisitorDay).where(VisitorDay.last_seen >= online_since)).scalar() or 0
            today = conn.execute(select(func.count()).select_from(VisitorDay).where(VisitorDay.day == local_today(now))).scalar() or 0
            live = conn.execute(select(func.coalesce(func.sum(VisitorDay.visits), 0), func.coalesce(func.sum(VisitorDay.page_views), 0), func.count()).select_from(VisitorDay)).one()
            old = conn.execute(select(func.coalesce(func.sum(DailyStat.visits), 0), func.coalesce(func.sum(DailyStat.page_views), 0), func.coalesce(func.sum(DailyStat.visitors), 0))).one()
        value = {
            "online": int(online),
            "today": int(today),
            "total_visits": int(live[0]) + int(old[0]),
            "total_page_views": int(live[1]) + int(old[1]),
            "total_visitors": int(live[2]) + int(old[2]),  # 每天算一次的“访客日”之和
        }
        _cache.update(at=time.monotonic(), value=value)
        return value
    except Exception:  # noqa: BLE001
        log.warning("访问统计读取失败", exc_info=True)
        return None


def recent_days(days: int = 7) -> list[dict]:
    """最近 N 天（含今天）的每日数据，新的在前；跨明细表与归档表。"""
    today = local_today()
    start = today - timedelta(days=days - 1)
    rows: dict = {}
    with db.engine.connect() as conn:
        for day, visitors, visits, pv in conn.execute(
            select(VisitorDay.day, func.count(), func.sum(VisitorDay.visits), func.sum(VisitorDay.page_views))
            .where(VisitorDay.day >= start).group_by(VisitorDay.day)
        ):
            rows[day] = [int(visitors), int(visits), int(pv)]
        for day, visitors, visits, pv in conn.execute(
            select(DailyStat.day, DailyStat.visitors, DailyStat.visits, DailyStat.page_views).where(DailyStat.day >= start)
        ):
            cur = rows.setdefault(day, [0, 0, 0])
            rows[day] = [cur[0] + visitors, cur[1] + visits, cur[2] + pv]
    return [
        {"day": d, "visitors": rows.get(d, [0, 0, 0])[0], "visits": rows.get(d, [0, 0, 0])[1], "page_views": rows.get(d, [0, 0, 0])[2]}
        for d in (today - timedelta(days=i) for i in range(days))
    ]


def prune(keep_days: int, *, dry_run: bool = False) -> dict:
    """把早于 keep_days 天的访客明细汇总进 daily_stats 并删除明细（累计数字不变，访客哈希不再保留）。"""
    cutoff = local_today() - timedelta(days=keep_days)
    with db.engine.begin() as conn:
        groups = conn.execute(
            select(VisitorDay.day, func.count(), func.sum(VisitorDay.visits), func.sum(VisitorDay.page_views))
            .where(VisitorDay.day < cutoff).group_by(VisitorDay.day)
        ).all()
        rows = sum(g[1] for g in groups)
        if not dry_run:
            for day, visitors, visits, pv in groups:
                conn.execute(
                    text(
                        "INSERT INTO daily_stats (day, visitors, visits, page_views) VALUES (:d, :v, :n, :p) "
                        "ON DUPLICATE KEY UPDATE visitors = visitors + :v, visits = visits + :n, page_views = page_views + :p"
                    ),
                    {"d": day, "v": int(visitors), "n": int(visits), "p": int(pv)},
                )
            if groups:
                conn.execute(text("DELETE FROM visitor_days WHERE day < :c"), {"c": cutoff})
            conn.execute(text("DELETE FROM article_visitors WHERE day < :c"), {"c": cutoff})  # 阅读数已累计在 articles.view_count
    reset_cache()
    return {"days": len(groups), "rows": rows, "cutoff": cutoff}
