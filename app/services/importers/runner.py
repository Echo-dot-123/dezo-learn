"""导入 worker：从 MySQL 领取任务，在独立子进程中转换，写回结果。

- 领取使用 `SELECT ... FOR UPDATE SKIP LOCKED`，多个 worker 不会重复领取同一任务。
- 每个转换都在新的子进程里运行；父进程强制超时并杀死整个进程组。
- 子进程只拿到最小环境变量（没有 SECRET_KEY / DATABASE_URL）。
- 子进程输出被视为不可信：路径、MIME、大小逐项复核后才入库。
"""
from __future__ import annotations

import hashlib
import json
import logging
import os
import re
import signal
import subprocess
import sys
import time
from dataclasses import dataclass, field
from datetime import timedelta
from pathlib import Path

from flask import current_app
from sqlalchemy import select

from app.extensions import db
from app.models import ImportJob, StoredFile
from app.models.imports import JOB_FAILED, JOB_PROCESSING, JOB_QUEUED, JOB_SUCCEEDED
from app.models.storage import KIND_ATTACHMENT, KIND_IMAGE, new_file_id
from app.services.importers.common import MIME_EXTENSIONS
from app.services.rendering import make_summary, render_markdown
from app.utils import utcnow

log = logging.getLogger(__name__)

PROJECT_ROOT = Path(__file__).resolve().parents[3]
STALE_GRACE_SECONDS = 60
MAX_RESULT_BYTES = 40 * 1024 * 1024
MAX_WARNINGS = 50
PLACEHOLDER_RE = re.compile(r"(?<![\w/])dezo-media:(\d+)(?!\d)")
SAFE_NAME_RE = re.compile(r"^[A-Za-z0-9._-]{1,64}$")


@dataclass
class Outcome:
    ok: bool
    code: str = ""
    message: str = ""
    payload: dict = field(default_factory=dict)


# ---------------- 子进程 ----------------
def child_command(spec_path: Path) -> list[str]:
    return [sys.executable, "-X", "utf8", "-m", "app.services.importers.child", str(spec_path)]


def child_env() -> dict[str, str]:
    keep = ("PATH", "SYSTEMROOT", "TEMP", "TMP", "TMPDIR", "LANG", "LC_ALL", "LD_LIBRARY_PATH")
    env = {k: os.environ[k] for k in keep if k in os.environ}
    env["PYTHONPATH"] = str(PROJECT_ROOT)
    env["PYTHONDONTWRITEBYTECODE"] = "1"
    env["PYTHONIOENCODING"] = "utf-8"
    return env


def _kill_tree(proc: subprocess.Popen) -> None:
    try:
        if os.name == "posix":
            os.killpg(proc.pid, signal.SIGKILL)
        else:
            proc.kill()
    except (ProcessLookupError, PermissionError, OSError):
        try:
            proc.kill()
        except OSError:
            pass


def run_child(spec: dict, work_dir: Path, timeout: int) -> Outcome:
    out_dir = Path(spec["out_dir"])
    spec_path = work_dir / "spec.json"
    spec_path.write_text(json.dumps(spec, ensure_ascii=False), encoding="utf-8")
    stderr_path = work_dir / "stderr.log"
    popen_kwargs = {"start_new_session": True} if os.name == "posix" else {}
    with open(stderr_path, "wb") as stderr_file:
        proc = subprocess.Popen(
            child_command(spec_path),
            cwd=str(PROJECT_ROOT),
            env=child_env(),
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=stderr_file,
            **popen_kwargs,
        )
        try:
            proc.wait(timeout=timeout)
        except subprocess.TimeoutExpired:
            _kill_tree(proc)
            proc.wait()
            return Outcome(False, "timeout", f"转换超过 {timeout} 秒，已被终止。文档可能过于复杂，请拆分后重试。")
    tail = _tail(stderr_path)
    result_path = out_dir / "result.json"
    if not result_path.is_file() or result_path.stat().st_size > MAX_RESULT_BYTES:
        log.error("转换子进程异常退出 returncode=%s stderr_tail=%r", proc.returncode, tail)
        return Outcome(False, "crashed", "转换进程异常退出，可能是文件结构异常或内存不足。请检查文件后重试。")
    try:
        data = json.loads(result_path.read_text(encoding="utf-8"))
    except (ValueError, OSError):
        return Outcome(False, "crashed", "转换结果无法读取。请重试。")
    if tail:
        log.warning("转换子进程有 stderr 输出（已截断）：%r", tail)
    if not isinstance(data, dict) or not data.get("ok"):
        code = str((data or {}).get("code", "convert_error"))[:40] if isinstance(data, dict) else "convert_error"
        message = str((data or {}).get("message", "转换失败。"))[:500] if isinstance(data, dict) else "转换失败。"
        return Outcome(False, code, message)
    return Outcome(True, payload=data)


def _tail(path: Path, limit: int = 1500) -> str:
    try:
        data = path.read_bytes()[-limit:]
    except OSError:
        return ""
    return data.decode("utf-8", errors="replace").strip()


# ---------------- 任务领取与恢复 ----------------
def claim_next_job() -> int | None:
    row = db.session.execute(
        select(ImportJob)
        .where(ImportJob.status == JOB_QUEUED)
        .order_by(ImportJob.id)
        .limit(1)
        .with_for_update(skip_locked=True)
    ).scalar_one_or_none()
    if row is None:
        db.session.rollback()
        return None
    row.status = JOB_PROCESSING
    row.started_at = utcnow()
    row.finished_at = None
    row.error_code = None
    row.safe_error_message = None
    row.attempt_count = (row.attempt_count or 0) + 1
    job_id = row.id
    db.session.commit()
    return job_id


def recover_stale_jobs(grace: int | None = None) -> int:
    """把超时仍处于 processing 的任务标记为失败，避免永久“导入中”。"""
    timeout = current_app.config["IMPORT_TIMEOUT_SECONDS"]
    grace = STALE_GRACE_SECONDS if grace is None else grace
    cutoff = utcnow() - timedelta(seconds=timeout + grace)
    stale = db.session.scalars(
        select(ImportJob).where(ImportJob.status == JOB_PROCESSING, ImportJob.started_at < cutoff)
    ).all()
    for job in stale:
        job.status = JOB_FAILED
        job.error_code = "worker_lost"
        job.safe_error_message = "转换任务意外中断或超时，可以重试。"
        job.finished_at = utcnow()
        log.warning("任务 %s 处理超时未完成，已标记失败", job.id)
    db.session.commit()
    return len(stale)


# ---------------- 任务处理 ----------------
def _limits_dict() -> dict:
    cfg = current_app.config
    return {
        "max_document_bytes": cfg["MAX_DOCUMENT_BYTES"],
        "max_image_bytes": cfg["MAX_IMAGE_BYTES"],
        "max_pdf_pages": cfg["MAX_PDF_PAGES"],
        "max_image_pixels": cfg["MAX_IMAGE_PIXELS"],
        "max_zip_entries": cfg["MAX_ZIP_ENTRIES"],
        "max_zip_uncompressed_bytes": cfg["MAX_ZIP_UNCOMPRESSED_BYTES"],
        "max_zip_ratio": cfg["MAX_ZIP_RATIO"],
    }


def process_job(job_id: int) -> None:
    storage = current_app.extensions["storage"]
    job = db.session.get(ImportJob, job_id)
    if job is None or job.status != JOB_PROCESSING:
        return
    attempt = job.attempt_count
    fmt = job.source_format
    source = job.source_file
    if source is None:
        _fail(job_id, attempt, "source_missing", "找不到原文件，请重新上传。")
        return
    attachments = [
        {"path": str(storage.path_for(f.storage_key)), "name": f.original_name}
        for f in db.session.scalars(
            select(StoredFile).where(StoredFile.article_id == job.article_id, StoredFile.kind == KIND_ATTACHMENT)
        )
    ]
    spec = {
        "format": fmt,
        "source_path": str(storage.path_for(source.storage_key)),
        "display_name": source.original_name,
        "attachments": attachments,
        "limits": _limits_dict(),
        "memory_mb": current_app.config["IMPORT_MEMORY_MB"] if os.name == "posix" else 0,
        "cpu_seconds": current_app.config["IMPORT_TIMEOUT_SECONDS"] + 5 if os.name == "posix" else 0,
    }
    log.info("开始转换 job=%s format=%s attempt=%s", job_id, fmt, attempt)
    db.session.commit()  # 释放事务，子进程运行期间不占用数据库连接上的锁

    work_dir = storage.new_work_dir()
    out_dir = work_dir / "out"
    out_dir.mkdir()
    spec["out_dir"] = str(out_dir)
    try:
        outcome = run_child(spec, work_dir, current_app.config["IMPORT_TIMEOUT_SECONDS"])
        if outcome.ok:
            try:
                _finalize_success(job_id, attempt, outcome.payload, out_dir)
            except Exception:
                db.session.rollback()
                log.exception("保存转换结果失败 job=%s", job_id)
                _fail(job_id, attempt, "save_failed", "转换已完成，但保存结果时出错。请重试。")
        else:
            _fail(job_id, attempt, outcome.code, outcome.message)
    finally:
        storage.remove_tree(work_dir)


def _fail(job_id: int, attempt: int, code: str, message: str) -> None:
    job = db.session.get(ImportJob, job_id)
    if job is None or job.status != JOB_PROCESSING or job.attempt_count != attempt:
        return
    job.status = JOB_FAILED
    job.error_code = code[:40]
    job.safe_error_message = message[:500]
    job.finished_at = utcnow()
    db.session.commit()
    log.warning("转换失败 job=%s code=%s", job_id, code)


def _clean_warnings(items) -> list[str]:
    if not isinstance(items, list):
        return []
    return [str(w)[:600] for w in items[:MAX_WARNINGS]]


def _finalize_success(job_id: int, attempt: int, payload: dict, out_dir: Path) -> None:
    storage = current_app.extensions["storage"]
    job = db.session.get(ImportJob, job_id)
    if job is None or job.status != JOB_PROCESSING or job.attempt_count != attempt:
        log.info("任务 %s 在转换期间已被删除或重置，丢弃结果", job_id)
        return
    article = job.article
    max_image_bytes = current_app.config["MAX_IMAGE_BYTES"] * 2  # 重编码后可能略大于原图

    moved_keys: list[str] = []
    index_to_id: dict[int, str] = {}
    new_rows: list[StoredFile] = []
    out_root = out_dir.resolve()
    try:
        for image in payload.get("images", []):
            name = str(image.get("path", ""))
            mime = str(image.get("mime", ""))
            index = int(image.get("index", 0))
            if not SAFE_NAME_RE.match(name) or mime not in MIME_EXTENSIONS or index < 1:
                continue
            path = (out_dir / name).resolve()
            if out_root not in path.parents or not path.is_file():
                continue
            size = path.stat().st_size
            if size == 0 or size > max_image_bytes:
                continue
            digest = hashlib.sha256(path.read_bytes()).hexdigest()
            key = storage.adopt_with_copy(path)
            moved_keys.append(key)
            row = StoredFile(
                id=new_file_id(), article_id=article.id, kind=KIND_IMAGE, storage_key=key,
                original_name=str(image.get("original_name", name))[:255], mime_type=mime,
                size_bytes=size, sha256=digest,
            )
            new_rows.append(row)
            index_to_id[index] = row.id

        markdown = str(payload.get("markdown", ""))
        markdown = PLACEHOLDER_RE.sub(
            lambda m: f"/media/{index_to_id[int(m.group(1))]}" if int(m.group(1)) in index_to_id else "", markdown
        )
        title = str(payload.get("title", "")).strip()[:200]
        if title:
            article.title = title
        article.body_markdown = markdown
        article.body_html = render_markdown(markdown)
        summary = str(payload.get("summary", "")).strip()
        article.summary = summary[:500] if summary else make_summary(markdown)
        article.updated_at = utcnow()
        db.session.add_all(new_rows)

        attachment_rows = db.session.scalars(
            select(StoredFile).where(StoredFile.article_id == article.id, StoredFile.kind == KIND_ATTACHMENT)
        ).all()
        attachment_keys = [a.storage_key for a in attachment_rows]
        for row in attachment_rows:
            db.session.delete(row)

        job.status = JOB_SUCCEEDED
        job.warnings = _clean_warnings(payload.get("warnings"))
        job.error_code = None
        job.safe_error_message = None
        job.finished_at = utcnow()
        db.session.commit()
    except BaseException:
        db.session.rollback()
        storage.delete_many(moved_keys)
        raise
    storage.delete_many(attachment_keys)
    log.info("转换成功 job=%s images=%d warnings=%d", job_id, len(new_rows), len(job.warnings or []))


# ---------------- worker 主循环 ----------------
def run_worker(once: bool = False) -> int:
    """处理队列。once=True 时处理完当前所有已排队任务后返回，返回处理数量。"""
    stop = {"flag": False}

    def request_stop(signum, frame):  # noqa: ARG001
        stop["flag"] = True
        log.info("收到停止信号，完成当前任务后退出")

    for sig_name in ("SIGTERM", "SIGINT"):
        try:
            signal.signal(getattr(signal, sig_name), request_stop)
        except (ValueError, OSError, AttributeError):
            pass

    recovered = recover_stale_jobs()
    if recovered:
        log.warning("启动时恢复了 %d 个超时任务", recovered)
    processed = 0
    last_recover = time.monotonic()
    poll = current_app.config["WORKER_POLL_SECONDS"]
    while not stop["flag"]:
        job_id = claim_next_job()
        if job_id is not None:
            try:
                process_job(job_id)
            except Exception:
                db.session.rollback()
                log.exception("处理任务时发生未预期错误 job=%s", job_id)
                _fail_any(job_id)
            processed += 1
            continue
        if once:
            break
        if time.monotonic() - last_recover > 60:
            recover_stale_jobs()
            last_recover = time.monotonic()
        time.sleep(poll)
    return processed


def _fail_any(job_id: int) -> None:
    job = db.session.get(ImportJob, job_id)
    if job is not None and job.status == JOB_PROCESSING:
        job.status = JOB_FAILED
        job.error_code = "internal_error"
        job.safe_error_message = "处理时发生内部错误，已记录日志。可以重试。"
        job.finished_at = utcnow()
        db.session.commit()
