"""转换子进程入口：python -m app.services.importers.child <spec.json>

由 worker 以独立进程启动并施加超时。本进程不连接数据库，也拿不到应用密钥
（父进程只传递最小环境变量）。结果写入 spec 指定的 out_dir/result.json。
"""
from __future__ import annotations

import json
import sys
import traceback
from dataclasses import asdict
from pathlib import Path


def _apply_resource_limits(memory_mb: int, cpu_seconds: int) -> None:
    try:
        import resource
    except ImportError:  # Windows 没有 resource 模块
        return
    try:
        if memory_mb > 0:
            limit = memory_mb * 1024 * 1024
            resource.setrlimit(resource.RLIMIT_AS, (limit, limit))
        if cpu_seconds > 0:
            resource.setrlimit(resource.RLIMIT_CPU, (cpu_seconds, cpu_seconds + 5))
        resource.setrlimit(resource.RLIMIT_CORE, (0, 0))
    except (ValueError, OSError):
        pass


def run(spec: dict) -> dict:
    from app.services.importers.common import ImportFailure, Limits

    out_dir = Path(spec["out_dir"])
    limits = Limits.from_dict(spec["limits"])
    source = Path(spec["source_path"])
    fmt = spec["format"]
    display_name = spec.get("display_name", "")
    try:
        if fmt == "md":
            from app.services.importers.markdown_import import convert_markdown

            result = convert_markdown(source, spec.get("attachments", []), limits, out_dir, display_name)
        elif fmt == "docx":
            from app.services.importers.docx_import import convert_docx

            result = convert_docx(source, limits, out_dir, display_name)
        elif fmt == "pdf":
            from app.services.importers.pdf_import import convert_pdf

            result = convert_pdf(source, limits, out_dir, display_name)
        else:
            raise ImportFailure("unsupported_format", "不支持的文件格式。")
    except ImportFailure as exc:
        return {"ok": False, "code": exc.code, "message": exc.message}
    except MemoryError:
        return {"ok": False, "code": "resource_limit", "message": "文档过于复杂，转换时内存不足。"}
    payload = asdict(result)
    return {"ok": True, **payload}


def main(argv: list[str]) -> int:
    spec_path = Path(argv[1])
    spec = json.loads(spec_path.read_text(encoding="utf-8"))
    _apply_resource_limits(int(spec.get("memory_mb", 0)), int(spec.get("cpu_seconds", 0)))
    out_dir = Path(spec["out_dir"])
    try:
        outcome = run(spec)
    except BaseException:  # noqa: BLE001 - 任何异常都要写出结构化失败结果
        # 堆栈只写 stderr（由 worker 截断后记录），不写入给用户看的消息。
        traceback.print_exc(file=sys.stderr)
        outcome = {"ok": False, "code": "convert_error", "message": "转换失败：文件内容无法被正确解析。"}
    (out_dir / "result.json").write_text(json.dumps(outcome, ensure_ascii=False), encoding="utf-8")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
