"""基于数据库的登录限速：跨 Gunicorn worker 与重启仍然有效。"""
from __future__ import annotations

from datetime import timedelta

from flask import current_app
from sqlalchemy import delete, func, select

from app.extensions import db
from app.models import LoginAttempt
from app.utils import utcnow

# 单用户名的阈值高于单 IP，避免攻击者用错误密码把管理员账户长期锁死。
USERNAME_FAILURE_MULTIPLIER = 4


def _window_start():
    return utcnow() - timedelta(seconds=current_app.config["LOGIN_WINDOW_SECONDS"])


def retry_after_seconds(ip: str, username: str) -> int:
    """被限速时返回建议等待秒数；未被限速返回 0。"""
    start = _window_start()
    limit = current_app.config["LOGIN_MAX_FAILURES"]
    window = current_app.config["LOGIN_WINDOW_SECONDS"]

    def oldest_failure_wait(column, value, max_failures):
        count = db.session.scalar(
            select(func.count(LoginAttempt.id)).where(
                column == value, LoginAttempt.success.is_(False), LoginAttempt.created_at >= start
            )
        )
        if count < max_failures:
            return 0
        oldest = db.session.scalar(
            select(func.min(LoginAttempt.created_at)).where(
                column == value, LoginAttempt.success.is_(False), LoginAttempt.created_at >= start
            )
        )
        elapsed = (utcnow() - oldest).total_seconds()
        return max(1, int(window - elapsed))

    wait_ip = oldest_failure_wait(LoginAttempt.ip, ip, limit)
    wait_user = oldest_failure_wait(LoginAttempt.username, username, limit * USERNAME_FAILURE_MULTIPLIER)
    return max(wait_ip, wait_user)


def record_attempt(ip: str, username: str, success: bool) -> None:
    db.session.add(LoginAttempt(ip=ip[:64], username=username[:80], success=success))
    if success:
        # 成功登录后清除该 IP 的失败记录，避免管理员输错几次后被误限速。
        db.session.execute(
            delete(LoginAttempt).where(LoginAttempt.ip == ip[:64], LoginAttempt.success.is_(False))
        )
    # 顺手清理过期记录，保持表很小。
    cutoff = utcnow() - timedelta(days=7)
    db.session.execute(delete(LoginAttempt).where(LoginAttempt.created_at < cutoff))
    db.session.commit()
