"""上传校验与安全：伪装格式、损坏、超限、压缩炸弹、路径穿越、图片类型（验收 5、8）。"""
import io

import pytest

from app.extensions import db
from app.models import Article, ImportJob, StoredFile
from tests import factories as f
from tests.helpers import upload


def counts(app):
    with app.app_context():
        return (db.session.query(Article).count(), db.session.query(StoredFile).count(),
                db.session.query(ImportJob).count())


def storage_files(app):
    root = app.extensions["storage"].root
    return [p for d in ("files", "tmp") for p in (root / d).rglob("*") if p.is_file()]


def assert_rejected(app, response, expected_text, status=400):
    assert response.status_code == status, response.get_data(as_text=True)[:400]
    assert expected_text in response.get_data(as_text=True)
    assert counts(app) == (0, 0, 0)  # 没有留下半成品草稿
    assert storage_files(app) == []  # 没有遗留文件


def test_legacy_doc_is_rejected_with_saveas_hint(app, admin_client):
    r = upload(admin_client, "old.doc", b"\xd0\xcf\x11\xe0" + b"0" * 100)
    assert_rejected(app, r, "另存为 .docx")


@pytest.mark.parametrize("name", ["tool.exe", "script.js", "page.html", "archive.zip", "noext", "image.png", "sheet.xlsx", "x.docm"])
def test_unsupported_extensions_rejected(app, admin_client, name):
    assert_rejected(app, upload(admin_client, name, b"hello world"), "不支持的文件类型")


def test_fake_docx_text_renamed(app, admin_client):
    assert_rejected(app, upload(admin_client, "fake.docx", b"just plain text, not a zip"), "不是有效的 .docx")


def test_zip_that_is_not_docx_rejected(app, admin_client):
    buf = io.BytesIO()
    import zipfile

    with zipfile.ZipFile(buf, "w") as z:
        z.writestr("hello.txt", "x")
    assert_rejected(app, upload(admin_client, "notword.docx", buf.getvalue()), "不是有效的 Word")


def test_xlsx_renamed_to_docx_rejected(app, admin_client):
    import zipfile

    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        z.writestr("[Content_Types].xml", "<Types/>")
        z.writestr("xl/workbook.xml", "<workbook/>")
    assert_rejected(app, upload(admin_client, "sheet.docx", buf.getvalue()), "不是有效的 Word")


def test_truncated_docx_rejected(app, admin_client):
    data = f.make_docx()
    assert_rejected(app, upload(admin_client, "cut.docx", data[: len(data) // 2]), "损坏")


def test_fake_pdf_rejected(app, admin_client):
    assert_rejected(app, upload(admin_client, "fake.pdf", b"PK\x03\x04 not a pdf"), "不是有效的 PDF")


def test_markdown_that_is_really_binary_rejected(app, admin_client):
    assert_rejected(app, upload(admin_client, "bin.md", f.make_png()), "不是文本")
    assert_rejected(app, upload(admin_client, "pdf.md", f.make_pdf()), "不是文本")


def test_markdown_non_utf8_rejected(app, admin_client):
    assert_rejected(app, upload(admin_client, "gbk.md", "中文内容".encode("gbk")), "UTF-8")


def test_empty_file_rejected(app, admin_client):
    assert_rejected(app, upload(admin_client, "empty.md", b""), "文件是空的")


def test_no_file_selected(app, admin_client):
    r = admin_client.post("/admin/imports", data={"csrf_token": admin_client.token}, content_type="multipart/form-data")
    assert_rejected(app, r, "请选择要导入的文件")


def test_document_over_size_limit(app, admin_client):
    app.config["MAX_DOCUMENT_BYTES"] = 2048
    r = upload(admin_client, "big.md", b"a" * 5000)
    assert_rejected(app, r, "大小限制", 413)


def test_request_over_total_limit_gets_413_page(app, admin_client):
    app.config["MAX_CONTENT_LENGTH"] = 4096
    try:
        r = upload(admin_client, "big.md", b"a" * 50_000)
    finally:
        app.config["MAX_CONTENT_LENGTH"] = 20 * 1024 * 1024 + 5 * 1024 * 1024 * 20 + 1024 * 1024
    assert r.status_code == 413 and "文件过大" in r.get_data(as_text=True)
    assert counts(app) == (0, 0, 0)


def test_zip_bomb_docx_rejected_by_ratio(app, admin_client):
    bomb = f.make_zip_bomb_docx(60)
    assert len(bomb) < 1024 * 1024  # 压缩后很小
    assert_rejected(app, upload(admin_client, "bomb.docx", bomb), "压缩")


def test_zip_uncompressed_total_limit(app, admin_client):
    app.config["MAX_ZIP_UNCOMPRESSED_BYTES"] = 1024 * 1024
    assert_rejected(app, upload(admin_client, "big.docx", f.make_zip_bomb_docx(5)), "体积过大")


def test_zip_path_traversal_rejected(app, admin_client):
    assert_rejected(app, upload(admin_client, "evil.docx", f.make_traversal_docx()), "不安全的路径")


def test_traversal_in_uploaded_filename_is_display_only(app, admin_client):
    r = upload(admin_client, "../../../../etc/passwd.md", "# 标题\n\n内容".encode())
    assert r.status_code == 302
    with app.app_context():
        src = db.session.query(StoredFile).filter_by(kind="source").one()
        assert src.original_name == "passwd.md"  # 只保留末段，仅用于显示
        assert "/" not in src.storage_key and ".." not in src.storage_key and len(src.storage_key) == 32
    names = [p.name for p in storage_files(app)]
    assert all(len(n) == 32 and n.isalnum() for n in names)


def test_filename_with_html_is_escaped_in_ui(app, admin_client):
    upload(admin_client, "<img src=x onerror=alert(1)>.md", "# t\n\ncontent".encode())
    with app.app_context():
        job_id = db.session.query(ImportJob).one().id
    html = admin_client.get(f"/admin/imports/{job_id}").get_data(as_text=True)
    assert "<img src=x onerror" not in html and "&lt;img src=x onerror" in html


# ---------- 图片 ----------
@pytest.mark.parametrize(
    "fname,content,hint",
    [
        ("evil.svg", f.SVG_BYTES, "格式不受支持|无法识别"),
        ("anim.gif", f.make_gif(), "格式不受支持"),
        ("fake.png", b"this is not an image", "无法识别"),
        ("script.png", b"<?php system($_GET['c']); ?>", "无法识别"),
    ],
)
def test_attachment_image_type_enforced_by_content(app, admin_client, fname, content, hint):
    import re

    r = upload(admin_client, "a.md", "# t\n\n![x](a.png)".encode(), images=[(fname, content)])
    assert r.status_code == 400
    assert re.search(hint, r.get_data(as_text=True))
    assert counts(app) == (0, 0, 0) and storage_files(app) == []


def test_png_renamed_to_jpg_is_accepted_by_real_format(app, admin_client):
    r = upload(admin_client, "a.md", "# t\n\n![x](pic.jpg)".encode(), images=[("pic.jpg", f.make_png())])
    assert r.status_code == 302


def test_oversize_attachment_rejected(app, admin_client):
    app.config["MAX_IMAGE_BYTES"] = 1024
    r = upload(admin_client, "a.md", b"# t", images=[("big.png", f.make_png((400, 400)))])
    assert r.status_code == 413 and "大小限制" in r.get_data(as_text=True)
    assert counts(app) == (0, 0, 0)


def test_pixel_bomb_image_rejected(app, admin_client):
    app.config["MAX_IMAGE_PIXELS"] = 1000
    r = upload(admin_client, "a.md", b"# t", images=[("p.png", f.make_png((100, 100)))])
    assert r.status_code == 400 and "像素" in r.get_data(as_text=True)


def test_duplicate_attachment_names_require_rename(app, admin_client):
    r = upload(admin_client, "a.md", b"# t", images=[("a.png", f.make_png()), ("A.PNG", f.make_jpeg())])
    assert r.status_code == 400 and "同名" in r.get_data(as_text=True)
    assert counts(app) == (0, 0, 0)


def test_too_many_images(app, admin_client):
    app.config["MAX_IMAGES_PER_IMPORT"] = 2
    imgs = [(f"{i}.png", f.make_png()) for i in range(3)]
    assert upload(admin_client, "a.md", b"# t", images=imgs).status_code == 400


def test_images_not_allowed_for_docx_or_pdf(app, admin_client):
    r = upload(admin_client, "a.docx", f.make_docx(), images=[("a.png", f.make_png())])
    assert r.status_code == 400 and "只有 Markdown" in r.get_data(as_text=True)


# ---------- 编辑器图片上传 ----------
def json_headers(client):
    return {"X-CSRFToken": client.token, "X-Requested-With": "fetch", "Accept": "application/json"}


def upload_image(client, article_id, name, data, headers=True):
    return client.post(f"/admin/articles/{article_id}/images", data={"image": (io.BytesIO(data), name)},
                       content_type="multipart/form-data", headers=json_headers(client) if headers else {})


def test_editor_image_upload_and_reencode(app, admin_client, make_article):
    aid = make_article(published=False)
    # 带 EXIF 的 JPEG，重编码后应丢弃元数据
    from PIL import Image

    img = Image.new("RGB", (50, 40), (1, 2, 3))
    exif = img.getexif()
    exif[270] = "SECRET-DESCRIPTION"
    buf = io.BytesIO()
    img.save(buf, "JPEG", exif=exif)
    assert b"SECRET-DESCRIPTION" in buf.getvalue()
    r = upload_image(admin_client, aid, "photo.jpg", buf.getvalue())
    assert r.status_code == 201
    data = r.get_json()
    assert data["ok"] and data["markdown"].startswith("![photo](/media/") and len(data["id"]) == 32
    stored = [p for p in storage_files(app) if p.is_file()]
    assert stored and all(b"SECRET-DESCRIPTION" not in p.read_bytes() for p in stored)
    page = admin_client.get(f"/admin/articles/{aid}/edit").get_data(as_text=True)
    assert data["id"] in page and "插入正文" in page


@pytest.mark.parametrize("name,content", [("a.svg", f.SVG_BYTES), ("a.gif", f.make_gif()), ("a.png", b"junk")])
def test_editor_image_upload_rejects_bad_types(app, admin_client, make_article, name, content):
    aid = make_article(published=False)
    r = upload_image(admin_client, aid, name, content)
    assert r.status_code == 400 and r.get_json()["ok"] is False
    assert storage_files(app) == []


def test_editor_image_upload_too_large(app, admin_client, make_article):
    aid = make_article(published=False)
    app.config["MAX_IMAGE_BYTES"] = 500
    assert upload_image(admin_client, aid, "a.png", f.make_png((300, 300))).status_code == 413


def test_editor_image_upload_needs_csrf_and_login(app, client, admin_client, make_article):
    aid = make_article(published=False)
    r = admin_client.post(f"/admin/articles/{aid}/images", data={"image": (io.BytesIO(f.make_png()), "a.png")},
                          content_type="multipart/form-data", headers={"X-Requested-With": "fetch", "Accept": "application/json"})
    assert r.status_code == 400
    r = client.post(f"/admin/articles/{aid}/images", data={"image": (io.BytesIO(f.make_png()), "a.png")},
                    content_type="multipart/form-data")
    assert r.status_code in (302, 400)
    assert storage_files(app) == []


def test_preview_endpoint_sanitises(admin_client):
    r = admin_client.post("/admin/preview", json={"markdown": "<script>alert(1)</script> [x](javascript:alert(1)) **b**"},
                          headers=json_headers(admin_client))
    data = r.get_json()
    assert data["ok"] and "<script" not in data["html"] and "<a " not in data["html"] and "<strong>b</strong>" in data["html"]


def test_preview_endpoint_requires_csrf(admin_client):
    r = admin_client.post("/admin/preview", json={"markdown": "x"}, headers={"X-Requested-With": "fetch", "Accept": "application/json"})
    assert r.status_code == 400 and r.get_json()["ok"] is False
