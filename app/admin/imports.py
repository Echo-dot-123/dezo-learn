"""后台：文档导入与正文图片。"""
from __future__ import annotations

import logging
from pathlib import Path

from flask import abort, current_app, flash, jsonify, redirect, render_template, request, url_for
from sqlalchemy import select

from app.admin import bp
from app.admin.forms import EmptyForm
from app.extensions import db
from app.models import Article, Category, ImportJob, StoredFile
from app.models.imports import JOB_FAILED, JOB_QUEUED
from app.models.storage import KIND_ATTACHMENT, KIND_IMAGE, KIND_SOURCE, new_file_id
from app.services import categories as categories_service
from app.services import publishing
from app.services.importers.common import ImportFailure, Limits, process_image
from app.services.publishing import ArticleError
from app.services.storage import FileTooLarge
from app.services import uploads
from app.services.uploads import UploadError
from app.utils import utcnow

log = logging.getLogger(__name__)


def _limits() -> Limits:
    cfg = current_app.config
    return Limits(
        max_document_bytes=cfg["MAX_DOCUMENT_BYTES"],
        max_image_bytes=cfg["MAX_IMAGE_BYTES"],
        max_pdf_pages=cfg["MAX_PDF_PAGES"],
        max_image_pixels=cfg["MAX_IMAGE_PIXELS"],
        max_zip_entries=cfg["MAX_ZIP_ENTRIES"],
        max_zip_uncompressed_bytes=cfg["MAX_ZIP_UNCOMPRESSED_BYTES"],
        max_zip_ratio=cfg["MAX_ZIP_RATIO"],
    )


def _mib(value: int) -> str:
    return f"{value / (1024 * 1024):g} MiB"


def _render_form(message: str | None, status: int):
    if message:
        flash(message, "error")
    categories = categories_service.choices()
    cfg = current_app.config
    return (
        render_template(
            "admin/import_new.html",
            categories=categories,
            action_form=EmptyForm(),
            limits={
                "doc": _mib(cfg["MAX_DOCUMENT_BYTES"]),
                "image": _mib(cfg["MAX_IMAGE_BYTES"]),
                "pages": cfg["MAX_PDF_PAGES"],
                "images": cfg["MAX_IMAGES_PER_IMPORT"],
            },
        ),
        status,
    )


@bp.route("/imports/new")
def import_new():
    return _render_form(None, 200)


@bp.route("/imports", methods=["POST"])
def import_create():
    cfg = current_app.config
    storage = current_app.extensions["storage"]
    limits = _limits()
    tmp_paths: list[Path] = []
    adopted_keys: list[str] = []
    try:
        document = request.files.get("document")
        if document is None or not document.filename:
            raise UploadError("请选择要导入的文件。")
        fmt = uploads.detect_format(document.filename)
        images = [f for f in request.files.getlist("images") if f.filename]
        if images and fmt != "md":
            raise UploadError("只有 Markdown 导入可以附加图片；Word 文档内嵌的图片会自动提取。")
        if len(images) > cfg["MAX_IMAGES_PER_IMPORT"]:
            raise UploadError(f"一次最多附加 {cfg['MAX_IMAGES_PER_IMPORT']} 张图片。")
        names = [uploads.display_name(f.filename) for f in images]
        lowered = [n.casefold() for n in names]
        duplicates = sorted({n for n in names if lowered.count(n.casefold()) > 1})
        if duplicates:
            raise UploadError(f"附加图片存在同名文件（{'、'.join(duplicates)}），请重命名后再上传。")

        category_id = None
        raw_category = request.form.get("category_id", "")
        if raw_category.isdigit() and int(raw_category) > 0:
            if db.session.get(Category, int(raw_category)) is None:
                raise UploadError("所选分类不存在。")
            category_id = int(raw_category)

        try:
            doc_tmp, doc_size, doc_sha = storage.save_stream_to_tmp(document.stream, cfg["MAX_DOCUMENT_BYTES"])
        except FileTooLarge:
            raise UploadError(f"文档超过 {_mib(cfg['MAX_DOCUMENT_BYTES'])} 的大小限制。", 413) from None
        tmp_paths.append(doc_tmp)
        uploads.sniff_document(doc_tmp, fmt, limits)

        image_tmps = []
        for storage_file, name in zip(images, names):
            try:
                path, size, sha = storage.save_stream_to_tmp(storage_file.stream, cfg["MAX_IMAGE_BYTES"])
            except FileTooLarge:
                raise UploadError(f"图片「{name}」超过 {_mib(cfg['MAX_IMAGE_BYTES'])} 的大小限制。", 413) from None
            tmp_paths.append(path)
            try:
                uploads.sniff_image(path, limits)
            except UploadError as exc:
                raise UploadError(f"图片「{name}」：{exc.message}") from None
            image_tmps.append((path, size, sha, name))

        display = uploads.display_name(document.filename)
        stem = Path(display).stem[:200] or "未命名文档"
        article = publishing.create_draft(stem, category_id=category_id)
        doc_key = storage.adopt(doc_tmp)
        adopted_keys.append(doc_key)
        source = StoredFile(
            id=new_file_id(), article_id=article.id, kind=KIND_SOURCE, storage_key=doc_key,
            original_name=display, mime_type=uploads.DOC_MIME[fmt], size_bytes=doc_size, sha256=doc_sha,
        )
        db.session.add(source)
        for path, size, sha, name in image_tmps:
            key = storage.adopt(path)
            adopted_keys.append(key)
            db.session.add(
                StoredFile(
                    id=new_file_id(), article_id=article.id, kind=KIND_ATTACHMENT, storage_key=key,
                    original_name=name, mime_type="application/octet-stream", size_bytes=size, sha256=sha,
                )
            )
        db.session.flush()
        job = ImportJob(
            article_id=article.id, source_file_id=source.id, source_format=fmt, status=JOB_QUEUED, attempt_count=0
        )
        db.session.add(job)
        db.session.commit()
    except UploadError as exc:
        db.session.rollback()
        _cleanup(storage, tmp_paths, adopted_keys)
        return _render_form(exc.message, exc.status)
    except ArticleError as exc:
        db.session.rollback()
        _cleanup(storage, tmp_paths, adopted_keys)
        return _render_form(str(exc), 400)
    except Exception:
        db.session.rollback()
        _cleanup(storage, tmp_paths, adopted_keys)
        log.exception("创建导入任务失败")
        raise
    log.info("已创建导入任务 job=%s format=%s size=%d images=%d", job.id, fmt, doc_size, len(image_tmps))
    flash("文件已上传，正在转换。完成后可以编辑并预览。", "success")
    return redirect(url_for("admin.import_status", job_id=job.id))


def _cleanup(storage, tmp_paths, adopted_keys) -> None:
    for path in tmp_paths:
        path.unlink(missing_ok=True)
    storage.delete_many(adopted_keys)


def _job_payload(job: ImportJob) -> dict:
    return {
        "ok": True,
        "status": job.status,
        "attempt_count": job.attempt_count,
        "warnings": job.warnings or [],
        "error_code": job.error_code,
        "error": job.safe_error_message,
        "article_id": job.article_id,
        "edit_url": url_for("admin.article_edit", article_id=job.article_id),
    }


@bp.route("/imports/<int:job_id>")
def import_status(job_id: int):
    job = db.session.get(ImportJob, job_id) or abort(404)
    wants_json = request.args.get("format") == "json" or request.headers.get("X-Requested-With") == "fetch"
    if wants_json:
        return jsonify(_job_payload(job))
    return render_template("admin/import_status.html", job=job, article=job.article, action_form=EmptyForm())


@bp.route("/imports/<int:job_id>/retry", methods=["POST"])
def import_retry(job_id: int):
    job = db.session.get(ImportJob, job_id) or abort(404)
    storage = current_app.extensions["storage"]
    if job.status != JOB_FAILED:
        flash("只有失败的导入可以重试。", "error")
    elif job.source_file is None or not storage.path_for(job.source_file.storage_key).is_file():
        flash("原文件已不存在，请删除这个草稿后重新上传。", "error")
    else:
        job.status = JOB_QUEUED
        job.finished_at = None
        db.session.commit()
        flash("已重新加入转换队列。", "success")
    return redirect(url_for("admin.import_status", job_id=job.id))


# ---------------- 正文图片 ----------------
def _wants_json() -> bool:
    return request.headers.get("X-Requested-With") == "fetch" or request.accept_mimetypes.best == "application/json"


def _image_response(ok: bool, message: str, status: int, **extra):
    if _wants_json():
        return jsonify({"ok": ok, ("message" if ok else "error"): message, **extra}), status
    flash(message, "success" if ok else "error")
    return redirect(url_for("admin.article_edit", article_id=extra.get("article_id", 0))), 303


@bp.route("/articles/<int:article_id>/images", methods=["POST"])
def article_image_upload(article_id: int):
    article = db.session.get(Article, article_id) or abort(404)
    cfg = current_app.config
    storage = current_app.extensions["storage"]
    limits = _limits()
    upload = request.files.get("image")
    if upload is None or not upload.filename:
        return _image_response(False, "请选择一张图片。", 400, article_id=article_id)
    name = uploads.display_name(upload.filename)
    try:
        tmp, size, _sha = storage.save_stream_to_tmp(upload.stream, cfg["MAX_IMAGE_BYTES"])
    except FileTooLarge:
        return _image_response(False, f"图片超过 {_mib(cfg['MAX_IMAGE_BYTES'])} 的大小限制。", 413, article_id=article_id)
    try:
        try:
            data, mime, _dims = process_image(
                tmp.read_bytes(), max_bytes=cfg["MAX_IMAGE_BYTES"], max_pixels=cfg["MAX_IMAGE_PIXELS"]
            )
        except ImportFailure as exc:
            return _image_response(False, exc.message, 400, article_id=article_id)
    finally:
        tmp.unlink(missing_ok=True)
    blob = storage.save_bytes(data)
    row = StoredFile(
        id=new_file_id(), article_id=article.id, kind=KIND_IMAGE, storage_key=blob.storage_key,
        original_name=name, mime_type=mime, size_bytes=blob.size, sha256=blob.sha256,
    )
    try:
        db.session.add(row)
        db.session.commit()
    except Exception:
        db.session.rollback()
        storage.delete(blob.storage_key)
        raise
    url = f"/media/{row.id}"
    return _image_response(
        True, "图片已上传。", 201, article_id=article_id, id=row.id, url=url,
        markdown=f"![{_alt(name)}]({url})", name=name,
    )


def _alt(name: str) -> str:
    stem = Path(name).stem
    return "".join(ch for ch in stem if ch not in "[]()\\`")[:60] or "图片"


@bp.route("/articles/<int:article_id>/images/<file_id>/delete", methods=["POST"])
def article_image_delete(article_id: int, file_id: str):
    row = db.session.get(StoredFile, file_id)
    if row is None or row.article_id != article_id or row.kind != KIND_IMAGE:
        abort(404)
    storage = current_app.extensions["storage"]
    key = row.storage_key
    db.session.delete(row)
    db.session.commit()
    storage.delete(key)
    flash("图片已删除。如果正文仍引用它，请同步移除引用。", "success")
    return redirect(url_for("admin.article_edit", article_id=article_id))
