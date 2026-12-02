import os, sys, sqlite3, time, threading, urllib.parse
from pathlib import Path
from datetime import datetime
import requests
from PySide6.QtCore import Qt, QThread, Signal
from PySide6.QtGui import QAction, QFont
from PySide6.QtWidgets import (
    QApplication, QMainWindow, QWidget, QVBoxLayout, QHBoxLayout, QLabel,
    QPushButton, QLineEdit, QTableWidget, QTableWidgetItem, QHeaderView,
    QFileDialog, QMessageBox, QProgressBar, QFrame, QAbstractItemView
)

APP_NAME = "MOIZ DOWNLOAD MANAGER"
APP_DIR = Path.home() / "AppData" / "Local" / "MoizDownloadManager"
APP_DIR.mkdir(parents=True, exist_ok=True)
DB_PATH = APP_DIR / "downloads.db"
DEFAULT_DIR = Path.home() / "Downloads" / "MDM"
DEFAULT_DIR.mkdir(parents=True, exist_ok=True)

STYLESHEET = """
QMainWindow, QWidget { background: #09090d; color: #f2f2f5; font-family: 'Segoe UI'; }
QLabel#brand { color: #ff3155; font-size: 23px; font-weight: 800; }
QLabel#muted { color: #92929e; }
QFrame#panel { background: #121219; border: 1px solid #252530; border-radius: 12px; }
QLineEdit { background: #171720; border: 1px solid #30303c; border-radius: 8px; padding: 11px; color: white; }
QLineEdit:focus { border: 1px solid #e3264d; }
QPushButton { background: #20202a; color: #f5f5f7; border: 1px solid #343440; border-radius: 8px; padding: 9px 15px; font-weight: 600; }
QPushButton:hover { background: #2a2a36; border-color: #e3264d; }
QPushButton#primary { background: #d91f45; border: 1px solid #f04462; }
QPushButton#primary:hover { background: #f02b52; }
QTableWidget { background: #111118; alternate-background-color: #15151e; border: 1px solid #292934; border-radius: 10px; gridline-color: #24242e; selection-background-color: #48202b; }
QHeaderView::section { background: #191922; color: #aaaab5; border: none; padding: 10px; font-weight: 700; }
QTableWidget::item { padding: 7px; }
QProgressBar { background: #252530; border: none; border-radius: 5px; height: 9px; text-align: center; }
QProgressBar::chunk { background: #e3264d; border-radius: 5px; }
"""

class Database:
    def __init__(self):
        self.conn = sqlite3.connect(DB_PATH)
        self.conn.execute("""CREATE TABLE IF NOT EXISTS downloads (
            id INTEGER PRIMARY KEY AUTOINCREMENT, url TEXT NOT NULL, filename TEXT NOT NULL,
            folder TEXT NOT NULL, status TEXT NOT NULL, downloaded INTEGER DEFAULT 0,
            total INTEGER DEFAULT 0, created TEXT NOT NULL)""")
        self.conn.commit()

    def add(self, url, filename, folder):
        cur = self.conn.execute("INSERT INTO downloads(url,filename,folder,status,created) VALUES(?,?,?,?,?)",
                                (url, filename, str(folder), "Queued", datetime.now().isoformat(timespec="seconds")))
        self.conn.commit(); return cur.lastrowid

    def update(self, did, **values):
        if not values: return
        keys = list(values)
        self.conn.execute("UPDATE downloads SET " + ",".join(k + "=?" for k in keys) + " WHERE id=?",
                          [values[k] for k in keys] + [did])
        self.conn.commit()

    def all(self):
        return self.conn.execute("SELECT id,url,filename,folder,status,downloaded,total FROM downloads ORDER BY id DESC").fetchall()

class DownloadWorker(QThread):
    progress = Signal(int, int, float)
    status = Signal(str)
    finished_result = Signal(str)

    def __init__(self, url, destination, offset=0):
        super().__init__()
        self.url, self.destination, self.offset = url, Path(destination), offset
        self.pause_requested = threading.Event()
        self.cancel_requested = threading.Event()

    def pause(self): self.pause_requested.set()
    def cancel(self): self.cancel_requested.set()

    def run(self):
        try:
            headers = {"User-Agent": "Mozilla/5.0 MDM/1.0"}
            if self.offset:
                headers["Range"] = f"bytes={self.offset}-"
            with requests.get(self.url, headers=headers, stream=True, timeout=(15, 30), allow_redirects=True) as r:
                if self.offset and r.status_code != 206:
                    # Server ignored Range: restart safely rather than append duplicate bytes.
                    self.offset = 0
                r.raise_for_status()
                content_range = r.headers.get("Content-Range", "")
                if r.status_code == 206 and "/" in content_range:
                    try: total = int(content_range.rsplit("/", 1)[1])
                    except ValueError: total = self.offset + int(r.headers.get("Content-Length", 0))
                else:
                    total = int(r.headers.get("Content-Length", 0))
                mode = "ab" if self.offset and r.status_code == 206 else "wb"
                downloaded = self.offset if mode == "ab" else 0
                started = time.monotonic(); last_emit = started; last_bytes = downloaded
                self.status.emit("Downloading")
                with open(self.destination, mode) as f:
                    for chunk in r.iter_content(chunk_size=256 * 1024):
                        if self.cancel_requested.is_set():
                            self.status.emit("Cancelled"); self.finished_result.emit("cancelled"); return
                        if self.pause_requested.is_set():
                            self.status.emit("Paused"); self.finished_result.emit("paused"); return
                        if chunk:
                            f.write(chunk); downloaded += len(chunk)
                            now = time.monotonic()
                            if now - last_emit >= 0.35:
                                speed = (downloaded - last_bytes) / max(now - last_emit, 0.001)
                                self.progress.emit(downloaded, total, speed)
                                last_emit, last_bytes = now, downloaded
                self.progress.emit(downloaded, total, 0)
                self.status.emit("Completed"); self.finished_result.emit("completed")
        except requests.exceptions.RequestException as e:
            self.status.emit("Error")
            self.finished_result.emit(str(e))
        except Exception as e:
            self.status.emit("Error"); self.finished_result.emit(str(e))

class MainWindow(QMainWindow):
    def __init__(self):
        super().__init__()
        self.setWindowTitle(APP_NAME)
        self.resize(1120, 720)
        self.db = Database(); self.workers = {}; self.rows = {}
        self.build_ui(); self.load_rows()

    def build_ui(self):
        root = QWidget(); self.setCentralWidget(root)
        layout = QVBoxLayout(root); layout.setContentsMargins(26, 22, 26, 22); layout.setSpacing(16)
        top = QHBoxLayout()
        brand = QLabel("MOIZ DOWNLOAD MANAGER"); brand.setObjectName("brand")
        subtitle = QLabel("Fast • Simple • In your control"); subtitle.setObjectName("muted")
        titlecol = QVBoxLayout(); titlecol.addWidget(brand); titlecol.addWidget(subtitle)
        top.addLayout(titlecol); top.addStretch()
        self.folder_btn = QPushButton("Choose Folder"); self.folder_btn.clicked.connect(self.choose_folder)
        top.addWidget(self.folder_btn); layout.addLayout(top)

        panel = QFrame(); panel.setObjectName("panel"); p = QVBoxLayout(panel); p.setContentsMargins(16, 16, 16, 16)
        row = QHBoxLayout()
        self.url_input = QLineEdit(); self.url_input.setPlaceholderText("Paste a direct download URL (https://...)")
        self.url_input.returnPressed.connect(self.add_download)
        add = QPushButton("＋  Add Download"); add.setObjectName("primary"); add.clicked.connect(self.add_download)
        row.addWidget(self.url_input, 1); row.addWidget(add); p.addLayout(row)
        self.folder_label = QLabel(f"Save location: {DEFAULT_DIR}"); self.folder_label.setObjectName("muted")
        p.addWidget(self.folder_label); layout.addWidget(panel)

        stats = QHBoxLayout()
        self.total_label = QLabel("0 downloads"); self.active_label = QLabel("0 active"); self.done_label = QLabel("0 completed")
        for w in (self.total_label, self.active_label, self.done_label):
            w.setObjectName("muted"); stats.addWidget(w)
        stats.addStretch(); layout.addLayout(stats)

        self.table = QTableWidget(0, 5)
        self.table.setHorizontalHeaderLabels(["FILE", "STATUS", "PROGRESS", "SPEED", "ACTIONS"])
        self.table.horizontalHeader().setSectionResizeMode(0, QHeaderView.Stretch)
        self.table.horizontalHeader().setSectionResizeMode(1, QHeaderView.ResizeToContents)
        self.table.horizontalHeader().setSectionResizeMode(2, QHeaderView.Stretch)
        self.table.horizontalHeader().setSectionResizeMode(3, QHeaderView.ResizeToContents)
        self.table.horizontalHeader().setSectionResizeMode(4, QHeaderView.ResizeToContents)
        self.table.verticalHeader().setVisible(False); self.table.setAlternatingRowColors(True)
        self.table.setSelectionBehavior(QAbstractItemView.SelectRows); self.table.setEditTriggers(QAbstractItemView.NoEditTriggers)
        layout.addWidget(self.table, 1)
        bottom = QHBoxLayout()
        note = QLabel("V1.0 • HTTP/HTTPS downloads • Pause & resume • Local download history")
        note.setObjectName("muted"); bottom.addWidget(note); bottom.addStretch()
        clear = QPushButton("Clear Completed"); clear.clicked.connect(self.clear_completed); bottom.addWidget(clear)
        layout.addLayout(bottom)

    def choose_folder(self):
        folder = QFileDialog.getExistingDirectory(self, "Choose download folder", str(DEFAULT_DIR))
        if folder:
            self.download_dir = Path(folder); self.folder_label.setText(f"Save location: {folder}")

    def add_download(self):
        url = self.url_input.text().strip()
        parsed = urllib.parse.urlparse(url)
        if parsed.scheme not in ("http", "https") or not parsed.netloc:
            QMessageBox.warning(self, "Invalid URL", "Please enter a valid HTTP or HTTPS direct download URL."); return
        name = urllib.parse.unquote(Path(parsed.path).name) or "downloaded_file"
        name = "".join(c for c in name if c not in '<>:\\"/|?*') or "downloaded_file"
        folder = getattr(self, "download_dir", DEFAULT_DIR)
        dest = folder / name
        if dest.exists():
            stem, suffix, n = dest.stem, dest.suffix, 1
            while (folder / f"{stem} ({n}){suffix}").exists(): n += 1
            name = f"{stem} ({n}){suffix}"; dest = folder / name
        did = self.db.add(url, name, folder)
        self.url_input.clear(); self.load_rows(); self.start_download(did, url, dest, 0)

    def load_rows(self):
        records = self.db.all(); self.table.setRowCount(len(records)); self.rows = {}
        active = done = 0
        for i, rec in enumerate(records):
            did, url, filename, folder, status, downloaded, total = rec; self.rows[did] = i
            if status == "Downloading": active += 1
            if status == "Completed": done += 1
            self.table.setItem(i, 0, QTableWidgetItem(filename))
            self.table.setItem(i, 1, QTableWidgetItem(status))
            bar = QProgressBar(); bar.setTextVisible(False); bar.setRange(0, 100)
            bar.setValue(int(downloaded * 100 / total) if total else (100 if status == "Completed" else 0))
            self.table.setCellWidget(i, 2, bar)
            self.table.setItem(i, 3, QTableWidgetItem("—"))
            actions = QWidget(); ar = QHBoxLayout(actions); ar.setContentsMargins(2, 2, 2, 2); ar.setSpacing(5)
            if status in ("Queued", "Paused", "Error"):
                b = QPushButton("Resume" if downloaded else "Start"); b.clicked.connect(lambda checked=False, x=did: self.resume_download(x)); ar.addWidget(b)
            elif status == "Downloading":
                b = QPushButton("Pause"); b.clicked.connect(lambda checked=False, x=did: self.pause_download(x)); ar.addWidget(b)
            elif status == "Completed":
                b = QPushButton("Open"); b.clicked.connect(lambda checked=False, x=did: self.open_file(x)); ar.addWidget(b)
            self.table.setCellWidget(i, 4, actions)
        self.total_label.setText(f"{len(records)} downloads"); self.active_label.setText(f"{active} active"); self.done_label.setText(f"{done} completed")

    def start_download(self, did, url, dest, offset):
        self.db.update(did, status="Downloading")
        worker = DownloadWorker(url, dest, offset); self.workers[did] = worker
        worker.progress.connect(lambda d, t, s, x=did: self.on_progress(x, d, t, s))
        worker.status.connect(lambda st, x=did: self.on_status(x, st))
        worker.finished_result.connect(lambda result, x=did: self.on_finished(x, result))
        worker.start(); self.load_rows()

    def resume_download(self, did):
        rec = next((r for r in self.db.all() if r[0] == did), None)
        if not rec: return
        _, url, filename, folder, status, downloaded, total = rec
        dest = Path(folder) / filename
        offset = dest.stat().st_size if dest.exists() else 0
        self.start_download(did, url, dest, offset)

    def pause_download(self, did):
        worker = self.workers.get(did)
        if worker: worker.pause()

    def on_progress(self, did, downloaded, total, speed):
        self.db.update(did, downloaded=downloaded, total=total, status="Downloading")
        row = self.rows.get(did)
        if row is not None:
            bar = self.table.cellWidget(row, 2)
            if bar: bar.setValue(int(downloaded * 100 / total) if total else 0)
            self.table.setItem(row, 3, QTableWidgetItem(f"{speed/1024/1024:.2f} MB/s" if speed else "—"))

    def on_status(self, did, status):
        self.db.update(did, status=status); self.load_rows()

    def on_finished(self, did, result):
        worker = self.workers.pop(did, None)
        if result not in ("completed", "paused", "cancelled"):
            self.db.update(did, status="Error")
            QMessageBox.warning(self, "Download error", str(result))
        elif result == "completed":
            rec = next((r for r in self.db.all() if r[0] == did), None)
            if rec:
                path = Path(rec[3]) / rec[2]
                size = path.stat().st_size if path.exists() else 0
                self.db.update(did, downloaded=size, total=size, status="Completed")
        self.load_rows()

    def open_file(self, did):
        rec = next((r for r in self.db.all() if r[0] == did), None)
        if rec:
            path = Path(rec[3]) / rec[2]
            if path.exists(): os.startfile(path)

    def clear_completed(self):
        self.db.conn.execute("DELETE FROM downloads WHERE status='Completed'"); self.db.conn.commit(); self.load_rows()

    def closeEvent(self, event):
        running = [w for w in self.workers.values() if w.isRunning()]
        if running:
            for w in running: w.pause()
            for w in running: w.wait(3000)
        event.accept()

def main():
    app = QApplication(sys.argv); app.setStyle("Fusion"); app.setStyleSheet(STYLESHEET)
    font = QFont("Segoe UI", 10); app.setFont(font)
    window = MainWindow(); window.show(); sys.exit(app.exec())

if __name__ == "__main__": main()
