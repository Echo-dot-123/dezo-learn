"""文章管理、发布状态、公众页面、搜索、分类、分页（验收 3 的手动创建部分、6、9）。"""
import re

import pytest

from app.extensions import db
from app.models import Article, Category, StoredFile
from tests.helpers import main_list


def post_article(admin_client, **overrides):
    data = {"csrf_token": admin_client.token, "title": "我的第一篇笔记", "slug": "", "summary": "",
            "category_id": "0", "body_markdown": "## 小节\n\n你好，世界。", "version": "1"}
    data.update(overrides)
    return admin_client.post("/admin/articles/new", data=data)


def article_by_title(app, title):
    with app.app_context():
        a = db.session.query(Article).filter_by(title=title).one()
        return a.id, a.slug, a.status


def test_manual_article_full_lifecycle(app, admin_client, client):
    r = post_article(admin_client)
    assert r.status_code == 302
    aid, slug, status = article_by_title(app, "我的第一篇笔记")
    assert status == "draft"
    # 草稿：公众 404，列表/搜索不可见，后台预览可见
    assert client.get(f"/articles/{slug}").status_code == 404
    assert "我的第一篇笔记" not in client.get("/").get_data(as_text=True)
    assert "我的第一篇笔记" not in client.get("/search?q=世界").get_data(as_text=True)
    assert admin_client.get(f"/admin/articles/{aid}/preview").status_code == 200
    # 发布
    r = admin_client.post(f"/admin/articles/{aid}/publish", data={"csrf_token": admin_client.token})
    assert r.status_code == 302
    page = client.get(f"/articles/{slug}")
    assert page.status_code == 200
    html = page.get_data(as_text=True)
    assert "我的第一篇笔记" in html and "你好，世界" in html and "发布于" in html and "更新于" in html
    assert "我的第一篇笔记" in client.get("/").get_data(as_text=True)
    assert "我的第一篇笔记" in client.get("/search?q=世界").get_data(as_text=True)
    # 取消发布 → 原地址 404，首页/搜索消失
    admin_client.post(f"/admin/articles/{aid}/unpublish", data={"csrf_token": admin_client.token})
    assert client.get(f"/articles/{slug}").status_code == 404
    assert "我的第一篇笔记" not in client.get("/").get_data(as_text=True)
    assert "我的第一篇笔记" not in client.get("/search?q=世界").get_data(as_text=True)
    # 再发布，地址不变
    admin_client.post(f"/admin/articles/{aid}/publish", data={"csrf_token": admin_client.token})
    assert client.get(f"/articles/{slug}").status_code == 200


def current_version(admin_client, aid) -> str:
    page = admin_client.get(f"/admin/articles/{aid}/edit").get_data(as_text=True)
    return re.search(r'name="version" value="(\d+)"', page).group(1)


def test_edit_updates_html_and_summary_and_keeps_slug_after_publish(app, admin_client, client):
    post_article(admin_client)
    aid, slug, _ = article_by_title(app, "我的第一篇笔记")
    admin_client.post(f"/admin/articles/{aid}/publish", data={"csrf_token": admin_client.token})
    r = admin_client.post(f"/admin/articles/{aid}/edit", data={
        "csrf_token": admin_client.token, "title": "改过的标题", "slug": "attempt-to-change", "summary": "",
        "category_id": "0", "body_markdown": "# 新正文\n\n全新的内容 **加粗**", "version": current_version(admin_client, aid)})
    assert r.status_code == 302
    html = client.get(f"/articles/{slug}").get_data(as_text=True)  # 发布后地址保持稳定
    assert "改过的标题" in html and "<strong>加粗</strong>" in html
    with app.app_context():
        a = db.session.get(Article, aid)
        assert a.slug == slug
        assert "全新的内容" in a.summary and "<" not in a.summary  # 摘要自动生成且为纯文本


def test_draft_slug_is_editable_until_first_publish(app, admin_client):
    post_article(admin_client, slug="my-custom-slug")
    aid, slug, _ = article_by_title(app, "我的第一篇笔记")
    assert slug == "my-custom-slug"
    r = admin_client.post(f"/admin/articles/{aid}/edit", data={
        "csrf_token": admin_client.token, "title": "我的第一篇笔记", "slug": "renamed-slug", "summary": "",
        "category_id": "0", "body_markdown": "x", "version": "1"})
    assert r.status_code == 302
    with app.app_context():
        assert db.session.get(Article, aid).slug == "renamed-slug"


def test_duplicate_and_invalid_slug_rejected(app, admin_client):
    post_article(admin_client, slug="dup-slug")
    r = post_article(admin_client, title="另一篇", slug="dup-slug")
    assert r.status_code == 200 and "已被使用" in r.get_data(as_text=True)
    r = post_article(admin_client, title="第三篇", slug="Bad Slug!")
    assert r.status_code == 200 and "只能包含" in r.get_data(as_text=True)
    with app.app_context():
        assert db.session.query(Article).count() == 1


def test_chinese_title_gets_safe_generated_slug(app, admin_client):
    post_article(admin_client, title="纯中文标题")
    _, slug, _ = article_by_title(app, "纯中文标题")
    assert re.match(r"^[a-z0-9-]+$", slug)


def test_empty_title_rejected(app, admin_client):
    r = post_article(admin_client, title="")
    assert r.status_code == 200 and "请输入标题" in r.get_data(as_text=True)


def test_cannot_publish_empty_body(app, admin_client, make_article):
    aid = make_article(title="空正文", body="", published=False)
    r = admin_client.post(f"/admin/articles/{aid}/publish", data={"csrf_token": admin_client.token}, follow_redirects=True)
    assert "正文为空" in r.get_data(as_text=True)
    with app.app_context():
        assert db.session.get(Article, aid).status == "draft"


def test_optimistic_lock_prevents_overwrite(app, admin_client, make_article):
    aid = make_article(title="并发编辑", published=False)
    base = {"csrf_token": admin_client.token, "title": "并发编辑", "slug": "", "summary": "", "category_id": "0"}
    page = admin_client.get(f"/admin/articles/{aid}/edit").get_data(as_text=True)
    version = re.search(r'name="version" value="(\d+)"', page).group(1)
    first = admin_client.post(f"/admin/articles/{aid}/edit", data={**base, "body_markdown": "来自页面一", "version": version})
    assert first.status_code == 302
    second = admin_client.post(f"/admin/articles/{aid}/edit", data={**base, "body_markdown": "来自页面二", "version": version})
    assert second.status_code == 200 and "已在其他页面被修改" in second.get_data(as_text=True)
    with app.app_context():
        assert db.session.get(Article, aid).body_markdown == "来自页面一"


def test_delete_needs_post_csrf_and_explicit_confirmation(app, admin_client, make_article, client):
    aid = make_article(title="待删除", slug="to-delete")
    confirm_page = admin_client.get(f"/admin/articles/{aid}/delete")  # GET 只显示确认页，不删除
    assert confirm_page.status_code == 200 and "此操作无法撤销" in confirm_page.get_data(as_text=True)
    with app.app_context():
        assert db.session.get(Article, aid) is not None
    no_confirm = admin_client.post(f"/admin/articles/{aid}/delete", data={"csrf_token": admin_client.token})
    assert no_confirm.status_code == 200 and "请勾选确认框" in no_confirm.get_data(as_text=True)
    no_csrf = admin_client.post(f"/admin/articles/{aid}/delete", data={"confirm_delete": "yes"})
    assert no_csrf.status_code == 400
    with app.app_context():
        assert db.session.get(Article, aid) is not None
    ok = admin_client.post(f"/admin/articles/{aid}/delete", data={"csrf_token": admin_client.token, "confirm_delete": "yes"})
    assert ok.status_code == 302
    with app.app_context():
        assert db.session.get(Article, aid) is None
    assert client.get("/articles/to-delete").status_code == 404


def test_state_changes_never_use_get(admin_client, make_article):
    aid = make_article(published=False)
    for action in ("publish", "unpublish"):
        assert admin_client.get(f"/admin/articles/{aid}/{action}").status_code == 405


# ---------- 公众页面 ----------
def test_home_empty_state(client):
    html = client.get("/").get_data(as_text=True)
    assert "还没有发布任何笔记" in html


def test_missing_article_has_clear_404(client):
    r = client.get("/articles/no-such-article")
    assert r.status_code == 404 and "页面不存在" in r.get_data(as_text=True)


def test_search_empty_and_no_result_messages(client, make_article):
    assert "输入关键词开始搜索" in client.get("/search").get_data(as_text=True)
    make_article(title="Python 入门")
    html = client.get("/search?q=不存在的词汇xyz").get_data(as_text=True)
    assert "没有找到" in html


def test_chinese_search_matches_title_summary_and_body(client, make_article):
    make_article(title="数据库索引原理", body="B 树是常见的索引结构。", summary="介绍 InnoDB")
    make_article(title="无关文章", body="这里讲的是烹饪与美食。")
    assert "数据库索引原理" in client.get("/search?q=索引").get_data(as_text=True)
    assert "数据库索引原理" in client.get("/search?q=InnoDB").get_data(as_text=True)
    assert "数据库索引原理" in client.get("/search?q=B 树").get_data(as_text=True)
    body_hit = main_list(client.get("/search?q=美食").get_data(as_text=True))
    assert "无关文章" in body_hit and "数据库索引原理" not in body_hit


def test_search_multiple_terms_are_and(client, make_article):
    make_article(title="甲", body="苹果 香蕉")
    make_article(title="乙", body="苹果 橙子")
    html = main_list(client.get("/search?q=苹果 香蕉").get_data(as_text=True))
    assert ">甲<" in html and ">乙<" not in html


@pytest.mark.parametrize("q", ["%", "_", "100%", "a_b", "\\", "' OR 1=1 --", "\"; DROP TABLE articles; --"])
def test_search_wildcards_and_sql_metacharacters_are_literal(app, client, make_article, q):
    make_article(title="普通文章", body="没有特殊字符的正文")
    r = client.get("/search", query_string={"q": q})
    assert r.status_code == 200
    assert "普通文章" not in main_list(r.get_data(as_text=True))  # %、_ 不能作为通配符匹配一切
    with app.app_context():
        assert db.session.query(Article).count() == 1


def test_search_percent_matches_only_literal_percent(client, make_article):
    make_article(title="含百分号", body="完成度 100% 达成")
    make_article(title="不含", body="完成度一百")
    html = main_list(client.get("/search?q=100%25").get_data(as_text=True))
    assert "含百分号" in html and ">不含<" not in html


def test_search_limits_query_and_terms(client):
    long = "字" * 5000
    assert client.get("/search", query_string={"q": long}).status_code == 200
    many = " ".join(f"词{i}" for i in range(50))
    assert client.get("/search", query_string={"q": many}).status_code == 200


def test_search_output_is_escaped(client, make_article):
    make_article(title="含脚本<script>x</script>", body="正文")
    html = client.get("/search", query_string={"q": "<script>alert(1)</script>"}).get_data(as_text=True)
    assert "<script>alert(1)</script>" not in html
    page = client.get("/").get_data(as_text=True)
    assert "<script>x</script>" not in page and "&lt;script&gt;x&lt;/script&gt;" in page


def test_pagination_home_and_search(client, make_article):
    for i in range(12):
        make_article(title=f"分页文章{i:02d}", body="分页关键词 内容")
    p1 = client.get("/").get_data(as_text=True)
    assert "第 1 / 3 页" in p1 and "下一页" in p1
    assert p1.count('class="entry"') == 5
    p3 = client.get("/?page=3").get_data(as_text=True)
    assert p3.count('class="entry"') == 2
    assert client.get("/?page=999").get_data(as_text=True).count('class="entry"') == 2  # 越界夹到最后一页
    assert client.get("/?page=abc").status_code == 200 and client.get("/?page=-5").status_code == 200
    s2 = client.get("/search?q=分页关键词&page=2").get_data(as_text=True)
    assert "第 2 / 3 页" in s2 and "q=%E5%88%86%E9%A1%B5%E5%85%B3%E9%94%AE%E8%AF%8D" in s2


def test_categories_filter_and_counts(app, admin_client, client, make_article):
    admin_client.post("/admin/categories", data={"csrf_token": admin_client.token, "name": "后端", "slug": "backend"})
    admin_client.post("/admin/categories", data={"csrf_token": admin_client.token, "name": "前端", "slug": ""})
    with app.app_context():
        back = db.session.query(Category).filter_by(slug="backend").one().id
        front = db.session.query(Category).filter_by(name="前端").one()
        assert re.match(r"^[a-z0-9-]+$", front.slug)
    make_article(title="后端文章一", category_id=back)
    make_article(title="无分类文章")
    make_article(title="后端草稿", category_id=back, published=False)
    html = main_list(client.get("/?category=backend").get_data(as_text=True))
    assert "后端文章一" in html and "无分类文章" not in html and "后端草稿" not in html
    home = client.get("/").get_data(as_text=True)
    assert 'aria-label="后端，1 篇"' in home  # 草稿不计入公开计数（书架上的书脊）
    assert "没有这个分类" in client.get("/?category=nope").get_data(as_text=True)
    assert "下还没有已发布的笔记" in client.get(f"/?category={front.slug}").get_data(as_text=True)


def test_category_with_articles_cannot_be_deleted(app, admin_client, make_article):
    admin_client.post("/admin/categories", data={"csrf_token": admin_client.token, "name": "有文章", "slug": "has"})
    with app.app_context():
        cid = db.session.query(Category).one().id
    make_article(category_id=cid, published=False)
    r = admin_client.post(f"/admin/categories/{cid}/delete", data={"csrf_token": admin_client.token}, follow_redirects=True)
    assert "请先把它们移到其他分类" in r.get_data(as_text=True)
    with app.app_context():
        assert db.session.query(Category).count() == 1
        art = db.session.query(Article).one()
        art.category_id = None
        db.session.commit()
    admin_client.post(f"/admin/categories/{cid}/delete", data={"csrf_token": admin_client.token})
    with app.app_context():
        assert db.session.query(Category).count() == 0


def test_category_duplicate_and_rename(app, admin_client):
    admin_client.post("/admin/categories", data={"csrf_token": admin_client.token, "name": "笔记", "slug": "notes"})
    r = admin_client.post("/admin/categories", data={"csrf_token": admin_client.token, "name": "笔记", "slug": "other"}, follow_redirects=True)
    assert "同一上级分类下已有同名分类" in r.get_data(as_text=True)
    with app.app_context():
        cid = db.session.query(Category).one().id
    admin_client.post(f"/admin/categories/{cid}/update", data={"csrf_token": admin_client.token, "name": "读书笔记", "parent_id": "0", "sort_order": "0"})
    with app.app_context():
        assert db.session.query(Category).one().name == "读书笔记"


def test_article_page_has_toc_and_metadata(client, make_article):
    make_article(title="带目录", slug="with-toc", body="## 第一部分\n\n文字\n\n## 第二部分\n\n### 子节\n\n文字")
    html = client.get("/articles/with-toc").get_data(as_text=True)
    assert 'class="toc"' in html and html.count('class="toc-item') == 3
    assert 'href="#sec-1"' in html and 'id="sec-1"' in html
    assert "<title>带目录" in html


def test_article_without_headings_has_no_toc(client, make_article):
    make_article(title="无目录", slug="no-toc", body="只有一段文字。")
    assert 'class="toc"' not in client.get("/articles/no-toc").get_data(as_text=True)


def test_stored_xss_in_article_body_is_neutralised(client, make_article):
    make_article(title="XSS", slug="xss", body='<script>alert(1)</script>\n\n[x](javascript:alert(1))\n\n<img src=x onerror=alert(1)>')
    html = client.get("/articles/xss").get_data(as_text=True)
    assert "<script>alert" not in html and 'href="javascript' not in html and "<img src=x" not in html


def test_admin_list_filters(app, admin_client, make_article):
    make_article(title="已发布甲")
    make_article(title="草稿乙", published=False)
    all_html = admin_client.get("/admin/articles").get_data(as_text=True)
    assert "已发布甲" in all_html and "草稿乙" in all_html
    assert "草稿乙" not in admin_client.get("/admin/articles?status=published").get_data(as_text=True)
    assert "已发布甲" not in admin_client.get("/admin/articles?status=draft").get_data(as_text=True)
    assert "已发布甲" in admin_client.get("/admin/articles?q=甲").get_data(as_text=True)


def test_dashboard_counts(admin_client, make_article):
    make_article(title="a")
    make_article(title="b", published=False)
    html = admin_client.get("/admin/").get_data(as_text=True)
    assert re.search(r'stat-num">1</span><span class="stat-label">已发布', html)
    assert re.search(r'stat-num">1</span><span class="stat-label">草稿', html)


def test_healthz_is_minimal(client):
    r = client.get("/healthz")
    assert r.status_code == 200 and r.get_json() == {"status": "ok"}
