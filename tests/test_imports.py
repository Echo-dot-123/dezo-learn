"""三种格式端到端：上传 → 转换草稿 → 编辑 → 预览 → 发布 → 阅读（验收 3、4）。"""
import re

import pytest

from app.extensions import db
from app.models import Article, StoredFile
from tests import factories as f
from tests.helpers import (assert_only_safe_hrefs, hrefs, image_ids, image_srcs, import_ok, job_and_article, prose,
                           run_worker, upload)


def publish_and_read(admin_client, client, info):
    aid, slug = info["article_id"], info["slug"]
    assert client.get(f"/articles/{slug}").status_code == 404  # 上传后不自动公开
    assert admin_client.get(f"/admin/articles/{aid}/preview").status_code == 200
    r = admin_client.post(f"/admin/articles/{aid}/publish", data={"csrf_token": admin_client.token})
    assert r.status_code == 302
    page = client.get(f"/articles/{slug}")
    assert page.status_code == 200
    return page.get_data(as_text=True)


def test_markdown_import_end_to_end_with_images(app, admin_client, client):
    md = f.make_markdown_bytes()
    r = upload(admin_client, "笔记.md", md, images=[("pic-a.png", f.make_png((80, 60)))])
    assert r.status_code == 302 and "/admin/imports/" in r.headers["Location"]
    # 转换前：草稿存在，状态为排队，且编辑被锁定
    queued = job_and_article(app)
    assert queued["status"] == "queued"
    status_page = admin_client.get(r.headers["Location"]).get_data(as_text=True)
    assert "排队中" in status_page
    edit_page = admin_client.get(f"/admin/articles/{queued['article_id']}/edit").get_data(as_text=True)
    assert "文件正在转换" in edit_page
    assert admin_client.post(f"/admin/articles/{queued['article_id']}/publish",
                             data={"csrf_token": admin_client.token}, follow_redirects=True).status_code == 200
    with app.app_context():
        assert db.session.get(Article, queued["article_id"]).status == "draft"  # 导入中不能发布

    assert run_worker(app) == 1
    info = job_and_article(app, queued["job_id"])
    assert info["status"] == "succeeded" and info["title"] == "合成 Markdown 笔记"
    warnings = "\n".join(info["warnings"])
    assert "missing.png" in warnings  # 缺失图片明确列出
    assert "https://example.com/remote.png" in warnings and "不会自动抓取" in warnings
    assert ".." in warnings  # 路径穿越引用被拒绝并警告
    assert "javascript" in warnings

    status_json = admin_client.get(f"/admin/imports/{info['job_id']}?format=json").get_json()
    assert status_json["status"] == "succeeded" and len(status_json["warnings"]) >= 4

    html = publish_and_read(admin_client, client, info)
    srcs = image_srcs(html)
    assert len(srcs) == 1  # 只有匹配上的本地图片被渲染
    assert html.count("img-missing") == 3  # 缺失、外部、危险路径各一个占位
    body = prose(html)
    assert_only_safe_hrefs(body)
    assert hrefs(body) == ["https://example.com"]  # 只剩正常链接
    assert "<script" not in body
    assert '<pre class="highlight"><code class="language-python">' in html
    assert "<table>" in html and "table-wrap" in html
    media = client.get(srcs[0])
    assert media.status_code == 200 and media.mimetype == "image/png"


def test_markdown_import_uses_filename_when_no_title(app, admin_client):
    info = import_ok(app, admin_client, "我的读书笔记.md", "只有正文，没有标题。\n".encode())
    assert info["title"] == "我的读书笔记"


def test_markdown_h1_is_not_duplicated_in_body(app, admin_client):
    import_ok(app, admin_client, "x.md", "# 文章标题\n\n正文第一段\n".encode())
    with app.app_context():
        a = db.session.query(Article).one()
        assert a.title == "文章标题" and not a.body_markdown.lstrip().startswith("# 文章标题")


def test_markdown_image_matching_rules(app, admin_client):
    md = ("![a](img/Photo.PNG)\n\n![b](./sub/dir/Other.png?x=1#y)\n\n![c](%E5%9B%BE%E7%89%87.png)\n\n"
          "![d](/etc/passwd.png)\n\n![e](C:\\\\Users\\\\x.png)\n\n![f](file:///etc/x.png)\n\n![g](data:image/png;base64,AAAA)\n").encode()
    imgs = [("photo.png", f.make_png()), ("other.png", f.make_jpeg()), ("图片.png", f.make_webp()), ("unused.png", f.make_png())]
    info = import_ok(app, admin_client, "m.md", md, images=imgs)
    with app.app_context():
        a = db.session.query(Article).one()
        assert a.body_markdown.count("/media/") == 3  # 大小写不敏感、相对路径取文件名、URL 解码
        assert "/etc/passwd.png" in a.body_markdown and "file:///etc/x.png" in a.body_markdown  # 未解析的保持原样
        stored = db.session.query(StoredFile).filter_by(article_id=a.id, kind="image").all()
        assert len(stored) == 4  # 未被引用的图片进入图片库
        mimes = {s.original_name: s.mime_type for s in stored}
        assert mimes["other.png"] == "image/jpeg"  # 按真实内容识别并重编码，而不是看扩展名
    w = "\n".join(info["warnings"])
    assert "绝对路径" in w and "没有被文档引用" in w and "unused.png" in w and "外部图片" in w


def test_markdown_code_blocks_are_not_rewritten(app, admin_client):
    md = "示例：\n\n```md\n![x](pic.png)\n```\n\n![real](pic.png)\n".encode()
    import_ok(app, admin_client, "c.md", md, images=[("pic.png", f.make_png())])
    with app.app_context():
        body = db.session.query(Article).one().body_markdown
        assert "```md\n![x](pic.png)\n```" in body and body.count("/media/") == 1


def test_markdown_front_matter_title_summary(app, admin_client):
    import_ok(app, admin_client, "fm.md", "---\ntitle: 前置标题\nsummary: 前置摘要\n---\n\n正文\n".encode())
    with app.app_context():
        a = db.session.query(Article).one()
        assert (a.title, a.summary) == ("前置标题", "前置摘要") and "---" not in a.body_markdown


def test_docx_import_end_to_end(app, admin_client, client):
    info = import_ok(app, admin_client, "课程笔记.docx", f.make_docx())
    assert info["title"] == "合成测试文档标题"
    with app.app_context():
        a = db.session.query(Article).one()
        assert "## 第一节 列表" in a.body_markdown and "| 列A | 列B |" in a.body_markdown
        assert "[示例链接](https://example.com/doc)" in a.body_markdown
        assert "dezo-media" not in a.body_markdown and a.body_markdown.count("/media/") == 1
        assert not a.body_markdown.startswith("# 合成测试文档标题")
    assert len(image_ids(app, info["article_id"])) == 1
    html = publish_and_read(admin_client, client, info)
    assert "<th>列A</th>" in html and "<li>无序条目一</li>" in html and "<ol>" in html
    assert 'href="https://example.com/doc"' in html
    srcs = image_srcs(html)
    assert len(srcs) == 1 and client.get(srcs[0]).status_code == 200  # DOCX 嵌入图片正确显示
    assert "含竖线 a|b" in html  # 单元格里的竖线没有破坏表格


def test_docx_dangerous_link_is_warned_and_disabled(app, admin_client, client):
    info = import_ok(app, admin_client, "evil.docx", f.make_docx_with_js_link())
    assert any("javascript" in w for w in info["warnings"])
    html = publish_and_read(admin_client, client, info)
    assert_only_safe_hrefs(prose(html))


def test_pdf_import_end_to_end(app, admin_client, client):
    info = import_ok(app, admin_client, "paper.pdf", f.make_pdf(title="PDF 元数据标题"))
    assert info["title"] == "PDF 元数据标题"
    assert any("只提取文字" in w for w in info["warnings"])
    with app.app_context():
        a = db.session.query(Article).one()
        assert "PDF 第 1 页开始" in a.body_markdown  # 页间边界提示留给管理员修订
        assert "- first bullet item" in a.body_markdown
    html = publish_and_read(admin_client, client, info)
    assert "first paragraph of the synthetic PDF" in html and "PDF 第 1 页" not in html  # 边界提示对读者不可见


@pytest.mark.parametrize(
    "name,data,code",
    [
        ("scan.pdf", f.make_scanned_pdf(), "ocr_required"),
        ("locked.pdf", f.make_encrypted_pdf(), "encrypted_pdf"),
        ("broken.pdf", f.make_pdf_bomb_header(), "corrupt_file"),
    ],
)
def test_bad_pdfs_fail_clearly_and_stay_private(app, admin_client, client, name, data, code):
    r = upload(admin_client, name, data)
    assert r.status_code == 302
    run_worker(app)
    info = job_and_article(app)
    assert info["status"] == "failed" and info["code"] == code and info["message"]
    if code == "ocr_required":
        assert "需要 OCR，当前版本不支持自动转换" in info["message"]
    if code == "encrypted_pdf":
        assert "解除密码" in info["message"]
    with app.app_context():
        a = db.session.get(Article, info["article_id"])
        assert a.status == "draft" and not a.body_markdown  # 没有“成功但无正文”的文章
    assert client.get(f"/articles/{info['slug']}").status_code == 404
    assert info["title"] not in client.get("/").get_data(as_text=True)
    # 管理员不能发布失败的导入
    r = admin_client.post(f"/admin/articles/{info['article_id']}/publish", data={"csrf_token": admin_client.token}, follow_redirects=True)
    assert "导入失败" in r.get_data(as_text=True)
    with app.app_context():
        assert db.session.get(Article, info["article_id"]).status == "draft"
    page = admin_client.get(f"/admin/imports/{info['job_id']}").get_data(as_text=True)
    assert info["message"] in page and "重新上传" in page
    assert "password" not in page.lower() or "密码" in page  # 不展示/保存任何口令


def test_pdf_with_too_many_pages_is_rejected(app, admin_client):
    app.config["MAX_PDF_PAGES"] = 1
    upload(admin_client, "long.pdf", f.make_pdf())
    run_worker(app)
    info = job_and_article(app)
    assert info["status"] == "failed" and info["code"] == "too_many_pages"


def test_scanned_pdf_never_becomes_empty_success(app, admin_client):
    upload(admin_client, "scan.pdf", f.make_scanned_pdf())
    run_worker(app)
    assert job_and_article(app)["status"] != "succeeded"


def test_failed_import_can_be_deleted_and_reuploaded(app, admin_client):
    upload(admin_client, "scan.pdf", f.make_scanned_pdf())
    run_worker(app)
    info = job_and_article(app)
    r = admin_client.post(f"/admin/articles/{info['article_id']}/delete",
                          data={"csrf_token": admin_client.token, "confirm_delete": "yes"})
    assert r.status_code == 302
    info2 = import_ok(app, admin_client, "ok.pdf", f.make_pdf())
    assert info2["status"] == "succeeded"


def test_editing_after_import_then_publish_flow(app, admin_client, client):
    info = import_ok(app, admin_client, "n.md", "# 初稿\n\n原始正文\n".encode())
    aid = info["article_id"]
    page = admin_client.get(f"/admin/articles/{aid}/edit").get_data(as_text=True)
    version = re.search(r'name="version" value="(\d+)"', page).group(1)
    r = admin_client.post(f"/admin/articles/{aid}/edit", data={
        "csrf_token": admin_client.token, "title": "修订后的标题", "slug": info["slug"], "summary": "",
        "category_id": "0", "body_markdown": "修订后的正文", "version": version})
    assert r.status_code == 302
    html = publish_and_read(admin_client, client, {**info, "slug": info["slug"]})
    assert "修订后的标题" in html and "修订后的正文" in html and "原始正文" not in html
