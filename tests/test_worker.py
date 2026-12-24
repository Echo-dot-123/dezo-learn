"""worker 健壮性：超时、崩溃、失败重试、重启恢复、领取互斥、结果不可信（需求 §5.1、实施文档 §6.5-6.10）。"""
import sys
import time
from datetime import timedelta

import pytest

from app.extensions import db
from app.models import Article, ImportJob, StoredFile
from app.services.importers import runner
from app.utils import utcnow
from tests import factories as f
from tests.helpers import image_ids, job_and_article, run_worker, upload


def queue_markdown(admin_client, body="# 标题\n\n正文内容\n"):
    r = upload(admin_client, "doc.md", body.encode())
    assert r.status_code == 302


def fake_child(monkeypatch, code: str):
    monkeypatch.setattr(runner, "child_command", lambda spec_path: [sys.executable, "-c", code])


def test_timeout_kills_child_and_marks_failed(app, admin_client, monkeypatch):
    app.config["IMPORT_TIMEOUT_SECONDS"] = 2
    fake_child(monkeypatch, "import time; time.sleep(60)")
    queue_markdown(admin_client)
    started = time.monotonic()
    run_worker(app)
    assert time.monotonic() - started < 15  # 被强制终止，而不是等到 60 秒
    info = job_and_article(app)
    assert info["status"] == "failed" and info["code"] == "timeout" and "2 秒" in info["message"]
    assert (app.extensions["storage"].work_dir).exists() and list(app.extensions["storage"].work_dir.iterdir()) == []  # 临时目录已清理


def test_timeout_kills_whole_process_group(app, admin_client, monkeypatch, tmp_path):
    """子进程再派生孙进程时，超时后孙进程也被杀掉（POSIX）。"""
    if sys.platform == "win32":
        pytest.skip("进程组仅 POSIX")
    marker = tmp_path / "grandchild.pid"
    code = (
        "import subprocess, sys, time\n"
        f"p = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(60)'])\n"
        f"open({str(marker)!r}, 'w').write(str(p.pid))\n"
        "time.sleep(60)\n"
    )
    app.config["IMPORT_TIMEOUT_SECONDS"] = 2
    fake_child(monkeypatch, code)
    queue_markdown(admin_client)
    run_worker(app)
    import os

    pid = int(marker.read_text())
    time.sleep(0.3)
    with pytest.raises(ProcessLookupError):
        os.kill(pid, 0)


def test_child_crash_without_result_fails_cleanly(app, admin_client, monkeypatch):
    fake_child(monkeypatch, "import os; os._exit(139)")
    queue_markdown(admin_client)
    run_worker(app)
    info = job_and_article(app)
    assert info["status"] == "failed" and info["code"] == "crashed" and "异常退出" in info["message"]


def test_child_garbage_result_is_handled(app, admin_client, monkeypatch):
    code = ("import json,sys,pathlib\n"
            "spec=json.load(open(sys.argv[1], encoding='utf-8'))\n"
            "pathlib.Path(spec['out_dir'],'result.json').write_text('not json{{')\n")
    monkeypatch.setattr(runner, "child_command", lambda p: [sys.executable, "-c", code, str(p)])
    queue_markdown(admin_client)
    run_worker(app)
    assert job_and_article(app)["status"] == "failed"


def test_unexpected_exception_in_converter_gives_safe_message(app, admin_client, monkeypatch):
    code = ("import sys\n"
            "from app.services.importers import child, markdown_import\n"
            "def boom(*a, **k): raise RuntimeError('SECRET-INTERNAL-DETAIL /etc/shadow')\n"
            "markdown_import.convert_markdown = boom\n"
            "sys.exit(child.main(['child', sys.argv[1]]))\n")
    monkeypatch.setattr(runner, "child_command", lambda p: [sys.executable, "-c", code, str(p)])
    queue_markdown(admin_client)
    run_worker(app)
    info = job_and_article(app)
    assert info["status"] == "failed" and info["code"] == "convert_error"
    assert "SECRET-INTERNAL-DETAIL" not in (info["message"] or "")  # 内部细节不会展示给用户


def test_retry_after_failure_then_success(app, admin_client, monkeypatch):
    fake_child(monkeypatch, "import os; os._exit(1)")
    queue_markdown(admin_client)
    run_worker(app)
    info = job_and_article(app)
    assert info["status"] == "failed" and info["attempts"] == 1
    monkeypatch.undo()
    page = admin_client.get(f"/admin/imports/{info['job_id']}").get_data(as_text=True)
    assert "重试转换" in page
    r = admin_client.post(f"/admin/imports/{info['job_id']}/retry", data={"csrf_token": admin_client.token})
    assert r.status_code == 302
    assert job_and_article(app)["status"] == "queued"
    run_worker(app)
    info = job_and_article(app)
    assert info["status"] == "succeeded" and info["attempts"] == 2 and info["code"] is None


def test_retry_only_for_failed_jobs(app, admin_client):
    queue_markdown(admin_client)
    jid = job_and_article(app)["job_id"]
    r = admin_client.post(f"/admin/imports/{jid}/retry", data={"csrf_token": admin_client.token}, follow_redirects=True)
    assert "只有失败的导入可以重试" in r.get_data(as_text=True)


def test_stale_processing_jobs_are_recovered_after_restart(app, admin_client):
    queue_markdown(admin_client)
    info = job_and_article(app)
    with app.app_context():
        job = db.session.get(ImportJob, info["job_id"])
        job.status = "processing"
        job.started_at = utcnow() - timedelta(seconds=app.config["IMPORT_TIMEOUT_SECONDS"] + 600)
        job.attempt_count = 1
        db.session.commit()
    # 模拟 worker 重启：run_worker 启动时先恢复，再没有排队任务就退出
    assert run_worker(app) == 0
    info = job_and_article(app)
    assert info["status"] == "failed" and info["code"] == "worker_lost"
    assert "可以重试" in info["message"]
    r = admin_client.post(f"/admin/imports/{info['job_id']}/retry", data={"csrf_token": admin_client.token})
    run_worker(app)
    assert job_and_article(app)["status"] == "succeeded"


def test_recent_processing_job_is_not_stolen(app, admin_client):
    queue_markdown(admin_client)
    info = job_and_article(app)
    with app.app_context():
        job = db.session.get(ImportJob, info["job_id"])
        job.status = "processing"
        job.started_at = utcnow()
        db.session.commit()
    run_worker(app)
    assert job_and_article(app)["status"] == "processing"


def test_claim_is_exclusive(app, admin_client):
    queue_markdown(admin_client)
    with app.app_context():
        first = runner.claim_next_job()
        second = runner.claim_next_job()
        assert first is not None and second is None


def test_concurrent_claims_never_duplicate(app, admin_client):
    for i in range(4):
        queue_markdown(admin_client, f"# 文{i}\n\n正文")
    import threading

    claimed, lock = [], threading.Lock()

    def worker():
        with app.app_context():
            while True:
                jid = runner.claim_next_job()
                if jid is None:
                    break
                with lock:
                    claimed.append(jid)
            db.session.remove()

    threads = [threading.Thread(target=worker) for _ in range(4)]
    [t.start() for t in threads]
    [t.join() for t in threads]
    assert sorted(claimed) == sorted(set(claimed)) and len(claimed) == 4


def test_job_ordering_is_fifo(app, admin_client):
    for i in range(3):
        queue_markdown(admin_client, f"# 第{i}篇\n\n正文")
    with app.app_context():
        ids = [runner.claim_next_job() for _ in range(3)]
        assert ids == sorted(ids)


def test_article_deleted_during_processing_discards_result(app, admin_client, monkeypatch):
    queue_markdown(admin_client)
    info = job_and_article(app)
    real_run_child = runner.run_child

    def run_child_and_delete(spec, work_dir, timeout):
        outcome = real_run_child(spec, work_dir, timeout)
        with app.app_context():  # 转换期间管理员删除了文章
            from app.services import publishing

            publishing.delete_article(db.session.get(Article, info["article_id"]))
        return outcome

    monkeypatch.setattr(runner, "run_child", run_child_and_delete)
    run_worker(app)
    with app.app_context():
        assert db.session.query(Article).count() == 0 and db.session.query(ImportJob).count() == 0
        assert db.session.query(StoredFile).count() == 0
    root = app.extensions["storage"].root
    assert [p for p in (root / "files").rglob("*") if p.is_file()] == []  # 没有孤儿文件


def test_child_environment_has_no_secrets(app, monkeypatch):
    monkeypatch.setenv("SECRET_KEY", "super-secret")
    monkeypatch.setenv("DATABASE_URL", "mysql+pymysql://u:pw@h/db")
    env = runner.child_env()
    assert "SECRET_KEY" not in env and "DATABASE_URL" not in env
    assert not any("super-secret" in v or "pw@h" in v for v in env.values())


def test_untrusted_child_output_paths_are_not_followed(app, admin_client, tmp_path):
    """子进程输出被视为不可信：路径穿越、非法 MIME、不存在的文件都会被忽略。"""
    queue_markdown(admin_client)
    outside = tmp_path / "outside-secret.png"
    outside.write_bytes(f.make_png())
    out_dir = tmp_path / "out"
    out_dir.mkdir()
    (out_dir / "ok.png").write_bytes(f.make_png())
    payload = {
        "title": "恶意输出", "markdown": "![a](dezo-media:1) ![b](dezo-media:2) ![c](dezo-media:3) ![d](dezo-media:4)", "warnings": ["x"],
        "images": [
            {"index": 1, "path": "../outside-secret.png", "mime": "image/png", "original_name": "a"},
            {"index": 2, "path": str(outside), "mime": "image/png", "original_name": "b"},
            {"index": 3, "path": "ok.png", "mime": "text/html", "original_name": "c"},
            {"index": 4, "path": "ok.png", "mime": "image/png", "original_name": "d"},
        ],
    }
    with app.app_context():
        jid = runner.claim_next_job()
        job = db.session.get(ImportJob, jid)
        runner._finalize_success(jid, job.attempt_count, payload, out_dir)
        article = db.session.query(Article).one()
        assert article.body_markdown.count("/media/") == 1  # 只有合法的第 4 张被采纳
        assert db.session.query(StoredFile).filter_by(kind="image").count() == 1


def test_attachments_are_removed_after_success(app, admin_client):
    upload(admin_client, "a.md", "# t\n\n![x](a.png)".encode(), images=[("a.png", f.make_png())])
    with app.app_context():
        assert db.session.query(StoredFile).filter_by(kind="attachment").count() == 1
    run_worker(app)
    info = job_and_article(app)
    assert info["status"] == "succeeded"
    with app.app_context():
        assert db.session.query(StoredFile).filter_by(kind="attachment").count() == 0
        assert db.session.query(StoredFile).filter_by(kind="image").count() == 1
        assert db.session.query(StoredFile).filter_by(kind="source").count() == 1
    root = app.extensions["storage"].root
    assert len([p for p in (root / "files").rglob("*") if p.is_file()]) == 2  # 原件 + 重编码后的图片


def test_deleting_article_removes_all_files_from_disk(app, admin_client):
    upload(admin_client, "a.md", "# t\n\n![x](a.png)".encode(), images=[("a.png", f.make_png())])
    run_worker(app)
    info = job_and_article(app)
    root = app.extensions["storage"].root
    assert len([p for p in (root / "files").rglob("*") if p.is_file()]) == 2
    admin_client.post(f"/admin/articles/{info['article_id']}/delete", data={"csrf_token": admin_client.token, "confirm_delete": "yes"})
    assert [p for p in (root / "files").rglob("*") if p.is_file()] == []
    with app.app_context():
        assert db.session.query(StoredFile).count() == 0


def test_cli_import_worker_once(app, admin_client):
    queue_markdown(admin_client)
    result = app.test_cli_runner().invoke(args=["import-worker", "--once"])
    assert result.exit_code == 0 and "已处理 1 个任务" in result.output
    assert job_and_article(app)["status"] == "succeeded"


def test_logs_do_not_contain_document_text(app, admin_client, caplog):
    import logging

    with caplog.at_level(logging.DEBUG):
        queue_markdown(admin_client, "# 隐私标题\n\nSUPER-PRIVATE-BODY-TEXT\n")
        run_worker(app)
    assert "SUPER-PRIVATE-BODY-TEXT" not in caplog.text and "隐私标题" not in caplog.text
