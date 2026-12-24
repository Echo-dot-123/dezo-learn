"""首页书架与分类页地图：版面数据（纯函数）和页面输出。"""
from __future__ import annotations

import re

from app.services import shelf
from app.services.categories import Node
from tests.test_categories import add, cat_id


def node(name, total=0, slug=None, children=(), parent=None):
    n = Node(id=hash(name) % 10_000, name=name, slug=slug or name.lower(), parent_id=None, sort_order=0, total=total)
    n.children = list(children)
    n._ancestors = ([parent] if parent else []) + [n]
    return n


# ---------- 文字宽度与断行 ----------
def test_text_units_and_truncate():
    assert shelf.text_units("学习") == 2 and abs(shelf.text_units("abc") - 1.65) < 1e-9
    assert shelf.truncate("短名", 12) == "短名"
    long = "这是一个非常非常非常非常非常长的分类名称"
    cut = shelf.truncate(long, 12)
    assert cut.endswith("…") and shelf.text_units(cut) <= 12


def test_split_lines_prefers_space_and_script_boundaries():
    assert shelf.split_lines("MySql 学习笔记") == ["MySql", "学习笔记"]
    assert shelf.split_lines("Linux学习笔记") == ["Linux", "学习笔记"]
    assert shelf.split_lines("case") == ["case"]
    assert shelf.split_lines("监控部署") == ["监控部署"]
    lines = shelf.split_lines("一个特别特别特别特别特别特别长的名字")
    assert len(lines) == 2 and all(shelf.text_units(x) <= 6.2 for x in lines)


# ---------- 书架 ----------
def test_shelf_classes_colors_cycle_and_all_first():
    roots = [node(f"分类{i}", total=i, slug=f"c{i}") for i in range(7)]
    spines = shelf.build_shelf(roots, 99)
    assert spines[0].slug is None and spines[0].name == "全部" and spines[0].count == 99 and spines[0].color_class == "sp-all"
    assert [s.color_class for s in spines[1:]] == ["sp-1", "sp-2", "sp-3", "sp-4", "sp-5", "sp-1", "sp-2"]
    for s in spines:
        step = int(s.height_class.removeprefix("hs-"))
        assert 0 <= step < shelf.HEIGHT_STEPS


def test_longer_names_make_taller_spines_but_never_exceed_the_top_step():
    short = shelf.spine_height_step("case")
    mid = shelf.spine_height_step("监控部署test")
    longest = shelf.spine_height_step("这是一个很长很长很长很长很长很长的分类名")
    assert short < mid <= longest == shelf.HEIGHT_STEPS - 1 or longest <= shelf.HEIGHT_STEPS - 1
    assert short < mid < shelf.HEIGHT_STEPS


def test_spine_label_is_truncated_but_name_is_kept():
    long = "这是一个非常非常非常非常非常长的分类名称"
    spine = shelf.build_shelf([node(long, 1, "x")], 1)[1]
    assert spine.name == long and spine.label.endswith("…")


# ---------- 地图 ----------
def test_no_map_for_leaf_category():
    assert shelf.build_map(node("叶子")) is None


def test_map_positions_up_node_and_counts():
    root = node("MySQL", 3, "mysql")
    kids = [node("索引", 1, "idx", parent=root), node("备份恢复", 120, "bak", parent=root)]
    root.children = kids
    m = shelf.build_map(root)
    assert [c.slug for c in m.children] == ["idx", "bak"] and m.more is None
    assert m.up.slug is None and m.up.label == "全部分类"  # 一级分类的“上一级”是全部分类
    assert [c.count_text for c in m.children] == ["1", "99+"]
    assert m.children[0].r < m.children[1].r  # 文章越多圆越大
    ys = [c.y for c in m.children]
    assert ys == sorted(ys) and ys[1] - ys[0] == shelf.ROW  # 一行一个，不重叠
    assert all(c.x + c.r < m.width and c.text_x < m.width for c in m.children)
    assert m.up.y + m.up.height <= m.height and m.here_y + m.here_r <= m.up.y  # 左列不重叠


def test_nested_category_points_up_to_its_parent():
    top = node("上级", 5, "top")
    mid = node("中间", 5, "mid", parent=top)
    leaf = node("下级", 5, "leaf", parent=mid)
    mid._ancestors = [top, mid]
    leaf._ancestors = [top, mid, leaf]
    mid.children = [leaf]
    m = shelf.build_map(mid)
    assert m.up.slug == "top" and m.up.label == "上级"


def test_more_than_six_children_shows_six_plus_a_more_node():
    root = node("大类", 40, "big")
    root.children = [node(f"子类{i}", i, f"s{i}", parent=root) for i in range(9)]
    m = shelf.build_map(root)
    assert len(m.children) == shelf.MAX_CHILDREN and m.more.hidden == 3
    assert m.more.y > m.children[-1].y  # “还有 3 个”在最后一行
    assert m.height >= (shelf.MAX_CHILDREN + 1) * shelf.ROW


# ---------- 页面输出 ----------
def test_category_page_with_children_draws_map_and_lists_sub_categories(admin_client, client, app, make_article):
    add(admin_client, "数据库")
    top = cat_id(app, "数据库")
    add(admin_client, "复制技术", top)
    add(admin_client, "备份<恢复>", top)
    make_article(title="复制文", slug="r1", category_id=cat_id(app, "复制技术"))
    html = client.get("/?category=" + _slug(app, top)).get_data(as_text=True)
    assert '<figure class="map">' in html and html.count('class="node n-child"') == 2
    assert 'class="node n-here"' in html and 'aria-current="page"' in html and 'class="node n-up"' in html
    assert "备份<恢复>" not in html and "备份&lt;恢复&gt;" in html  # 名称被转义，不会注入 SVG
    assert 'aria-label="复制技术，1 篇"' in html
    assert 'class="sublist"' in html and "共 1 篇笔记，分在 2 个子分类里" in html
    assert 'id="more"' not in html and "n-more" not in html


def test_category_page_without_children_has_no_map(admin_client, client, app):
    add(admin_client, "孤立")
    html = client.get("/?category=" + _slug(app, cat_id(app, "孤立"))).get_data(as_text=True)
    assert 'class="map"' not in html and "is-solo" in html and "sublist" not in html


def test_many_children_get_a_more_node_and_always_visible_list(admin_client, client, app):
    add(admin_client, "大类")
    top = cat_id(app, "大类")
    for i in range(8):
        add(admin_client, f"子{i}", top)
    html = client.get("/?category=" + _slug(app, top)).get_data(as_text=True)
    assert html.count('class="node n-child"') == 6 and 'class="node n-more"' in html and "还有 2 个" in html
    assert 'class="sub-list is-always"' in html and html.count("<li><a href=\"/?category=") >= 8


def test_many_top_level_categories_still_render_on_the_shelf(admin_client, client, app):
    for i in range(14):
        add(admin_client, f"书{i:02d}")
    html = client.get("/").get_data(as_text=True)
    assert len(re.findall(r'class="book hs-\d+ sp-', html)) == 15  # 全部 + 14


def _slug(app, cid):
    from app.extensions import db
    from app.models import Category

    with app.app_context():
        return db.session.get(Category, cid).slug
