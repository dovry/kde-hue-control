#!/usr/bin/env python3
"""KDE Hue tray controller with saved settings and Wayland idle dimming."""

import json
import os
import shlex
import shutil
import signal
import subprocess
import sys
import threading
from pathlib import Path

from PyQt6.QtCore import Qt, QTimer, QUrl
from PyQt6.QtGui import QAction, QIcon, QDesktopServices
from PyQt6.QtWidgets import (
    QApplication, QCheckBox, QFrame, QHBoxLayout, QLabel, QLineEdit,
    QMenu, QPushButton, QSlider, QSystemTrayIcon, QVBoxLayout, QWidget,
    QSpinBox, QStyle, QMessageBox, QToolButton, QDialog, QInputDialog, QScrollArea
)

APP_DIR = Path.home() / ".config" / "hue-tray"
CONFIG_FILE = APP_DIR / "settings.json"
IDLE_MARKER = APP_DIR / "idle-state"
SWAYIDLE_LOG = APP_DIR / "swayidle.log"
LOG_MAX_BYTES = 1024 * 1024
DEFAULT_MAX_VISIBLE_BULBS = 4
MAX_VISIBLE_BULBS_LIMIT = 20

DEFAULTS = {
    "log_backups": 3,
    "max_visible_bulbs": DEFAULT_MAX_VISIBLE_BULBS,
    "idle_seconds": 60,
    "minimum_brightness": 20,
    "fade_seconds": 2,
    "global_auto": True,
    "bridge_ip": "",
    "bulb_settings": {},
}


def load_config():
    APP_DIR.mkdir(parents=True, exist_ok=True)
    data = {}
    if CONFIG_FILE.exists():
        try:
            data = json.loads(CONFIG_FILE.read_text())
        except (OSError, json.JSONDecodeError):
            print("Warning: settings file could not be read; using defaults", flush=True)
    merged = DEFAULTS.copy()
    if isinstance(data, dict):
        merged.update(data)
    if not isinstance(merged.get("bulb_settings"), dict):
        merged["bulb_settings"] = {}
    # Migrate per-bulb Auto dim preferences from the previous build.
    old_auto = data.get("bulb_auto_dim", {}) if isinstance(data, dict) else {}
    if isinstance(old_auto, dict):
        for light_id, enabled in old_auto.items():
            merged["bulb_settings"].setdefault(str(light_id), {})
            merged["bulb_settings"][str(light_id)].setdefault("auto_dim", bool(enabled))
    return merged


def save_config(config):
    APP_DIR.mkdir(parents=True, exist_ok=True)
    temp = CONFIG_FILE.with_suffix(".json.tmp")
    temp.write_text(json.dumps(config, indent=2))
    temp.replace(CONFIG_FILE)


class RollingLog:
    def __init__(self, path, backups, max_bytes=LOG_MAX_BYTES):
        self.path = path
        self.max_bytes = max_bytes
        self.lock = threading.Lock()
        self.set_backups(backups)
        with self.lock:
            if self.path.exists() and self.path.stat().st_size >= self.max_bytes:
                self.rotate()

    def archive(self, number):
        return self.path.with_name(f"{self.path.name}.{number}")

    def set_backups(self, count):
        with self.lock:
            self.backups = count
            for path in self.path.parent.glob(f"{self.path.name}.*"):
                suffix = path.name.rsplit(".", 1)[-1]
                if suffix.isdigit() and int(suffix) > count:
                    path.unlink(missing_ok=True)

    def rotate(self):
        if self.backups:
            self.archive(self.backups).unlink(missing_ok=True)
            for number in range(self.backups - 1, 0, -1):
                source = self.archive(number)
                if source.exists():
                    source.replace(self.archive(number + 1))
            if self.path.exists():
                self.path.replace(self.archive(1))
        else:
            self.path.unlink(missing_ok=True)

    def write(self, data):
        with self.lock:
            while data:
                size = self.path.stat().st_size if self.path.exists() else 0
                if size >= self.max_bytes:
                    self.rotate()
                    size = 0
                length = min(len(data), self.max_bytes - size)
                with self.path.open("ab") as stream:
                    stream.write(data[:length])
                data = data[length:]

    def drain(self, pipe):
        with pipe:
            while True:
                chunk = pipe.read(8192)
                if not chunk:
                    break
                try:
                    self.write(chunk)
                except OSError as exc:
                    print(f"swayidle log write failed: {exc}", file=sys.stderr)


class BulbRow(QFrame):
    def __init__(self, light_id, light, prefs, on_change):
        super().__init__()
        self.light_id = str(light_id)
        self.light = light
        self.on_change = on_change
        self.setObjectName("BulbRow")
        layout = QVBoxLayout(self)
        layout.setContentsMargins(10, 8, 10, 8)
        layout.setSpacing(6)

        top = QHBoxLayout()
        self.bridge_name = str(prefs["name"])
        self.name_label = QLabel(str(prefs.get("custom_name", "")).strip() or self.bridge_name)
        self.name_label.setObjectName("BulbName")
        self.auto = QCheckBox("Auto dim")
        self.auto.setChecked(bool(prefs.get("auto_dim", True)))
        self.auto.stateChanged.connect(self.changed)
        self.power = QPushButton("On" if light.on else "Off")
        self.power.setCheckable(True)
        self.power.setChecked(bool(light.on))
        self.power.clicked.connect(self.power_changed)
        top.addWidget(self.name_label)
        rename = QToolButton(self)
        rename.setIcon(QIcon.fromTheme("document-edit"))
        if rename.icon().isNull():
            rename.setText("Rename")
        rename.setToolTip("Rename bulb")
        rename.setAccessibleName("Rename bulb")
        rename.clicked.connect(self.rename_bulb)
        top.addWidget(rename)
        top.addStretch(1)
        top.addWidget(self.auto)
        top.addWidget(self.power)
        layout.addLayout(top)

        bottom = QHBoxLayout()
        self.slider = QSlider(Qt.Orientation.Horizontal)
        self.slider.setRange(1, 100)
        try:
            actual = max(1, min(100, round(int(light.brightness) * 100 / 254)))
        except Exception:
            actual = 100
        self.slider.setValue(max(1, min(100, int(prefs.get("brightness", actual)))))
        self.slider.valueChanged.connect(self.value_changed)
        self.slider_timer = QTimer(self)
        self.slider_timer.setSingleShot(True)
        self.slider_timer.setInterval(120)
        self.slider_timer.timeout.connect(self.apply_brightness)
        self.slider.sliderReleased.connect(self.commit_brightness)
        self.value = QLabel(f"{self.slider.value()}%")
        self.value.setMinimumWidth(38)
        self.value.setAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
        bottom.addWidget(self.slider, 1)
        bottom.addWidget(self.value)
        layout.addLayout(bottom)

    def rename_bulb(self):
        name, accepted = QInputDialog.getText(
            self, "Rename bulb", "Custom name (blank uses Hue name):",
            text=self.name_label.text()
        )
        if accepted:
            self.on_change(self.light_id, self.slider.value(), self.auto.isChecked(), ("rename", name.strip()))

    def value_changed(self, value):
        self.value.setText(f"{value}%")
        self.slider_timer.start()

    def commit_brightness(self):
        if self.slider_timer.isActive():
            self.slider_timer.stop()
            self.apply_brightness()

    def changed(self, *_):
        self.on_change(self.light_id, self.slider.value(), self.auto.isChecked(), None)

    def apply_brightness(self):
        self.on_change(self.light_id, self.slider.value(), self.auto.isChecked(), "brightness")

    def power_changed(self, checked):
        self.power.setText("On" if checked else "Off")
        self.on_change(self.light_id, self.slider.value(), self.auto.isChecked(), ("power", checked))


class HuePopup(QWidget):
    def __init__(self, tray, config):
        super().__init__(None)
        self.tray = tray
        self.config = config
        self.bridge = None
        self.rows = []
        self.is_idle = False
        self.dimmed_ids = set()
        self.swayidle = None
        self.log_thread = None
        try:
            backups = max(0, min(100, int(config.get("log_backups", 3))))
        except (ValueError, TypeError):
            backups = 3
        self.config["log_backups"] = backups
        try:
            visible_bulbs = int(config.get("max_visible_bulbs", DEFAULT_MAX_VISIBLE_BULBS))
        except (ValueError, TypeError, OverflowError):
            visible_bulbs = DEFAULT_MAX_VISIBLE_BULBS
        self.config["max_visible_bulbs"] = max(1, min(MAX_VISIBLE_BULBS_LIMIT, visible_bulbs))
        self.rolling_log = RollingLog(SWAYIDLE_LOG, backups)
        self.setWindowTitle("Hue Control")
        # Keep the exact window type and show behavior from the working prototype.
        self.setWindowFlags(Qt.WindowType.Tool)
        self.setMinimumWidth(360)
        self.build_ui()
        self.apply_style()
        self.update_bulb_scroll_height()

        self.idle_poll = QTimer(self)
        self.idle_poll.timeout.connect(self.check_idle_marker)
        self.idle_poll.start(350)


    def build_ui(self):
        root = QVBoxLayout(self)
        root.setContentsMargins(14, 12, 14, 12)
        root.setSpacing(10)

        header = QHBoxLayout()
        title = QLabel("Hue Control")
        title.setObjectName("Title")
        self.status = QLabel("Not connected")
        self.status.setObjectName("Status")
        header.addWidget(title)
        header.addStretch(1)
        header.addWidget(self.status)
        cog = QToolButton(self)
        cog.setObjectName("SettingsCog")
        cog.setIcon(QIcon.fromTheme("settings-configure"))
        if cog.icon().isNull():
            cog.setText("⚙")
        cog.setToolTip("Settings")
        cog.setAccessibleName("Settings")
        cog.clicked.connect(self.show_settings)
        header.addWidget(cog)
        root.addLayout(header)

        self.settings_dialog = QDialog(self)
        self.settings_dialog.setWindowTitle("Hue Control Settings")
        self.settings_dialog.setMinimumWidth(420)
        settings_root = QVBoxLayout(self.settings_dialog)
        settings_root.addWidget(QLabel("Hue Bridge"))
        bridge_line = QHBoxLayout()
        bridge_line.addWidget(QLabel("Bridge IP"))
        self.bridge_ip = QLineEdit(self.config.get("bridge_ip", ""))
        self.bridge_ip.setPlaceholderText("e.g. 192.168.1.100")
        bridge_line.addWidget(self.bridge_ip, 1)
        self.connect_btn = QPushButton("Connect")
        self.connect_btn.clicked.connect(lambda: self.connect_bridge())
        bridge_line.addWidget(self.connect_btn)
        settings_root.addLayout(bridge_line)
        settings_root.addWidget(QLabel("Appearance"))
        self.max_visible_bulbs_spin = self.add_spin_row(
            settings_root, "Maximum visible bulbs", self.config["max_visible_bulbs"],
            1, MAX_VISIBLE_BULBS_LIMIT, "bulbs"
        )
        self.max_visible_bulbs_spin.valueChanged.connect(self.save_max_visible_bulbs)
        settings_root.addWidget(QLabel("Configuration files"))
        self.add_file_controls(settings_root, CONFIG_FILE)
        self.add_file_controls(settings_root, Path.home() / ".python_hue")
        settings_root.addWidget(QLabel("Diagnostics"))
        self.add_file_controls(settings_root, SWAYIDLE_LOG)
        self.log_backups_spin = self.add_spin_row(settings_root, "Old log files to keep", self.config["log_backups"], 0, 100, "files")
        self.log_backups_spin.valueChanged.connect(self.save_log_retention)
        log_hint = QLabel("Logs rotate at 1 MiB. Zero keeps only the current log.")
        log_hint.setWordWrap(True)
        settings_root.addWidget(log_hint)
        hint = QLabel("External configuration changes take effect after restarting. Close the app before editing settings to avoid overwriting changes.")
        hint.setWordWrap(True)
        hint.setObjectName("Note")
        settings_root.addWidget(hint)
        close_btn = QPushButton("Close")
        close_btn.clicked.connect(self.settings_dialog.hide)
        settings_root.addWidget(close_btn)

        global_line = QHBoxLayout()
        global_line.addWidget(QLabel("Automatic dimming"))
        self.global_auto = QCheckBox("Enabled")
        self.global_auto.setChecked(bool(self.config.get("global_auto", True)))
        self.global_auto.stateChanged.connect(self.persist)
        global_line.addStretch(1)
        global_line.addWidget(self.global_auto)
        root.addLayout(global_line)

        divider = QFrame()
        divider.setFrameShape(QFrame.Shape.HLine)
        divider.setObjectName("Divider")
        root.addWidget(divider)

        bulbs_section = self.add_collapsible(root, "INDIVIDUAL BULBS", "bulbs_expanded")
        self.bulb_scroll = QScrollArea()
        self.bulb_scroll.setWidgetResizable(True)
        self.bulb_scroll.setFrameShape(QFrame.Shape.NoFrame)
        self.bulb_scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.bulb_scroll.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAsNeeded)
        self.bulb_scroll.setAlignment(Qt.AlignmentFlag.AlignTop)
        bulb_content = QWidget()
        self.bulb_container = QVBoxLayout(bulb_content)
        self.bulb_container.setContentsMargins(0, 0, 0, 0)
        self.bulb_container.setAlignment(Qt.AlignmentFlag.AlignTop)
        self.bulb_scroll.setWidget(bulb_content)
        bulbs_section.addWidget(self.bulb_scroll)
        self.bulb_container.setSpacing(8)
        self.empty_label = QLabel("Connect to your Hue Bridge to load your bulbs.")
        self.empty_label.setObjectName("Note")
        self.bulb_container.addWidget(self.empty_label)
        self.update_bulb_scroll_height()

        divider2 = QFrame()
        divider2.setFrameShape(QFrame.Shape.HLine)
        divider2.setObjectName("Divider")
        root.addWidget(divider2)

        settings = self.add_collapsible(root, "DIMMING SETTINGS", "settings_expanded")
        self.idle_spin = self.add_spin_row(settings, "Dim after", self.config["idle_seconds"], 5, 3600, "sec")
        self.min_spin = self.add_spin_row(settings, "Minimum brightness", self.config["minimum_brightness"], 0, 100, "%")
        self.fade_spin = self.add_spin_row(settings, "Fade duration", self.config["fade_seconds"], 0, 3600, "sec")
        for spin in (self.idle_spin, self.min_spin, self.fade_spin):
            spin.valueChanged.connect(self.persist)

        footer = QHBoxLayout()
        self.note = QLabel("Connect to begin automatic dimming")
        self.note.setObjectName("Note")
        footer.addWidget(self.note)
        footer.addStretch(1)
        quit_btn = QPushButton("Quit")
        quit_btn.clicked.connect(QApplication.quit)
        footer.addWidget(quit_btn)
        root.addLayout(footer)

    def save_max_visible_bulbs(self, count):
        self.config["max_visible_bulbs"] = count
        self.update_bulb_scroll_height()
        QTimer.singleShot(0, self.adjustSize)
        try:
            save_config(self.config)
        except OSError as exc:
            QMessageBox.warning(self.settings_dialog, "Appearance", str(exc))

    def save_log_retention(self, count):
        try:
            self.rolling_log.set_backups(count)
            self.config["log_backups"] = count
            save_config(self.config)
        except OSError as exc:
            QMessageBox.warning(self.settings_dialog, "Log retention", str(exc))

    def show_settings(self):
        self.settings_dialog.show()
        self.settings_dialog.raise_()
        self.settings_dialog.activateWindow()

    def add_file_controls(self, layout, path):
        label = QLabel(str(path))
        label.setWordWrap(True)
        label.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        layout.addWidget(label)
        row = QHBoxLayout()
        location = QPushButton("Open location")
        location.clicked.connect(lambda: self.open_file_location(path))
        editor = QPushButton("Open in editor")
        editor.clicked.connect(lambda: self.open_in_editor(path))
        row.addWidget(location)
        row.addWidget(editor)
        layout.addLayout(row)

    def open_file_location(self, path):
        if not QDesktopServices.openUrl(QUrl.fromLocalFile(str(path.parent))):
            QMessageBox.warning(self.settings_dialog, "Open location", f"Could not open {path.parent}")

    def open_in_editor(self, path):
        if not path.is_file():
            QMessageBox.information(self.settings_dialog, "File unavailable", f"File does not exist yet:\n{path}")
            return
        try:
            desktop_id = subprocess.check_output(
                ["xdg-mime", "query", "default", "text/plain"],
                text=True, timeout=5
            ).strip()
            if not desktop_id:
                raise RuntimeError("No default text editor is configured in KDE.")
            launcher = shutil.which("kioclient6") or shutil.which("kioclient5") or shutil.which("kioclient")
            gtk_launch = shutil.which("gtk-launch")
            if gtk_launch:
                subprocess.Popen([gtk_launch, desktop_id, str(path)])
            elif launcher:
                subprocess.Popen([launcher, "exec", str(path), "text/plain"])
            else:
                raise RuntimeError("No desktop application launcher was found.")
        except (OSError, subprocess.SubprocessError, RuntimeError) as exc:
            QMessageBox.warning(self.settings_dialog, "Open in editor", str(exc))

    def add_collapsible(self, parent, title, key):
        button = QToolButton(self)
        button.setObjectName("SectionToggle")
        button.setText(title)
        button.setCheckable(True)
        button.setToolButtonStyle(Qt.ToolButtonStyle.ToolButtonTextBesideIcon)
        parent.addWidget(button)
        content = QWidget(self)
        layout = QVBoxLayout(content)
        layout.setContentsMargins(0, 0, 0, 0)
        parent.addWidget(content)
        expanded = bool(self.config.get(key, True))
        button.setChecked(expanded)
        content.setVisible(expanded)
        button.setArrowType(Qt.ArrowType.DownArrow if expanded else Qt.ArrowType.RightArrow)

        def toggle(checked):
            content.setVisible(checked)
            button.setArrowType(Qt.ArrowType.DownArrow if checked else Qt.ArrowType.RightArrow)
            self.config[key] = checked
            save_config(self.config)
            QTimer.singleShot(0, self.adjustSize)

        button.toggled.connect(toggle)
        return layout

    def add_spin_row(self, parent, label, value, minimum, maximum, suffix):
        line = QHBoxLayout()
        line.addWidget(QLabel(label))
        line.addStretch(1)
        spin = QSpinBox()
        spin.setRange(minimum, maximum)
        spin.setValue(int(value))
        spin.setSuffix(f" {suffix}")
        spin.setFixedWidth(105)
        line.addWidget(spin)
        parent.addLayout(line)
        return spin

    def auto_connect_saved_bridge(self):
        if self.config.get("bridge_ip"):
            self.connect_bridge(silent=True)

    def connect_bridge(self, silent=False):
        try:
            from phue import Bridge
        except Exception as exc:
            self.status.setText("phue unavailable")
            if not silent:
                QMessageBox.critical(self, "Hue library unavailable", f"Could not import phue: {exc}\n\nActivate your virtual environment and run: pip install phue")
            return
        ip = self.bridge_ip.text().strip()
        if not ip:
            if not silent:
                QMessageBox.warning(self, "Hue Bridge", "Enter your Hue Bridge IP address.")
            return
        self.connect_btn.setEnabled(False)
        self.status.setText("Connecting…")
        QApplication.processEvents()
        try:
            bridge = Bridge(ip)
            bridge.connect()
            lights = bridge.get_light_objects("id")
            if not lights:
                raise RuntimeError("No lights were found on this Bridge.")
            self.bridge = bridge
            self.config["bridge_ip"] = ip
            self.populate_bulbs(lights)
            save_config(self.config)
            self.status.setText(f"Connected · {len(lights)} bulbs")
            self.start_idle_monitor()
        except Exception as exc:
            self.bridge = None
            self.status.setText("Connection failed")
            self.stop_idle_monitor()
            if not silent:
                QMessageBox.critical(
                    self, "Could not connect to Hue Bridge",
                    f"{exc}\n\nIf this is the first connection, press the physical link button on the Bridge and try again."
                )
            else:
                self.note.setText(f"Saved Bridge connection failed: {exc}")
            print(f"Hue Bridge connection failed: {exc}", file=sys.stderr, flush=True)
        finally:
            self.connect_btn.setEnabled(True)

    def update_bulb_scroll_height(self):
        max_visible = self.config["max_visible_bulbs"]
        widgets = self.rows[:max_visible] or [self.empty_label]
        for widget in widgets:
            widget.ensurePolished()
        height = sum(widget.sizeHint().height() for widget in widgets)
        height += self.bulb_container.spacing() * (len(widgets) - 1)
        self.bulb_scroll.setFixedHeight(height + 2 * self.bulb_scroll.frameWidth())
        self.bulb_scroll.setVerticalScrollBarPolicy(
            Qt.ScrollBarPolicy.ScrollBarAlwaysOn if len(self.rows) > max_visible
            else Qt.ScrollBarPolicy.ScrollBarAsNeeded
        )
        self.bulb_scroll.verticalScrollBar().setValue(0)

    def populate_bulbs(self, lights):
        while self.bulb_container.count():
            item = self.bulb_container.takeAt(0)
            widget = item.widget()
            if widget is not None:
                widget.deleteLater()
        self.rows = []
        prefs_map = self.config.setdefault("bulb_settings", {})
        for light_id, light in lights.items():
            key = str(light_id)
            prefs = prefs_map.setdefault(key, {})
            # Carry forward the prior version's Auto dim preference if present.
            old_map = self.config.get("bulb_auto_dim", {})
            if "auto_dim" not in prefs and isinstance(old_map, dict) and key in old_map:
                prefs["auto_dim"] = bool(old_map[key])
            try:
                actual_pct = max(1, min(100, round(int(light.brightness) * 100 / 254)))
            except Exception:
                actual_pct = 100
            if "brightness" not in prefs:
                prefs["brightness"] = actual_pct
            prefs["name"] = light.name
            row = BulbRow(light_id, light, prefs, self.bulb_changed)
            self.rows.append(row)
            self.bulb_container.addWidget(row)
            # Restore the saved slider level to the bulb on reconnect.
            self.set_brightness(row, row.slider.value(), fade=False)
        self.update_bulb_scroll_height()
        QTimer.singleShot(0, self.adjustSize)
        save_config(self.config)

    def bulb_changed(self, light_id, brightness, auto_dim, action):
        key = str(light_id)
        prefs = self.config.setdefault("bulb_settings", {}).setdefault(key, {})
        if isinstance(action, tuple) and action[0] == "rename":
            name = action[1].strip()
            if name:
                prefs["custom_name"] = name
            else:
                prefs.pop("custom_name", None)
            save_config(self.config)
            row = next((r for r in self.rows if r.light_id == key), None)
            if row is not None:
                row.name_label.setText(name or row.bridge_name)
            return
        prefs["brightness"] = int(brightness)
        prefs["auto_dim"] = bool(auto_dim)
        save_config(self.config)
        row = next((r for r in self.rows if r.light_id == key), None)
        if row is None or self.bridge is None:
            return

        try:
            if action == "brightness":
                if key in self.dimmed_ids:
                    self.restore_bulb(row)
                else:
                    self.set_brightness(row, brightness, fade=False)
            elif isinstance(action, tuple) and action[0] == "power":
                self.dimmed_ids.discard(key)
                row.light.on = bool(action[1])
                if action[1] and self.is_idle and self.global_auto.isChecked() and auto_dim:
                    self.dim_bulb(row)
            elif action is None:
                if self.is_idle:
                    if self.global_auto.isChecked() and auto_dim:
                        self.dim_bulb(row)
                    else:
                        self.restore_bulb(row)
                if self.bridge:
                    if self.idle_monitor_needed():
                        if self.swayidle is None or self.swayidle.poll() is not None:
                            self.start_idle_monitor()
                    else:
                        self.stop_idle_monitor()
        except Exception as exc:
            self.status.setText("Update failed")
            print(f"Could not update bulb {key}: {exc}", file=sys.stderr, flush=True)

    def set_brightness(self, row, percent, fade=True):
        target = max(1, min(254, round(int(percent) * 254 / 100)))
        self.bridge.set_light(int(row.light_id), {
            "bri": target,
            "transitiontime": self.fade_spin.value() * 10 if fade else 0,
        })

    def dim_bulb(self, row):
        key = row.light_id
        if key not in self.dimmed_ids and not row.light.on:
            return
        percent = self.min_spin.value()
        command = {"transitiontime": self.fade_spin.value() * 10}
        if percent == 0:
            command["on"] = False
        else:
            command.update(on=True, bri=max(1, round(percent * 254 / 100)))
        self.bridge.set_light(int(key), command)
        self.dimmed_ids.add(key)

    def restore_bulb(self, row):
        key = row.light_id
        if key in self.dimmed_ids:
            self.bridge.set_light(int(key), {
                "on": True,
                "bri": max(1, round(row.slider.value() * 254 / 100)),
                "transitiontime": 15,
            })
            self.dimmed_ids.discard(key)

    def enter_idle(self):
        if self.is_idle:
            return
        self.is_idle = True
        if self.global_auto.isChecked():
            for row in self.rows:
                if row.auto.isChecked():
                    self.dim_bulb(row)
        self.note.setText("Idle detected · selected bulbs dimmed")

    def leave_idle(self):
        if not self.is_idle:
            return
        self.is_idle = False
        for row in self.rows:
            self.restore_bulb(row)
        self.note.setText("Activity detected · brightness restored")

    def check_idle_marker(self):
        try:
            state = IDLE_MARKER.read_text().strip()
        except OSError:
            state = ""
        if state == "idle":
            self.enter_idle()
        elif state == "active":
            self.leave_idle()
        if self.swayidle is not None and self.swayidle.poll() is not None:
            code = self.swayidle.returncode
            self.swayidle = None
            if self.config.get("global_auto", True) and any(p.get("auto_dim", True) for p in self.config.get("bulb_settings", {}).values()):
                self.note.setText(f"Idle monitor stopped (exit {code}); check swayidle.log")

    def idle_monitor_needed(self):
        return bool(self.config.get("global_auto", True)) and any(
            row.auto.isChecked() for row in self.rows
        )

    def start_idle_monitor(self):
        if self.swayidle is not None and self.swayidle.poll() is None and self.idle_monitor_needed():
            return
        self.stop_idle_monitor(restore=True)
        if not self.bridge or not self.idle_monitor_needed():
            self.note.setText("Automatic dimming is disabled")
            return
        bundled = Path(getattr(sys, "_MEIPASS", Path(__file__).parent)) / "bin" / "swayidle"
        swayidle = str(bundled) if bundled.is_file() else shutil.which("swayidle")
        if not swayidle:
            self.note.setText("Install swayidle for KDE Wayland idle detection")
            return
        try:
            IDLE_MARKER.unlink(missing_ok=True)
            marker_q = shlex.quote(str(IDLE_MARKER))
            idle_cmd = f"printf '%s' idle > {marker_q}"
            active_cmd = f"printf '%s' active > {marker_q}"
            # Isolate swayidle from any personal swayidle config so it only
            # runs the Hue callbacks managed by this application.
            sway_home = APP_DIR / "swayidle-home"
            sway_xdg = APP_DIR / "swayidle-xdg"
            sway_home.mkdir(parents=True, exist_ok=True)
            sway_xdg.mkdir(parents=True, exist_ok=True)
            child_env = os.environ.copy()
            child_env["HOME"] = str(sway_home)
            child_env["XDG_CONFIG_HOME"] = str(sway_xdg)
            self.swayidle = subprocess.Popen(
                [swayidle, "-d", "-w", "timeout", str(self.idle_spin.value()), idle_cmd, "resume", active_cmd],
                stdout=subprocess.PIPE, stderr=subprocess.STDOUT, env=child_env, bufsize=0
            )
            self.log_thread = threading.Thread(target=self.rolling_log.drain, args=(self.swayidle.stdout,), daemon=True)
            self.log_thread.start()
            self.note.setText(f"Idle monitor active · dim after {self.idle_spin.value()} sec")
        except Exception as exc:
            self.swayidle = None
            self.note.setText(f"Could not start idle monitor: {exc}")

    def stop_idle_monitor(self, restore=True):
        if self.swayidle is not None:
            try:
                self.swayidle.terminate()
                self.swayidle.wait(timeout=2)
            except Exception:
                try:
                    self.swayidle.kill()
                    self.swayidle.wait(timeout=2)
                except Exception:
                    pass
            self.swayidle = None
        if self.log_thread is not None:
            self.log_thread.join(timeout=0.5)
            self.log_thread = None
        IDLE_MARKER.unlink(missing_ok=True)
        if restore:
            self.leave_idle()

    def persist(self, *_):
        old_idle = self.config.get("idle_seconds", 60)
        old_global = bool(self.config.get("global_auto", True))
        self.config["idle_seconds"] = self.idle_spin.value()
        self.config["minimum_brightness"] = self.min_spin.value()
        self.config["fade_seconds"] = self.fade_spin.value()
        self.config["global_auto"] = self.global_auto.isChecked()
        save_config(self.config)

        global_now = self.global_auto.isChecked()
        if self.bridge and (old_idle != self.idle_spin.value() or old_global != global_now):
            if global_now:
                self.start_idle_monitor()
            else:
                self.stop_idle_monitor()
        if self.is_idle:
            if not global_now:
                self.leave_idle()
            else:
                for row in self.rows:
                    if row.auto.isChecked():
                        self.dim_bulb(row)

    def closeEvent(self, event):
        # Closing the popup (including its window-manager close button) should
        # behave like hiding it. The tray application owns the idle monitor,
        # which must keep running until the user chooses Quit.
        event.ignore()
        self.settings_dialog.hide()
        self.hide()

    def apply_style(self):
        self.setStyleSheet("""
            QWidget { background: #25272b; color: #eeeeee; font-size: 10pt; }
            QLabel#Title { font-size: 15pt; font-weight: 600; }
            QLabel#Status { color: #9fc9a5; font-size: 9pt; }
            QToolButton#SettingsCog { border: none; padding: 5px; font-size: 16pt; }
            QToolButton#SettingsCog:hover { background: #454950; border-radius: 4px; }
            QToolButton#SectionToggle { color: #aeb4bd; font-size: 8pt; font-weight: 700; border: none; padding: 4px; }
            QLabel#Section { color: #aeb4bd; font-size: 8pt; font-weight: 700; }
            QLabel#BulbName { font-weight: 600; }
            QLabel#Note { color: #aeb4bd; font-size: 8pt; }
            QFrame#BulbRow { background: #303339; border: 1px solid #41454d; border-radius: 8px; }
            QFrame#Divider { color: #454950; }
            QSlider::groove:horizontal { height: 6px; background: #4a4e56; border-radius: 3px; }
            QSlider::sub-page:horizontal { background: #e4b84f; border-radius: 3px; }
            QSlider::handle:horizontal { background: #f2cf75; width: 14px; margin: -5px 0; border-radius: 7px; }
            QCheckBox { spacing: 6px; }
            QCheckBox::indicator { width: 16px; height: 16px; }
            QSpinBox, QLineEdit { background: #353940; border: 1px solid #50555e; border-radius: 5px; padding: 4px; }
            QPushButton { background: #3b4048; border: 1px solid #555b65; border-radius: 6px; padding: 5px 12px; }
            QPushButton:hover { background: #4a505a; }
        """)

    def show_at_tray(self):
        # Preserve the known-working prototype behavior.
        self.adjustSize()
        self.show()
        self.raise_()
        self.activateWindow()


class TrayApp:
    def __init__(self, app):
        self.app = app
        self.config = load_config()
        icon = app.style().standardIcon(QStyle.StandardPixmap.SP_ComputerIcon)
        self.tray = QSystemTrayIcon(icon, app)
        self.tray.setToolTip("Hue Control")
        self.popup = HuePopup(self.tray, self.config)

        menu = QMenu()
        open_action = QAction("Open Hue Control")
        open_action.triggered.connect(self.popup.show_at_tray)
        menu.addAction(open_action)
        menu.addSeparator()
        quit_action = QAction("Quit")
        quit_action.triggered.connect(app.quit)
        menu.addAction(quit_action)
        self.tray.setContextMenu(menu)
        self.tray.activated.connect(self.activated)
        self.tray.show()

    def activated(self, reason):
        if reason != QSystemTrayIcon.ActivationReason.Context:
            if self.popup.isVisible():
                self.popup.hide()
            else:
                self.popup.show_at_tray()


def main():
    # swayidle invokes this short-lived helper to signal idle/resume events.
    if len(sys.argv) == 4 and sys.argv[1] == "--idle-event":
        try:
            Path(sys.argv[2]).write_text(sys.argv[3])
            return
        except OSError:
            return

    signal.signal(signal.SIGINT, signal.SIG_DFL)
    app = QApplication(sys.argv)
    app.setApplicationName("Hue Control")
    app.setQuitOnLastWindowClosed(False)

    interrupt_timer = QTimer()
    interrupt_timer.timeout.connect(lambda: None)
    interrupt_timer.start(250)

    if not QSystemTrayIcon.isSystemTrayAvailable():
        print("No system tray detected. Check that the KDE system tray is enabled.", flush=True)

    # Keep this reference alive; this is required for the working tray/window.
    tray_app = TrayApp(app)
    app.aboutToQuit.connect(tray_app.popup.stop_idle_monitor)
    print("Starting Qt event loop", flush=True)

    def show_gui():
        print("Startup timer fired", flush=True)
        tray_app.popup.show_at_tray()
        print(
            f"GUI visible: {tray_app.popup.isVisible()} "
            f"Geometry: {tray_app.popup.geometry()}", flush=True
        )

    QTimer.singleShot(2000, show_gui)
    # Attempt reconnect after the window has appeared, using saved Bridge IP.
    QTimer.singleShot(2600, tray_app.popup.auto_connect_saved_bridge)
    sys.exit(app.exec())


if __name__ == "__main__":
    main()
