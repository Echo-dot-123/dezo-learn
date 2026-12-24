from __future__ import annotations

from flask import flash, redirect, render_template, request, session, url_for
from flask_login import current_user, login_user, logout_user
from flask_wtf import FlaskForm
from sqlalchemy import select
from werkzeug.security import check_password_hash, generate_password_hash
from wtforms import PasswordField, StringField
from wtforms.validators import DataRequired, Length

from app.auth import bp
from app.auth.throttle import record_attempt, retry_after_seconds
from app.extensions import db
from app.models import AdminUser
from app.utils import is_safe_next_url

# 用户不存在时也做一次等价的哈希校验，避免通过响应时间枚举用户名。
_DUMMY_HASH = generate_password_hash("study-dezo-dummy-password")


class LoginForm(FlaskForm):
    username = StringField("用户名", validators=[DataRequired(message="请输入用户名"), Length(max=80)])
    password = PasswordField("密码", validators=[DataRequired(message="请输入密码"), Length(max=256)])


@bp.route("/login", methods=["GET", "POST"])
def login():
    next_url = request.values.get("next")
    if current_user.is_authenticated:
        return redirect(next_url if is_safe_next_url(next_url) else url_for("admin.dashboard"))

    form = LoginForm()
    if form.validate_on_submit():
        ip = request.remote_addr or "unknown"
        username = form.username.data.strip()
        wait = retry_after_seconds(ip, username)
        if wait:
            minutes = max(1, (wait + 59) // 60)
            form.password.errors.append(f"登录尝试次数过多，请约 {minutes} 分钟后再试。")
            return render_template("auth/login.html", form=form, next_url=next_url), 429

        user = db.session.scalar(select(AdminUser).where(AdminUser.username == username))
        password_hash = user.password_hash if user else _DUMMY_HASH
        valid = check_password_hash(password_hash, form.password.data) and user is not None and user.is_active
        record_attempt(ip, username, bool(valid))
        if valid:
            session.clear()
            session.permanent = True
            login_user(user)
            flash("登录成功。", "success")
            return redirect(next_url if is_safe_next_url(next_url) else url_for("admin.dashboard"))
        form.password.errors.append("用户名或密码不正确。")
        return render_template("auth/login.html", form=form, next_url=next_url), 401

    return render_template("auth/login.html", form=form, next_url=next_url)


@bp.route("/logout", methods=["POST"])
def logout():
    logout_user()
    session.clear()
    flash("已退出登录。", "success")
    return redirect(url_for("public.index"))
