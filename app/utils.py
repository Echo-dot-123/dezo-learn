"""通用小工具：时间、slug、安全跳转。"""
from __future__ import annotations

import re
import secrets
import unicodedata
from datetime import datetime, timedelta, timezone
from urllib.parse import urlsplit

try:
    from zoneinfo import ZoneInfo

    DISPLAY_TZ = ZoneInfo("Asia/Shanghai")
except Exception:  # pragma: no cover - 缺少 tzdata 时退化为固定 +8（中国无夏令时）
    DISPLAY_TZ = timezone(timedelta(hours=8))


def utcnow() -> datetime:
    """UTC 无时区时间，数据库统一存此格式。"""
    return datetime.now(timezone.utc).replace(tzinfo=None)


def to_local(value: datetime | None) -> datetime | None:
    if value is None:
        return None
    return value.replace(tzinfo=timezone.utc).astimezone(DISPLAY_TZ)


def format_local(value: datetime | None, fmt: str = "%Y-%m-%d %H:%M") -> str:
    local = to_local(value)
    return local.strftime(fmt) if local else ""


_SLUG_STRIP = re.compile(r"[^a-z0-9]+")


def slugify(text: str, fallback_prefix: str = "n") -> str:
    """生成 URL 友好的 ASCII slug。无可用 ASCII 字符（如纯中文）时使用随机后缀。"""
    normalized = unicodedata.normalize("NFKD", text or "")
    ascii_text = normalized.encode("ascii", "ignore").decode("ascii").lower()
    slug = _SLUG_STRIP.sub("-", ascii_text).strip("-")[:60].strip("-")
    if len(slug) < 2:
        return f"{fallback_prefix}-{secrets.token_hex(4)}"
    return slug


SLUG_PATTERN = re.compile(r"^[a-z0-9]+(?:-[a-z0-9]+)*$")


def is_valid_slug(value: str) -> bool:
    return bool(value) and len(value) <= 120 and bool(SLUG_PATTERN.match(value))


def is_safe_next_url(target: str | None) -> bool:
    """只允许站内相对路径，防止开放重定向。"""
    if not target:
        return False
    if any(ch in target for ch in ("\\", "\r", "\n", "\t")):
        return False
    parts = urlsplit(target)
    if parts.scheme or parts.netloc:
        return False
    return target.startswith("/") and not target.startswith("//")
