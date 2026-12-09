from __future__ import annotations

import csv
import ctypes
import logging
import math
import platform
import sys
import threading
from collections import deque
from datetime import datetime, timezone
from pathlib import Path
from typing import Any
from typing import TextIO

from PyQt6.QtCore import QPointF, QSettings, QSize, Qt, QTimer
from PyQt6.QtGui import (
    QAction,
    QActionGroup,
    QColor,
    QCloseEvent,
    QFont,
    QIcon,
    QPainter,
    QPen,
    QPixmap,
)
from PyQt6.QtWidgets import (
    QApplication,
    QFileDialog,
    QDialog,
    QDialogButtonBox,
    QDoubleSpinBox,
    QFrame,
    QFormLayout,
    QGridLayout,
    QGroupBox,
    QHeaderView,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QMainWindow,
    QMessageBox,
    QPushButton,
    QScrollArea,
    QSizePolicy,
    QSplitter,
    QStackedWidget,
    QTableWidget,
    QTableWidgetItem,
    QToolBar,
    QTreeWidget,
    QTreeWidgetItem,
    QVBoxLayout,
    QWidget,
)

from bridge import HardwareBridge
from monitoring import (
    CATEGORY_ORDER,
    Diagnostic,
    SensorReading,
    analyze_sensors,
    collect_sensor_readings,
    format_reading,
    hardware_category,
    iter_hardware,
)


LOGGER = logging.getLogger(__name__)
USER_ROLE = int(Qt.ItemDataRole.UserRole)

COLORS = {
    "surface": "#FFFFFF",
    "background": "#F3F4F6",
    "header": "#EFEFEF",
    "inset": "#C9C9C9",
    "hover": "#E5F3FF",
    "active": "#D7EBFB",
    "zebra": "#F5F5F5",
    "border": "#C9C9C9",
    "ink": "#2E2E2E",
    "muted": "#6D6D6D",
    "subtle": "#6D6D6D",
    "blue": "#2E7CD6",
    "intel": "#0071C5",
    "green": "#43A047",
    "teal": "#26A69A",
    "amber": "#EF8B3B",
    "danger": "#C42B1C",
    "warning": "#B54708",
}

SENSOR_HEADERS = ("Sensor Name", "Current", "Minimum", "Maximum", "Average")
DIAGNOSTIC_HEADERS = ("Severity", "Component", "Finding", "Recommendation")
NAV_CATEGORY_ORDER = (
    "CPU",
    "Motherboard",
    "RAM",
    "GPU",
    "Storage",
    "Network",
    "Other",
)


class Sparkline(QWidget):
    def __init__(
        self,
        color: str,
        parent: QWidget | None = None,
        size: tuple[int, int] = (96, 20),
    ) -> None:
        super().__init__(parent)
        self._color = QColor(color)
        self._values: list[float] = []
        self.setFixedSize(*size)

    def set_values(self, values: list[float]) -> None:
        self._values = values
        self.update()

    def paintEvent(self, _event: Any) -> None:
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, False)
        painter.fillRect(self.rect(), QColor(COLORS["surface"]))
        painter.setPen(QPen(QColor(COLORS["inset"]), 1))
        painter.drawRect(self.rect().adjusted(0, 0, -1, -1))
        if len(self._values) < 2:
            return

        plot = self.rect().adjusted(3, 3, -3, -3)
        low = min(self._values)
        high = max(self._values)
        span = high - low or 1.0
        points = [
            QPointF(
                plot.left() + index * plot.width() / (len(self._values) - 1),
                plot.bottom() - (value - low) * plot.height() / span,
            )
            for index, value in enumerate(self._values)
        ]
        painter.setPen(QPen(self._color, 1))
        for start, end in zip(points, points[1:]):
            painter.drawLine(start, end)


def _widget_item(
    text: str,
    alignment: Qt.AlignmentFlag,
    *,
    monospaced: bool = False,
) -> QTableWidgetItem:
    item = QTableWidgetItem(text)
    item.setTextAlignment(alignment)
    item.setFlags(item.flags() & ~Qt.ItemFlag.ItemIsEditable)
    if monospaced:
        item.setFont(QFont("Consolas", 9))
    return item


def _pixel_icon(kind: str) -> QIcon:
    pixmap = QPixmap(16, 16)
    pixmap.fill(QColor(0, 0, 0, 0))
    painter = QPainter(pixmap)
    painter.setRenderHint(QPainter.RenderHint.Antialiasing, False)

    def rect(x: int, y: int, width: int, height: int, color: str) -> None:
        painter.fillRect(x, y, width, height, QColor(color))

    if kind == "system":
        rect(1, 2, 14, 9, "#2563EB")
        rect(2, 3, 12, 7, "#DBEAFE")
        rect(6, 11, 4, 2, "#475569")
        rect(4, 13, 8, 1, "#334155")
    elif kind == "cpu":
        rect(3, 3, 10, 10, "#0068B5")
        rect(5, 5, 6, 6, "#93C5FD")
        for offset in (5, 8, 11):
            rect(offset, 1, 1, 2, "#D97706")
            rect(offset, 13, 1, 2, "#D97706")
            rect(1, offset, 2, 1, "#D97706")
            rect(13, offset, 2, 1, "#D97706")
    elif kind == "motherboard":
        rect(2, 2, 12, 12, "#15803D")
        rect(4, 4, 4, 4, "#FBBF24")
        rect(10, 4, 2, 6, "#334155")
        rect(4, 10, 4, 2, "#CBD5E1")
    elif kind == "memory":
        rect(1, 4, 14, 6, "#0F766E")
        for offset in (3, 7, 11):
            rect(offset, 5, 2, 4, "#1E293B")
        rect(2, 10, 12, 2, "#D97706")
    elif kind == "gpu":
        rect(1, 4, 14, 7, "#334155")
        rect(3, 5, 4, 5, "#14B8A6")
        rect(9, 5, 4, 5, "#14B8A6")
        rect(3, 11, 6, 2, "#D97706")
    elif kind == "storage":
        rect(2, 3, 12, 10, "#94A3B8")
        rect(3, 4, 10, 5, "#E2E8F0")
        rect(11, 10, 2, 2, "#16A34A")
    elif kind == "network":
        painter.setPen(QPen(QColor("#0067C0"), 2))
        painter.drawLine(4, 5, 11, 4)
        painter.drawLine(4, 5, 8, 12)
        painter.drawLine(11, 4, 8, 12)
        painter.setPen(Qt.PenStyle.NoPen)
        for x, y in ((2, 3), (9, 2), (6, 10)):
            painter.setBrush(QColor("#60A5FA"))
            painter.drawEllipse(x, y, 5, 5)
    elif kind == "sensors":
        rect(2, 10, 2, 4, "#0F766E")
        rect(6, 7, 2, 7, "#0F766E")
        rect(10, 4, 2, 10, "#0F766E")
        rect(14, 2, 1, 12, "#16A34A")
    elif kind == "summary":
        rect(3, 2, 10, 13, "#0067C0")
        rect(5, 4, 6, 1, "#FFFFFF")
        rect(5, 7, 2, 2, "#FFFFFF")
        rect(8, 8, 3, 1, "#FFFFFF")
        rect(5, 11, 6, 1, "#FFFFFF")
    elif kind == "report":
        rect(3, 1, 10, 14, "#FFFFFF")
        painter.setPen(QPen(QColor("#D97706"), 1))
        painter.drawRect(3, 1, 9, 13)
        painter.drawLine(5, 5, 10, 5)
        painter.drawLine(5, 8, 10, 8)
        painter.drawLine(5, 11, 9, 11)
    elif kind == "settings":
        painter.setPen(QPen(QColor("#4D4D4D"), 2))
        painter.setBrush(QColor("#E6E6E6"))
        painter.drawEllipse(3, 3, 10, 10)
        painter.setBrush(QColor("#4D4D4D"))
        painter.drawEllipse(6, 6, 4, 4)
    elif kind == "export":
        rect(2, 1, 12, 14, "#0067C0")
        rect(4, 2, 8, 4, "#FFFFFF")
        rect(5, 9, 6, 4, "#DCEBFA")
        rect(10, 2, 1, 3, "#334155")
    else:
        rect(3, 3, 10, 10, "#64748B")
        rect(5, 5, 6, 6, "#CBD5E1")

    painter.end()
    return QIcon(pixmap)


def _hardware_icon(category: str) -> QIcon:
    icon_names = {
        "CPU": "cpu",
        "Motherboard": "motherboard",
        "RAM": "memory",
        "GPU": "gpu",
        "Storage": "storage",
        "Network": "network",
    }
    return _pixel_icon(icon_names.get(category, "other"))


def _tree_expansion(tree: QTreeWidget) -> dict[str, bool]:
    expanded: dict[str, bool] = {}

    def visit(item: QTreeWidgetItem) -> None:
        key = item.data(0, USER_ROLE)
        if isinstance(key, str):
            expanded[key] = item.isExpanded()
        for index in range(item.childCount()):
            visit(item.child(index))

    for index in range(tree.topLevelItemCount()):
        visit(tree.topLevelItem(index))
    return expanded


class HardwareMonitorApp(QMainWindow):
    def __init__(self, bridge: HardwareBridge | None = None) -> None:
        super().__init__()
        self.bridge = bridge or HardwareBridge()
        self.snapshot: dict[str, Any] | None = None
        self.readings: list[SensorReading] = []
        self._history: dict[tuple[str, str, int], deque[float]] = {}
        self._tree_signature: tuple[tuple[str, str, str], ...] = ()
        self._sensor_tree_signature: tuple[
            tuple[str, str, str, str, str, int], ...
        ] = ()
        self._sensor_tree_items: dict[str, QTreeWidgetItem] = {}
        self._selected_filter: tuple[str, str | None] | None = None
        self._closing = False
        self._shutdown_complete = threading.Event()
        self._settings = QSettings("DiplomaHardwareMonitor", "HardwareMonitor")
        self._temperature_alert_c = self._settings.value(
            "diagnostics/temperatureAlertC", 85.0, type=float
        )
        if not math.isfinite(self._temperature_alert_c) or not (
            50.0 <= self._temperature_alert_c <= 110.0
        ):
            LOGGER.warning("Invalid temperature threshold in settings; using 85 °C")
            self._temperature_alert_c = 85.0
        self._logging_interval_ms = max(
            1500,
            min(60000, self._settings.value("logging/intervalMs", 1500, type=int)),
        )
        self._log_output: TextIO | None = None
        self._last_logged_timestamp: str | None = None
        self._diagnostics: list[Diagnostic] = []

        self.setWindowTitle("Hardware Monitor - Sensors")
        self.setWindowIcon(_pixel_icon("system"))
        self.resize(1104, 570)
        self.setMinimumSize(980, 570)
        self.setFont(QFont("Segoe UI", 9))
        self._apply_styles()
        self._build_toolbar()
        self._build_menu()
        self._build_layout()
        self._build_timers()

        try:
            self.bridge.start()
        except RuntimeError as exception:
            LOGGER.exception("Could not start the hardware bridge")
            self.statusBar().showMessage(f"Core unavailable: {exception}")

        self.refresh_timer.start()
        QTimer.singleShot(0, self._refresh)

    def _apply_styles(self) -> None:
        self.setStyleSheet(
            f"""
            QMainWindow, QWidget {{ background: {COLORS['background']}; color: {COLORS['ink']}; }}
            QMenuBar {{ background: {COLORS['background']}; border-bottom: 1px solid {COLORS['border']}; }}
            QMenuBar::item {{ padding: 3px 9px; }}
            QMenuBar::item:selected, QMenu::item:selected {{ background: {COLORS['active']}; }}
            QMenu {{ background: {COLORS['surface']}; border: 1px solid {COLORS['inset']}; }}
            QToolBar {{ background: {COLORS['background']}; border: 0; border-bottom: 1px solid {COLORS['inset']}; spacing: 3px; padding: 3px 6px; }}
            QToolButton {{ border: 1px solid transparent; padding: 2px 7px; }}
            QToolButton:hover {{ background: {COLORS['hover']}; border-color: {COLORS['inset']}; }}
            QToolButton:checked {{ background: {COLORS['active']}; border: 1px solid {COLORS['blue']}; font-weight: 600; }}
            QTreeWidget, QTableWidget {{ background: {COLORS['surface']}; alternate-background-color: {COLORS['zebra']}; border: 1px solid {COLORS['inset']}; gridline-color: {COLORS['border']}; selection-background-color: {COLORS['active']}; selection-color: {COLORS['ink']}; }}
            QTreeWidget::item:selected {{ background: {COLORS['active']}; border: 1px solid #8AB8E3; color: {COLORS['ink']}; }}
            QHeaderView::section {{ background: {COLORS['header']}; color: {COLORS['muted']}; border: 0; border-right: 1px solid {COLORS['border']}; border-bottom: 1px solid {COLORS['inset']}; padding: 2px 6px; font-weight: 600; }}
            QTreeWidget::item {{ height: 24px; padding: 0 2px; }}
            QGroupBox {{ background: {COLORS['background']}; border: 1px solid {COLORS['inset']}; margin-top: 0.8em; padding-top: 5px; }}
            QGroupBox::title {{ subcontrol-origin: margin; left: 8px; padding: 0 3px; }}
            QFrame#hardwarePane, QFrame#metadataPane {{ background: {COLORS['surface']}; border: 1px solid {COLORS['inset']}; }}
            QFrame#summarySection {{ background: {COLORS['background']}; border: 1px solid {COLORS['inset']}; }}
            QFrame#summaryHeader {{ background: {COLORS['header']}; border: 0; border-bottom: 1px solid {COLORS['inset']}; }}
            QFrame#summaryInset {{ background: {COLORS['surface']}; border: 1px solid {COLORS['inset']}; }}
            QTableWidget#summaryTable {{ border: 1px solid {COLORS['inset']}; }}
            QStatusBar {{ background: {COLORS['background']}; border-top: 1px solid {COLORS['inset']}; }}
            QSplitter::handle {{ background: {COLORS['inset']}; width: 4px; }}
            """
        )

    def _build_menu(self) -> None:
        menu_bar = self.menuBar()
        menu_bar.setFixedHeight(22)
        file_menu = menu_bar.addMenu("&File")
        export_action = QAction("Export CSV...", self)
        export_action.setIcon(_pixel_icon("export"))
        export_action.triggered.connect(self._export_csv)
        file_menu.addAction(export_action)
        file_menu.addSeparator()
        exit_action = QAction("Exit", self)
        exit_action.triggered.connect(self.close)
        file_menu.addAction(exit_action)

        view_menu = self.menuBar().addMenu("&View")
        view_menu.addAction(self.sensors_action)
        view_menu.addAction(self.summary_action)
        view_menu.addAction(self.report_action)

        tools_menu = self.menuBar().addMenu("&Tools")
        refresh_action = QAction("Refresh now", self)
        refresh_action.triggered.connect(self._refresh)
        tools_menu.addAction(refresh_action)
        tools_menu.addAction(self.reset_statistics_action)
        tools_menu.addAction(self.log_action)
        tools_menu.addSeparator()
        tools_menu.addAction(self.settings_action)

        help_menu = self.menuBar().addMenu("&Help")
        about_action = QAction("About", self)
        about_action.triggered.connect(self._show_about)
        help_menu.addAction(about_action)

    def _build_toolbar(self) -> None:
        toolbar = QToolBar("Main toolbar", self)
        toolbar.setMovable(False)
        toolbar.setFloatable(False)
        toolbar.setFixedHeight(30)
        toolbar.setContentsMargins(6, 0, 6, 0)
        toolbar.setIconSize(QSize(16, 16))
        toolbar.setToolButtonStyle(Qt.ToolButtonStyle.ToolButtonTextBesideIcon)
        self.addToolBar(toolbar)

        action_group = QActionGroup(self)
        action_group.setExclusive(True)
        self.sensors_action = QAction("Sensors", self, checkable=True)
        self.summary_action = QAction("Overview", self, checkable=True)
        self.report_action = QAction("Diagnostics", self, checkable=True)
        self.summary_action.setToolTip(
            "Live workload, telemetry coverage, and current findings"
        )
        self.report_action.setToolTip("View sensor alerts and recommendations")
        self.sensors_action.setIcon(_pixel_icon("sensors"))
        self.summary_action.setIcon(_pixel_icon("summary"))
        self.report_action.setIcon(_pixel_icon("report"))
        for action in (self.sensors_action, self.summary_action, self.report_action):
            action_group.addAction(action)
        toolbar.addAction(self.sensors_action)
        toolbar.addAction(self.summary_action)
        toolbar.addAction(self.report_action)
        self.settings_action = QAction("Settings", self)
        self.settings_action.setIcon(_pixel_icon("settings"))
        toolbar.addAction(self.settings_action)

        self.reset_statistics_action = QAction("Reset all sensor statistics", self)
        self.reset_statistics_action.triggered.connect(
            self._reset_sensor_statistics
        )
        self.log_action = QAction("Start CSV logging...", self)
        self.log_action.setCheckable(True)
        self.log_action.toggled.connect(self._set_sensor_logging)

        self.sensors_action.triggered.connect(
            lambda checked: self._show_page("sensors") if checked else None
        )
        self.summary_action.triggered.connect(
            lambda checked: self._show_page("summary") if checked else None
        )
        self.report_action.triggered.connect(
            lambda checked: self._show_page("diagnostics") if checked else None
        )
        self.settings_action.triggered.connect(self._show_settings)
        self.sensors_action.setChecked(True)

        spacer = QWidget()
        spacer.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Preferred)
        toolbar.addWidget(spacer)
        toolbar.addWidget(QLabel("Polling:"))
        self.polling_value = QLabel("1500 ms")
        self.polling_value.setStyleSheet(
            "font-family: Consolas, monospace; color: #1A1A1A;"
        )
        toolbar.addWidget(self.polling_value)

        toolbar.addSeparator()
        export_action = QAction("Export CSV", self)
        export_action.setIcon(_pixel_icon("export"))
        export_action.triggered.connect(self._export_csv)
        toolbar.addAction(export_action)

    def _build_layout(self) -> None:
        splitter = QSplitter(Qt.Orientation.Horizontal)
        splitter.setChildrenCollapsible(False)
        self.setCentralWidget(splitter)

        sidebar = QWidget()
        sidebar.setMinimumWidth(223)
        sidebar.setMaximumWidth(223)
        sidebar_layout = QVBoxLayout(sidebar)
        sidebar_layout.setContentsMargins(0, 0, 0, 0)
        sidebar_layout.setSpacing(0)

        hardware_group = QFrame()
        hardware_group.setObjectName("hardwarePane")
        hardware_layout = QVBoxLayout(hardware_group)
        hardware_layout.setContentsMargins(3, 3, 3, 3)
        self.navigation_tree = QTreeWidget()
        self.navigation_tree.setColumnCount(2)
        self.navigation_tree.setHeaderLabels(("Hardware", ""))
        self.navigation_tree.setHeaderHidden(True)
        self.navigation_tree.setHorizontalScrollBarPolicy(
            Qt.ScrollBarPolicy.ScrollBarAlwaysOff
        )
        self.navigation_tree.setColumnWidth(0, 170)
        self.navigation_tree.setColumnWidth(1, 48)
        self.navigation_tree.setUniformRowHeights(True)
        self.navigation_tree.itemClicked.connect(self._on_navigation_select)
        hardware_layout.addWidget(self.navigation_tree)
        sidebar_layout.addWidget(hardware_group, stretch=1)

        metadata_group = QFrame()
        metadata_group.setObjectName("metadataPane")
        metadata_group.setFixedHeight(52)
        metadata_layout = QVBoxLayout(metadata_group)
        metadata_layout.setContentsMargins(0, 0, 0, 0)
        metadata_layout.setSpacing(0)
        for label, value in (
            ("BIOS version", self._bios_version()),
            ("OS build", self._os_build()),
        ):
            row_widget = QWidget()
            row_widget.setFixedHeight(25)
            row_widget.setStyleSheet(
                f"background: {COLORS['zebra'] if label == 'OS build' else COLORS['surface']};"
            )
            row = QHBoxLayout(row_widget)
            row.setContentsMargins(8, 0, 8, 0)
            label_widget = QLabel(label)
            label_widget.setStyleSheet(f"color: {COLORS['subtle']};")
            value_widget = QLabel(value)
            value_widget.setAlignment(Qt.AlignmentFlag.AlignRight)
            value_widget.setStyleSheet("font-family: Consolas, monospace;")
            value_widget.setToolTip(value)
            value_widget.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
            row.addWidget(label_widget)
            row.addWidget(value_widget, stretch=1)
            metadata_layout.addWidget(row_widget)
        sidebar_layout.addWidget(metadata_group)
        splitter.addWidget(sidebar)

        self.pages = QStackedWidget()
        self.summary_page = self._build_summary_page()
        self.sensor_page = self._build_sensor_page()
        self.diagnostics_page = self._build_diagnostics_page()
        self.pages.addWidget(self.summary_page)
        self.pages.addWidget(self.sensor_page)
        self.pages.addWidget(self.diagnostics_page)
        self.pages.setCurrentWidget(self.sensor_page)
        splitter.addWidget(self.pages)
        splitter.setSizes((223, 877))
        self.statusBar().showMessage("Starting sensor core...")
        self.statusBar().setVisible(True)

    def _bios_version(self) -> str:
        if sys.platform != "win32":
            return "Unavailable"
        try:
            import winreg

            with winreg.OpenKey(
                winreg.HKEY_LOCAL_MACHINE,
                r"HARDWARE\DESCRIPTION\System\BIOS",
            ) as key:
                version, _ = winreg.QueryValueEx(key, "BIOSVersion")
        except (ImportError, OSError):
            return "Unavailable"
        if isinstance(version, (list, tuple)):
            return ", ".join(str(part) for part in version if part) or "Unavailable"
        return str(version) or "Unavailable"

    def _os_label(self) -> str:
        if platform.system() != "Windows":
            return platform.system() or "System"
        try:
            build = int(platform.version().rsplit(".", 1)[-1])
        except ValueError:
            return f"Windows {platform.release()}"
        return "Windows 11" if build >= 22000 else f"Windows {platform.release()}"

    def _os_build(self) -> str:
        if sys.platform != "win32":
            return platform.version() or "Unavailable"
        try:
            import winreg

            with winreg.OpenKey(
                winreg.HKEY_LOCAL_MACHINE,
                r"SOFTWARE\Microsoft\Windows NT\CurrentVersion",
            ) as key:
                build, _ = winreg.QueryValueEx(key, "CurrentBuild")
                try:
                    update_revision, _ = winreg.QueryValueEx(key, "UBR")
                except OSError:
                    return str(build)
        except (ImportError, OSError):
            return "Unavailable"
        return f"{build}.{update_revision}"

    def _physical_memory_label(self) -> str:
        if sys.platform != "win32":
            return ""

        class MemoryStatus(ctypes.Structure):
            _fields_ = [
                ("length", ctypes.c_ulong),
                ("memory_load", ctypes.c_ulong),
                ("total_physical", ctypes.c_ulonglong),
                ("available_physical", ctypes.c_ulonglong),
                ("total_page_file", ctypes.c_ulonglong),
                ("available_page_file", ctypes.c_ulonglong),
                ("total_virtual", ctypes.c_ulonglong),
                ("available_virtual", ctypes.c_ulonglong),
                ("available_extended_virtual", ctypes.c_ulonglong),
            ]

        status = MemoryStatus()
        status.length = ctypes.sizeof(MemoryStatus)
        if not ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(status)):
            return ""
        gibibytes = status.total_physical / (1024**3)
        return f"{gibibytes:.0f} GB"

    def _build_summary_page(self) -> QWidget:
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.Shape.NoFrame)
        content = QWidget()
        layout = QVBoxLayout(content)
        layout.setContentsMargins(8, 8, 8, 8)
        layout.setSpacing(10)
        scroll.setWidget(content)

        status_panel = QFrame()
        status_panel.setObjectName("summarySection")
        status_layout = QVBoxLayout(status_panel)
        status_layout.setContentsMargins(12, 9, 12, 9)
        status_layout.setSpacing(4)
        self.overview_health_label = QLabel("Waiting for the first sensor sample...")
        self.overview_health_label.setWordWrap(True)
        self.overview_health_label.setStyleSheet("font-size: 11pt; font-weight: 600;")
        self.overview_update_label = QLabel("The overview is based only on values reported by the sensor core.")
        self.overview_update_label.setStyleSheet(f"color: {COLORS['muted']};")
        status_layout.addWidget(self.overview_health_label)
        status_layout.addWidget(self.overview_update_label)
        layout.addWidget(status_panel)

        metric_grid = QGridLayout()
        metric_grid.setHorizontalSpacing(8)
        metric_grid.setVerticalSpacing(8)
        self._overview_metrics: dict[str, tuple[QLabel, QLabel, Sparkline]] = {}
        metrics = (
            ("cpu_load", "CPU load", COLORS["blue"]),
            ("cpu_temperature", "CPU temperature", COLORS["amber"]),
            ("gpu_load", "GPU load", COLORS["teal"]),
            ("gpu_temperature", "GPU temperature", COLORS["amber"]),
            ("memory_load", "Physical memory", COLORS["blue"]),
        )
        for index, (key, title, color) in enumerate(metrics):
            card = QFrame()
            card.setObjectName("summarySection")
            card_layout = QVBoxLayout(card)
            card_layout.setContentsMargins(10, 8, 10, 8)
            card_layout.setSpacing(4)
            title_label = QLabel(title)
            title_label.setStyleSheet(f"color: {COLORS['muted']}; font-weight: 600;")
            value_label = QLabel("Not available")
            value_label.setStyleSheet("font-family: Consolas, monospace; font-size: 20pt; font-weight: 600;")
            detail_label = QLabel("Waiting for data")
            detail_label.setWordWrap(True)
            detail_label.setStyleSheet(f"color: {COLORS['muted']};")
            trend = Sparkline(color, size=(112, 22))
            trend_row = QHBoxLayout()
            trend_row.addWidget(detail_label, stretch=1)
            trend_row.addWidget(trend)
            card_layout.addWidget(title_label)
            card_layout.addWidget(value_label)
            card_layout.addLayout(trend_row)
            metric_grid.addWidget(card, index // 3, index % 3)
            self._overview_metrics[key] = (value_label, detail_label, trend)
        layout.addLayout(metric_grid)

        coverage_group = QGroupBox("Hardware and telemetry")
        coverage_layout = QVBoxLayout(coverage_group)
        coverage_layout.setContentsMargins(6, 8, 6, 6)
        self.overview_coverage_table = QTableWidget(0, 5)
        self.overview_coverage_table.setHorizontalHeaderLabels(
            ("Component", "Devices", "Sensors", "Live values", "Availability")
        )
        self.overview_coverage_table.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers)
        self.overview_coverage_table.setSelectionBehavior(QTableWidget.SelectionBehavior.SelectRows)
        self.overview_coverage_table.setAlternatingRowColors(True)
        self.overview_coverage_table.verticalHeader().setVisible(False)
        self.overview_coverage_table.horizontalHeader().setSectionResizeMode(
            0, QHeaderView.ResizeMode.Stretch
        )
        for column in range(1, 5):
            self.overview_coverage_table.horizontalHeader().setSectionResizeMode(
                column, QHeaderView.ResizeMode.ResizeToContents
            )
        self.overview_coverage_table.cellDoubleClicked.connect(
            self._open_overview_component
        )
        self.overview_coverage_table.setToolTip(
            "Double-click a component with telemetry to inspect its sensors."
        )
        coverage_layout.addWidget(self.overview_coverage_table)
        layout.addWidget(coverage_group)

        alerts_group = QGroupBox("Alerts and data gaps")
        alerts_layout = QVBoxLayout(alerts_group)
        alerts_layout.setContentsMargins(6, 8, 6, 6)
        self.overview_alert_empty_label = QLabel("Waiting for sensor data?")
        self.overview_alert_empty_label.setWordWrap(True)
        self.overview_alert_table = QTableWidget(0, 4)
        self.overview_alert_table.setHorizontalHeaderLabels(DIAGNOSTIC_HEADERS)
        self.overview_alert_table.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers)
        self.overview_alert_table.setSelectionBehavior(QTableWidget.SelectionBehavior.SelectRows)
        self.overview_alert_table.setAlternatingRowColors(True)
        self.overview_alert_table.verticalHeader().setVisible(False)
        self.overview_alert_table.horizontalHeader().setSectionResizeMode(
            0, QHeaderView.ResizeMode.ResizeToContents
        )
        self.overview_alert_table.horizontalHeader().setSectionResizeMode(
            1, QHeaderView.ResizeMode.ResizeToContents
        )
        self.overview_alert_table.horizontalHeader().setSectionResizeMode(
            2, QHeaderView.ResizeMode.ResizeToContents
        )
        self.overview_alert_table.horizontalHeader().setSectionResizeMode(
            3, QHeaderView.ResizeMode.Stretch
        )
        self.overview_alert_table.cellDoubleClicked.connect(
            self._open_overview_diagnostic
        )
        alerts_layout.addWidget(self.overview_alert_empty_label)
        alerts_layout.addWidget(self.overview_alert_table)
        layout.addWidget(alerts_group)
        layout.addStretch(1)
        return scroll

    def _build_sensor_page(self) -> QWidget:
        page = QWidget()
        layout = QVBoxLayout(page)
        layout.setContentsMargins(4, 0, 0, 0)

        group = QGroupBox("Sensor status")
        group_layout = QVBoxLayout(group)
        group_layout.setContentsMargins(5, 7, 5, 5)
        controls = QHBoxLayout()
        self.sensor_search = QLineEdit()
        self.sensor_search.setPlaceholderText("Filter sensors by name, device or type...")
        self.sensor_search.setClearButtonEnabled(True)
        self.sensor_search.textChanged.connect(self._apply_sensor_search)
        controls.addWidget(self.sensor_search, stretch=1)
        self.sensor_match_label = QLabel("0 sensors")
        controls.addWidget(self.sensor_match_label)
        self.reset_statistics_button = QPushButton("Reset all stats")
        self.reset_statistics_button.setToolTip(
            "Clear Min/Max/Average for every sensor. Current readings are kept."
        )
        self.reset_statistics_button.clicked.connect(
            lambda: self.reset_statistics_action.trigger()
        )
        controls.addWidget(self.reset_statistics_button)
        self.log_button = QPushButton(self.log_action.text())
        self.log_button.setToolTip("Start or stop a CSV log of all sensor readings.")
        self.log_button.clicked.connect(lambda: self.log_action.trigger())
        controls.addWidget(self.log_button)
        group_layout.addLayout(controls)

        self.sensor_tree = QTreeWidget()
        self.sensor_tree.setColumnCount(len(SENSOR_HEADERS))
        self.sensor_tree.setHeaderLabels(SENSOR_HEADERS)
        self.sensor_tree.setAlternatingRowColors(True)
        self.sensor_tree.setUniformRowHeights(True)
        self.sensor_tree.setRootIsDecorated(True)
        self.sensor_tree.header().setStretchLastSection(False)
        self.sensor_tree.header().setSectionResizeMode(0, QHeaderView.ResizeMode.Stretch)
        for column in range(1, len(SENSOR_HEADERS)):
            self.sensor_tree.header().setSectionResizeMode(
                column, QHeaderView.ResizeMode.ResizeToContents
            )
        group_layout.addWidget(self.sensor_tree)
        layout.addWidget(group)
        return page

    def _build_diagnostics_page(self) -> QWidget:
        page = QWidget()
        layout = QVBoxLayout(page)
        layout.setContentsMargins(4, 0, 0, 0)

        group = QGroupBox("Rule-based health checks")
        group_layout = QVBoxLayout(group)
        group_layout.setContentsMargins(5, 7, 5, 5)
        self.diagnostic_summary = QLabel("Waiting for sensor data...")
        self.diagnostic_summary.setWordWrap(True)
        self.diagnostic_summary.setStyleSheet(
            f"background: {COLORS['surface']}; border: 1px solid {COLORS['inset']}; padding: 9px;"
        )
        group_layout.addWidget(self.diagnostic_summary)

        self.diagnostic_table = QTableWidget(0, len(DIAGNOSTIC_HEADERS))
        self.diagnostic_table.setHorizontalHeaderLabels(DIAGNOSTIC_HEADERS)
        self.diagnostic_table.setAlternatingRowColors(True)
        self.diagnostic_table.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers)
        self.diagnostic_table.setSelectionBehavior(
            QTableWidget.SelectionBehavior.SelectRows
        )
        self.diagnostic_table.setToolTip(
            "Select a finding and open its source reading in Sensors."
        )
        self.diagnostic_table.cellDoubleClicked.connect(
            self._open_diagnostic_sensor
        )
        self.diagnostic_table.itemSelectionChanged.connect(
            self._update_diagnostic_actions
        )
        self.diagnostic_table.verticalHeader().setVisible(False)
        header = self.diagnostic_table.horizontalHeader()
        header.setSectionResizeMode(0, QHeaderView.ResizeMode.ResizeToContents)
        header.setSectionResizeMode(1, QHeaderView.ResizeMode.ResizeToContents)
        header.setSectionResizeMode(2, QHeaderView.ResizeMode.ResizeToContents)
        header.setSectionResizeMode(3, QHeaderView.ResizeMode.Stretch)
        group_layout.addWidget(self.diagnostic_table)
        actions = QHBoxLayout()
        self.open_diagnostic_sensor_button = QPushButton("Open source sensor")
        self.open_diagnostic_sensor_button.setEnabled(False)
        self.open_diagnostic_sensor_button.setToolTip(
            "Available when the selected finding maps to a specific sensor."
        )
        self.open_diagnostic_sensor_button.clicked.connect(
            self._open_selected_diagnostic_sensor
        )
        actions.addStretch(1)
        actions.addWidget(self.open_diagnostic_sensor_button)
        group_layout.addLayout(actions)
        layout.addWidget(group)
        return page

    def _build_timers(self) -> None:
        self.refresh_timer = QTimer(self)
        self.refresh_timer.setInterval(1000)
        self.refresh_timer.timeout.connect(self._refresh)
        self.logging_timer = QTimer(self)
        self.logging_timer.setInterval(self._logging_interval_ms)
        self.logging_timer.timeout.connect(self._write_sensor_log)
        self.shutdown_timer = QTimer(self)
        self.shutdown_timer.setInterval(50)
        self.shutdown_timer.timeout.connect(self._finish_close)

    def _show_page(self, page: str) -> None:
        page_widgets = {
            "summary": self.summary_page,
            "sensors": self.sensor_page,
            "diagnostics": self.diagnostics_page,
        }
        page_actions = {
            "summary": self.summary_action,
            "sensors": self.sensors_action,
            "diagnostics": self.report_action,
        }
        self.pages.setCurrentWidget(page_widgets[page])
        page_actions[page].setChecked(True)
        self.statusBar().setVisible(True)

    def _show_settings(self) -> None:
        dialog = QDialog(self)
        dialog.setWindowTitle("Settings")
        dialog.setModal(True)
        layout = QVBoxLayout(dialog)
        form = QFormLayout()
        temperature_threshold = QDoubleSpinBox()
        temperature_threshold.setRange(50.0, 110.0)
        temperature_threshold.setDecimals(0)
        temperature_threshold.setSingleStep(1.0)
        temperature_threshold.setSuffix(" °C")
        temperature_threshold.setValue(self._temperature_alert_c)
        form.addRow("Temperature alert above:", temperature_threshold)

        logging_interval = QDoubleSpinBox()
        logging_interval.setRange(1.5, 60.0)
        logging_interval.setDecimals(1)
        logging_interval.setSingleStep(0.5)
        logging_interval.setSuffix(" s")
        logging_interval.setValue(self._logging_interval_ms / 1000)
        form.addRow("CSV sample interval:", logging_interval)
        layout.addLayout(form)
        layout.addWidget(
            QLabel(
                "Hardware polling is fixed at 1.5 s; CSV logging cannot sample "
                "faster than the sensor core."
            )
        )
        buttons = QDialogButtonBox(
            QDialogButtonBox.StandardButton.Ok
            | QDialogButtonBox.StandardButton.Cancel
        )
        buttons.accepted.connect(dialog.accept)
        buttons.rejected.connect(dialog.reject)
        layout.addWidget(buttons)
        if dialog.exec() != QDialog.DialogCode.Accepted:
            return

        self._temperature_alert_c = temperature_threshold.value()
        self._logging_interval_ms = max(
            1500, round(logging_interval.value() * 1000)
        )
        self._settings.setValue(
            "diagnostics/temperatureAlertC", self._temperature_alert_c
        )
        self._settings.setValue("logging/intervalMs", self._logging_interval_ms)
        self.logging_timer.setInterval(self._logging_interval_ms)
        if self.snapshot is not None:
            self._refresh_diagnostics(self.snapshot)
            self._refresh_summary()
        self.statusBar().showMessage("Settings saved.", 5000)

    def _refresh(self) -> None:
        if self._closing:
            return
        snapshot = self.bridge.get_latest_sensors_tree()
        if snapshot is None:
            message = self.bridge.error or "Waiting for sensor data..."
            self.statusBar().showMessage(message)
            self.polling_value.setText("Unavailable" if self.bridge.error else "Starting")
            self.polling_value.setToolTip(message)
            return

        self.snapshot = snapshot
        self.readings = collect_sensor_readings(snapshot)
        self._update_history()
        timestamp = str(snapshot.get("TimestampUtc", "Live"))[:25]
        self.polling_value.setText("Last snapshot" if self.bridge.error else "1500 ms")
        self.polling_value.setToolTip(self.bridge.error or f"Updated: {timestamp}")
        if self.bridge.error:
            self.statusBar().showMessage(
                f"Core error: {self.bridge.error} — showing last snapshot"
            )
        else:
            self.statusBar().showMessage(
                f"Connected • {len(self.readings)} sensors • core polling every 1.5 seconds"
            )
        self._refresh_navigation(snapshot)
        self._refresh_sensor_tree()
        self._refresh_diagnostics(snapshot)
        self._refresh_summary()

    def _refresh_navigation(self, snapshot: dict[str, Any]) -> None:
        hardware_nodes = snapshot.get("Hardware", [])
        if not isinstance(hardware_nodes, list):
            return
        signature = tuple(
            (
                hardware_category(hardware),
                str(hardware.get("Identifier") or path),
                str(hardware.get("Name", "Unknown hardware")),
            )
            for hardware, path in iter_hardware(hardware_nodes)
        )
        if signature == self._tree_signature:
            return

        expanded = _tree_expansion(self.navigation_tree)
        self.navigation_tree.clear()
        os_short_label = self._os_label().replace("Windows ", "Win")
        system_item = QTreeWidgetItem(["System", os_short_label])
        system_item.setData(0, USER_ROLE, "system")
        system_item.setIcon(0, _pixel_icon("system"))
        self.navigation_tree.addTopLevelItem(system_item)
        for key, label, value in (
            ("system:host", "Computer", platform.node()),
            ("system:os-build", "OS build", self._os_build()),
            ("system:bios", "BIOS version", self._bios_version()),
        ):
            child = QTreeWidgetItem([label, value])
            child.setData(0, USER_ROLE, key)
            system_item.addChild(child)
        system_item.setExpanded(expanded.get("system", False))

        categories: dict[str, QTreeWidgetItem] = {}
        counts = dict.fromkeys(CATEGORY_ORDER, 0)
        names_by_category = {category: [] for category in CATEGORY_ORDER}
        for hardware, _ in iter_hardware(hardware_nodes):
            category = hardware_category(hardware)
            counts[category] += 1
            names_by_category[category].append(
                str(hardware.get("Name", "Unknown hardware"))
            )

        category_names = {"RAM": "Memory", "Storage": "Drives"}
        for category in NAV_CATEGORY_ORDER:
            if category == "RAM":
                category_detail = self._physical_memory_label()
            elif category == "Storage":
                nvme_count = sum(
                    "nvme" in name.casefold()
                    for name in names_by_category[category]
                )
                category_detail = (
                    f"{nvme_count} NVMe"
                    if nvme_count
                    else f"{counts[category]} drives"
                    if counts[category]
                    else ""
                )
            else:
                category_detail = ""
            item = QTreeWidgetItem(
                [category_names.get(category, category), category_detail]
            )
            item.setData(0, USER_ROLE, f"category:{category}")
            item.setIcon(0, _hardware_icon(category))
            self.navigation_tree.addTopLevelItem(item)
            item.setExpanded(
                expanded.get(
                    item.data(0, USER_ROLE),
                    category in ("CPU", "GPU", "Motherboard"),
                )
            )
            categories[category] = item

        def add_nodes(
            nodes: list[Any],
            parent: QTreeWidgetItem,
            path_prefix: str = "",
        ) -> None:
            for index, hardware in enumerate(nodes):
                if not isinstance(hardware, dict):
                    continue
                category = hardware_category(hardware)
                name = str(hardware.get("Name", "Unknown hardware"))
                hardware_id = str(
                    hardware.get("Identifier") or f"{path_prefix}/{index}:{name}"
                )
                item = QTreeWidgetItem([name])
                item.setData(0, USER_ROLE, f"hardware:{category}:{hardware_id}")
                item.setIcon(0, _hardware_icon(category))
                parent.addChild(item)
                children = hardware.get("SubHardware", [])
                if isinstance(children, list):
                    add_nodes(children, item, hardware_id)

        for index, hardware in enumerate(hardware_nodes):
            if not isinstance(hardware, dict):
                continue
            category = hardware_category(hardware)
            name = str(hardware.get("Name", "Unknown hardware"))
            hardware_id = str(hardware.get("Identifier") or f"/{index}:{name}")
            item = QTreeWidgetItem([name])
            item_key = f"hardware:{category}:{hardware_id}"
            item.setData(0, USER_ROLE, item_key)
            item.setIcon(0, _hardware_icon(category))
            categories[category].addChild(item)
            children = hardware.get("SubHardware", [])
            if isinstance(children, list):
                add_nodes(children, item, hardware_id)

        for index in range(self.navigation_tree.topLevelItemCount()):
            item = self.navigation_tree.topLevelItem(index)
            key = item.data(0, USER_ROLE)
            default_expanded = (
                isinstance(key, str)
                and key in ("category:CPU", "category:GPU", "category:Motherboard")
            )
            item.setExpanded(expanded.get(key, default_expanded))
            self._restore_expansion(item, expanded)

        self._tree_signature = signature
        if self._selected_filter is None and categories["CPU"].childCount():
            self.navigation_tree.setCurrentItem(categories["CPU"].child(0))
        if self._selected_filter is not None:
            selected_key = (
                f"category:{self._selected_filter[0]}"
                if self._selected_filter[1] is None
                else f"hardware:{self._selected_filter[0]}:{self._selected_filter[1]}"
            )
            selected_item = self._find_item(selected_key)
            if selected_item is not None:
                self.navigation_tree.setCurrentItem(selected_item)
            else:
                self._selected_filter = None

    def _restore_expansion(
        self, parent: QTreeWidgetItem, expanded: dict[str, bool]
    ) -> None:
        for index in range(parent.childCount()):
            child = parent.child(index)
            key = child.data(0, USER_ROLE)
            child.setExpanded(expanded.get(key, True))
            self._restore_expansion(child, expanded)

    def _find_item(self, key: str) -> QTreeWidgetItem | None:
        def search(parent: QTreeWidgetItem) -> QTreeWidgetItem | None:
            if parent.data(0, USER_ROLE) == key:
                return parent
            for index in range(parent.childCount()):
                found = search(parent.child(index))
                if found is not None:
                    return found
            return None

        for index in range(self.navigation_tree.topLevelItemCount()):
            found = search(self.navigation_tree.topLevelItem(index))
            if found is not None:
                return found
        return None

    def _refresh_sensor_tree(self) -> None:
        grouped: dict[str, dict[str, list[SensorReading]]] = {}
        for reading in self.readings:
            if self._selected_filter is not None:
                category, hardware_id = self._selected_filter
                if reading.category != category:
                    continue
                if hardware_id is not None and reading.hardware_id != hardware_id:
                    continue
            grouped.setdefault(reading.category, {}).setdefault(
                reading.hardware_id, []
            ).append(reading)

        visible_readings = [
            reading
            for category in CATEGORY_ORDER
            for hardware_readings in grouped.get(category, {}).values()
            for reading in hardware_readings
        ]
        signature = tuple(
            (
                reading.category,
                reading.hardware_id,
                reading.hardware,
                reading.name,
                reading.sensor_type,
                reading.index,
            )
            for reading in visible_readings
        )
        if signature == self._sensor_tree_signature:
            for reading in visible_readings:
                item_key = f"sensor:{reading.hardware_id}:{reading.index}"
                item = self._sensor_tree_items[item_key]
                for column, value in enumerate(self._sensor_row_values(reading)):
                    if item.text(column) != value:
                        item.setText(column, value)
            return

        expanded = _tree_expansion(self.sensor_tree)
        current_item = self.sensor_tree.currentItem()
        selected_key = (
            current_item.data(0, USER_ROLE)
            if current_item is not None
            else None
        )
        scroll_position = self.sensor_tree.verticalScrollBar().value()
        self.sensor_tree.clear()
        tree_items: dict[str, QTreeWidgetItem] = {}
        for category in CATEGORY_ORDER:
            hardware_groups = grouped.get(category)
            if not hardware_groups:
                continue
            category_item = QTreeWidgetItem([category, "", "", "", ""])
            category_key = f"category:{category}"
            category_item.setData(0, USER_ROLE, category_key)
            tree_items[category_key] = category_item
            self.sensor_tree.addTopLevelItem(category_item)
            category_item.setExpanded(
                expanded.get(f"category:{category}", True)
            )
            for hardware_id, readings in hardware_groups.items():
                hardware_item = QTreeWidgetItem(
                    [readings[0].hardware, "", "", "", ""]
                )
                hardware_key = f"hardware:{category}:{hardware_id}"
                hardware_item.setData(
                    0, USER_ROLE, hardware_key
                )
                tree_items[hardware_key] = hardware_item
                category_item.addChild(hardware_item)
                hardware_item.setExpanded(
                    expanded.get(f"hardware:{category}:{hardware_id}", True)
                )
                for reading in readings:
                    values = self._sensor_row_values(reading)
                    sensor_item = QTreeWidgetItem(values)
                    sensor_key = f"sensor:{hardware_id}:{reading.index}"
                    sensor_item.setData(
                        0, USER_ROLE, sensor_key
                    )
                    sensor_item.setToolTip(
                        0,
                        f"{reading.hardware} — {reading.sensor_type}",
                    )
                    tree_items[sensor_key] = sensor_item
                    for column in range(1, len(SENSOR_HEADERS)):
                        sensor_item.setTextAlignment(
                            column,
                            Qt.AlignmentFlag.AlignRight
                            | Qt.AlignmentFlag.AlignVCenter,
                        )
                        sensor_item.setFont(column, QFont("Consolas", 9))
                    hardware_item.addChild(sensor_item)
        self._sensor_tree_signature = signature
        self._sensor_tree_items = tree_items
        if isinstance(selected_key, str):
            restored_item = tree_items.get(selected_key)
            if restored_item is not None:
                self.sensor_tree.setCurrentItem(restored_item)
        self.sensor_tree.verticalScrollBar().setValue(scroll_position)
        self._apply_sensor_search()

    @staticmethod
    def _sensor_row_values(reading: SensorReading) -> tuple[str, str, str, str, str]:
        return (
            reading.name,
            format_reading(reading.current, reading.sensor_type),
            format_reading(reading.minimum, reading.sensor_type),
            format_reading(reading.maximum, reading.sensor_type),
            format_reading(reading.average, reading.sensor_type),
        )

    def _apply_sensor_search(self, query: str = "") -> None:
        normalized_query = query.strip().casefold()
        matched_count = 0
        total_count = 0
        for category_index in range(self.sensor_tree.topLevelItemCount()):
            category_item = self.sensor_tree.topLevelItem(category_index)
            category_matches = 0
            for hardware_index in range(category_item.childCount()):
                hardware_item = category_item.child(hardware_index)
                hardware_matches = 0
                for sensor_index in range(hardware_item.childCount()):
                    sensor_item = hardware_item.child(sensor_index)
                    total_count += 1
                    search_text = " ".join(
                        (
                            category_item.text(0),
                            hardware_item.text(0),
                            sensor_item.text(0),
                            sensor_item.toolTip(0),
                        )
                    ).casefold()
                    matches = not normalized_query or normalized_query in search_text
                    sensor_item.setHidden(not matches)
                    if matches:
                        matched_count += 1
                        hardware_matches += 1
                hardware_item.setHidden(hardware_matches == 0)
                category_matches += hardware_matches
            category_item.setHidden(category_matches == 0)

        self.sensor_match_label.setText(
            f"{matched_count} / {total_count} sensors"
            if normalized_query
            else f"{total_count} sensors"
        )

    def _refresh_diagnostics(self, snapshot: dict[str, Any]) -> None:
        diagnostics = analyze_sensors(
            snapshot,
            temperature_alert_c=self._temperature_alert_c,
        )
        selected_identity: tuple[str, str] | None = None
        selected_row = self.diagnostic_table.currentRow()
        if selected_row >= 0:
            severity_item = self.diagnostic_table.item(selected_row, 0)
            component_item = self.diagnostic_table.item(selected_row, 1)
            if severity_item is not None and component_item is not None:
                selected_identity = (severity_item.text(), component_item.text())
        scroll_position = self.diagnostic_table.verticalScrollBar().value()

        self._diagnostics = diagnostics
        if self.diagnostic_table.rowCount() != len(diagnostics):
            self.diagnostic_table.setRowCount(len(diagnostics))
        for row, diagnostic in enumerate(diagnostics):
            self._set_diagnostic_row(row, diagnostic)

        if selected_identity is not None:
            for row, diagnostic in enumerate(diagnostics):
                if (diagnostic.severity, diagnostic.component) == selected_identity:
                    self.diagnostic_table.selectRow(row)
                    break
        self.diagnostic_table.verticalScrollBar().setValue(scroll_position)

        critical = sum(item.severity == "CRITICAL" for item in diagnostics)
        warnings = sum(item.severity == "WARNING" for item in diagnostics)
        information = sum(item.severity == "INFO" for item in diagnostics)
        if critical:
            critical_label = "finding" if critical == 1 else "findings"
            warning_label = "warning" if warnings == 1 else "warnings"
            summary = (
                f"{critical} critical {critical_label}; "
                f"{warnings} {warning_label}."
            )
            color = COLORS["danger"]
        elif warnings:
            warning_label = "warning" if warnings == 1 else "warnings"
            summary = f"{warnings} {warning_label} in available sensor data."
            color = COLORS["warning"]
        elif information:
            check_label = "check has" if information == 1 else "checks have"
            summary = (
                "No alerts in reported values, but "
                f"{information} {check_label} missing telemetry."
            )
            color = COLORS["warning"]
        else:
            summary = "No rule-based alerts in the available sensor data."
            color = COLORS["green"]
        self.diagnostic_summary.setText(
            f"{summary} Temperature alert: > {self._temperature_alert_c:g} C. "
            "Missing readings are unknown, not a passed health check."
        )
        self.diagnostic_summary.setStyleSheet(
            f"background: {COLORS['surface']}; border: 1px solid {COLORS['inset']}; "
            f"padding: 9px; color: {color};"
        )
        self._update_diagnostic_actions()

    def _update_history(self) -> None:
        for reading in self.readings:
            if reading.current is None:
                continue
            key = (reading.hardware_id, reading.name, reading.index)
            self._history.setdefault(key, deque(maxlen=32)).append(reading.current)

    def _history_for(self, reading: SensorReading) -> list[float]:
        return list(
            self._history.get(
                (reading.hardware_id, reading.name, reading.index), ()
            )
        )

    def _refresh_summary(self) -> None:
        if self.snapshot is None:
            return

        timestamp = str(self.snapshot.get("TimestampUtc", ""))
        self.overview_update_label.setText(
            f"{len(self.readings)} sensor readings | Updated {timestamp or 'just now'}"
        )

        metric_specs = (
            ("cpu_load", "CPU", "load", ("cpu total",)),
            ("cpu_temperature", "CPU", "temperature", ("cpu package", "core max")),
            ("gpu_load", "GPU", "load", ("gpu core", "3d 3d")),
            ("gpu_temperature", "GPU", "temperature", ("gpu core", "gpu hotspot")),
            ("memory_load", "RAM", "load", ("memory",)),
        )
        for key, category, sensor_type, preferred_names in metric_specs:
            candidates = [
                reading
                for reading in self.readings
                if reading.category == category
                and reading.sensor_type.casefold() == sensor_type
                and reading.current is not None
            ]
            if key == "memory_load":
                candidates.sort(
                    key=lambda reading: reading.hardware.casefold() != "total memory"
                )
                candidates = [
                    reading
                    for reading in candidates
                    if "virtual" not in reading.hardware.casefold()
                ]
            reading = next(
                (
                    candidate
                    for term in preferred_names
                    for candidate in candidates
                    if term in candidate.name.casefold()
                ),
                None,
            )
            value_label, detail_label, trend = self._overview_metrics[key]
            value_label.setText(
                format_reading(reading.current, reading.sensor_type)
                if reading is not None
                else "Not available"
            )
            if reading is not None:
                detail_label.setText(f"{reading.name} | {reading.hardware}")
                trend.set_values(self._history_for(reading))
            else:
                reported = any(
                    item.category == category
                    and item.sensor_type.casefold() == sensor_type
                    for item in self.readings
                )
                detail_label.setText(
                    "Sensor found, but it reports no current value"
                    if reported
                    else "No matching live sensor is exposed"
                )
                trend.set_values([])
            value_color = COLORS["ink"]
            if (
                reading is not None
                and sensor_type == "temperature"
                and reading.current is not None
                and reading.current > self._temperature_alert_c
            ):
                value_color = COLORS["danger"]
            value_label.setStyleSheet(
                f"font-family: Consolas, monospace; font-size: 20pt; "
                f"font-weight: 600; color: {value_color};"
            )

        for row, category in enumerate(NAV_CATEGORY_ORDER):
            category_readings = [
                reading for reading in self.readings if reading.category == category
            ]
            device_count = len({reading.hardware_id for reading in category_readings})
            live_count = sum(reading.current is not None for reading in category_readings)
            if not category_readings:
                availability = "No telemetry"
                availability_color = COLORS["muted"]
            elif live_count == len(category_readings):
                availability = "Live"
                availability_color = COLORS["green"]
            elif live_count:
                availability = "Partial"
                availability_color = COLORS["warning"]
            else:
                availability = "No live values"
                availability_color = COLORS["muted"]

            values = (
                category,
                str(device_count),
                str(len(category_readings)),
                f"{live_count} / {len(category_readings)}",
                availability,
            )
            if self.overview_coverage_table.rowCount() <= row:
                self.overview_coverage_table.insertRow(row)
            for column, value in enumerate(values):
                item = self.overview_coverage_table.item(row, column)
                if item is None:
                    item = QTableWidgetItem(value)
                    self.overview_coverage_table.setItem(row, column, item)
                elif item.text() != value:
                    item.setText(value)
                item.setTextAlignment(
                    (Qt.AlignmentFlag.AlignLeft if column in (0, 4) else Qt.AlignmentFlag.AlignRight)
                    | Qt.AlignmentFlag.AlignVCenter
                )
                if column == 0:
                    item.setData(USER_ROLE, category)
                elif column == 4:
                    item.setForeground(QColor(availability_color))
            self.overview_coverage_table.setRowHeight(row, 25)
        self.overview_coverage_table.setRowCount(len(NAV_CATEGORY_ORDER))

        findings = [
            (index, diagnostic)
            for index, diagnostic in enumerate(self._diagnostics)
            if diagnostic.severity in ("CRITICAL", "WARNING", "INFO")
        ]
        self.overview_alert_empty_label.setVisible(not findings)
        self.overview_alert_empty_label.setText(
            "No rule-based alerts in the values currently reported."
            if not findings
            else "Missing telemetry is shown as unavailable, not as a passed health check."
        )
        if self.overview_alert_table.rowCount() != len(findings):
            self.overview_alert_table.setRowCount(len(findings))
        for row, (diagnostic_index, diagnostic) in enumerate(findings):
            values = (
                diagnostic.severity,
                diagnostic.component,
                diagnostic.finding,
                diagnostic.recommendation,
            )
            for column, value in enumerate(values):
                item = self.overview_alert_table.item(row, column)
                if item is None:
                    item = QTableWidgetItem(value)
                    self.overview_alert_table.setItem(row, column, item)
                elif item.text() != value:
                    item.setText(value)
                if column == 0:
                    item.setForeground(
                        QColor(
                            COLORS["danger"]
                            if diagnostic.severity == "CRITICAL"
                            else COLORS["warning"]
                            if diagnostic.severity == "WARNING"
                            else COLORS["muted"]
                        )
                    )
                if column == 1:
                    item.setData(USER_ROLE, diagnostic_index)

        critical = sum(item.severity == "CRITICAL" for item in self._diagnostics)
        warnings = sum(item.severity == "WARNING" for item in self._diagnostics)
        information = sum(item.severity == "INFO" for item in self._diagnostics)
        if critical:
            message = f"{critical} critical finding(s) need attention."
            color = COLORS["danger"]
        elif warnings:
            message = f"{warnings} warning(s); review the findings below."
            color = COLORS["warning"]
        elif information:
            gap_label = "telemetry gap" if information == 1 else "telemetry gaps"
            message = (
                "No alerts in available readings; "
                f"{information} {gap_label} need attention."
            )
            color = COLORS["warning"]
        else:
            message = "No rule-based alerts in the available readings."
            color = COLORS["green"]
        self.overview_health_label.setText(message)
        self.overview_health_label.setStyleSheet(
            f"font-size: 11pt; font-weight: 600; color: {color};"
        )

    def _open_overview_component(self, row: int, _column: int) -> None:
        item = self.overview_coverage_table.item(row, 0)
        if item is None:
            return
        category = item.data(USER_ROLE)
        if not isinstance(category, str) or not any(
            reading.category == category for reading in self.readings
        ):
            return
        self._selected_filter = (category, None)
        self.sensor_search.clear()
        self._show_page("sensors")
        self._refresh_sensor_tree()
        navigation_item = self._find_item(f"category:{category}")
        if navigation_item is not None:
            self.navigation_tree.setCurrentItem(navigation_item)

    def _open_overview_diagnostic(self, row: int, _column: int) -> None:
        item = self.overview_alert_table.item(row, 1)
        if item is None:
            return
        diagnostic_index = item.data(USER_ROLE)
        if isinstance(diagnostic_index, int):
            self._open_diagnostic_sensor(diagnostic_index, 0)

    def _set_diagnostic_row(self, row: int, diagnostic: Diagnostic) -> None:
        values = (
            diagnostic.severity,
            diagnostic.component,
            diagnostic.finding,
            diagnostic.recommendation,
        )
        foreground = {
            "CRITICAL": COLORS["danger"],
            "WARNING": COLORS["warning"],
            "OK": COLORS["green"],
            "INFO": COLORS["muted"],
        }.get(diagnostic.severity, COLORS["ink"])
        for column, value in enumerate(values):
            item = self.diagnostic_table.item(row, column)
            if item is None:
                item = _widget_item(
                    value,
                    Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter,
                )
                self.diagnostic_table.setItem(row, column, item)
            elif item.text() != value:
                item.setText(value)
            item.setForeground(QColor(foreground))
        self.diagnostic_table.setRowHeight(row, 34)

    def _on_navigation_select(self, item: QTreeWidgetItem, *_: Any) -> None:
        key = item.data(0, USER_ROLE)
        if not isinstance(key, str):
            return
        if key == "system" or key.startswith("system:"):
            self._selected_filter = None
            self._show_page("summary")
        elif key.startswith("category:"):
            self._selected_filter = (key.removeprefix("category:"), None)
            self.sensor_search.clear()
            self._show_page("sensors")
        elif key.startswith("hardware:"):
            _, category, hardware_id = key.split(":", 2)
            self._selected_filter = (category, hardware_id)
            self.sensor_search.clear()
            self._show_page("sensors")
        if self.snapshot is not None:
            self._refresh_sensor_tree()

    def _open_diagnostic_sensor(self, row: int, _column: int) -> None:
        if not 0 <= row < len(self._diagnostics):
            return
        diagnostic = self._diagnostics[row]
        reading = self._diagnostic_reading(diagnostic)
        if reading is None:
            self.statusBar().showMessage(
                "This finding has no direct sensor reading to open.", 5000
            )
            return

        self._selected_filter = (reading.category, reading.hardware_id)
        self.sensor_search.clear()
        self._show_page("sensors")
        self._refresh_sensor_tree()
        navigation_item = self._find_item(
            f"hardware:{reading.category}:{reading.hardware_id}"
        )
        if navigation_item is not None:
            self.navigation_tree.setCurrentItem(navigation_item)
        sensor_item = self._sensor_tree_items.get(
            f"sensor:{reading.hardware_id}:{reading.index}"
        )
        if sensor_item is not None:
            self.sensor_tree.setCurrentItem(sensor_item)
            self.sensor_tree.scrollToItem(sensor_item)

    def _diagnostic_reading(self, diagnostic: Diagnostic) -> SensorReading | None:
        searchable_text = (
            f"{diagnostic.component} {diagnostic.finding}"
        ).casefold()
        return next(
            (
                item
                for item in self.readings
                if item.hardware.casefold() in searchable_text
                and item.name.casefold() in searchable_text
            ),
            None,
        )

    def _update_diagnostic_actions(self) -> None:
        row = self.diagnostic_table.currentRow()
        enabled = (
            0 <= row < len(self._diagnostics)
            and self._diagnostic_reading(self._diagnostics[row]) is not None
        )
        self.open_diagnostic_sensor_button.setEnabled(enabled)

    def _open_selected_diagnostic_sensor(self) -> None:
        row = self.diagnostic_table.currentRow()
        if row >= 0:
            self._open_diagnostic_sensor(row, 0)

    def _reset_sensor_statistics(self) -> None:
        self.bridge.reset_statistics()
        self._history.clear()
        if self.snapshot is not None:
            self._refresh()
        self.statusBar().showMessage(
            "Min/Max/Average reset; new statistics start with the next sample.",
            5000,
        )

    def _set_sensor_logging(self, enabled: bool) -> None:
        if enabled:
            if self._start_sensor_logging():
                self._set_logging_controls(True)
                return
            self.log_action.blockSignals(True)
            self.log_action.setChecked(False)
            self.log_action.blockSignals(False)
            self._set_logging_controls(False)
            return
        self._stop_sensor_logging()

    def _start_sensor_logging(self) -> bool:
        if self.snapshot is None:
            QMessageBox.information(
                self,
                "Sensor data not ready",
                "Wait for the first hardware snapshot before starting a log.",
            )
            return False

        default_name = datetime.now().strftime("hardware-sensors-%Y%m%d-%H%M%S.csv")
        path, _ = QFileDialog.getSaveFileName(
            self,
            "Start sensor CSV log",
            str(Path.home() / default_name),
            "CSV files (*.csv);;All files (*)",
        )
        if not path:
            return False

        output: TextIO | None = None
        try:
            output = open(path, "w", newline="", encoding="utf-8-sig")
            csv.writer(output).writerow(
                (
                    "Timestamp UTC",
                    "Category",
                    "Hardware",
                    "Sensor",
                    "Type",
                    "Current",
                    "Minimum",
                    "Maximum",
                    "Average",
                )
            )
            output.flush()
        except OSError as exception:
            if output is not None:
                try:
                    output.close()
                except OSError:
                    LOGGER.exception("Could not close the failed sensor log")
            LOGGER.exception("Could not start sensor CSV logging")
            QMessageBox.warning(self, "CSV logging failed", str(exception))
            return False

        self._log_output = output
        self._last_logged_timestamp = None
        self.logging_timer.setInterval(self._logging_interval_ms)
        self.logging_timer.start()
        self._set_logging_controls(True)
        self._write_sensor_log()
        self.statusBar().showMessage(f"Logging all sensor readings to {path}")
        return self._log_output is not None

    def _write_sensor_log(self) -> None:
        output = self._log_output
        if output is None:
            return
        snapshot = self.bridge.get_latest_sensors_tree()
        if snapshot is None:
            return

        timestamp = str(
            snapshot.get("TimestampUtc")
            or datetime.now(timezone.utc).isoformat()
        )
        if timestamp == self._last_logged_timestamp:
            return

        writer = csv.writer(output)
        try:
            writer.writerows(
                (
                    timestamp,
                    reading.category,
                    reading.hardware,
                    reading.name,
                    reading.sensor_type,
                    reading.current,
                    reading.minimum,
                    reading.maximum,
                    reading.average,
                )
                for reading in collect_sensor_readings(snapshot)
            )
            output.flush()
        except OSError as exception:
            LOGGER.exception("Sensor CSV logging stopped after a write error")
            self._stop_sensor_logging(announce=False, show_error=False)
            QMessageBox.warning(self, "CSV logging failed", str(exception))
            return
        self._last_logged_timestamp = timestamp

    def _stop_sensor_logging(
        self,
        *,
        announce: bool = True,
        show_error: bool = True,
    ) -> None:
        self.logging_timer.stop()
        output = self._log_output
        self._log_output = None
        close_error: OSError | None = None
        if output is not None:
            try:
                output.flush()
            except OSError as exception:
                close_error = exception
            try:
                output.close()
            except OSError as exception:
                close_error = exception

        if self.log_action.isChecked():
            self.log_action.blockSignals(True)
            self.log_action.setChecked(False)
            self.log_action.blockSignals(False)
        self._set_logging_controls(False)
        if close_error is not None:
            LOGGER.error("Could not finish sensor CSV log: %s", close_error)
            if show_error:
                QMessageBox.warning(
                    self,
                    "CSV logging failed",
                    str(close_error),
                )
        elif announce and output is not None:
            self.statusBar().showMessage("Sensor CSV logging stopped.", 5000)

    def _set_logging_controls(self, active: bool) -> None:
        action_text = "Stop CSV logging" if active else "Start CSV logging..."
        self.log_action.setText(action_text)
        self.log_button.setText(action_text)
        self.log_button.setToolTip(
            "Stop the current sensor log."
            if active
            else "Start or stop a CSV log of all sensor readings."
        )

    def _export_csv(self) -> None:
        if self.snapshot is None:
            self.statusBar().showMessage("No sensor snapshot is available to export.")
            return
        path, _ = QFileDialog.getSaveFileName(
            self,
            "Export sensor data",
            "sensors.csv",
            "CSV files (*.csv);;All files (*)",
        )
        if not path:
            return
        try:
            with open(path, "w", newline="", encoding="utf-8-sig") as output:
                writer = csv.writer(output)
                writer.writerow(
                    (
                        "Category",
                        "Hardware",
                        "Sensor Name",
                        "Sensor Type",
                        "Current",
                        "Minimum",
                        "Maximum",
                        "Average",
                    )
                )
                for reading in self.readings:
                    writer.writerow(
                        (
                            reading.category,
                            reading.hardware,
                            reading.name,
                            reading.sensor_type,
                            reading.current,
                            reading.minimum,
                            reading.maximum,
                            reading.average,
                        )
                    )
        except OSError as exception:
            LOGGER.exception("Could not export sensor CSV")
            QMessageBox.warning(self, "CSV export failed", str(exception))
            return
        self.statusBar().showMessage(f"Exported {len(self.readings)} sensors to {path}")

    def _show_about(self) -> None:
        QMessageBox.about(
            self,
            "About Hardware Monitor",
            "Hardware Monitor\nC# sensor core with Python diagnostics",
        )

    def closeEvent(self, event: QCloseEvent) -> None:
        if self._shutdown_complete.is_set():
            event.accept()
            return
        event.ignore()
        if self._closing:
            return

        self._closing = True
        self._stop_sensor_logging(announce=False, show_error=False)
        self.setEnabled(False)
        self.statusBar().showMessage("Stopping sensor core...")
        threading.Thread(
            target=self._shutdown_bridge,
            name="hardware-bridge-shutdown",
            daemon=True,
        ).start()
        self.shutdown_timer.start()

    def _shutdown_bridge(self) -> None:
        try:
            self.bridge.close()
        except Exception:
            LOGGER.exception("Error while stopping the sensor core")
        finally:
            self._shutdown_complete.set()

    def _finish_close(self) -> None:
        if self._shutdown_complete.is_set():
            self.shutdown_timer.stop()
            self.close()


def main() -> None:
    logging.basicConfig(level=logging.INFO, format="%(levelname)s: %(message)s")
    application = QApplication(sys.argv)
    application.setApplicationName("Hardware Monitor")
    window = HardwareMonitorApp()
    window.show()
    sys.exit(application.exec())


if __name__ == "__main__":
    main()
