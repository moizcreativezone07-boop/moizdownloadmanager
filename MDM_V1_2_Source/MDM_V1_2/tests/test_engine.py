import hashlib
import tempfile
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest

from mdm.engine import DownloadEngine, RateLimiter


class ServerState:
    def __init__(self, data: bytes, mode: str = "range"):
        self.data = data
        self.mode = mode
        self.lock = threading.Lock()
        self.requests = 0
        self.range_requests = 0
        self.retry_requests = 0


class LocalHTTPHandler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, *args):
        pass

    def do_GET(self):
        state: ServerState = self.server.state
        with state.lock:
            state.requests += 1
            if self.path.startswith("/retry"):
                state.retry_requests += 1
                if state.retry_requests == 1:
                    body = b"temporary server failure"
                    self.send_response(503)
                    self.send_header("Content-Length", str(len(body)))
                    self.end_headers()
                    self.wfile.write(body)
                    return

        data = state.data
        range_header = self.headers.get("Range")
        use_range = state.mode == "range" and bool(range_header)
        if use_range:
            with state.lock:
                state.range_requests += 1
            try:
                unit, span = range_header.split("=", 1)
                start_s, end_s = span.split("-", 1)
                start = int(start_s)
                end = int(end_s) if end_s else len(data) - 1
                if unit != "bytes" or start >= len(data):
                    self.send_response(416)
                    self.send_header("Content-Range", f"bytes */{len(data)}")
                    self.send_header("Content-Length", "0")
                    self.end_headers()
                    return
                end = min(end, len(data) - 1)
            except Exception:
                self.send_response(400)
                self.send_header("Content-Length", "0")
                self.end_headers()
                return
            payload = data[start:end + 1]
            self.send_response(206)
            self.send_header("Content-Range", f"bytes {start}-{end}/{len(data)}")
            self.send_header("Content-Length", str(len(payload)))
            self.send_header("Accept-Ranges", "bytes")
            self.end_headers()
        else:
            payload = data
            self.send_response(200)
            self.send_header("Content-Length", str(len(payload)))
            if state.mode == "range":
                self.send_header("Accept-Ranges", "bytes")
            self.end_headers()

        slow = self.path.startswith("/slow")
        step = 32 * 1024
        for offset in range(0, len(payload), step):
            block = payload[offset:offset + step]
            try:
                self.wfile.write(block)
                self.wfile.flush()
            except (BrokenPipeError, ConnectionResetError):
                break
            if slow:
                time.sleep(0.012)


class LocalServer:
    def __init__(self, data: bytes, mode: str = "range"):
        self.state = ServerState(data, mode)
        handler = type("BoundHandler", (LocalHTTPHandler,), {})
        self.httpd = ThreadingHTTPServer(("127.0.0.1", 0), handler)
        self.httpd.state = self.state
        self.thread = threading.Thread(target=self.httpd.serve_forever, daemon=True)
        self.thread.start()
        self.base = f"http://127.0.0.1:{self.httpd.server_port}"

    def close(self):
        self.httpd.shutdown()
        self.httpd.server_close()
        self.thread.join(timeout=2)


@pytest.fixture

def temp_area(tmp_path):
    return tmp_path


def wait_for(engine, task_id, statuses, timeout=20):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        task = next(t for t in engine.get_tasks() if t.id == task_id)
        if task.status in statuses:
            return task
        time.sleep(0.04)
    task = next(t for t in engine.get_tasks() if t.id == task_id)
    raise AssertionError(f"Task did not reach {statuses}; last status={task.status}, error={task.error}")


def test_multiconnection_range_download_is_byte_exact(temp_area):
    payload = bytes((i * 17) % 256 for i in range(2 * 1024 * 1024 + 123))
    server = LocalServer(payload, "range")
    engine = DownloadEngine(temp_area / "db.sqlite", max_concurrent=2, default_connections=4)
    try:
        task_id = engine.add_download(server.base + "/asset.bin", temp_area / "out", connections=4)
        task = wait_for(engine, task_id, {"Completed"})
        output = Path(task.folder) / task.filename
        assert output.read_bytes() == payload
        assert hashlib.sha256(output.read_bytes()).hexdigest() == hashlib.sha256(payload).hexdigest()
        # One probe plus at least two actual range segments.
        assert server.state.range_requests >= 3
    finally:
        engine.shutdown()
        server.close()


def test_server_without_ranges_falls_back_without_corrupting_file(temp_area):
    payload = b"NO-RANGE-FALLBACK" * 90000
    server = LocalServer(payload, "ignore")
    engine = DownloadEngine(temp_area / "db.sqlite", max_concurrent=1, default_connections=6)
    try:
        task_id = engine.add_download(server.base + "/plain.dat", temp_area / "out", connections=6)
        task = wait_for(engine, task_id, {"Completed"})
        output = Path(task.folder) / task.filename
        assert output.read_bytes() == payload
        assert task.total == len(payload)
    finally:
        engine.shutdown()
        server.close()


def test_pause_resume_preserves_segmented_partial_data(temp_area):
    payload = bytes((i * 31) % 256 for i in range(5 * 1024 * 1024))
    server = LocalServer(payload, "range")
    engine = DownloadEngine(temp_area / "db.sqlite", max_concurrent=1, default_connections=4)
    try:
        task_id = engine.add_download(server.base + "/slow.bin", temp_area / "out", connections=4)
        deadline = time.monotonic() + 8
        while time.monotonic() < deadline:
            task = next(t for t in engine.get_tasks() if t.id == task_id)
            if task.downloaded > 350_000:
                engine.pause(task_id)
                break
            time.sleep(0.03)
        paused = wait_for(engine, task_id, {"Paused"}, timeout=8)
        assert paused.downloaded > 0
        engine.resume(task_id)
        completed = wait_for(engine, task_id, {"Completed"}, timeout=25)
        output = Path(completed.folder) / completed.filename
        assert output.read_bytes() == payload
    finally:
        engine.shutdown()
        server.close()


def test_queue_concurrency_and_retry_after_transient_503(temp_area):
    payload = b"queue-test" * 70000
    server = LocalServer(payload, "range")
    engine = DownloadEngine(temp_area / "db.sqlite", max_concurrent=1, default_connections=1)
    try:
        first = engine.add_download(server.base + "/slow-first.bin", temp_area / "out", connections=1)
        second = engine.add_download(server.base + "/second.bin", temp_area / "out", connections=1)
        # With one worker slot, the second task must remain queued while first is active.
        deadline = time.monotonic() + 5
        saw_queued = False
        while time.monotonic() < deadline:
            statuses = {t.id: t.status for t in engine.get_tasks()}
            if statuses.get(first) == "Downloading" and statuses.get(second) == "Queued":
                saw_queued = True
                break
            time.sleep(0.02)
        assert saw_queued
        wait_for(engine, first, {"Completed"})
        wait_for(engine, second, {"Completed"})

        retry_id = engine.add_download(server.base + "/retry.bin", temp_area / "out", connections=1)
        wait_for(engine, retry_id, {"Completed"}, timeout=15)
        retry_task = next(t for t in engine.get_tasks() if t.id == retry_id)
        assert retry_task.attempts >= 1
        assert server.state.retry_requests >= 2
    finally:
        engine.shutdown()
        server.close()


def test_rate_limiter_enforces_configured_rate():
    limiter = RateLimiter(64 * 1024)
    stop = threading.Event()
    started = time.monotonic()
    assert limiter.acquire(64 * 1024, stop)
    assert limiter.acquire(32 * 1024, stop)
    elapsed = time.monotonic() - started
    assert elapsed >= 0.35, f"rate limiter returned too quickly: {elapsed:.3f}s"


def test_global_and_per_download_speed_limits_are_applied(temp_area):
    payload = b"limit-test" * 14000  # 140 KB; below the multi-range threshold.
    server = LocalServer(payload, "ignore")
    engine = DownloadEngine(temp_area / "db.sqlite", max_concurrent=1, default_connections=1,
                            global_limit_bps=0)
    try:
        task_id = engine.add_download(server.base + "/limited.bin", temp_area / "out",
                                      connections=1, speed_limit_bps=64 * 1024)
        started = time.monotonic()
        wait_for(engine, task_id, {"Completed"}, timeout=12)
        elapsed = time.monotonic() - started
        assert elapsed >= 1.0, f"per-download speed cap was not observed: {elapsed:.2f}s"

        # The shared limiter is exercised independently by a second download.
        engine.set_task_limit(task_id, 0)
        engine.set_global_limit(64 * 1024)
        task2 = engine.add_download(server.base + "/global-limited.bin", temp_area / "out",
                                    connections=1, speed_limit_bps=0)
        started = time.monotonic()
        wait_for(engine, task2, {"Completed"}, timeout=12)
        elapsed = time.monotonic() - started
        assert elapsed >= 1.0, f"global speed cap was not observed: {elapsed:.2f}s"
    finally:
        engine.shutdown()
        server.close()


def test_existing_v10_sqlite_schema_is_migrated_in_place(temp_area):
    import sqlite3
    db_path = temp_area / "legacy.sqlite"
    connection = sqlite3.connect(db_path)
    connection.execute("""CREATE TABLE downloads (
        id INTEGER PRIMARY KEY AUTOINCREMENT, url TEXT NOT NULL, filename TEXT NOT NULL,
        folder TEXT NOT NULL, status TEXT NOT NULL, downloaded INTEGER DEFAULT 0,
        total INTEGER DEFAULT 0, created TEXT NOT NULL)""")
    connection.execute("INSERT INTO downloads(url,filename,folder,status,downloaded,total,created) VALUES(?,?,?,?,?,?,?)",
                       ("http://127.0.0.1/file.bin", "file.bin", str(temp_area), "Queued", 0, 0, "2026-01-01T00:00:00"))
    connection.commit()
    connection.close()
    engine = DownloadEngine(db_path)
    try:
        task = engine.get_tasks()[0]
        assert task.filename == "file.bin"
        assert task.category == "Other"
        columns = {row[1] for row in engine._db.execute("PRAGMA table_info(downloads)")}
        assert {"category", "connections", "speed_limit_bps", "attempts", "error"}.issubset(columns)
    finally:
        engine.shutdown()
