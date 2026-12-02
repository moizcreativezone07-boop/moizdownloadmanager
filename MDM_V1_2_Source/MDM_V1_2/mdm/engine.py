"""Download engine for MOIZ DOWNLOAD MANAGER V1.1.

Features: queued concurrent jobs, HTTP byte-range segmentation, safe single-stream
fallback, resumable partial files, retries, and shared/per-job token-bucket limits.
"""
from __future__ import annotations

import json
import os
import re
import shutil
import sqlite3
import threading
import time
import urllib.parse
from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import dataclass, replace
from datetime import datetime
from pathlib import Path
from typing import Callable, Optional

import requests

APP_USER_AGENT = "Mozilla/5.0 (compatible; MoizDownloadManager/1.1)"
CHUNK_SIZE = 128 * 1024
REQUEST_TIMEOUT = (8, 5)
MAX_AUTO_RETRIES = 3

CATEGORY_EXTENSIONS = {
    "Video": {".mp4", ".mkv", ".mov", ".avi", ".webm", ".m4v", ".wmv", ".flv", ".3gp"},
    "Audio": {".mp3", ".wav", ".flac", ".aac", ".m4a", ".ogg", ".opus", ".wma"},
    "Documents": {".pdf", ".doc", ".docx", ".xls", ".xlsx", ".ppt", ".pptx", ".txt", ".rtf", ".csv", ".odt"},
    "Images": {".jpg", ".jpeg", ".png", ".gif", ".webp", ".bmp", ".svg", ".tif", ".tiff", ".ico"},
    "Archives": {".zip", ".rar", ".7z", ".tar", ".gz", ".bz2", ".xz", ".iso"},
    "Programs": {".exe", ".msi", ".msix", ".apk", ".dmg", ".deb", ".rpm", ".appx"},
}
CATEGORIES = tuple(CATEGORY_EXTENSIONS) + ("Other",)


def infer_category(filename: str) -> str:
    ext = Path(filename).suffix.lower()
    for category, extensions in CATEGORY_EXTENSIONS.items():
        if ext in extensions:
            return category
    return "Other"


def safe_filename(value: str) -> str:
    value = urllib.parse.unquote(value or "download")
    value = value.replace("\\", "_").replace("/", "_")
    value = re.sub(r'[<>:"/\\|?*\x00-\x1f]', "_", value).strip(" .")
    return value[:180] or "download"


@dataclass
class DownloadTask:
    id: int
    url: str
    filename: str
    folder: str
    category: str
    status: str
    downloaded: int
    total: int
    created: str
    connections: int = 4
    speed_limit_bps: int = 0
    attempts: int = 0
    error: str = ""
    speed_bps: float = 0.0

    @property
    def destination(self) -> Path:
        return Path(self.folder) / self.filename

    @property
    def part_path(self) -> Path:
        return Path(str(self.destination) + ".mdm.part")

    @property
    def percent(self) -> Optional[float]:
        if self.status == "Completed":
            return 100.0
        if self.total > 0:
            return min(100.0, self.downloaded * 100.0 / self.total)
        return None

    @property
    def eta_seconds(self) -> Optional[int]:
        if self.total > self.downloaded and self.speed_bps > 0:
            return int((self.total - self.downloaded) / self.speed_bps)
        return None


class DownloadError(Exception):
    def __init__(self, message: str, retryable: bool = False):
        super().__init__(message)
        self.retryable = retryable


class PauseRequested(Exception):
    pass


class CancelRequested(Exception):
    pass


class RangeNotSupported(Exception):
    pass


class InternalAbort(Exception):
    pass


class CompositeEvent:
    """An Event-like view that also stops sibling segments after one fails."""
    def __init__(self, primary: threading.Event, secondary: threading.Event):
        self.primary = primary
        self.secondary = secondary

    def is_set(self) -> bool:
        return self.primary.is_set() or self.secondary.is_set()

    def wait(self, timeout: Optional[float] = None) -> bool:
        end = None if timeout is None else time.monotonic() + timeout
        while not self.is_set():
            if end is not None and time.monotonic() >= end:
                return False
            time.sleep(0.04 if end is None else min(0.04, max(0.0, end - time.monotonic())))
        return True


class RateLimiter:
    """Thread-safe token bucket. A zero rate means unlimited."""
    def __init__(self, rate_bps: int = 0):
        self._lock = threading.Lock()
        self._rate = max(0, int(rate_bps))
        self._tokens = float(self._rate)
        self._last = time.monotonic()

    def set_rate(self, rate_bps: int) -> None:
        with self._lock:
            self._rate = max(0, int(rate_bps))
            self._tokens = min(self._tokens, float(self._rate)) if self._rate else 0.0
            self._last = time.monotonic()

    def acquire(self, amount: int, stop_event) -> bool:
        remaining = max(0, int(amount))
        while remaining:
            if stop_event.is_set():
                return False
            with self._lock:
                rate = self._rate
                if rate <= 0:
                    return True
                now = time.monotonic()
                self._tokens = min(float(rate), self._tokens + (now - self._last) * rate)
                self._last = now
                take = min(float(remaining), self._tokens)
                self._tokens -= take
                remaining -= int(take)
                if remaining <= 0:
                    return True
                wait_for = min(0.15, max(0.01, (remaining - self._tokens) / rate))
            if stop_event.wait(wait_for):
                return False
        return True


class DownloadEngine:
    """Threaded queue/HTTP engine. The GUI should poll get_tasks()."""

    def __init__(self, db_path: Path | str, max_concurrent: int = 3,
                 default_connections: int = 4, global_limit_bps: int = 0):
        self.db_path = Path(db_path)
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._db_lock = threading.RLock()
        self._db = sqlite3.connect(str(self.db_path), check_same_thread=False)
        self._db.row_factory = sqlite3.Row
        self._init_db()
        self._lock = threading.RLock()
        self._wake = threading.Event()
        self._shutdown = threading.Event()
        self._max_concurrent = max(1, int(max_concurrent))
        self._default_connections = self._clamp_connections(default_connections)
        self._global_limiter = RateLimiter(global_limit_bps)
        self._task_limiters: dict[int, RateLimiter] = {}
        self._tasks: dict[int, DownloadTask] = {}
        self._stop_events: dict[int, threading.Event] = {}
        self._stop_reasons: dict[int, Optional[str]] = {}
        self._active: set[int] = set()
        self._threads: dict[int, threading.Thread] = {}
        self._last_speed: dict[int, tuple[float, int]] = {}
        self._load_tasks()
        self._scheduler = threading.Thread(target=self._scheduler_loop, name="MDM-Queue", daemon=True)
        self._scheduler.start()
        self._wake.set()

    @staticmethod
    def _clamp_connections(value: int) -> int:
        return max(1, min(16, int(value)))

    def _init_db(self) -> None:
        with self._db_lock:
            self._db.execute("""CREATE TABLE IF NOT EXISTS downloads (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                url TEXT NOT NULL, filename TEXT NOT NULL, folder TEXT NOT NULL,
                status TEXT NOT NULL, downloaded INTEGER DEFAULT 0,
                total INTEGER DEFAULT 0, created TEXT NOT NULL,
                category TEXT DEFAULT 'Other', connections INTEGER DEFAULT 4,
                speed_limit_bps INTEGER DEFAULT 0, attempts INTEGER DEFAULT 0,
                error TEXT DEFAULT '')""")
            existing = {row[1] for row in self._db.execute("PRAGMA table_info(downloads)")}
            migrations = {
                "category": "TEXT DEFAULT 'Other'",
                "connections": "INTEGER DEFAULT 4",
                "speed_limit_bps": "INTEGER DEFAULT 0",
                "attempts": "INTEGER DEFAULT 0",
                "error": "TEXT DEFAULT ''",
            }
            for name, declaration in migrations.items():
                if name not in existing:
                    self._db.execute(f"ALTER TABLE downloads ADD COLUMN {name} {declaration}")
            self._db.commit()

    def _load_tasks(self) -> None:
        with self._db_lock:
            rows = self._db.execute("SELECT * FROM downloads ORDER BY id DESC").fetchall()
        for row in rows:
            keys = set(row.keys())
            filename = row["filename"]
            category = row["category"] if "category" in keys and row["category"] else infer_category(filename)
            status = row["status"]
            if status in ("Downloading", "Pausing", "Retrying"):
                status = "Paused"
            task = DownloadTask(
                id=row["id"], url=row["url"], filename=filename, folder=row["folder"],
                category=category, status=status, downloaded=int(row["downloaded"] or 0),
                total=int(row["total"] or 0), created=row["created"],
                connections=self._clamp_connections(row["connections"] if "connections" in keys else 4),
                speed_limit_bps=int(row["speed_limit_bps"] or 0) if "speed_limit_bps" in keys else 0,
                attempts=int(row["attempts"] or 0) if "attempts" in keys else 0,
                error=row["error"] or "" if "error" in keys else "",
            )
            # V1.0 wrote partial data directly to the final file. Move an interrupted
            # file to the new .part path so the new range-aware engine can resume it.
            if status in ("Paused", "Error") and task.destination.exists() and not task.part_path.exists():
                try:
                    if task.total and task.destination.stat().st_size >= task.total:
                        task.status = "Completed"
                        task.downloaded = task.total
                    else:
                        os.replace(task.destination, task.part_path)
                        task.downloaded = task.part_path.stat().st_size
                except OSError:
                    pass
            self._tasks[task.id] = task
            self._stop_events[task.id] = threading.Event()
            self._stop_reasons[task.id] = None
            self._task_limiters[task.id] = RateLimiter(task.speed_limit_bps)
            self._persist(task)

    def _persist(self, task: DownloadTask) -> None:
        with self._db_lock:
            self._db.execute("""UPDATE downloads SET filename=?, folder=?, status=?, downloaded=?, total=?,
                category=?, connections=?, speed_limit_bps=?, attempts=?, error=? WHERE id=?""",
                (task.filename, task.folder, task.status, task.downloaded, task.total,
                 task.category, task.connections, task.speed_limit_bps, task.attempts,
                 task.error, task.id))
            self._db.commit()

    def _set_state(self, task_id: int, status: Optional[str] = None,
                   error: Optional[str] = None) -> None:
        with self._lock:
            task = self._tasks.get(task_id)
            if not task:
                return
            if status is not None:
                task.status = status
            if error is not None:
                task.error = error
            self._persist(task)

    def get_tasks(self) -> list[DownloadTask]:
        with self._lock:
            return [replace(task) for task in sorted(self._tasks.values(), key=lambda x: x.id, reverse=True)]

    def add_download(self, url: str, folder: Path | str, category: Optional[str] = None,
                     connections: Optional[int] = None, speed_limit_bps: int = 0) -> int:
        parsed = urllib.parse.urlparse(url.strip())
        if parsed.scheme not in ("http", "https") or not parsed.netloc:
            raise ValueError("Please enter a valid HTTP or HTTPS URL.")
        folder_path = Path(folder).expanduser().resolve()
        folder_path.mkdir(parents=True, exist_ok=True)
        filename = safe_filename(Path(parsed.path).name or "download")
        with self._lock:
            reserved = {t.filename.casefold() for t in self._tasks.values() if t.folder == str(folder_path)}
            candidate = filename
            stem, suffix = Path(filename).stem, Path(filename).suffix
            index = 1
            while candidate.casefold() in reserved or (folder_path / candidate).exists():
                candidate = safe_filename(f"{stem} ({index}){suffix}")
                index += 1
            category = category if category in CATEGORIES else infer_category(candidate)
            created = datetime.now().isoformat(timespec="seconds")
            with self._db_lock:
                cursor = self._db.execute("""INSERT INTO downloads
                    (url,filename,folder,status,downloaded,total,created,category,connections,speed_limit_bps,attempts,error)
                    VALUES(?,?,?,?,?,?,?,?,?,?,?,?)""",
                    (url.strip(), candidate, str(folder_path), "Queued", 0, 0, created,
                     category, self._clamp_connections(connections or self._default_connections),
                     max(0, int(speed_limit_bps)), 0, ""))
                self._db.commit()
                task_id = int(cursor.lastrowid)
            task = DownloadTask(task_id, url.strip(), candidate, str(folder_path), category,
                                "Queued", 0, 0, created,
                                self._clamp_connections(connections or self._default_connections),
                                max(0, int(speed_limit_bps)))
            self._tasks[task_id] = task
            self._stop_events[task_id] = threading.Event()
            self._stop_reasons[task_id] = None
            self._task_limiters[task_id] = RateLimiter(task.speed_limit_bps)
        self._wake.set()
        return task_id

    def set_max_concurrent(self, value: int) -> None:
        with self._lock:
            self._max_concurrent = max(1, min(12, int(value)))
        self._wake.set()

    def set_default_connections(self, value: int) -> None:
        with self._lock:
            self._default_connections = self._clamp_connections(value)

    def set_global_limit(self, limit_bps: int) -> None:
        self._global_limiter.set_rate(max(0, int(limit_bps)))

    def set_task_limit(self, task_id: int, limit_bps: int) -> None:
        with self._lock:
            task = self._tasks.get(task_id)
            if not task:
                return
            task.speed_limit_bps = max(0, int(limit_bps))
            limiter = self._task_limiters.setdefault(task_id, RateLimiter())
            limiter.set_rate(task.speed_limit_bps)
            self._persist(task)

    def set_task_connections(self, task_id: int, connections: int) -> None:
        with self._lock:
            task = self._tasks.get(task_id)
            if task and task.status in ("Queued", "Paused", "Error"):
                task.connections = self._clamp_connections(connections)
                self._persist(task)

    def pause(self, task_id: int) -> None:
        with self._lock:
            task = self._tasks.get(task_id)
            if not task or task.status in ("Completed", "Cancelled", "Paused"):
                return
            self._stop_reasons[task_id] = "pause"
            self._stop_events[task_id].set()
            if task.status == "Queued":
                task.status = "Paused"
            else:
                task.status = "Pausing"
            self._persist(task)
        self._wake.set()

    def resume(self, task_id: int) -> None:
        with self._lock:
            task = self._tasks.get(task_id)
            if not task or task.status not in ("Paused", "Pausing"):
                return
            if task_id in self._active:
                return
            self._stop_events[task_id].clear()
            self._stop_reasons[task_id] = None
            task.status = "Queued"
            task.error = ""
            task.speed_bps = 0.0
            self._persist(task)
        self._wake.set()

    def retry(self, task_id: int) -> None:
        with self._lock:
            task = self._tasks.get(task_id)
            if not task or task.status not in ("Error", "Cancelled"):
                return
            if task.status == "Cancelled":
                self._delete_temporary_files(task)
                task.downloaded = 0
            self._stop_events[task_id].clear()
            self._stop_reasons[task_id] = None
            task.status = "Queued"
            task.error = ""
            task.attempts = 0
            task.speed_bps = 0.0
            self._persist(task)
        self._wake.set()

    def cancel(self, task_id: int) -> None:
        with self._lock:
            task = self._tasks.get(task_id)
            if not task or task.status == "Completed":
                return
            self._stop_reasons[task_id] = "cancel"
            self._stop_events[task_id].set()
            if task_id not in self._active:
                task.status = "Cancelled"
                self._delete_temporary_files(task)
            self._persist(task)
        self._wake.set()

    def cancel_all_queued(self) -> None:
        for task in self.get_tasks():
            if task.status == "Queued":
                self.cancel(task.id)

    def clear_completed(self) -> None:
        with self._lock:
            completed_ids = [t.id for t in self._tasks.values() if t.status == "Completed"]
            with self._db_lock:
                self._db.executemany("DELETE FROM downloads WHERE id=?", [(i,) for i in completed_ids])
                self._db.commit()
            for task_id in completed_ids:
                self._tasks.pop(task_id, None)
                self._task_limiters.pop(task_id, None)
                self._stop_events.pop(task_id, None)
                self._stop_reasons.pop(task_id, None)

    def _scheduler_loop(self) -> None:
        while not self._shutdown.is_set():
            launched = False
            with self._lock:
                while len(self._active) < self._max_concurrent:
                    candidate = next((t for t in self._tasks.values() if t.status == "Queued" and t.id not in self._active), None)
                    if candidate is None:
                        break
                    self._active.add(candidate.id)
                    thread = threading.Thread(target=self._run_task, args=(candidate.id,),
                                              name=f"MDM-Download-{candidate.id}", daemon=True)
                    self._threads[candidate.id] = thread
                    thread.start()
                    launched = True
            self._wake.wait(0.25 if not launched else 0.05)
            self._wake.clear()

    def _run_task(self, task_id: int) -> None:
        with self._lock:
            task = self._tasks.get(task_id)
            if not task:
                self._active.discard(task_id)
                return
            task.status = "Downloading"
            task.error = ""
            self._persist(task)
        retry_number = 0
        try:
            while not self._shutdown.is_set():
                try:
                    self._raise_if_user_stopped(task_id)
                    self._download_http(task_id)
                    with self._lock:
                        task = self._tasks[task_id]
                        task.status = "Completed"
                        task.speed_bps = 0.0
                        task.error = ""
                        if task.total:
                            task.downloaded = task.total
                        self._persist(task)
                    break
                except PauseRequested:
                    self._set_state(task_id, "Paused")
                    break
                except CancelRequested:
                    with self._lock:
                        task = self._tasks[task_id]
                        task.status = "Cancelled"
                        task.speed_bps = 0.0
                        self._delete_temporary_files(task)
                        self._persist(task)
                    break
                except DownloadError as exc:
                    if exc.retryable and retry_number < MAX_AUTO_RETRIES:
                        retry_number += 1
                        with self._lock:
                            task = self._tasks[task_id]
                            task.attempts += 1
                            task.status = "Retrying"
                            task.error = f"{exc} (retry {retry_number}/{MAX_AUTO_RETRIES})"
                            self._persist(task)
                        delay = min(8.0, 0.8 * (2 ** (retry_number - 1)))
                        if self._stop_events[task_id].wait(delay):
                            try:
                                self._raise_if_user_stopped(task_id)
                            except PauseRequested:
                                self._set_state(task_id, "Paused")
                                break
                            except CancelRequested:
                                with self._lock:
                                    task = self._tasks[task_id]
                                    task.status = "Cancelled"
                                    self._delete_temporary_files(task)
                                    self._persist(task)
                                break
                        self._set_state(task_id, "Downloading", "")
                        continue
                    self._set_state(task_id, "Error", str(exc))
                    break
                except Exception as exc:
                    self._set_state(task_id, "Error", f"Unexpected error: {exc}")
                    break
        finally:
            with self._lock:
                task = self._tasks.get(task_id)
                if task:
                    if self._shutdown.is_set() and task.status in ("Downloading", "Retrying", "Pausing"):
                        task.status = "Paused"
                    task.speed_bps = 0.0
                    self._persist(task)
                self._active.discard(task_id)
                self._threads.pop(task_id, None)
                self._last_speed.pop(task_id, None)
            self._wake.set()

    def _raise_if_user_stopped(self, task_id: int) -> None:
        event = self._stop_events[task_id]
        if event.is_set():
            reason = self._stop_reasons.get(task_id)
            if reason == "cancel":
                raise CancelRequested()
            raise PauseRequested()
        if self._shutdown.is_set():
            raise PauseRequested()

    def _download_http(self, task_id: int) -> None:
        with self._lock:
            task = self._tasks[task_id]
            url = task.url
            destination = task.destination
            part_path = task.part_path
            connection_count = task.connections
        destination.parent.mkdir(parents=True, exist_ok=True)
        range_supported, total = self._probe_ranges(url, task_id)
        if total > 0 and range_supported and connection_count > 1 and total >= 2 * CHUNK_SIZE:
            try:
                self._download_segmented(task_id, url, destination, total, connection_count)
                return
            except RangeNotSupported:
                # Server advertised ranges but did not honor one of the segment requests.
                # Discard segment fragments and restart safely as a single stream.
                parts_dir = self._parts_dir(destination)
                shutil.rmtree(parts_dir, ignore_errors=True)
        self._download_single(task_id, url, destination, part_path, total)

    def _probe_ranges(self, url: str, task_id: int) -> tuple[bool, int]:
        self._raise_if_user_stopped(task_id)
        headers = {"User-Agent": APP_USER_AGENT, "Accept-Encoding": "identity", "Range": "bytes=0-0"}
        try:
            with requests.get(url, headers=headers, stream=True, allow_redirects=True,
                              timeout=REQUEST_TIMEOUT) as response:
                if response.status_code == 206:
                    content_range = response.headers.get("Content-Range", "")
                    match = re.match(r"bytes\s+0-0/(\d+)$", content_range.strip(), re.I)
                    if match:
                        return True, int(match.group(1))
                    # A one-byte 206 response without a valid total is not enough
                    # information to safely split the resource.
                    return False, 0
                response.raise_for_status()
                return False, int(response.headers.get("Content-Length", 0) or 0)
        except requests.RequestException as exc:
            raise DownloadError(f"Could not inspect download URL: {exc}", retryable=self._is_retryable(exc)) from exc

    @staticmethod
    def _parts_dir(destination: Path) -> Path:
        return destination.parent / f".{destination.name}.mdm_parts"

    def _download_segmented(self, task_id: int, url: str, destination: Path,
                            total: int, connection_count: int) -> None:
        parts_dir = self._parts_dir(destination)
        parts_dir.mkdir(parents=True, exist_ok=True)
        count = max(1, min(16, connection_count))
        ranges = []
        for index in range(count):
            start = (total * index) // count
            end = (total * (index + 1)) // count - 1
            if end >= start:
                ranges.append((start, end))
        part_files = [(start, end, parts_dir / f"segment_{start}_{end}.part") for start, end in ranges]
        # If the user changed connection count after a previous partial run, stale
        # segment files from the old partition are not mixed into the new file.
        valid_names = {p.name for _, _, p in part_files}
        for existing in parts_dir.glob("segment_*.part"):
            if existing.name not in valid_names:
                existing.unlink(missing_ok=True)
        initial = 0
        for start, end, path in part_files:
            expected = end - start + 1
            if path.exists() and path.stat().st_size > expected:
                path.unlink()
            if path.exists():
                initial += path.stat().st_size
        self._reset_progress(task_id, initial, total)
        abort_event = threading.Event()
        composite = CompositeEvent(self._stop_events[task_id], abort_event)
        range_error: Optional[Exception] = None
        other_error: Optional[Exception] = None
        with ThreadPoolExecutor(max_workers=len(part_files), thread_name_prefix="MDM-Range") as pool:
            futures = [pool.submit(self._download_segment, task_id, url, start, end, path, total, composite, abort_event)
                       for start, end, path in part_files]
            for future in as_completed(futures):
                try:
                    future.result()
                except RangeNotSupported as exc:
                    range_error = exc
                    abort_event.set()
                except (PauseRequested, CancelRequested) as exc:
                    other_error = exc
                    abort_event.set()
                except InternalAbort:
                    pass
                except Exception as exc:
                    if other_error is None:
                        other_error = exc
                    abort_event.set()
        self._raise_if_user_stopped(task_id)
        if isinstance(other_error, (PauseRequested, CancelRequested)):
            raise other_error
        if range_error:
            raise RangeNotSupported(str(range_error))
        if other_error:
            if isinstance(other_error, DownloadError):
                raise other_error
            raise DownloadError(str(other_error), retryable=True)
        for start, end, path in part_files:
            if not path.exists() or path.stat().st_size != end - start + 1:
                raise DownloadError("A download segment ended before all bytes arrived.", retryable=True)
        assembled = Path(str(destination) + ".mdm.part")
        with open(assembled, "wb") as output:
            for _, _, path in part_files:
                with open(path, "rb") as source:
                    shutil.copyfileobj(source, output, length=1024 * 1024)
        if assembled.stat().st_size != total:
            raise DownloadError("Final file size did not match the server's Content-Length.", retryable=True)
        os.replace(assembled, destination)
        shutil.rmtree(parts_dir, ignore_errors=True)
        self._set_downloaded(task_id, total, total)

    def _download_segment(self, task_id: int, url: str, start: int, end: int,
                          part_path: Path, total: int, stop_event, abort_event: threading.Event) -> None:
        expected = end - start + 1
        existing = part_path.stat().st_size if part_path.exists() else 0
        if existing >= expected:
            return
        request_start = start + existing
        headers = {"User-Agent": APP_USER_AGENT, "Accept-Encoding": "identity",
                   "Range": f"bytes={request_start}-{end}"}
        try:
            with requests.get(url, headers=headers, stream=True, allow_redirects=True,
                              timeout=REQUEST_TIMEOUT) as response:
                if response.status_code != 206:
                    if response.status_code == 200:
                        raise RangeNotSupported("The server ignored a segmented Range request.")
                    response.raise_for_status()
                    raise RangeNotSupported(f"Unexpected range response: HTTP {response.status_code}")
                content_range = response.headers.get("Content-Range", "")
                match = re.match(r"bytes\s+(\d+)-(\d+)/(\d+)", content_range.strip(), re.I)
                if not match or int(match.group(1)) != request_start or int(match.group(3)) != total:
                    raise RangeNotSupported("The server returned an invalid Content-Range header.")
                if int(match.group(2)) > end:
                    raise RangeNotSupported("The server returned bytes outside the requested segment.")
                mode = "ab" if existing else "wb"
                with open(part_path, mode) as output:
                    for chunk in response.iter_content(chunk_size=CHUNK_SIZE):
                        self._check_composite_stop(task_id, stop_event, abort_event)
                        if not chunk:
                            continue
                        if not self._acquire_limits(task_id, len(chunk), stop_event):
                            self._check_composite_stop(task_id, stop_event, abort_event)
                        output.write(chunk)
                        self._add_progress(task_id, len(chunk))
        except RangeNotSupported:
            raise
        except requests.RequestException as exc:
            if stop_event.is_set():
                self._check_composite_stop(task_id, stop_event, abort_event)
            raise DownloadError(f"Segment request failed: {exc}", retryable=self._is_retryable(exc)) from exc

    def _check_composite_stop(self, task_id: int, stop_event, abort_event: threading.Event) -> None:
        if self._stop_events[task_id].is_set() or self._shutdown.is_set():
            self._raise_if_user_stopped(task_id)
        if abort_event.is_set():
            raise InternalAbort()

    def _download_single(self, task_id: int, url: str, destination: Path,
                         part_path: Path, probed_total: int) -> None:
        existing = part_path.stat().st_size if part_path.exists() else 0
        headers = {"User-Agent": APP_USER_AGENT, "Accept-Encoding": "identity"}
        if existing:
            headers["Range"] = f"bytes={existing}-"
        try:
            with requests.get(url, headers=headers, stream=True, allow_redirects=True,
                              timeout=REQUEST_TIMEOUT) as response:
                if response.status_code == 416 and existing and probed_total == existing:
                    os.replace(part_path, destination)
                    self._set_downloaded(task_id, existing, existing)
                    return
                response.raise_for_status()
                append = False
                if existing and response.status_code == 206:
                    content_range = response.headers.get("Content-Range", "")
                    match = re.match(r"bytes\s+(\d+)-\d+/(\d+|\*)", content_range.strip(), re.I)
                    if match and int(match.group(1)) == existing:
                        append = True
                    else:
                        raise DownloadError("Server returned an invalid resume range; retry the download.", retryable=False)
                # A 200 after a Range request means the server ignored Range. Restart
                # from byte zero and truncate the old partial to prevent duplicate data.
                total_header = response.headers.get("Content-Length")
                total = probed_total
                if response.status_code == 206:
                    cr = response.headers.get("Content-Range", "")
                    match = re.match(r"bytes\s+\d+-\d+/(\d+)", cr.strip(), re.I)
                    if match:
                        total = int(match.group(1))
                elif total_header and total_header.isdigit():
                    total = int(total_header)
                initial = existing if append else 0
                self._reset_progress(task_id, initial, total)
                mode = "ab" if append else "wb"
                with open(part_path, mode) as output:
                    for chunk in response.iter_content(chunk_size=CHUNK_SIZE):
                        self._raise_if_user_stopped(task_id)
                        if not chunk:
                            continue
                        if not self._acquire_limits(task_id, len(chunk), self._stop_events[task_id]):
                            self._raise_if_user_stopped(task_id)
                        output.write(chunk)
                        self._add_progress(task_id, len(chunk))
            final_size = part_path.stat().st_size if part_path.exists() else 0
            if total and final_size != total:
                raise DownloadError(f"Download incomplete: received {final_size} of {total} bytes.", retryable=True)
            os.replace(part_path, destination)
            self._set_downloaded(task_id, final_size, total or final_size)
        except requests.RequestException as exc:
            if self._stop_events[task_id].is_set():
                self._raise_if_user_stopped(task_id)
            raise DownloadError(str(exc), retryable=self._is_retryable(exc)) from exc

    def _acquire_limits(self, task_id: int, amount: int, stop_event) -> bool:
        if not self._global_limiter.acquire(amount, stop_event):
            return False
        limiter = self._task_limiters.get(task_id)
        if limiter and not limiter.acquire(amount, stop_event):
            return False
        return True

    def _reset_progress(self, task_id: int, downloaded: int, total: int) -> None:
        with self._lock:
            task = self._tasks[task_id]
            task.downloaded = int(downloaded)
            task.total = int(total or 0)
            task.speed_bps = 0.0
            self._last_speed[task_id] = (time.monotonic(), task.downloaded)
            self._persist(task)

    def _add_progress(self, task_id: int, amount: int) -> None:
        now = time.monotonic()
        with self._lock:
            task = self._tasks[task_id]
            task.downloaded += int(amount)
            previous_time, previous_bytes = self._last_speed.get(task_id, (now, task.downloaded))
            elapsed = now - previous_time
            if elapsed >= 0.4:
                task.speed_bps = max(0.0, (task.downloaded - previous_bytes) / elapsed)
                self._last_speed[task_id] = (now, task.downloaded)
            # Persist often enough to recover after a crash without writing every chunk.
            if elapsed >= 1.0:
                self._persist(task)

    def _set_downloaded(self, task_id: int, downloaded: int, total: int) -> None:
        with self._lock:
            task = self._tasks[task_id]
            task.downloaded = int(downloaded)
            task.total = int(total or downloaded)
            task.speed_bps = 0.0
            self._persist(task)

    @staticmethod
    def _is_retryable(exc: Exception) -> bool:
        if isinstance(exc, requests.exceptions.HTTPError):
            response = getattr(exc, "response", None)
            return bool(response is not None and (response.status_code in (408, 425, 429) or response.status_code >= 500))
        return isinstance(exc, (requests.exceptions.Timeout, requests.exceptions.ConnectionError,
                                requests.exceptions.ChunkedEncodingError, requests.exceptions.ContentDecodingError))

    @staticmethod
    def _delete_temporary_files(task: DownloadTask) -> None:
        try:
            task.part_path.unlink(missing_ok=True)
            shutil.rmtree(DownloadEngine._parts_dir(task.destination), ignore_errors=True)
        except OSError:
            pass

    def shutdown(self, timeout: float = 8.0) -> None:
        if self._shutdown.is_set():
            return
        with self._lock:
            for task_id in list(self._active):
                self._stop_reasons[task_id] = "pause"
                self._stop_events[task_id].set()
        self._shutdown.set()
        self._wake.set()
        deadline = time.monotonic() + max(0.0, timeout)
        for thread in list(self._threads.values()):
            thread.join(max(0.0, deadline - time.monotonic()))
        self._scheduler.join(max(0.0, deadline - time.monotonic()))
        with self._db_lock:
            self._db.close()
