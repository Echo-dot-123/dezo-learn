"""首页“书架”和分类页“知识地图”需要的版面数据。

页面有严格的内容安全策略（不允许 style 属性），所以这里只算出“档位/颜色编号/坐标”这类数字，
书脊高度和颜色由样式表里的 class（hs-N / sp-N）决定，地图的坐标则写在 SVG 的属性里。
"""
from __future__ import annotations

from dataclasses import dataclass, field

from app.services.categories import Node

# ---------- 文字宽度（以一个汉字为 1） ----------


def text_units(text: str) -> float:
    """粗略的显示宽度：汉字等宽字符算 1，英文字母/数字算 0.55，空格算 0.35。"""
    total = 0.0
    for ch in text:
        if ch == " ":
            total += 0.35
        elif ch.isascii():
            total += 0.55
        else:
            total += 1.0
    return total


def truncate(text: str, max_units: float) -> str:
    """超过 max_units 就截断并加省略号。"""
    if text_units(text) <= max_units:
        return text
    out, used = "", 0.0
    for ch in text:
        w = text_units(ch)
        if used + w > max_units - 1:  # 给省略号留 1 个汉字的位置
            break
        out += ch
        used += w
    return out.rstrip() + "…"


def _script(ch: str) -> int:
    """0 = 空格，1 = 英文数字，2 = 其他（汉字等）。用来找“不会把一个词拆开”的断行点。"""
    if ch == " ":
        return 0
    return 1 if ch.isascii() else 2


def split_lines(name: str, max_units: float = 6.2) -> list[str]:
    """把圆圈里的名称拆成一行或两行；优先在空格或中英文交界处断开，每行超长则截断。"""
    if text_units(name) <= max_units:
        return [name]
    candidates: list[int] = []
    for i in range(1, len(name)):
        if name[i - 1] == " " or name[i] == " " or _script(name[i - 1]) != _script(name[i]):
            candidates.append(i)
    if not candidates:
        candidates = list(range(1, len(name)))

    def cost(i: int) -> float:
        return max(text_units(name[:i].strip()), text_units(name[i:].strip()))

    best = min(candidates, key=cost)
    return [truncate(name[:best].strip(), max_units), truncate(name[best:].strip(), max_units)]


# ---------- 书架 ----------

# 书脊高度共 16 档：120px + 档位 × 12px（样式表里 hs-0 … hs-15）
HEIGHT_STEPS = 16
SPINE_COLORS = 5  # sp-1 … sp-5 循环，sp-all 给“全部”


@dataclass
class Spine:
    name: str  # 完整名称（用于无障碍标签和悬停提示）
    label: str  # 书脊上显示的名称（过长会截断）
    slug: str | None  # None 表示“全部”
    count: int
    height_class: str
    color_class: str


def spine_height_step(name: str) -> int:
    units = min(text_units(name), 11.0)
    height = 112 + 15 * units
    return max(0, min(HEIGHT_STEPS - 1, round((height - 120) / 12)))


def build_shelf(roots: list[Node], total_published: int) -> list[Spine]:
    """第一本永远是“全部”，后面是一级分类（按分类树顺序），颜色循环使用。"""
    spines = [Spine("全部", "全部", None, total_published, "hs-12", "sp-all")]  # 264px，比多数分类高一点
    for i, root in enumerate(roots):
        spines.append(
            Spine(
                name=root.name,
                label=truncate(root.name, 12.0),
                slug=root.slug,
                count=root.total,
                height_class="hs-%d" % spine_height_step(root.name),
                color_class="sp-%d" % (i % SPINE_COLORS + 1),
            )
        )
    return spines


# ---------- 分类地图（左边当前分类，右边子分类，一行一个） ----------

MAP_WIDTH = 536
ROW = 48
MAX_CHILDREN = 6
HERE_R = 56
HERE_X = 104
CHILD_X = 300


@dataclass
class MapChild:
    name: str
    label: str
    slug: str
    count: int
    count_text: str
    x: int
    y: int
    r: int
    text_x: int
    text_y: int


@dataclass
class MapMore:
    hidden: int
    x: int
    y: int
    width: int = 112
    height: int = 32

    @property
    def text_x(self) -> int:
        return self.x + self.width // 2

    @property
    def text_y(self) -> int:
        return self.y + 22


@dataclass
class MapUp:
    label: str
    name: str | None  # None 表示回到“全部分类”
    slug: str | None
    x: int
    y: int
    width: int = 116
    height: int = 38

    @property
    def text_x(self) -> int:
        return self.x + self.width // 2

    @property
    def text_y(self) -> int:
        return self.y + 25


@dataclass
class CategoryMap:
    width: int
    height: int
    here_x: int
    here_y: int
    here_r: int
    here_lines: list[str]
    children: list[MapChild] = field(default_factory=list)
    more: MapMore | None = None
    up: MapUp | None = None

    @property
    def here_text_ys(self) -> list[int]:
        if len(self.here_lines) == 1:
            return [self.here_y + 6]
        return [self.here_y - 3, self.here_y + 19]


def build_map(node: Node) -> CategoryMap | None:
    """当前分类没有下级分类时返回 None（页面不画地图）。"""
    if not node.children:
        return None
    shown = node.children[:MAX_CHILDREN]
    hidden = len(node.children) - len(shown)
    rows = len(shown) + (1 if hidden else 0)
    height = max(rows * ROW + 24, 200)

    top = (height - 164) // 2  # 左列：圆 112 + 间隔 14 + “上一级”38
    here_y = top + HERE_R
    parent = node.ancestors[-2] if len(node.ancestors) >= 2 else None
    up = MapUp(
        label=truncate(parent.name, 6.0) if parent else "全部分类",
        name=parent.name if parent else None,
        slug=parent.slug if parent else None,
        x=HERE_X - 58,
        y=top + 126,
    )

    first_y = (height - rows * ROW) // 2 + ROW // 2
    children: list[MapChild] = []
    for i, child in enumerate(shown):
        r = round(14 + min(child.total, 12) * 1.4)
        y = first_y + i * ROW
        children.append(
            MapChild(
                name=child.name,
                label=truncate(child.name, 12.0),
                slug=child.slug,
                count=child.total,
                count_text="99+" if child.total > 99 else str(child.total),
                x=CHILD_X,
                y=y,
                r=r,
                text_x=CHILD_X + r + 10,
                text_y=y + 5,
            )
        )
    more = MapMore(hidden=hidden, x=CHILD_X - 12, y=first_y + len(shown) * ROW - 16) if hidden else None
    return CategoryMap(
        width=MAP_WIDTH,
        height=height,
        here_x=HERE_X,
        here_y=here_y,
        here_r=HERE_R,
        here_lines=split_lines(node.name),
        children=children,
        more=more,
        up=up,
    )
