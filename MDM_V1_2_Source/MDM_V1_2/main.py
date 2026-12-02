from __future__ import annotations

import os
import sys
import re
from pathlib import Path
from urllib.parse import urlparse, parse_qs, unquote


from PySide6.QtCore import Qt, QTimer, QUrl, QProcess
from PySide6.QtGui import QColor, QDesktopServices, QFont, QPainter, QPen, QIcon, QPixmap
from PySide6.QtWidgets import (
    QApplication, QComboBox, QDoubleSpinBox, QFileDialog, QFrame, QHBoxLayout,
    QHeaderView, QLabel, QLineEdit, QMainWindow, QMessageBox, QPushButton,
    QProgressBar, QSpinBox, QTabWidget, QTableWidget, QTableWidgetItem, QSplashScreen,
    QVBoxLayout, QWidget, QAbstractItemView,
)

from mdm.engine import CATEGORIES, DownloadEngine, DownloadTask

APP_NAME = "MOIZ DOWNLOAD MANAGER"
APP_DIR = Path.home() / "AppData" / "Local" / "MoizDownloadManager"
APP_DIR.mkdir(parents=True, exist_ok=True)
DB_PATH = APP_DIR / "downloads.db"
DEFAULT_DIR = Path.home() / "Downloads" / "MDM"
DEFAULT_DIR.mkdir(parents=True, exist_ok=True)

STYLESHEET = """
QMainWindow, QWidget { background:#09090d; color:#f3f3f6; font-family:'Segoe UI'; }
QLabel#brand { color:#ff3155; font-size:25px; font-weight:850; letter-spacing:1px; }
QLabel#muted { color:#9696a4; }
QLabel#section { color:#f1f1f4; font-size:13px; font-weight:700; }
QFrame#panel { background:#121219; border:1px solid #292934; border-radius:13px; }
QLineEdit, QComboBox, QSpinBox, QDoubleSpinBox { background:#191922; border:1px solid #343440; border-radius:8px; padding:8px 10px; color:#fff; min-height:20px; }
QLineEdit:focus, QComboBox:focus, QSpinBox:focus, QDoubleSpinBox:focus { border:1px solid #e3264d; }
QComboBox QAbstractItemView { background:#191922; color:#fff; selection-background-color:#642238; }
QPushButton { background:#20202a; color:#f5f5f7; border:1px solid #383844; border-radius:8px; padding:8px 13px; font-weight:650; }
QPushButton:hover { background:#2b2b37; border-color:#e3264d; }
QPushButton#primary { background:#d91f45; border:1px solid #f04462; }
QPushButton#primary:hover { background:#f02b52; }
QPushButton#small { padding:5px 8px; font-size:11px; }
QTabWidget::pane { border:1px solid #292934; border-radius:10px; top:-1px; background:#111118; }
QTabBar::tab { background:#171720; color:#a6a6b2; border:1px solid #292934; padding:9px 14px; margin-right:4px; border-top-left-radius:8px; border-top-right-radius:8px; }
QTabBar::tab:selected { background:#321722; color:#fff; border-color:#a92545; }
QTableWidget { background:#111118; alternate-background-color:#15151e; border:0; gridline-color:#252530; selection-background-color:#48202b; selection-color:#fff; }
QHeaderView::section { background:#191922; color:#aaaab5; border:0; padding:10px 6px; font-weight:750; }
QTableWidget::item { padding:5px; }
QProgressBar { background:#292934; border:0; border-radius:5px; height:9px; text-align:center; }
QProgressBar::chunk { background:#e3264d; border-radius:5px; }
"""


def fmt_bytes(value: int) -> str:
    if value < 0:
        return "—"
    units = ("B", "KB", "MB", "GB", "TB")
    amount = float(value)
    for unit in units:
        if amount < 1024 or unit == units[-1]:
            return f"{amount:.1f} {unit}"
        amount /= 1024
    return f"{amount:.1f} TB"


def fmt_speed(value: float) -> str:
    if value <= 0:
        return "—"
    return f"{fmt_bytes(int(value))}/s"


def fmt_eta(seconds: int | None) -> str:
    if seconds is None:
        return "—"
    seconds = max(0, seconds)
    if seconds >= 3600:
        return f"{seconds // 3600}h {(seconds % 3600) // 60}m"
    if seconds >= 60:
        return f"{seconds // 60}m {seconds % 60}s"
    return f"{seconds}s"


class SpeedGauge(QWidget):
    def __init__(self):
        super().__init__()
        self.speed_bps = 0.0
        self.setMinimumSize(220, 118)
        self.setMaximumHeight(132)

    def set_speed(self, speed_bps: float):
        self.speed_bps = max(0.0, speed_bps)
        self.update()

    def paintEvent(self, event):
        painter = QPainter(self)
        painter.setRenderHint(QPainter.Antialiasing)
        rect = self.rect().adjusted(12, 8, -12, -5)
        arc = rect.adjusted(13, 5, -13, -8)
        painter.setPen(QPen(QColor("#34343f"), 10, Qt.SolidLine, Qt.RoundCap))
        painter.drawArc(arc, 180 * 16, -180 * 16)
        # Dynamic scale keeps the needle useful on both slow and fast connections.
        max_speed = max(5 * 1024 * 1024, self.speed_bps * 1.25)
        ratio = min(1.0, self.speed_bps / max_speed)
        painter.setPen(QPen(QColor("#e3264d"), 10, Qt.SolidLine, Qt.RoundCap))
        painter.drawArc(arc, 180 * 16, int(-180 * 16 * ratio))
        cx = rect.center().x()
        cy = rect.bottom() - 8
        radius = min(rect.width() * 0.42, rect.height() * 0.9)
        import math
        angle = math.pi * (1.0 - ratio)
        nx = cx + radius * math.cos(angle)
        ny = cy - radius * math.sin(angle)
        painter.setPen(QPen(QColor("#ff5575"), 3, Qt.SolidLine, Qt.RoundCap))
        painter.drawLine(int(cx), int(cy), int(nx), int(ny))
        painter.setBrush(QColor("#ff5575"))
        painter.setPen(Qt.NoPen)
        painter.drawEllipse(int(cx - 5), int(cy - 5), 10, 10)
        painter.setPen(QColor("#ffffff"))
        painter.setFont(QFont("Segoe UI", 13, QFont.Bold))
        painter.drawText(rect.adjusted(0, 25, 0, -18), Qt.AlignHCenter | Qt.AlignVCenter, fmt_speed(self.speed_bps))
        painter.setPen(QColor("#9a9aa7"))
        painter.setFont(QFont("Segoe UI", 8, QFont.DemiBold))
        painter.drawText(rect.adjusted(0, 48, 0, -2), Qt.AlignHCenter | Qt.AlignVCenter, "LIVE DOWNLOAD SPEED")


class MainWindow(QMainWindow):
    def __init__(self):
        super().__init__()
        self.setWindowTitle(f"{APP_NAME} — V1.2")
        icon_path = Path(__file__).with_name("mdm_icon.ico")
        if icon_path.exists(): self.setWindowIcon(QIcon(str(icon_path)))
        self.resize(1420, 850)
        self.setMinimumSize(1120, 700)
        self.download_dir = DEFAULT_DIR
        self.engine = DownloadEngine(DB_PATH, max_concurrent=3, default_connections=4)
        self.tables: dict[str, QTableWidget] = {}
        self.youtube_processes = []
        self._build_ui()
        self._setup_clipboard_detection()
        self.timer = QTimer(self)
        self.timer.timeout.connect(self.refresh)
        self.timer.start(500)
        self.refresh()

    def _build_ui(self):
        central = QWidget()
        self.setCentralWidget(central)
        root = QVBoxLayout(central)
        root.setContentsMargins(24, 20, 24, 16)
        root.setSpacing(13)

        header = QHBoxLayout()
        title_col = QVBoxLayout()
        brand = QLabel("MOIZ DOWNLOAD MANAGER")
        brand.setObjectName("brand")
        subtitle = QLabel("V1.2  •  Smart capture  •  YouTube handoff  •  Multi-connection engine")
        subtitle.setObjectName("muted")
        title_col.addWidget(brand)
        title_col.addWidget(subtitle)
        header.addLayout(title_col)
        header.addStretch()
        self.gauge = SpeedGauge()
        header.addWidget(self.gauge)
        self.folder_button = QPushButton("Choose Folder")
        self.folder_button.clicked.connect(self.choose_folder)
        header.addWidget(self.folder_button, alignment=Qt.AlignVCenter)
        root.addLayout(header)

        add_panel = QFrame()
        add_panel.setObjectName("panel")
        add_layout = QVBoxLayout(add_panel)
        add_layout.setContentsMargins(15, 13, 15, 13)
        add_layout.setSpacing(9)
        url_row = QHBoxLayout()
        self.url_input = QLineEdit()
        self.url_input.setPlaceholderText("Paste a direct URL or YouTube video link…")
        self.url_input.returnPressed.connect(self.add_download)
        self.add_button = QPushButton("＋  Add Download")
        self.add_button.setObjectName("primary")
        self.add_button.clicked.connect(self.add_download)
        url_row.addWidget(self.url_input, 1)
        url_row.addWidget(self.add_button)
        add_layout.addLayout(url_row)

        options_row = QHBoxLayout()
        self.category_combo = QComboBox()
        self.category_combo.addItem("Auto category", "Auto")
        for category in CATEGORIES:
            self.category_combo.addItem(category, category)
        self.connection_spin = QSpinBox()
        self.connection_spin.setRange(1, 16)
        self.connection_spin.setValue(4)
        self.connection_spin.setToolTip("HTTP byte-range connections for this download (when supported by the server).")
        self.job_limit_spin = QDoubleSpinBox()
        self.job_limit_spin.setRange(0, 1000)
        self.job_limit_spin.setDecimals(2)
        self.job_limit_spin.setSingleStep(0.25)
        self.job_limit_spin.setSuffix(" MB/s")
        self.job_limit_spin.setSpecialValueText("Unlimited")
        options_row.addWidget(QLabel("Category"))
        options_row.addWidget(self.category_combo)
        options_row.addSpacing(10)
        options_row.addWidget(QLabel("Connections"))
        options_row.addWidget(self.connection_spin)
        options_row.addSpacing(10)
        options_row.addWidget(QLabel("Per-download limit"))
        options_row.addWidget(self.job_limit_spin)
        options_row.addStretch()
        self.folder_label = QLabel(f"Save to: {self.download_dir}")
        self.folder_label.setObjectName("muted")
        options_row.addWidget(self.folder_label)
        add_layout.addLayout(options_row)
        root.addWidget(add_panel)

        settings = QFrame()
        settings.setObjectName("panel")
        settings_row = QHBoxLayout(settings)
        settings_row.setContentsMargins(14, 9, 14, 9)
        settings_row.addWidget(QLabel("QUEUE SETTINGS"))
        settings_row.addSpacing(8)
        settings_row.addWidget(QLabel("Simultaneous downloads"))
        self.concurrent_spin = QSpinBox()
        self.concurrent_spin.setRange(1, 12)
        self.concurrent_spin.setValue(3)
        self.concurrent_spin.valueChanged.connect(self.engine.set_max_concurrent)
        settings_row.addWidget(self.concurrent_spin)
        settings_row.addSpacing(12)
        settings_row.addWidget(QLabel("Default connections"))
        self.default_connections_spin = QSpinBox()
        self.default_connections_spin.setRange(1, 16)
        self.default_connections_spin.setValue(4)
        self.default_connections_spin.valueChanged.connect(self.engine.set_default_connections)
        settings_row.addWidget(self.default_connections_spin)
        settings_row.addSpacing(12)
        settings_row.addWidget(QLabel("Global speed limit"))
        self.global_limit_spin = QDoubleSpinBox()
        self.global_limit_spin.setRange(0, 2000)
        self.global_limit_spin.setDecimals(2)
        self.global_limit_spin.setSingleStep(0.5)
        self.global_limit_spin.setSuffix(" MB/s")
        self.global_limit_spin.setSpecialValueText("Unlimited")
        self.global_limit_spin.valueChanged.connect(lambda v: self.engine.set_global_limit(int(v * 1024 * 1024)))
        settings_row.addWidget(self.global_limit_spin)
        settings_row.addStretch()
        self.stats_label = QLabel("0 downloads  •  0 active  •  0 completed")
        self.stats_label.setObjectName("muted")
        settings_row.addWidget(self.stats_label)
        root.addWidget(settings)

        self.tabs = QTabWidget()
        for category in ("All",) + CATEGORIES:
            table = self._create_table()
            self.tables[category] = table
            self.tabs.addTab(table, category)
        root.addWidget(self.tabs, 1)

        # Persistent compact download showbar, similar to a mini transfer dock.
        self.showbar = QFrame(); self.showbar.setObjectName("panel")
        showbar_layout = QHBoxLayout(self.showbar); showbar_layout.setContentsMargins(12,7,12,7)
        self.showbar_title = QLabel("DOWNLOAD BAR  •  Waiting for downloads")
        self.showbar_title.setObjectName("muted")
        self.showbar_progress = QProgressBar(); self.showbar_progress.setFixedWidth(210); self.showbar_progress.setRange(0,100); self.showbar_progress.setValue(0)
        self.showbar_speed = QLabel("—")
        self.showbar_speed.setMinimumWidth(95)
        showbar_layout.addWidget(self.showbar_title,1); showbar_layout.addWidget(self.showbar_progress); showbar_layout.addWidget(self.showbar_speed)
        root.addWidget(self.showbar)

        footer = QHBoxLayout()
        self.footer_label = QLabel("HTTP/HTTPS  •  Range-aware acceleration  •  Pause/resume  •  Automatic retry  •  Local history")
        self.footer_label.setObjectName("muted")
        footer.addWidget(self.footer_label)
        footer.addStretch()
        pause_all = QPushButton("Pause Active")
        pause_all.clicked.connect(self.pause_active)
        footer.addWidget(pause_all)
        cancel_queue = QPushButton("Cancel Queued")
        cancel_queue.clicked.connect(self.engine.cancel_all_queued)
        footer.addWidget(cancel_queue)
        clear = QPushButton("Clear Completed")
        clear.clicked.connect(self.clear_completed)
        footer.addWidget(clear)
        root.addLayout(footer)
        credit = QLabel("DEVELOPED BY MOIZ AHMAD  •  V1.2")
        credit.setAlignment(Qt.AlignRight)
        credit.setObjectName("muted")
        root.addWidget(credit)

    def _create_table(self) -> QTableWidget:
        table = QTableWidget(0, 8)
        table.setHorizontalHeaderLabels(["FILE", "STATUS", "PROGRESS", "SIZE", "SPEED", "ETA", "CONNECTIONS", "ACTIONS"])
        header = table.horizontalHeader()
        header.setSectionResizeMode(0, QHeaderView.Stretch)
        for column in (1, 3, 4, 5, 6, 7):
            header.setSectionResizeMode(column, QHeaderView.ResizeToContents)
        header.setSectionResizeMode(2, QHeaderView.ResizeToContents)
        table.verticalHeader().setVisible(False)
        table.setAlternatingRowColors(True)
        table.setSelectionBehavior(QAbstractItemView.SelectRows)
        table.setEditTriggers(QAbstractItemView.NoEditTriggers)
        table.setShowGrid(False)
        table.setWordWrap(False)
        return table

    def _setup_clipboard_detection(self):
        self._last_clipboard_url = ""
        QApplication.clipboard().dataChanged.connect(self._clipboard_changed)

    def _clipboard_changed(self):
        value = QApplication.clipboard().text().strip()
        if value.startswith(("https://", "http://")) and value != self._last_clipboard_url:
            self._last_clipboard_url = value
            # Avoid unsolicited downloads: offer the detected URL in the input box.
            self.url_input.setText(value)
            self.url_input.setPlaceholderText("Link detected from clipboard — press Add Download")

    def receive_protocol_url(self, raw_url: str):
        try:
            parsed = urlparse(raw_url)
            params = parse_qs(parsed.query)
            url = params.get("url", [""])[0]
            kind = params.get("kind", ["http"])[0]
            if url:
                self.url_input.setText(unquote(url))
                if kind == "youtube" or self._is_youtube_url(url):
                    self.start_youtube_download(url)
                else:
                    self.add_download()
        except Exception as exc:
            QMessageBox.warning(self, "MDM link error", str(exc))

    @staticmethod
    def _is_youtube_url(url: str) -> bool:
        host = (urlparse(url).hostname or "").lower()
        return host in ("youtube.com", "www.youtube.com", "m.youtube.com", "youtu.be", "www.youtu.be")

    def start_youtube_download(self, url: str):
        if not self._is_youtube_url(url):
            QMessageBox.warning(self, "YouTube downloader", "Please enter a valid YouTube video URL.")
            return
        program = "yt-dlp"
        process = QProcess(self)
        process.setWorkingDirectory(str(self.download_dir))
        process.setProgram(program)
        process.setArguments(["--newline", "--no-playlist", "-f", "bv*+ba/b", "--merge-output-format", "mp4", "-o", str(self.download_dir / "%(title).160B [%(id)s].%(ext)s"), url])
        process.readyReadStandardOutput.connect(lambda p=process: self._youtube_output(p))
        process.readyReadStandardError.connect(lambda p=process: self._youtube_output(p, True))
        process.finished.connect(lambda code, status, p=process: self._youtube_finished(p, code))
        self.youtube_processes.append(process)
        self.showbar_title.setText("YOUTUBE  •  Preparing video download…")
        self.showbar_progress.setRange(0,0)
        process.start()
        if not process.waitForStarted(2500):
            self.youtube_processes.remove(process)
            QMessageBox.warning(self, "yt-dlp not found", "Install yt-dlp with: py -m pip install -U yt-dlp\nThen restart MDM. FFmpeg is recommended for merging video + audio.")
            self.showbar_title.setText("YOUTUBE  •  yt-dlp unavailable")
            self.showbar_progress.setRange(0,100); self.showbar_progress.setValue(0)

    def _youtube_output(self, process, is_error=False):
        raw = bytes(process.readAllStandardError() if is_error else process.readAllStandardOutput()).decode(errors="replace")
        for line in raw.splitlines():
            match = re.search(r"(\d+(?:\.\d+)?)%", line)
            if match:
                self.showbar_progress.setRange(0,100); self.showbar_progress.setValue(min(100,int(float(match.group(1)))))
                self.showbar_title.setText("YOUTUBE  •  " + line.strip()[:100])
            elif line.strip() and ("ERROR:" in line or "Downloading" in line):
                self.showbar_title.setText("YOUTUBE  •  " + line.strip()[:100])

    def _youtube_finished(self, process, code):
        self.showbar_progress.setRange(0,100)
        self.showbar_progress.setValue(100 if code == 0 else 0)
        self.showbar_title.setText("YOUTUBE  •  Download complete" if code == 0 else f"YOUTUBE  •  Failed (exit {code})")
        self.showbar_speed.setText("yt-dlp")
        if process in self.youtube_processes: self.youtube_processes.remove(process)

    def choose_folder(self):
        folder = QFileDialog.getExistingDirectory(self, "Choose download folder", str(self.download_dir))
        if folder:
            self.download_dir = Path(folder)
            self.folder_label.setText(f"Save to: {folder}")

    def add_download(self):
        url = self.url_input.text().strip()
        if not url:
            return
        if self._is_youtube_url(url):
            self.start_youtube_download(url)
            self.url_input.clear()
            return
        category = self.category_combo.currentData()
        if category == "Auto":
            category = None
        try:
            task_id = self.engine.add_download(
                url, self.download_dir, category=category,
                connections=self.connection_spin.value(),
                speed_limit_bps=int(self.job_limit_spin.value() * 1024 * 1024),
            )
        except Exception as exc:
            QMessageBox.warning(self, "MDM — Cannot add download", str(exc))
            return
        self.url_input.clear()
        self.tabs.setCurrentIndex(0)
        self.refresh()

    def _action_button(self, text: str, callback, primary: bool = False) -> QPushButton:
        button = QPushButton(text)
        button.setObjectName("small")
        if primary:
            button.setStyleSheet("QPushButton{background:#7d1c35;border-color:#b72b4e;} QPushButton:hover{background:#a32345;}")
        button.clicked.connect(callback)
        return button

    def _fill_table(self, table: QTableWidget, tasks: list[DownloadTask]):
        table.setRowCount(len(tasks))
        for row, task in enumerate(tasks):
            file_item = QTableWidgetItem(task.filename)
            file_item.setToolTip(f"{task.url}\n{task.destination}")
            table.setItem(row, 0, file_item)
            status_item = QTableWidgetItem(task.status)
            if task.status == "Completed":
                status_item.setForeground(QColor("#69d69a"))
            elif task.status in ("Error", "Cancelled"):
                status_item.setForeground(QColor("#ff7187"))
            elif task.status in ("Downloading", "Retrying"):
                status_item.setForeground(QColor("#ffbf69"))
            table.setItem(row, 1, status_item)

            progress = QProgressBar()
            progress.setTextVisible(False)
            if task.total > 0:
                progress.setRange(0, 100)
                progress.setValue(int(task.percent or 0))
            elif task.status in ("Downloading", "Retrying"):
                progress.setRange(0, 0)
            else:
                progress.setRange(0, 100)
                progress.setValue(0)
            table.setCellWidget(row, 2, progress)
            size_text = f"{fmt_bytes(task.downloaded)} / {fmt_bytes(task.total)}" if task.total else fmt_bytes(task.downloaded)
            table.setItem(row, 3, QTableWidgetItem(size_text))
            table.setItem(row, 4, QTableWidgetItem(fmt_speed(task.speed_bps)))
            table.setItem(row, 5, QTableWidgetItem(fmt_eta(task.eta_seconds)))
            table.setItem(row, 6, QTableWidgetItem(str(task.connections)))

            actions = QWidget()
            action_layout = QHBoxLayout(actions)
            action_layout.setContentsMargins(3, 2, 3, 2)
            action_layout.setSpacing(4)
            if task.status in ("Downloading", "Retrying", "Queued"):
                action_layout.addWidget(self._action_button("Pause", lambda checked=False, i=task.id: self.engine.pause(i)))
                action_layout.addWidget(self._action_button("Cancel", lambda checked=False, i=task.id: self.engine.cancel(i)))
            elif task.status in ("Paused", "Pausing"):
                action_layout.addWidget(self._action_button("Resume", lambda checked=False, i=task.id: self.engine.resume(i), True))
                action_layout.addWidget(self._action_button("Cancel", lambda checked=False, i=task.id: self.engine.cancel(i)))
            elif task.status in ("Error", "Cancelled"):
                action_layout.addWidget(self._action_button("Retry", lambda checked=False, i=task.id: self.engine.retry(i), True))
            elif task.status == "Completed":
                action_layout.addWidget(self._action_button("Open", lambda checked=False, i=task.id: self.open_file(i), True))
            table.setCellWidget(row, 7, actions)
            if task.error:
                status_item.setToolTip(task.error)

    def refresh(self):
        tasks = self.engine.get_tasks()
        for category, table in self.tables.items():
            selected = tasks if category == "All" else [t for t in tasks if t.category == category]
            self._fill_table(table, selected)
            tab_index = 0 if category == "All" else list(CATEGORIES).index(category) + 1
            self.tabs.setTabText(tab_index, f"{category} ({len(selected)})")
        active = sum(t.status in ("Downloading", "Retrying", "Pausing") for t in tasks)
        completed = sum(t.status == "Completed" for t in tasks)
        queued = sum(t.status == "Queued" for t in tasks)
        total_speed = sum(t.speed_bps for t in tasks)
        self.stats_label.setText(f"{len(tasks)} downloads  •  {active} active  •  {queued} queued  •  {completed} completed")
        self.gauge.set_speed(total_speed)
        active_tasks = [t for t in tasks if t.status in ("Downloading", "Retrying", "Pausing")]
        if active_tasks:
            current = max(active_tasks, key=lambda t: t.speed_bps)
            self.showbar_title.setText(f"DOWNLOADING  •  {current.filename[:54]}")
            self.showbar_progress.setRange(0,100 if current.total else 0)
            if current.total: self.showbar_progress.setValue(int(current.percent or 0))
            self.showbar_speed.setText(fmt_speed(total_speed))
        elif not self.youtube_processes:
            self.showbar_title.setText(f"DOWNLOAD BAR  •  {completed} completed  •  {queued} queued")
            self.showbar_progress.setRange(0,100); self.showbar_progress.setValue(100 if completed else 0)
            self.showbar_speed.setText(fmt_speed(total_speed))

    def pause_active(self):
        for task in self.engine.get_tasks():
            if task.status in ("Downloading", "Retrying", "Queued"):
                self.engine.pause(task.id)

    def open_file(self, task_id: int):
        task = next((t for t in self.engine.get_tasks() if t.id == task_id), None)
        if task and task.destination.exists():
            QDesktopServices.openUrl(QUrl.fromLocalFile(str(task.destination)))
        elif task:
            QMessageBox.information(self, "File not found", str(task.destination))

    def clear_completed(self):
        self.engine.clear_completed()
        self.refresh()

    def closeEvent(self, event):
        self.timer.stop()
        for process in self.youtube_processes:
            process.terminate()
        self.engine.shutdown(timeout=8.0)
        event.accept()


def main():
    app = QApplication(sys.argv)
    app.setApplicationName(APP_NAME)
    app.setStyle("Fusion")
    app.setStyleSheet(STYLESHEET)
    app.setFont(QFont("Segoe UI", 9))
    icon_path = Path(__file__).with_name("mdm_icon.ico")
    if icon_path.exists(): app.setWindowIcon(QIcon(str(icon_path)))
    # Branded splash screen while the local database and engine initialize.
    splash_pix = QPixmap(560, 250); splash_pix.fill(QColor("#09090d"))
    painter = QPainter(splash_pix); painter.setPen(QColor("#e3264d")); painter.setFont(QFont("Segoe UI", 23, QFont.Bold)); painter.drawText(32,95,"MOIZ DOWNLOAD MANAGER")
    painter.setPen(QColor("#b5b5c0")); painter.setFont(QFont("Segoe UI", 10)); painter.drawText(34,130,"V1.2  •  SMART DOWNLOAD EXPERIENCE")
    painter.setPen(QColor("#e3264d")); painter.drawText(34,196,"Initializing download engine…"); painter.end()
    splash = QSplashScreen(splash_pix); splash.show(); app.processEvents()
    window = MainWindow()
    splash.finish(window)
    # A custom mdm:// protocol launch carries browser-captured links.
    for arg in sys.argv[1:]:
        if arg.lower().startswith("mdm://"):
            QTimer.singleShot(350, lambda a=arg: window.receive_protocol_url(a))
    window.show()
    sys.exit(app.exec())


if __name__ == "__main__":
    main()
