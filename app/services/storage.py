"""私有文件存储。

所有文件放在 STORAGE_ROOT 下，该目录位于 app/static 之外，不被 Web 服务器直接映射。
磁盘文件名为随机 storage_key，用户提供的文件名只作为显示用途保存在数据库中。
"""
from __future__ import annotations

import hashlib
import os
import re
import secrets
import shutil
from dataclasses import dataclass
from pathlib import Path
from typing import BinaryIO

KEY_PATTERN = re.compile(r"^[0-9a-f]{32}$")
CHUNK = 64 * 1024


class FileTooLarge(Exception):
    def __init__(self, limit: int):
        super().__init__(f"超过大小上限 {limit} 字节")
        self.limit = limit


@dataclass
class SavedBlob:
    storage_key: str
    size: int
    sha256: str


class Storage:
    def __init__(self, root: Path):
        self.root = Path(root)
        self.files_dir = self.root / "files"
        self.tmp_dir = self.root / "tmp"
        self.work_dir = self.root / "work"

    def ensure_dirs(self) -> None:
        for directory in (self.files_dir, self.tmp_dir, self.work_dir):
            directory.mkdir(parents=True, exist_ok=True)
            try:
                os.chmod(directory, 0o700)
            except OSError:  # Windows 等平台可能不支持
                pass

    # ---- 路径 ----
    def path_for(self, storage_key: str) -> Path:
        if not KEY_PATTERN.match(storage_key or ""):
            raise ValueError("非法的 storage_key")
        return self.files_dir / storage_key[:2] / storage_key

    def new_tmp_path(self) -> Path:
        self.tmp_dir.mkdir(parents=True, exist_ok=True)
        return self.tmp_dir / f"{secrets.token_hex(16)}.part"

    def new_work_dir(self) -> Path:
        self.work_dir.mkdir(parents=True, exist_ok=True)
        path = self.work_dir / secrets.token_hex(12)
        path.mkdir()
        return path

    # ---- 写入 ----
    def save_stream_to_tmp(self, stream: BinaryIO, max_bytes: int) -> tuple[Path, int, str]:
        """限制大小地把流写入临时文件，返回（路径, 大小, sha256）。超限抛 FileTooLarge。"""
        tmp = self.new_tmp_path()
        digest = hashlib.sha256()
        size = 0
        try:
            with open(tmp, "wb") as handle:
                while True:
                    chunk = stream.read(CHUNK)
                    if not chunk:
                        break
                    size += len(chunk)
                    if size > max_bytes:
                        raise FileTooLarge(max_bytes)
                    digest.update(chunk)
                    handle.write(chunk)
        except BaseException:
            tmp.unlink(missing_ok=True)
            raise
        return tmp, size, digest.hexdigest()

    def adopt(self, tmp_path: Path) -> str:
        """把临时文件（同一文件系统内）移入正式存储，返回新的随机 storage_key。"""
        key = secrets.token_hex(16)
        target = self.path_for(key)
        target.parent.mkdir(parents=True, exist_ok=True)
        os.replace(tmp_path, target)
        return key

    def save_bytes(self, data: bytes) -> SavedBlob:
        tmp = self.new_tmp_path()
        tmp.write_bytes(data)
        key = self.adopt(tmp)
        return SavedBlob(key, len(data), hashlib.sha256(data).hexdigest())

    def adopt_with_copy(self, source: Path) -> str:
        """来源可能在 work 目录，用复制+删除确保跨目录安全。"""
        tmp = self.new_tmp_path()
        shutil.copyfile(source, tmp)
        return self.adopt(tmp)

    # ---- 删除 ----
    def delete(self, storage_key: str) -> bool:
        try:
            path = self.path_for(storage_key)
        except ValueError:
            return False
        try:
            path.unlink()
            return True
        except FileNotFoundError:
            return False

    def delete_many(self, keys: list[str]) -> list[str]:
        """尽力删除，返回失败的 key，调用方记录日志。"""
        failed = []
        for key in keys:
            try:
                self.delete(key)
            except OSError:
                failed.append(key)
        return failed

    def remove_tree(self, path: Path) -> None:
        shutil.rmtree(path, ignore_errors=True)
