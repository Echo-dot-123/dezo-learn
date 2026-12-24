from __future__ import annotations

from flask_wtf import FlaskForm
from wtforms import HiddenField, IntegerField, SelectField, StringField, TextAreaField
from wtforms.validators import DataRequired, Length, Optional


class ArticleForm(FlaskForm):
    title = StringField("标题", validators=[DataRequired(message="请输入标题"), Length(max=200)])
    slug = StringField("地址标识", validators=[Optional(), Length(max=120)])
    summary = TextAreaField("摘要", validators=[Optional(), Length(max=500)])
    category_id = SelectField("分类", coerce=int, default=0)
    tags = StringField("标签", validators=[Optional(), Length(max=600)])
    body_markdown = TextAreaField("正文（Markdown）")
    version = IntegerField("版本", validators=[Optional()], default=1)


class CategoryForm(FlaskForm):
    name = StringField("分类名称", validators=[DataRequired(message="请输入分类名称"), Length(max=60)])
    slug = StringField("地址标识", validators=[Optional(), Length(max=80)])


class LinkForm(FlaskForm):
    title = StringField("名称", validators=[DataRequired(message="请输入名称"), Length(max=60)])
    url = StringField("网址", validators=[DataRequired(message="请输入网址"), Length(max=500)])
    sort_order = IntegerField("排序", validators=[Optional()], default=0)


class EmptyForm(FlaskForm):
    """仅用于携带 CSRF 令牌的 POST 操作。"""

    confirm = HiddenField()
