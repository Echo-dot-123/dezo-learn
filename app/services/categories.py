"""多级分类：建树、路径、子孙、计数，以及创建 / 重命名 / 移动 / 删除的校验。

分类总量很小（个人站点），每次一次性读出全部分类在内存中建树，避免逐级懒加载查询，也便于防环。
"""
from __future__ import annotations

from dataclasses import dataclass, field

from sqlalchemy import func, select

from app.extensions import db
from app.models import Article, Category
from app.models.content import STATUS_PUBLISHED
from app.utils import is_valid_slug, slugify

MAX_DEPTH = 8  # 最多 8 级，超出没有实际意义，也能挡住异常数据
NAME_MAX = 60


class CategoryError(Exception):
    """可直接展示给管理员的业务错误。"""


@dataclass
class Node:
    id: int
    name: str
    slug: str
    parent_id: int | None
    sort_order: int
    depth: int = 0
    path: str = ""
    children: list["Node"] = field(default_factory=list)
    total: int = 0  # 含子孙分类的已发布文章数

    @property
    def ancestors(self) -> list["Node"]:
        return self._ancestors  # type: ignore[attr-defined]


def load_tree() -> tuple[list[Node], dict[int, Node]]:
    """返回（根节点列表, id→节点 映射）。同级按 sort_order、名称排序；已防环（异常数据中的环会被丢弃）。"""
    rows = db.session.scalars(select(Category)).all()
    nodes = {r.id: Node(r.id, r.name, r.slug, r.parent_id, r.sort_order) for r in rows}
    roots: list[Node] = []
    for node in nodes.values():
        parent = nodes.get(node.parent_id) if node.parent_id else None
        (parent.children if parent else roots).append(node)
    key = lambda n: (n.sort_order, n.name, n.id)  # noqa: E731
    roots.sort(key=key)

    reached: set[int] = set()

    def walk(node: Node, depth: int, trail: list[Node]):
        if node.id in reached:  # 环
            return
        reached.add(node.id)
        node.depth = depth
        node._ancestors = trail + [node]  # type: ignore[attr-defined]
        node.path = " / ".join(n.name for n in node._ancestors)  # type: ignore[attr-defined]
        node.children.sort(key=key)
        for child in node.children:
            walk(child, depth + 1, node._ancestors)  # type: ignore[attr-defined]

    for root in roots:
        walk(root, 0, [])
    counts = dict(
        db.session.execute(
            select(Article.category_id, func.count(Article.id))
            .where(Article.status == STATUS_PUBLISHED, Article.category_id.is_not(None))
            .group_by(Article.category_id)
        ).all()
    )

    def total(node: Node) -> int:
        node.total = counts.get(node.id, 0) + sum(total(c) for c in node.children if c.id in reached)
        return node.total

    for root in roots:
        total(root)
    reachable = {i: n for i, n in nodes.items() if i in reached}
    return roots, reachable


def flatten(roots: list[Node]) -> list[Node]:
    """深度优先的扁平列表（用于下拉框与后台树形表格）。"""
    out: list[Node] = []

    def walk(node: Node):
        out.append(node)
        for child in node.children:
            walk(child)

    for root in roots:
        walk(root)
    return out


def choices(exclude_subtree_of: int | None = None, include_uncategorized: bool = False) -> list[tuple[int, str]]:
    """下拉框选项 [(id, 带缩进的路径)]。exclude_subtree_of：不能选自己和自己的子孙作为父分类。"""
    roots, nodes = load_tree()
    banned = set(subtree_ids(exclude_subtree_of, nodes)) if exclude_subtree_of else set()
    items = [(n.id, n.path) for n in flatten(roots) if n.id not in banned]
    return ([(0, "未分类")] if include_uncategorized else []) + items


def node_for(category_id: int | None) -> Node | None:
    """某个分类对应的节点（含祖先路径），没有分类返回 None。"""
    if not category_id:
        return None
    return load_tree()[1].get(category_id)


def subtree_ids(category_id: int | None, nodes: dict[int, Node] | None = None) -> list[int]:
    """分类自身及全部子孙分类的 id。"""
    if category_id is None:
        return []
    if nodes is None:
        _, nodes = load_tree()
    start = nodes.get(category_id)
    if start is None:
        return []
    out: list[int] = []
    stack = [start]
    while stack:
        node = stack.pop()
        out.append(node.id)
        stack.extend(node.children)
    return out


# ---------------- 写操作校验 ----------------
def _clean_name(name: str) -> str:
    name = (name or "").strip()
    if not name:
        raise CategoryError("分类名称不能为空。")
    if len(name) > NAME_MAX:
        raise CategoryError(f"分类名称不能超过 {NAME_MAX} 个字符。")
    return name


def _check_parent(parent_id: int | None, nodes: dict[int, Node]) -> Node | None:
    if not parent_id:
        return None
    parent = nodes.get(parent_id)
    if parent is None:
        raise CategoryError("所选的上级分类不存在。")
    if parent.depth + 1 >= MAX_DEPTH:
        raise CategoryError(f"分类最多支持 {MAX_DEPTH} 级，不能再往下添加。")
    return parent


def _sibling_taken(name: str, parent_id: int | None, exclude_id: int | None = None) -> bool:
    query = select(Category.id).where(func.lower(Category.name) == name.lower())
    query = query.where(Category.parent_id.is_(None) if parent_id is None else Category.parent_id == parent_id)
    if exclude_id:
        query = query.where(Category.id != exclude_id)
    return db.session.scalar(query.limit(1)) is not None


def _unique_slug(base: str, exclude_id: int | None = None) -> str:
    candidate, n = slugify(base, "c"), 1
    root = candidate
    while True:
        found = db.session.scalar(select(Category.id).where(Category.slug == candidate))
        if found is None or found == exclude_id:
            return candidate
        n += 1
        candidate = f"{root}-{n}"[:80]


def create(name: str, parent_id: int | None, slug: str | None = None, sort_order: int = 0) -> Category:
    name = _clean_name(name)
    _, nodes = load_tree()
    parent = _check_parent(parent_id, nodes)
    pid = parent.id if parent else None
    if _sibling_taken(name, pid):
        raise CategoryError("同一上级分类下已有同名分类。")
    slug = (slug or "").strip().lower()
    if slug:
        if not is_valid_slug(slug) or len(slug) > 80:
            raise CategoryError("地址标识只能包含小写字母、数字和连字符。")
        if db.session.scalar(select(Category.id).where(Category.slug == slug)):
            raise CategoryError("该地址标识已被使用。")
    else:
        slug = _unique_slug(name)
    category = Category(name=name, slug=slug, parent_id=pid, sort_order=sort_order)
    db.session.add(category)
    db.session.flush()
    return category


def update(category: Category, name: str, parent_id: int | None, sort_order: int) -> None:
    """重命名 / 移动 / 调整排序。不能把分类移到自己或自己的子孙之下，也不能超过最大层数。"""
    name = _clean_name(name)
    _, nodes = load_tree()
    me = nodes.get(category.id)
    new_parent = _check_parent(parent_id, nodes)
    new_pid = new_parent.id if new_parent else None
    if new_pid is not None and me is not None and new_pid in subtree_ids(category.id, nodes):
        raise CategoryError("不能把分类移动到它自己或它的下级分类之下。")
    if new_parent is not None and me is not None:
        height = _height(me)
        if new_parent.depth + 1 + height >= MAX_DEPTH:
            raise CategoryError(f"移动后层级会超过 {MAX_DEPTH} 级。")
    if _sibling_taken(name, new_pid, exclude_id=category.id):
        raise CategoryError("目标上级分类下已有同名分类。")
    category.name, category.parent_id, category.sort_order = name, new_pid, sort_order


def _height(node: Node) -> int:
    return 0 if not node.children else 1 + max(_height(c) for c in node.children)


def delete(category: Category) -> None:
    children = db.session.scalar(select(func.count(Category.id)).where(Category.parent_id == category.id))
    if children:
        raise CategoryError(f"该分类下还有 {children} 个下级分类，请先移动或删除它们。")
    articles = db.session.scalar(select(func.count(Article.id)).where(Article.category_id == category.id))
    if articles:
        raise CategoryError(f"该分类下还有 {articles} 篇文章，请先把它们移到其他分类后再删除。")
    db.session.delete(category)
