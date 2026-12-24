"""WSGI 入口：flask --app wsgi:app ...  /  gunicorn wsgi:app  /  waitress-serve wsgi:app"""
import sys

from app import create_app
from app.config import ConfigError

try:
    app = create_app()
except ConfigError as exc:
    # 给出清晰的配置错误，而不是一长串堆栈。
    sys.stderr.write(f"\n[study-dezo 配置错误]\n{exc}\n\n")
    raise SystemExit(2)

if __name__ == "__main__":  # pragma: no cover
    app.run()
