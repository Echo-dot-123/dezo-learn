from flask import Blueprint, jsonify, redirect, request, url_for
from flask_login import current_user

bp = Blueprint("admin", __name__, url_prefix="/admin")


@bp.before_request
def require_admin():
    """服务端强制鉴权：整个后台蓝图（登录页在 auth 蓝图中）默认需要管理员会话。"""
    if current_user.is_authenticated:
        return None
    wants_json = request.headers.get("X-Requested-With") == "fetch" or request.accept_mimetypes.best == "application/json"
    if wants_json:
        return jsonify({"ok": False, "error": "登录已失效，请重新登录。"}), 401
    if request.method == "GET":
        return redirect(url_for("auth.login", next=request.full_path.rstrip("?")))
    return redirect(url_for("auth.login"))


from app.admin import routes  # noqa: E402,F401
from app.admin import imports  # noqa: E402,F401
