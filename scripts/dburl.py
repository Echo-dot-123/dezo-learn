"""把 DATABASE_URL 解析成 shell 变量，供备份/恢复脚本使用。

密码只通过环境变量 MYSQL_PWD 传给 mysql 客户端，不出现在命令行参数里（避免 ps 泄露）。
用法：eval "$(python scripts/dburl.py "$DATABASE_URL")"
"""
import shlex
import sys

from sqlalchemy.engine import make_url


def main() -> int:
    if len(sys.argv) != 2 or not sys.argv[1]:
        sys.stderr.write("用法: dburl.py <DATABASE_URL>\n")
        return 2
    url = make_url(sys.argv[1])
    values = {
        "DB_HOST": url.host or "127.0.0.1",
        "DB_PORT": str(url.port or 3306),
        "DB_USER": url.username or "",
        "DB_NAME": url.database or "",
        "MYSQL_PWD": url.password or "",
    }
    for key, value in values.items():
        print(f"export {key}={shlex.quote(value)}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
