"""UI 升级：顶部导航（首页）、右侧栏、标签、阅读数/热门、友情链接、句子缩进。"""
import re
from datetime import timedelta

import pytest
from sqlalchemy import text

from app.extensions import db
from app.models import Article, ArticleVisitor, Category, FriendLink, Tag
from app.services import stats, tags as tags_service
from app.services.rendering import make_summary, render_markdown
from tests.helpers import main_list

UA = "Mozilla/5.0 (Windows NT 10.0) Chrome/120"


def view(app, slug, ip="203.0.113.7", ua=UA, headers=None, method="GET"):
    return app.test_client().open(f"/articles/{slug}", method=method, environ_base={"REMOTE_ADDR": ip}, headers={"User-Agent": ua, **(headers or {})})


def article_by(app, **kw):
    with app.app_context():
        a = db.session.query(Article).filter_by(**kw).one()
        return {"id": a.id, "views": a.view_count, "version": a.version, "updated_at": a.updated_at, "tags": [t.name for t in a.tags]}


def post_article(admin_client, title="带标签文章", tags="", body="正文", article_id=None, version="1", slug=""):
    url = f"/admin/articles/{article_id}/edit" if article_id else "/admin/articles/new"
    return admin_client.post(url, data={"csrf_token": admin_client.token, "title": title, "slug": slug, "summary": "", "category_id": "0",
                                        "tags": tags, "body_markdown": body, "version": version})


def publish(admin_client, aid):
    admin_client.post(f"/admin/articles/{aid}/publish", data={"csrf_token": admin_client.token})


def section(html, title):
    """右栏里某个小模块（<h3>标题）的 HTML。"""
    m = re.search(rf'<h3>{title}</h3>(.*?)</section>', html, re.S)
    return m.group(1) if m else ""


# ---------- 导航与布局 ----------
def test_nav_has_four_plain_links_and_categories_live_on_the_shelf(admin_client, client, app):
    for name, slug in (("系统运维", "sys"), ("数据库", "db")):
        admin_client.post("/admin/categories", data={"csrf_token": admin_client.token, "name": name, "slug": slug})
    with app.app_context():
        parent = db.session.query(Category).filter_by(slug="db").one().id
    admin_client.post("/admin/categories", data={"csrf_token": admin_client.token, "name": "MySQL", "slug": "mysql", "parent_id": str(parent)})
    for path in ("/", "/search", "/tags"):
        html = client.get(path).get_data(as_text=True)
        nav = re.search(r'<nav id="site-nav".*?</nav>', html, re.S).group(0)
        labels = re.findall(r">([^<>\n]+)</a>", nav)
        assert labels == ["首页", "分类", "标签", "搜索"], labels
        assert "nav-sub" not in html and "下拉" not in html
    home = client.get("/").get_data(as_text=True)
    shelf = re.search(r'<nav class="shelf".*?</nav>', home, re.S).group(0)
    assert re.findall(r'<span class="book-title">([^<]+)</span>', shelf) == ["全部", "数据库", "系统运维"]  # 同排序值按名称；子分类不上书架
    assert 'href="/?category=db"' in shelf and 'href="/#latest"' in shelf


def test_current_nav_item_is_marked(admin_client, client, app):
    admin_client.post("/admin/categories", data={"csrf_token": admin_client.token, "name": "数据库", "slug": "db"})
    with app.app_context():
        parent = db.session.query(Category).filter_by(slug="db").one().id
    admin_client.post("/admin/categories", data={"csrf_token": admin_client.token, "name": "Redis", "slug": "redis", "parent_id": str(parent)})
    home = client.get("/").get_data(as_text=True)
    assert re.search(r'aria-current="page">首页</a>', home) and 'aria-current="page">分类' not in home
    sub = client.get("/?category=redis").get_data(as_text=True)
    assert re.search(r'aria-current="page">分类</a>', sub) and 'aria-current="page">首页' not in sub
    assert re.search(r'aria-current="page">标签</a>', client.get("/tags").get_data(as_text=True))
    assert re.search(r'aria-current="page">搜索</a>', client.get("/search?q=x").get_data(as_text=True))


def test_home_has_title_search_shelf_and_list_but_category_page_does_not(client, make_article, admin_client):
    make_article(title="公开文", slug="p1")
    make_article(title="草稿文", slug="d1", published=False)
    home = client.get("/").get_data(as_text=True)
    assert '<h1 id="home-title">测试笔记站</h1>' in home and 'class="shelf"' in home and 'class="search"' in home
    assert "公开文" in home and "草稿文" not in home
    assert "热门文章" not in home  # 还没有任何阅读：不显示榜单
    admin_client.post("/admin/categories", data={"csrf_token": admin_client.token, "name": "分类甲", "slug": "ca"})
    cat = client.get("/?category=ca").get_data(as_text=True)
    assert 'class="shelf"' not in cat and 'id="home-title"' not in cat and '<h1 id="cat-title">分类甲</h1>' in cat
    assert 'class="search"' not in client.get("/tags").get_data(as_text=True)


def test_site_name_is_used_in_title_wordmark_and_footer(client):
    home = client.get("/").get_data(as_text=True)
    assert "<title>测试笔记站</title>" in home and 'class="wordmark" href="/">测试笔记站</a>' in home
    assert "测试笔记站，个人学习笔记，内容仅供阅读。" in home


def test_pages_use_no_inline_style_attributes_for_shelf_and_map(app, admin_client, client, make_article):
    admin_client.post("/admin/categories", data={"csrf_token": admin_client.token, "name": "上级", "slug": "up"})
    with app.app_context():
        parent = db.session.query(Category).filter_by(slug="up").one().id
    admin_client.post("/admin/categories", data={"csrf_token": admin_client.token, "name": "下级甲", "slug": "k1", "parent_id": str(parent)})
    make_article(title="文", slug="w1")
    for path in ("/", "/?category=up", "/?category=k1"):
        html = client.get(path).get_data(as_text=True)
        assert "style=" not in html and "<script>" not in html
    shelf = re.search(r'<nav class="shelf".*?</nav>', client.get("/").get_data(as_text=True), re.S).group(0)
    assert re.search(r'class="book hs-\d+ sp-(all|\d)"', shelf)


def test_login_and_admin_pages_have_no_public_nav_or_aside(client, admin_client):
    for html in (client.get("/admin/login").get_data(as_text=True), admin_client.get("/admin/").get_data(as_text=True)):
        assert "site-nav" not in html and 'class="aside"' not in html and 'class="shelf"' not in html


def test_layout_failures_never_break_pages(client, make_article, monkeypatch):
    from app.services import queries

    make_article(title="公开文", slug="p1")

    def boom(*a, **k):
        raise RuntimeError("SECRET-xyz")

    monkeypatch.setattr(queries, "hot_published", boom)
    r = client.get("/articles/p1")
    assert r.status_code == 200 and "SECRET-xyz" not in r.get_data(as_text=True)


# ---------- 标签 ----------
def test_parse_tags_separators_dedupe_and_limits():
    assert tags_service.parse_tags(" Linux, mysql，运维、LINUX；  Shell   脚本 \n,, ") == ["Linux", "mysql", "运维", "Shell 脚本"]
    assert tags_service.parse_tags("") == [] and tags_service.parse_tags(None) == []
    with pytest.raises(tags_service.TagError, match="最多"):
        tags_service.parse_tags(",".join(f"t{i}" for i in range(11)))
    with pytest.raises(tags_service.TagError, match="太长"):
        tags_service.parse_tags("长" * 31)
    for bad in ('<script>', 'a"b', "a/b", "a\\b", "x\x00y"):
        with pytest.raises(tags_service.TagError):
            tags_service.parse_tags(bad)


def test_create_edit_reuse_and_remove_tags(app, admin_client):
    assert post_article(admin_client, title="一", tags="Linux, Shell").status_code == 302
    assert post_article(admin_client, title="二", tags="linux，数据库").status_code == 302
    with app.app_context():
        assert sorted(t.name for t in db.session.query(Tag).all()) == ["Linux", "Shell", "数据库"]  # 大小写不同视为同一个
    one = article_by(app, title="一")
    assert one["tags"] == ["Linux", "Shell"]
    edit = admin_client.get(f"/admin/articles/{one['id']}/edit").get_data(as_text=True)
    assert 'value="Linux, Shell"' in edit and '<option value="数据库">' in edit and 'data-tag="数据库"' in edit
    # 去掉 Shell：不再被任何文章使用的标签自动删除，仍被使用的保留
    assert post_article(admin_client, title="一", tags="Linux", article_id=one["id"], version=str(one["version"])).status_code == 302
    with app.app_context():
        assert sorted(t.name for t in db.session.query(Tag).all()) == ["Linux", "数据库"]


def test_changing_only_tags_is_saved(app, admin_client):
    post_article(admin_client, title="只改标签", tags="")
    a = article_by(app, title="只改标签")
    post_article(admin_client, title="只改标签", tags="新标签", article_id=a["id"], version=str(a["version"]))
    assert article_by(app, title="只改标签")["tags"] == ["新标签"]


def test_invalid_tags_keep_the_draft_text_and_save_nothing(app, admin_client):
    r = post_article(admin_client, title="坏标签", tags="<b>")
    assert r.status_code == 200 and "不能使用的字符" in r.get_data(as_text=True) and "坏标签" in r.get_data(as_text=True)
    with app.app_context():
        assert db.session.query(Article).count() == 0 and db.session.query(Tag).count() == 0


def test_edit_conflict_does_not_change_tags(app, admin_client):
    post_article(admin_client, title="冲突", tags="原标签")
    a = article_by(app, title="冲突")
    r = post_article(admin_client, title="冲突", tags="别的", article_id=a["id"], version="999")
    assert "已在其他页面被修改" in r.get_data(as_text=True)
    assert article_by(app, title="冲突")["tags"] == ["原标签"]


def test_deleting_an_article_removes_its_unused_tags_from_public_view(app, admin_client, client):
    post_article(admin_client, title="将删除", tags="临时标签")
    a = article_by(app, title="将删除")
    publish(admin_client, a["id"])
    assert "临时标签" in client.get("/tags").get_data(as_text=True)
    admin_client.post(f"/admin/articles/{a['id']}/delete", data={"csrf_token": admin_client.token, "confirm_delete": "yes"})
    assert "临时标签" not in client.get("/tags").get_data(as_text=True)
    with app.app_context():
        assert db.session.execute(text("SELECT COUNT(*) FROM article_tags")).scalar() == 0
        assert db.session.query(Tag).count() == 0  # 标签本身也被清掉，不会留在编辑页的候选里


def test_deleting_an_article_keeps_tags_still_used_by_others(app, admin_client):
    post_article(admin_client, title="留着", tags="共用, 独有甲")
    post_article(admin_client, title="删掉", tags="共用, 独有乙")
    gone = article_by(app, title="删掉")
    admin_client.post(f"/admin/articles/{gone['id']}/delete", data={"csrf_token": admin_client.token, "confirm_delete": "yes"})
    with app.app_context():
        assert sorted(t.name for t in db.session.query(Tag).all()) == ["共用", "独有甲"]


def test_public_tag_pages_show_only_published(app, admin_client, client):
    post_article(admin_client, title="公开甲", tags="运维")
    post_article(admin_client, title="草稿乙", tags="运维, 只在草稿")
    publish(admin_client, article_by(app, title="公开甲")["id"])
    with app.app_context():
        ids = {t.name: t.id for t in db.session.query(Tag).all()}
    page = client.get(f"/tags/{ids['运维']}").get_data(as_text=True)
    assert "公开甲" in page and "草稿乙" not in page and "共 1 篇文章" in page
    assert client.get(f"/tags/{ids['只在草稿']}").status_code == 404  # 只有草稿的标签对读者不存在
    assert client.get("/tags/999999").status_code == 404
    cloud = client.get("/tags").get_data(as_text=True)
    assert "运维" in cloud and "只在草稿" not in cloud
    article_page = client.get(f"/articles/{_slug(app, '公开甲')}").get_data(as_text=True)
    assert f'href="/tags/{ids["运维"]}"' in article_page
    assert f'href="/tags/{ids["运维"]}"' in main_list(client.get("/").get_data(as_text=True))


def _slug(app, title):
    with app.app_context():
        return db.session.query(Article).filter_by(title=title).one().slug


def test_tag_pagination(app, admin_client, client):
    for i in range(7):
        post_article(admin_client, title=f"分页{i}", tags="很多")
        publish(admin_client, article_by(app, title=f"分页{i}")["id"])
    with app.app_context():
        tid = db.session.query(Tag).one().id
    p1, p2 = (client.get(f"/tags/{tid}?page={n}").get_data(as_text=True) for n in (1, 2))
    assert p1.count('class="entry"') == 5 and p2.count('class="entry"') == 2


def test_tag_names_are_escaped_everywhere(app, admin_client, client):
    post_article(admin_client, title="转义", tags="a&b=1 #x")
    publish(admin_client, article_by(app, title="转义")["id"])
    html = client.get("/").get_data(as_text=True)
    assert "a&amp;b=1 #x" in html and "a&b=1" not in html


def test_admin_list_shows_tags_and_popularity(app, admin_client):
    post_article(admin_client, title="列表", tags="甲, 乙")
    html = admin_client.get("/admin/articles").get_data(as_text=True)
    assert '<span class="badge">甲</span>' in html and "<th scope=\"col\">人气</th>" in html


# ---------- 阅读数 / 热门 ----------
def test_views_count_once_per_visitor_per_day(app, client, make_article):
    make_article(title="热", slug="hot")
    first = view(app, "hot").get_data(as_text=True)
    assert "人气 1" in first
    for _ in range(3):
        view(app, "hot")
    assert article_by(app, slug="hot")["views"] == 1
    assert "人气 2" in view(app, "hot", ip="198.51.100.9").get_data(as_text=True)
    view(app, "hot", ua="Another/1.0")
    assert article_by(app, slug="hot")["views"] == 3
    with app.app_context():
        db.session.execute(text("UPDATE article_visitors SET day = :d"), {"d": stats.local_today() - timedelta(days=1)})
        db.session.commit()
    view(app, "hot")
    assert article_by(app, slug="hot")["views"] == 4  # 第二天同一访客可以再计一次


def test_viewing_never_bumps_version_or_updated_at(app, make_article):
    make_article(title="版本", slug="v")
    before = article_by(app, slug="v")
    view(app, "v")
    after = article_by(app, slug="v")
    assert after["views"] == 1 and (after["version"], after["updated_at"]) == (before["version"], before["updated_at"])


def test_saving_in_an_open_editor_still_works_after_readers_viewed(app, admin_client):
    post_article(admin_client, title="边读边改", tags="x", slug="rw")
    a = article_by(app, slug="rw")
    publish(admin_client, a["id"])
    a = article_by(app, slug="rw")
    view(app, "rw")
    r = post_article(admin_client, title="改了标题", tags="x", article_id=a["id"], version=str(a["version"]), slug="rw")
    assert r.status_code == 302 and article_by(app, slug="rw")["views"] == 1


@pytest.mark.parametrize("kw", [{"method": "HEAD"}, {"headers": {"Sec-Purpose": "prefetch"}}])
def test_head_and_prefetch_do_not_count(app, make_article, kw):
    make_article(title="x", slug="x")
    view(app, "x", **kw)
    assert article_by(app, slug="x")["views"] == 0


def test_drafts_and_admin_preview_do_not_count(app, admin_client, make_article):
    aid = make_article(title="草稿", slug="d", published=False)
    assert view(app, "d").status_code == 404
    admin_client.get(f"/admin/articles/{aid}/preview")
    assert article_by(app, slug="d")["views"] == 0


def test_hot_list_orders_by_views_and_hides_drafts(app, client, make_article):
    for slug in ("a", "b", "c"):
        make_article(title=f"文章{slug}", slug=slug)
    draft = make_article(title="草稿热门", slug="dh", published=False)
    for ip in ("1.1.1.1", "1.1.1.2", "1.1.1.3"):
        view(app, "b", ip=ip)
    view(app, "c", ip="1.1.1.1")
    with app.app_context():
        db.session.execute(text("UPDATE articles SET view_count = 100 WHERE id = :i"), {"i": draft})
        db.session.commit()
    hot = section(client.get("/").get_data(as_text=True), "热门文章")
    assert re.findall(r">(文章[abc]|草稿热门)</a>", hot) == ["文章b", "文章c"]


def test_view_counter_failure_does_not_break_the_page(app, make_article, monkeypatch):
    make_article(title="y", slug="y")
    monkeypatch.setattr(stats, "visitor_hash", lambda *a: (_ for _ in ()).throw(RuntimeError("x")))
    assert view(app, "y").status_code == 200


def test_prune_also_clears_old_article_visitor_rows_but_keeps_counts(app, make_article):
    make_article(title="z", slug="z")
    view(app, "z")
    with app.app_context():
        db.session.execute(text("UPDATE article_visitors SET day = :d"), {"d": stats.local_today() - timedelta(days=90)})
        db.session.commit()
        stats.prune(60)
        db.session.remove()
        assert db.session.query(ArticleVisitor).count() == 0
    assert article_by(app, slug="z")["views"] == 1


# ---------- 友情链接 ----------
def add_link(admin_client, title, url, sort="0"):
    return admin_client.post("/admin/links", data={"csrf_token": admin_client.token, "title": title, "url": url, "sort_order": sort}, follow_redirects=True)


def test_friend_links_crud_order_and_footer(app, admin_client, client):
    assert "友情链接" not in client.get("/").get_data(as_text=True)
    add_link(admin_client, "第二", "https://b.example.com/x?y=1", "2")
    add_link(admin_client, "第一", "a.example.com", "1")  # 没写协议时补 https://
    foot = re.search(r'<p class="footer-links">.*?</p>', client.get("/").get_data(as_text=True), re.S).group(0)
    assert re.findall(r">([^<>]+)</a>", foot) == ["第一", "第二"] and 'href="https://a.example.com"' in foot
    assert foot.count('rel="noopener noreferrer nofollow"') == 2 and foot.count('target="_blank"') == 2
    with app.app_context():
        lid = db.session.query(FriendLink).filter_by(title="第二").one().id
    admin_client.post(f"/admin/links/{lid}/update", data={"csrf_token": admin_client.token, "title": "改名", "url": "http://c.example.com", "sort_order": "0"})
    assert "改名" in client.get("/").get_data(as_text=True)
    admin_client.post(f"/admin/links/{lid}/delete", data={"csrf_token": admin_client.token})
    assert "改名" not in client.get("/").get_data(as_text=True)


@pytest.mark.parametrize("url", ["javascript:alert(1)", "javascript:alert(document.cookie)", "data:text/html,x", "vbscript:msgbox", "mailto:a@b.cn", "ftp://x.example.com",
                                 "file:///etc/passwd", "https://user:pw@evil.com", "https://", "http://:80", "ht tp://x.com", "https://x.com:abc", "https://x.com:99999",
                                 "https:\\\\evil.com", "//x.com", "/relative/path", "localhost", "just-text"])
def test_dangerous_or_malformed_link_urls_are_rejected(app, admin_client, url):
    r = add_link(admin_client, "坏链接", url)
    assert "网址不正确" in r.get_data(as_text=True), url
    with app.app_context():
        assert db.session.query(FriendLink).count() == 0, url


@pytest.mark.parametrize("raw,saved", [("example.com", "https://example.com"), ("a.example.cn:8080/x?y=1#z", "https://a.example.cn:8080/x?y=1#z"),
                                       ("http://192.168.1.1/", "http://192.168.1.1/"), (" https://中文.cn/路径 ", "https://中文.cn/路径")])
def test_good_link_urls_are_accepted(app, admin_client, raw, saved):
    add_link(admin_client, "好链接", raw)
    with app.app_context():
        assert db.session.query(FriendLink).one().url == saved


def test_link_management_requires_login_and_csrf(app, admin_client, client):
    add_link(admin_client, "好", "https://a.cn")
    with app.app_context():
        lid = db.session.query(FriendLink).one().id
    assert client.get("/admin/links").status_code in (302, 401)
    assert client.post(f"/admin/links/{lid}/delete").status_code in (302, 400, 401)
    assert admin_client.post(f"/admin/links/{lid}/delete").status_code == 400
    assert admin_client.post("/admin/links", data={"title": "x", "url": "https://x.cn"}).status_code in (200, 400)
    with app.app_context():
        assert db.session.query(FriendLink).count() == 1


# ---------- 句子缩进 ----------
F = "　"


def spans(html):
    return re.findall(r'<span class="ind ind-(\d+)">(.*?)</span>', html)


def test_indent_levels_by_leading_full_width_spaces():
    html = render_markdown(f"第一层\n{F*2}第二层\n{F*4}第三层\n回到第一层")
    assert spans(html) == [("0", "第一层"), ("2", "第二层"), ("4", "第三层"), ("0", "回到第一层")] and F not in html and "<br>" not in html


def test_single_indented_paragraph_and_cap():
    assert spans(render_markdown(f"{F*2}首行缩进")) == [("2", "首行缩进")]
    assert spans(render_markdown(f"{F*40}很深")) == [("12", "很深")]
    assert "ind" not in render_markdown("没有缩进\n第二行")


def test_indent_keeps_inline_formatting_and_forced_breaks():
    html = render_markdown(f"{F*2}**粗** 和 `代码` <br> 续行\n普通")
    assert '<span class="ind ind-2"><strong>粗</strong> 和 <code>代码</code> </span><span class="ind ind-2"> 续行</span><span class="ind ind-0">普通</span>' in html


def test_indent_ignored_inside_code_and_harmless_elsewhere():
    html = render_markdown(f"```\n{F*2}代码原样\n```\n\n    {F}缩进代码块\n\n| a |\n| - |\n| {F}x |\n\n## {F}标题")
    assert f"{F*2}代码原样" in html and "ind-" not in html and "" not in html
    assert "" not in render_markdown(f"{F*2}\n\n{F}\n文字里的私有字符")


def test_indent_cannot_forge_classes_and_summary_stays_readable():
    from app.services.rendering import sanitize_html

    cleaned = sanitize_html('<p><span class="ind ind-99">a</span><span class="ind ind-2 evil">b</span><span class="ind ind-3">c</span></p>')
    assert "ind-99" not in cleaned and "evil" not in cleaned and '<span class="ind ind-3">c</span>' in cleaned
    assert make_summary(f"{F*2}句子一\n{F*4}句子二", limit=50) == "句子一 句子二"


def test_indent_is_saved_and_shown_to_readers(app, admin_client, client):
    post_article(admin_client, title="缩进文", body=f"一级\r\n{F*2}二级\r\n{F*4}三级", slug="ind")
    publish(admin_client, article_by(app, slug="ind")["id"])
    assert [lv for lv, _ in spans(client.get("/articles/ind").get_data(as_text=True))] == ["0", "2", "4"]


def test_migration_0004_downgrade_and_upgrade_keeps_articles(app, make_article):
    from pathlib import Path

    from flask_migrate import downgrade, upgrade

    directory = str(Path(__file__).resolve().parents[1] / "migrations")
    make_article(title="迁移保留", slug="mig")
    with app.app_context():
        db.session.remove()
        downgrade(directory=directory, revision="0003")
        tables = {t for (t,) in db.session.execute(text("SHOW TABLES"))}
        assert not ({"tags", "article_tags", "article_visitors", "friend_links"} & tables)
        assert db.session.execute(text("SELECT title FROM articles WHERE slug='mig'")).scalar() == "迁移保留"
        db.session.remove()
        upgrade(directory=directory)
        assert db.session.execute(text("SELECT view_count FROM articles WHERE slug='mig'")).scalar() == 0
        db.session.remove()
