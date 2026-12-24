"""错误页面与 JSON 错误响应。"""
from __future__ import annotations

from flask import jsonify, render_template, request
from flask_wtf.csrf import CSRFError
from werkzeug.exceptions import HTTPException

MESSAGES = {
    400: ("请求无效", "请求无法处理，请返回上一页检查后重试。"),
    401: ("需要登录", "请先登录管理后台。"),
    403: ("无权访问", "你没有访问此页面的权限。"),
    404: ("页面不存在", "你访问的页面不存在，可能已被移除或尚未发布。"),
    405: ("请求方式不被允许", "此地址不支持当前的请求方式。"),
    413: ("文件过大", "上传内容超过了允许的大小，请压缩或拆分后重试。"),
    429: ("请求过于频繁", "操作过于频繁，请稍后再试。"),
    500: ("服务器出错", "页面暂时无法显示，错误已记录。请稍后重试。"),
}


def _wants_json() -> bool:
    if request.path.startswith("/admin/") and (
        request.headers.get("X-Requested-With") == "fetch"
        or request.accept_mimetypes.best == "application/json"
    ):
        return True
    return False


def _respond(code: int, message: str | None = None):
    title, default_message = MESSAGES.get(code, ("出错了", "请求未能完成。"))
    message = message or default_message
    if _wants_json():
        return jsonify({"ok": False, "error": message}), code
    return render_template("errors/error.html", code=code, title=title, message=message), code


def register(app) -> None:
    @app.errorhandler(CSRFError)
    def handle_csrf(error):
        return _respond(400, "页面已过期或请求来源无效，请刷新页面后重试。")

    @app.errorhandler(HTTPException)
    def handle_http(error):
        return _respond(error.code or 500)

    @app.errorhandler(Exception)
    def handle_unexpected(error):
        app.logger.exception("未处理的异常 path=%s", request.path)
        return _respond(500)
