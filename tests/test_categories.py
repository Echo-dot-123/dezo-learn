"""多级分类：建树、计数、筛选、搜索、移动、防环、层数限制、删除保护、旧数据迁移、页面渲染。"""
import re
from html.parser import HTMLParser

import pytest
from sqlalchemy import text

from app.extensions import db
from app.models import Article, Category
from app.services import categories as svc
from tests.helpers import main_list


def add(admin, name, parent=0, sort="0", slug=""):
    return admin.post("/admin/categories", data={"csrf_token": admin.token, "name": name, "parent_id": str(parent),
                                                 "sort_order": sort, "slug": slug}, follow_redirects=True)


def cat_id(app, name, parent_id="any"):
    with app.app_context():
        q = db.session.query(Category).filter_by(name=name)
        if parent_id != "any":
            q = q.filter_by(parent_id=parent_id)
        return q.one().id


def build(admin, app):
    """MySQL(索引, 备份恢复(物理备份)), Linux, 其他。返回各自 id。"""
    add(admin, "MySQL")
    my = cat_id(app, "MySQL")
    add(admin, "索引", my)
    add(admin, "备份恢复", my)
    idx, bak = cat_id(app, "索引"), cat_id(app, "备份恢复")
    add(admin, "物理备份", bak)
    add(admin, "Linux", sort="5")
    return {"mysql": my, "index": idx, "backup": bak, "physical": cat_id(app, "物理备份"), "linux": cat_id(app, "Linux")}


# ---------------- 建树与排序 ----------------
def test_tree_paths_depth_and_sort_order(admin_client, app):
    ids = build(admin_client, app)
    with app.app_context():
        roots, nodes = svc.load_tree()
        assert [r.name for r in roots] == ["MySQL", "Linux"]  # MySQL 排序 0，Linux 排序 5
        assert nodes[ids["physical"]].path == "MySQL / 备份恢复 / 物理备份" and nodes[ids["physical"]].depth == 2
        assert [n.name for n in nodes[ids["mysql"]].children] == ["备份恢复", "索引"]  # 同排序值按名称
        assert [n.name for n in svc.flatten(roots)] == ["MySQL", "备份恢复", "物理备份", "索引", "Linux"]  # 深度优先
    add(admin_client, "第一", ids["mysql"], sort="-1")
    with app.app_context():
        assert svc.load_tree()[1][ids["mysql"]].children[0].name == "第一"  # 排序数字小的在前


def test_same_name_allowed_under_different_parents_but_not_siblings(admin_client, app):
    ids = build(admin_client, app)
    add(admin_client, "Oracle")
    oracle = cat_id(app, "Oracle")
    assert "已添加" in add(admin_client, "索引", oracle).get_data(as_text=True)  # 不同上级可同名
    with app.app_context():
        assert db.session.query(Category).filter_by(name="索引").count() == 2
    assert "同一上级分类下已有同名分类" in add(admin_client, "索引", ids["mysql"]).get_data(as_text=True)
    assert "同一上级分类下已有同名分类" in add(admin_client, "索引", ids["mysql"]).get_data(as_text=True)
    assert "同一上级分类下已有同名分类" in add(admin_client, "mysql").get_data(as_text=True)  # 一级之间不分大小写
    with app.app_context():
        slugs = [c.slug for c in db.session.query(Category).filter_by(name="索引")]
        assert len(set(slugs)) == 2  # 同名分类的地址标识各不相同


def test_auto_slug_unique_for_duplicate_ascii_names(admin_client, app):
    add(admin_client, "Docker")
    d = cat_id(app, "Docker")
    add(admin_client, "Docker", d)  # 与父分类同名但在下一层，允许
    with app.app_context():
        slugs = sorted(c.slug for c in db.session.query(Category).all())
    assert slugs == ["docker", "docker-2"]


def test_name_validation(admin_client, app):
    assert "请输入分类名称" in add(admin_client, "").get_data(as_text=True)
    add(admin_client, "x" * 61)
    assert "只能包含" in add(admin_client, "ok", slug="Bad Slug!").get_data(as_text=True)
    assert "上级分类不存在" in add(admin_client, "ok", parent=999999).get_data(as_text=True)
    with app.app_context():
        assert db.session.query(Category).count() == 0  # 以上全部被拒绝，没有写入任何分类
    # 名称里的 HTML 一律转义
    add(admin_client, "<script>alert(1)</script>")
    page = admin_client.get("/admin/categories").get_data(as_text=True)
    assert "<script>alert(1)</script>" not in page and "&lt;script&gt;" in page


# ---------------- 移动、防环、层数 ----------------
def update(admin, cid, name, parent, sort="0"):
    return admin.post(f"/admin/categories/{cid}/update", data={"csrf_token": admin.token, "name": name, "parent_id": str(parent),
                                                                "sort_order": sort}, follow_redirects=True)


def test_move_subtree_and_reject_cycles(admin_client, app):
    ids = build(admin_client, app)
    assert "已保存" in update(admin_client, ids["backup"], "备份恢复", ids["linux"]).get_data(as_text=True)  # 连同子树一起搬
    with app.app_context():
        nodes = svc.load_tree()[1]
        assert nodes[ids["physical"]].path == "Linux / 备份恢复 / 物理备份"
    for bad_parent in (ids["backup"], ids["physical"]):  # 自己 / 自己的子孙
        assert "不能把分类移动到它自己或它的下级分类之下" in update(admin_client, ids["backup"], "备份恢复", bad_parent).get_data(as_text=True)
    with app.app_context():
        assert db.session.get(Category, ids["backup"]).parent_id == ids["linux"]
    assert "已保存" in update(admin_client, ids["backup"], "备份恢复", 0).get_data(as_text=True)  # 变回一级
    with app.app_context():
        assert db.session.get(Category, ids["backup"]).parent_id is None


def test_rename_and_move_checks_sibling_duplicates(admin_client, app):
    ids = build(admin_client, app)
    assert "已有同名分类" in update(admin_client, ids["index"], "备份恢复", ids["mysql"]).get_data(as_text=True)
    add(admin_client, "索引", ids["linux"])  # Linux 下已有"索引"
    assert "已有同名分类" in update(admin_client, ids["index"], "索引", ids["linux"]).get_data(as_text=True)  # 搬过去会重名
    assert "已保存" in update(admin_client, ids["index"], "索引（改）", ids["linux"]).get_data(as_text=True)


def test_depth_limit_on_create_and_move(admin_client, app):
    parent = 0
    for i in range(svc.MAX_DEPTH):
        add(admin_client, f"L{i}", parent)
        parent = cat_id(app, f"L{i}")
    assert f"最多支持 {svc.MAX_DEPTH} 级" in add(admin_client, "太深了", parent).get_data(as_text=True)
    with app.app_context():
        assert db.session.query(Category).filter_by(name="太深了").count() == 0
    add(admin_client, "带子树")
    top = cat_id(app, "带子树")
    add(admin_client, "子", top)
    # 把一棵 2 层的子树搬到第 7 层下，总层数会超过上限
    deep = cat_id(app, f"L{svc.MAX_DEPTH - 2}")
    assert "超过" in update(admin_client, top, "带子树", deep).get_data(as_text=True)


def test_parent_choices_exclude_self_and_descendants(admin_client, app):
    ids = build(admin_client, app)
    with app.app_context():
        offered = [i for i, _ in svc.choices(exclude_subtree_of=ids["backup"])]
    assert ids["backup"] not in offered and ids["physical"] not in offered and ids["mysql"] in offered


# ---------------- 删除保护 ----------------
def test_delete_protection(admin_client, app, make_article):
    ids = build(admin_client, app)
    post = lambda cid: admin_client.post(f"/admin/categories/{cid}/delete", data={"csrf_token": admin_client.token}, follow_redirects=True)  # noqa: E731
    assert "下级分类" in post(ids["mysql"]).get_data(as_text=True)
    make_article(title="挂在叶子上", category_id=ids["physical"], published=False)
    assert "1 篇文章" in post(ids["physical"]).get_data(as_text=True)
    with app.app_context():
        art = db.session.query(Article).one()
        art.category_id = None
        db.session.commit()
    assert "已删除" in post(ids["physical"]).get_data(as_text=True)
    with app.app_context():
        assert db.session.get(Category, ids["physical"]) is None and db.session.get(Category, ids["backup"]) is not None


# ---------------- 公开页：树、计数、筛选、搜索 ----------------
def test_public_tree_counts_filtering_and_search(admin_client, client, app, make_article):
    ids = build(admin_client, app)
    make_article(title="索引原理", slug="a-index", category_id=ids["index"], body="B 树 唯一词alpha")
    make_article(title="物理备份实战", slug="a-phys", category_id=ids["physical"], body="xtrabackup 唯一词alpha")
    make_article(title="MySQL 概述", slug="a-my", category_id=ids["mysql"], body="概述")
    make_article(title="草稿不计入", slug="a-draft", category_id=ids["index"], body="x", published=False)
    make_article(title="Linux 命令", slug="a-linux", category_id=ids["linux"], body="ls")
    home = client.get("/").get_data(as_text=True)
    assert "草稿不计入" not in home
    # 计数：MySQL 含下级 = 3；索引 = 1；备份恢复 = 1（来自物理备份）；物理备份 = 1；Linux = 1
    def shelf_count(name):
        return re.search(rf'aria-label="{re.escape(name)}，(\d+) 篇"', home).group(1)

    def sub_count(page, name):
        return re.search(rf">{re.escape(name)}</a><span class=\"num\">(\d+)</span>", page).group(1)
    assert [shelf_count(n) for n in ("全部", "MySQL", "Linux")] == ["4", "3", "1"]  # “全部”= 已发布文章总数，草稿不算
    assert "索引" not in re.search(r'<nav class="shelf".*?</nav>', home, re.S).group(0)  # 书架只放一级分类
    mysql_page = client.get("/?category=mysql").get_data(as_text=True)
    assert (sub_count(mysql_page, "索引"), sub_count(mysql_page, "备份恢复")) == ("1", "1")
    bak_page = client.get(f"/?category={_slug(app, ids['backup'])}").get_data(as_text=True)
    assert sub_count(bak_page, "物理备份") == "1"
    # 点大类：包含所有小类的文章
    by_mysql = main_list(client.get("/?category=mysql").get_data(as_text=True))
    for title in ("索引原理", "物理备份实战", "MySQL 概述"):
        assert title in by_mysql
    assert "Linux 命令" not in by_mysql and "草稿不计入" not in by_mysql
    assert "找到" not in by_mysql and 'class="sublist"' in by_mysql and "备份恢复" in by_mysql  # 下级分类标签
    only_phys = main_list(client.get(f"/?category={_slug(app, ids['physical'])}").get_data(as_text=True))
    assert "物理备份实战" in only_phys and "索引原理" not in only_phys
    assert "MySQL / 备份恢复 / 物理备份" in only_phys  # 面包屑与文章所属路径
    # 搜索：限定在大类内
    s_all = client.get("/search?q=唯一词alpha").get_data(as_text=True)
    assert "找到 2 篇" in s_all
    s_cat = main_list(client.get(f"/search?q=唯一词alpha&category={_slug(app, ids['index'])}").get_data(as_text=True))
    assert "找到 1 篇" in s_cat and "索引原理" in s_cat and "物理备份实战" not in s_cat
    assert "没有这个分类" in client.get("/?category=nope").get_data(as_text=True)


def _slug(app, cid):
    with app.app_context():
        return db.session.get(Category, cid).slug


def test_article_page_breadcrumb_and_admin_views_show_full_path(admin_client, client, app, make_article):
    ids = build(admin_client, app)
    make_article(title="深层文章", slug="deep", category_id=ids["physical"])
    page = client.get("/articles/deep").get_data(as_text=True)
    crumbs = re.search(r'class="article-category crumbs-inline">(.*?)</p>', page, re.S).group(1)
    assert [t for t in re.findall(r">([^<>]+)</a>", crumbs)] == ["MySQL", "备份恢复", "物理备份"]
    assert 'href="/?category=' in crumbs
    edit = admin_client.get("/admin/articles/1/edit").get_data(as_text=True)
    assert "MySQL / 备份恢复 / 物理备份" in edit
    assert "MySQL / 备份恢复 / 物理备份" in admin_client.get("/admin/articles").get_data(as_text=True)
    assert "MySQL / 备份恢复 / 物理备份" in admin_client.get("/admin/imports/new").get_data(as_text=True)
    preview = admin_client.get("/admin/articles/1/preview").get_data(as_text=True)
    crumbs = re.search(r'class="article-category crumbs-inline">(.*?)</p>', preview, re.S).group(1)
    assert re.findall(r">([^<>]+)</a>", crumbs) == ["MySQL", "备份恢复", "物理备份"]


def test_article_can_be_assigned_to_a_nested_category(admin_client, client, app):
    ids = build(admin_client, app)
    r = admin_client.post("/admin/articles/new", data={"csrf_token": admin_client.token, "title": "新文", "slug": "", "summary": "",
                                                        "category_id": str(ids["physical"]), "body_markdown": "正文", "version": "1"})
    assert r.status_code == 302
    with app.app_context():
        assert db.session.query(Article).one().category_id == ids["physical"]


# ---------------- 后台页面结构 ----------------
class _FormInRow(HTMLParser):
    """浏览器会丢弃直接放在 <tr> 里的 <form>（令牌脱离表单）。这里检查没有这种写法。"""

    def __init__(self):
        super().__init__()
        self.stack, self.bad = [], 0

    def handle_starttag(self, tag, attrs):
        if tag == "form" and self.stack and self.stack[-1] in ("tr", "tbody", "table"):
            self.bad += 1
        if tag in ("tr", "td", "th", "tbody", "table", "form"):
            self.stack.append(tag)

    def handle_endtag(self, tag):
        if tag in ("tr", "td", "th", "tbody", "table", "form") and tag in self.stack:
            while self.stack and self.stack.pop() != tag:
                pass


def test_admin_category_page_structure_and_csrf(admin_client, app):
    ids = build(admin_client, app)
    page = admin_client.get("/admin/categories").get_data(as_text=True)
    parser = _FormInRow()
    parser.feed(page)
    assert parser.bad == 0
    for cid in ids.values():
        assert f'id="cf{cid}"' in page and f'form="cf{cid}" type="hidden" name="csrf_token"' in page
    assert admin_client.post(f"/admin/categories/{ids['mysql']}/update", data={"name": "x", "parent_id": "0"}).status_code == 400
    assert admin_client.post("/admin/categories", data={"name": "x"}).status_code == 400
    # 下拉框不会提供自己和子孙作为上级
    block = re.search(rf'<select form="cf{ids["backup"]}".*?</select>', page, re.S).group(0)
    assert "MySQL / 备份恢复 / 物理备份" not in block and ">MySQL<" in block


def test_anonymous_cannot_touch_categories(client, admin_client, app):
    ids = build(admin_client, app)
    for path in ("/admin/categories", f"/admin/categories/{ids['mysql']}/update", f"/admin/categories/{ids['mysql']}/delete"):
        r = client.post(path, data={"name": "hack", "parent_id": "0"}) if "categories/" in path else client.get(path)
        assert r.status_code in (302, 400, 401)
    with app.app_context():
        assert db.session.get(Category, ids["mysql"]).name == "MySQL"


# ---------------- 异常数据与旧数据迁移 ----------------
def test_corrupted_cycle_does_not_hang_or_crash(client, admin_client, app):
    ids = build(admin_client, app)
    with app.app_context():
        db.session.execute(text("UPDATE categories SET parent_id=:c WHERE id=:p"), {"c": ids["physical"], "p": ids["mysql"]})
        db.session.commit()
    assert client.get("/").status_code == 200
    assert admin_client.get("/admin/categories").status_code == 200


def test_migration_0002_keeps_existing_data(app):
    """在真实 MySQL 上：降级到 0001 → 写入旧结构数据 → 升级到 0002，旧分类变一级分类，文章关系不变。"""
    from flask_migrate import downgrade, upgrade
    from pathlib import Path

    directory = str(Path(__file__).resolve().parents[1] / "migrations")
    with app.app_context():
        db.session.remove()
        downgrade(directory=directory, revision="0001")
        cols = {r[0] for r in db.session.execute(text("SHOW COLUMNS FROM categories"))}
        assert "parent_id" not in cols
        db.session.execute(text("INSERT INTO categories (id,name,slug,created_at) VALUES (1,'旧分类甲','a',NOW()),(2,'旧分类乙','b',NOW())"))
        db.session.execute(text("INSERT INTO articles (id,slug,title,summary,body_markdown,body_html,status,category_id,created_at,updated_at,version)"
                                " VALUES (1,'old','旧文章','','x','<p>x</p>','published',1,NOW(),NOW(),1)"))
        db.session.commit()
        upgrade(directory=directory)
        rows = db.session.execute(text("SELECT id,name,parent_id,sort_order FROM categories ORDER BY id")).all()
        assert [tuple(r) for r in rows] == [(1, "旧分类甲", None, 0), (2, "旧分类乙", None, 0)]
        assert db.session.execute(text("SELECT category_id FROM articles WHERE id=1")).scalar() == 1
        db.session.execute(text("INSERT INTO categories (name,slug,parent_id,created_at) VALUES ('旧分类甲',  'a2', NULL, NOW())"))  # 名称不再全局唯一
        db.session.commit()
        assert db.session.execute(text("SELECT COUNT(*) FROM categories WHERE name='旧分类甲'")).scalar() == 2
        db.session.remove()
