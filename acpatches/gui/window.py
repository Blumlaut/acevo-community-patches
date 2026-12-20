"""The window.

A thin shell over the engine: it scans, shows what each patch would do, and
applies or reverts only what is selected. Every decision that matters lives in
`acpatches.engine`; nothing here second-guesses it.
"""

from __future__ import annotations

import html
import pathlib
import traceback

from PySide6.QtCore import (
    QObject,
    QRunnable,
    QSettings,
    QSignalBlocker,
    QThreadPool,
    Qt,
    Signal,
)
from PySide6.QtGui import QAction, QDesktopServices, QFont, QKeySequence, QPixmap
from PySide6.QtWidgets import (
    QAbstractItemView,
    QComboBox,
    QDoubleSpinBox,
    QFileDialog,
    QFormLayout,
    QGroupBox,
    QHBoxLayout,
    QHeaderView,
    QInputDialog,
    QLabel,
    QLineEdit,
    QMainWindow,
    QMessageBox,
    QProgressBar,
    QPushButton,
    QSizePolicy,
    QSpinBox,
    QSplitter,
    QTableView,
    QTextBrowser,
    QToolBar,
    QVBoxLayout,
    QWidget,
)

from .. import __version__, engine, library, presets, updates
from .. import target as target_mod
from ..recipe import RecipeError
from ..store import Store
from . import scanner
from .elevate import is_elevated, relaunch_elevated
from .model import FilterProxy, PatchTableModel

FILTERS = [
    ("All patches", None),
    ("Ready to apply", {scanner.KIND_APPLICABLE}),
    ("Applied", {scanner.KIND_APPLIED, scanner.KIND_UPDATE}),
    ("Update available", {scanner.KIND_UPDATE}),
    ("Deprecated", {scanner.KIND_DEPRECATED}),
    (
        "Needs attention",
        {
            scanner.KIND_BLOCKED,
            scanner.KIND_UNRESOLVED,
            scanner.KIND_PARTIAL,
            scanner.KIND_INVALID,
            scanner.KIND_DEPRECATED,
        },
    ),
]


class PatchTableView(QTableView):
    """Selecting and ticking are separate: the whole checkbox cell toggles."""

    def mousePressEvent(self, event):
        index = self.indexAt(event.position().toPoint())
        if index.isValid() and index.column() == 0:
            state = index.data(Qt.CheckStateRole)
            new = Qt.Unchecked if state == Qt.Checked else Qt.Checked
            index.model().setData(index, new, Qt.CheckStateRole)
            event.accept()
            return
        super().mousePressEvent(event)


class TaskSignals(QObject):
    finished = Signal(object)
    failed = Signal(str)


def log_path() -> pathlib.Path:
    from ..store import data_root

    return data_root() / "gui.log"


def log_exception(detail: str, trace: str) -> None:
    """Keep the full trace, not just the message the dialog shows."""
    try:
        path = log_path()
        path.parent.mkdir(parents=True, exist_ok=True)
        with open(path, "a", encoding="utf-8") as handle:
            handle.write("\n--- " + _now() + " ---\n")
            handle.write(detail + "\n")
            handle.write(trace + "\n")
    except OSError:
        pass


def _now() -> str:
    import datetime

    return datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S")


class Task(QRunnable):
    """Run a slow engine call off the UI thread."""

    def __init__(self, function):
        super().__init__()
        self.function = function
        self.signals = TaskSignals()

    def run(self) -> None:  # pragma: no cover - exercised through the UI
        try:
            self.signals.finished.emit(self.function())
        except Exception as exc:
            log_exception(repr(exc), traceback.format_exc())
            self.signals.failed.emit(str(exc) or exc.__class__.__name__)


class PreviewLabel(QLabel):
    """Optional patch image, scaled to the details panel with its aspect kept."""

    MAX_HEIGHT = 200

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setObjectName("preview")
        self.setAlignment(Qt.AlignCenter)
        self.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Fixed)
        self._source = QPixmap()
        self._source_path: pathlib.Path | None = None
        self.setVisible(False)

    def set_preview(self, path: pathlib.Path | None) -> None:
        if path is None:
            self._source = QPixmap()
            self._source_path = None
            self.clear()
            self.setVisible(False)
            return
        if self._source_path != path:
            self._source = QPixmap(str(path))
            self._source_path = path
        if self._source.isNull():
            self._source = QPixmap()
            self._source_path = None
            self.clear()
            self.setVisible(False)
            return
        self.setVisible(True)
        self._rescale()

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self._rescale()

    def _rescale(self) -> None:
        if self._source.isNull():
            return
        width = max(1, self.width() - 2)
        self.setPixmap(
            self._source.scaled(
                width,
                self.MAX_HEIGHT,
                Qt.KeepAspectRatio,
                Qt.SmoothTransformation,
            )
        )


_AUTO = object()


class MainWindow(QMainWindow):
    def __init__(
        self,
        patch_dir: pathlib.Path | list[pathlib.Path],
        game_dir: str | None = None,
        theme: dict | None = None,
        install=None,
        autoscan: bool = True,
        preset_path: pathlib.Path | str | None = None,
        library_dir: pathlib.Path | None = None,
        bundled_dir: pathlib.Path | None = None,
        state_path: pathlib.Path | None = None,
        server_dir: str | None = None,
        server_install=_AUTO,
    ):
        super().__init__()
        self.setWindowTitle("AC Evo Community Patches")
        self.resize(1080, 660)

        self.settings = QSettings("Blumlaut", "ACEVO-Community-Patches")
        if isinstance(patch_dir, (list, tuple)):
            self.patch_dirs = [pathlib.Path(item) for item in patch_dir]
        else:
            self.patch_dirs = [pathlib.Path(patch_dir)]
        self.patch_dir = self.patch_dirs[0]
        self.library_dir = pathlib.Path(library_dir) if library_dir else None
        self.bundled_dir = pathlib.Path(bundled_dir) if bundled_dir else None
        self.library_state = (
            pathlib.Path(state_path) if state_path else library.default_state_path()
        )
        self._library_syncing = False
        self._library_manual = False
        self._pending_rescan = False
        self._pending_notice = ""
        self.game_dir = game_dir or self.settings.value("game_dir", "", type=str) or None
        self.server_dir = (
            server_dir or self.settings.value("server_dir", "", type=str) or None
        )
        self.theme_colors = theme or {}
        self.result = scanner.ScanResult(
            patch_dir=self.patch_dir, patch_dirs=self.patch_dirs
        )
        self._injected_install = install
        self._auto_server_install = server_install is _AUTO
        self._injected_server_install = (
            None if server_install is _AUTO else server_install
        )
        self.pool = QThreadPool.globalInstance()
        self._busy = False
        self._update_box: QMessageBox | None = None
        self.preset_path = (
            pathlib.Path(preset_path) if preset_path else presets.default_path()
        )
        self._presets: dict[str, dict[str, dict]] = {}
        self._preset_error = ""
        try:
            self._presets = presets.load(self.preset_path)
        except (presets.PresetError, OSError) as exc:
            self._preset_error = str(exc)

        self.model = PatchTableModel(self.theme_colors.get("status", {}))
        self.proxy = FilterProxy()
        self.proxy.setSourceModel(self.model)

        self._build_ui()
        self._build_actions()
        self._reload_presets()
        if autoscan:
            self.refresh()

    # -- construction ----------------------------------------------------
    def _build_ui(self) -> None:
        self.banner = QLabel()
        self.banner.setObjectName("banner")
        self.banner.setWordWrap(True)
        self.banner.setVisible(False)
        self.banner_action = QPushButton("Run as administrator")
        self.banner_action.clicked.connect(self._elevate)
        banner_row = QHBoxLayout()
        banner_row.addWidget(self.banner, 1)
        banner_row.addWidget(self.banner_action)

        self.search = QLineEdit()
        self.search.setPlaceholderText("Search patches…")
        self.search.setClearButtonEnabled(True)
        self.search.textChanged.connect(self.proxy.set_text)

        self.filter_box = QComboBox()
        for label, _ in FILTERS:
            self.filter_box.addItem(label)
        self.filter_box.currentIndexChanged.connect(self._apply_filter)

        self.table = PatchTableView()
        self.table.setModel(self.proxy)
        self.table.setSortingEnabled(True)
        self.table.sortByColumn(1, Qt.AscendingOrder)
        self.table.setSelectionBehavior(QAbstractItemView.SelectRows)
        self.table.setSelectionMode(QAbstractItemView.ExtendedSelection)
        self.table.setAlternatingRowColors(True)
        self.table.verticalHeader().setVisible(False)
        self.table.verticalHeader().setDefaultSectionSize(30)
        header = self.table.horizontalHeader()
        header.setMinimumSectionSize(28)
        header.setSectionResizeMode(0, QHeaderView.Fixed)
        header.setSectionResizeMode(1, QHeaderView.Stretch)
        header.setSectionResizeMode(2, QHeaderView.ResizeToContents)
        header.setSectionResizeMode(3, QHeaderView.ResizeToContents)
        header.setSectionResizeMode(4, QHeaderView.Fixed)
        header.setSectionResizeMode(5, QHeaderView.ResizeToContents)
        self.table.setColumnWidth(0, 28)
        self.table.setColumnWidth(4, 78)
        self.table.selectionModel().selectionChanged.connect(self._on_selection)
        self.model.dataChanged.connect(lambda *_: self._update_actions())

        self.preview = PreviewLabel()

        self.details = QTextBrowser()
        self.details.setOpenExternalLinks(False)
        self.details.setMinimumWidth(300)

        self.params_box = QGroupBox("Options")
        self.params_box.setVisible(False)
        self.params_layout = QVBoxLayout(self.params_box)
        self.params_layout.setContentsMargins(10, 8, 10, 8)
        self.params_host = QWidget()
        self.params_form = QFormLayout(self.params_host)
        self.params_form.setContentsMargins(0, 0, 0, 0)
        self.params_form.setLabelAlignment(Qt.AlignLeft)
        self.params_form.setFieldGrowthPolicy(QFormLayout.AllNonFixedFieldsGrow)
        self.params_layout.addWidget(self.params_host)
        self.params_notice = QLabel()
        self.params_notice.setWordWrap(True)
        self.params_notice.setObjectName("muted")
        self.params_notice.setVisible(False)
        self.params_layout.addWidget(self.params_notice)
        self.params_reset = QPushButton("Reset to defaults")
        self.params_reset.clicked.connect(self._reset_params)
        self.params_layout.addWidget(self.params_reset)
        self._param_row: scanner.PatchRow | None = None
        self._param_values: dict[str, dict] = {}

        right_panel = QWidget()
        right_layout = QVBoxLayout(right_panel)
        right_layout.setContentsMargins(0, 0, 0, 0)
        right_layout.setSpacing(8)
        right_layout.addWidget(self.preview, 0)
        right_layout.addWidget(self.details, 1)
        right_layout.addWidget(self.params_box)

        splitter = QSplitter(Qt.Horizontal)
        splitter.addWidget(self.table)
        splitter.addWidget(right_panel)
        splitter.setStretchFactor(0, 1)
        splitter.setStretchFactor(1, 0)
        splitter.setSizes([790, 320])

        central = QWidget()
        layout = QVBoxLayout(central)
        layout.setContentsMargins(12, 12, 12, 8)
        layout.setSpacing(8)
        layout.addLayout(banner_row)
        self.select_all = QPushButton("Select all")
        self.select_all.clicked.connect(self._select_all)
        self.select_none = QPushButton("Clear")
        self.select_none.clicked.connect(lambda: self.model.set_checked(set()))

        filter_row = QHBoxLayout()
        filter_row.addWidget(self.search, 2)
        filter_row.addWidget(self.filter_box, 0)
        filter_row.addWidget(self.select_all, 0)
        filter_row.addWidget(self.select_none, 0)
        layout.addLayout(filter_row)

        self.preset_box = QComboBox()
        self.preset_box.setMinimumWidth(150)
        self.preset_box.setMaximumWidth(280)
        self.preset_box.setToolTip("Choose a saved preset")
        self.preset_load = QPushButton("Load")
        self.preset_load.setToolTip("Load the selected preset's patches and options")
        self.preset_load.clicked.connect(self._load_selected_preset)
        self.preset_save = QPushButton("Save preset…")
        self.preset_save.setToolTip("Save the ticked patches and their options as a preset")
        self.preset_save.clicked.connect(self._save_preset_dialog)
        self.preset_delete = QPushButton("Delete")
        self.preset_delete.setToolTip("Delete the selected preset")
        self.preset_delete.clicked.connect(self._delete_selected_preset)
        preset_row = QHBoxLayout()
        preset_row.addWidget(QLabel("Presets:"))
        preset_row.addWidget(self.preset_box, 0)
        preset_row.addWidget(self.preset_load, 0)
        preset_row.addWidget(self.preset_save, 0)
        preset_row.addWidget(self.preset_delete, 0)
        preset_row.addStretch(1)
        layout.addLayout(preset_row)

        layout.addWidget(splitter, 1)
        layout.addWidget(self._build_action_bar())
        self.setCentralWidget(central)

        self.progress = QProgressBar()
        self.progress.setRange(0, 0)
        self.progress.setMaximumWidth(160)
        self.progress.setVisible(False)
        self.summary = QLabel()
        self.summary.setObjectName("muted")
        self.elevation = QLabel()
        self.elevation.setObjectName("muted")
        self.statusBar().addWidget(self.summary, 1)
        self.statusBar().addPermanentWidget(self.progress)
        self.statusBar().addPermanentWidget(self.elevation)

    def _build_actions(self) -> None:
        self.action_scan = QAction("Rescan", self)
        self.action_scan.setShortcut(QKeySequence.Refresh)
        self.action_scan.triggered.connect(self.refresh)

        self.action_apply = QAction("Apply checked", self)
        self.action_apply.setShortcut(QKeySequence("Ctrl+Return"))
        self.action_apply.triggered.connect(self._apply)

        self.action_revert = QAction("Revert checked", self)
        self.action_revert.triggered.connect(self._revert)

        self.action_folder = QAction("Open patch folder", self)
        self.action_folder.triggered.connect(self._open_folder)

        self.action_patch_updates = QAction("Check for patch updates…", self)
        self.action_patch_updates.setEnabled(self.library_dir is not None)
        self.action_patch_updates.triggered.connect(
            lambda: self.check_patch_updates(manual=True)
        )

        menu = self.menuBar().addMenu("&File")
        choose = QAction("Choose game folder\u2026", self)
        choose.triggered.connect(self._choose_game_dir)
        menu.addAction(choose)
        choose_server = QAction("Choose dedicated server folder\u2026", self)
        choose_server.triggered.connect(self._choose_server_dir)
        menu.addAction(choose_server)
        menu.addAction(self.action_folder)
        menu.addSeparator()
        quit_action = QAction("Exit", self)
        quit_action.setShortcut(QKeySequence.Quit)
        quit_action.triggered.connect(self.close)
        menu.addAction(quit_action)

        help_menu = self.menuBar().addMenu("&Help")
        help_menu.addAction(self.action_patch_updates)
        help_menu.addSeparator()
        about = QAction("About", self)
        about.triggered.connect(self._about)
        help_menu.addAction(about)

    def _build_action_bar(self) -> QWidget:
        """The primary actions, as large buttons, at the bottom of the window."""
        bar = QWidget()
        row = QHBoxLayout(bar)
        row.setContentsMargins(0, 4, 0, 0)
        row.setSpacing(8)

        self.apply_button = QPushButton("Apply checked")
        self.apply_button.setObjectName("primary")
        self.apply_button.setMinimumHeight(40)
        self.apply_button.setMinimumWidth(160)
        self.apply_button.clicked.connect(self._apply)

        self.revert_button = QPushButton("Revert checked")
        self.revert_button.setMinimumHeight(40)
        self.revert_button.setMinimumWidth(150)
        self.revert_button.clicked.connect(self._revert)

        self.apply_all_button = QPushButton("Apply all")
        self.apply_all_button.setMinimumHeight(40)
        self.apply_all_button.setToolTip("Apply every patch that is ready")
        self.apply_all_button.clicked.connect(self._apply_all)

        self.revert_all_button = QPushButton("Revert all")
        self.revert_all_button.setMinimumHeight(40)
        self.revert_all_button.setToolTip("Revert every applied patch")
        self.revert_all_button.clicked.connect(self._revert_all)

        self.rescan_button = QPushButton("Rescan")
        self.rescan_button.setMinimumHeight(40)
        self.rescan_button.clicked.connect(self.refresh)

        self.folder_button = QPushButton("Patch folder")
        self.folder_button.setMinimumHeight(40)
        self.folder_button.clicked.connect(self._open_folder)

        row.addWidget(self.apply_button)
        row.addWidget(self.revert_button)
        row.addWidget(self.apply_all_button)
        row.addWidget(self.revert_all_button)
        row.addStretch(1)
        row.addWidget(self.rescan_button)
        row.addWidget(self.folder_button)
        return bar

    # -- state -----------------------------------------------------------
    def _set_busy(self, busy: bool, message: str = "") -> None:
        self._busy = busy
        self.progress.setVisible(busy)
        self.action_scan.setEnabled(not busy)
        self.rescan_button.setEnabled(not busy)
        self.select_all.setEnabled(not busy)
        self.select_none.setEnabled(not busy)
        if busy:
            self.statusBar().showMessage(message, 0)
        else:
            self.statusBar().clearMessage()
        self._update_actions()

    def _install_for(self, target: str):
        if target == target_mod.SERVER:
            if self._auto_server_install:
                return scanner.resolve_install(self.server_dir, target=target)
            return self._injected_server_install
        if self._injected_install is not None:
            return self._injected_install
        return scanner.resolve_install(self.game_dir, target=target_mod.GAME)

    def _installs(self) -> dict:
        return {
            target_mod.GAME: self._install_for(target_mod.GAME),
            target_mod.SERVER: self._install_for(target_mod.SERVER),
        }

    def _install(self):
        """The game install (kept for callers that only know about the game)."""
        return self._install_for(target_mod.GAME)

    def _store(self, install) -> Store:
        return Store(install.directory)

    def _sync_buttons(self) -> None:
        for action, button in (
            (self.action_apply, self.apply_button),
            (self.action_revert, self.revert_button),
        ):
            button.setEnabled(action.isEnabled())
            button.setToolTip(action.toolTip())

    def refresh(self) -> None:
        if self._busy:
            return
        self._set_busy(True, "Scanning patches…")
        patch_dirs = list(self.patch_dirs)

        def work():
            # Resolving the installs reads both executables, so keep it off the
            # UI thread along with the scan itself.
            installs = self._installs()
            game = installs[target_mod.GAME]
            server = installs[target_mod.SERVER]
            return scanner.scan(
                patch_dirs,
                game,
                self._store(game) if game else None,
                server_install=server,
                server_store=self._store(server) if server else None,
            )

        task = Task(work)
        task.signals.finished.connect(self._on_scan)
        task.signals.failed.connect(self._on_task_failed)
        self.pool.start(task)

    def _on_scan(self, result: scanner.ScanResult) -> None:
        self._set_busy(False)
        if self._pending_rescan:
            self._pending_rescan = False
            self.refresh()
            return
        self.result = result
        self.model.set_rows(result.rows)
        self._sync_param_values(result.rows)
        self._apply_filter()
        self._update_summary()
        self._update_banner()
        self._on_selection()
        self._update_actions()
        if result.errors:
            self.statusBar().showMessage("; ".join(result.errors), 12000)
        elif result.dropped:
            ids = set(result.dropped)
            names = sorted({row.name for row in result.rows if row.id in ids})
            self.statusBar().showMessage(
                "old record cleared for " + ", ".join(names or sorted(ids))
                + " (game files changed)",
                12000,
            )
        elif self._pending_notice:
            self.statusBar().showMessage(self._pending_notice, 12000)
        self._pending_notice = ""

    def _on_task_failed(self, message: str) -> None:
        self._set_busy(False)
        box = QMessageBox(self)
        box.setIcon(QMessageBox.Warning)
        box.setWindowTitle("Something went wrong")
        box.setText(message)
        box.setInformativeText(f"Details were written to:\n{log_path()}")
        box.exec()
        self._update_summary()

    def _update_summary(self) -> None:
        counts = self.result.counts()
        parts = []
        for kind, label in (
            (scanner.KIND_APPLICABLE, "ready"),
            (scanner.KIND_UPDATE, "update available"),
            (scanner.KIND_APPLIED, "applied"),
            (scanner.KIND_EXTERNAL, "patched outside this tool"),
            (scanner.KIND_DEPRECATED, "deprecated"),
            (scanner.KIND_UNRESOLVED, "not for this build"),
            (scanner.KIND_INCOMPATIBLE, "for another game version"),
            (scanner.KIND_BLOCKED, "need another patch"),
            (scanner.KIND_INVALID, "invalid recipe"),
            (scanner.KIND_UNAVAILABLE, "unavailable"),
        ):
            if counts.get(kind):
                parts.append(f"{counts[kind]} {label}")
        total = len(self.result.rows)
        text = f"{total} patch{'es' if total != 1 else ''}"
        if parts:
            text += ": " + ", ".join(parts)
        if self.result.build:
            text += f"  ·  game {self.result.build}"
        if self.result.server_build:
            text += f"  ·  server {self.result.server_build}"
        self.summary.setText(text)
        self.elevation.setText("administrator" if self.result.elevated else "")

    def _update_banner(self) -> None:
        running = self.result.running_labels()
        if running:
            verb = "are" if len(running) > 1 else "is"
            self.banner.setText(
                " and ".join(running)
                + f" {verb} running. Close it before applying or reverting."
            )
            self.banner.setVisible(True)
            self.banner_action.setVisible(False)
            return
        if (
            not self.result.game_dir
            and self.game_dir is None
            and not self.result.server_dir
            and self.server_dir is None
        ):
            self.banner.setText(
                "No game or dedicated server folder found. "
                "Use File → Choose game folder…"
            )
            self.banner.setVisible(True)
            self.banner_action.setVisible(False)
            return
        elevated = is_elevated()
        self.banner_action.setVisible(False)
        if not elevated:
            self.banner.setText("Applying patches needs administrator rights.")
            self.banner.setVisible(True)
            self.banner_action.setText("Run as administrator")
            self.banner_action.setVisible(True)
            return
        self.banner.setVisible(False)

    # -- selection -------------------------------------------------------
    def _apply_filter(self) -> None:
        index = self.filter_box.currentIndex()
        kinds = FILTERS[index][1] if 0 <= index < len(FILTERS) else None
        self.proxy.set_kinds(kinds)

    def _checked_rows(self) -> list[scanner.PatchRow]:
        checked = self.model.checked_ids()
        return [row for row in self.model._rows if row.id in checked]

    def _select_all(self) -> None:
        self.model.set_checked({row.id for row in self.model._rows if row.actionable})

    def _on_selection(self, *_) -> None:
        self._update_actions()
        rows = []
        for index in self.table.selectionModel().selectedRows():
            row = self.model.row_at(index)
            if row is not None and row not in rows:
                rows.append(row)
        self._render_details(rows)
        self._render_parameters(rows)

    def _row_update_needed(self, row: scanner.PatchRow) -> bool:
        """True when an applied patch has a newer recipe or changed options."""
        if not row.revertible or row.recipe is None:
            return False
        if row.recipe.deprecated or row.kind == scanner.KIND_DEPRECATED:
            return False
        if row.outdated:
            return True
        if not row.recipe.parameters:
            return False
        current = self._param_values.get(row.id, {})
        base = row.values or {}
        for parameter in row.recipe.parameters:
            try:
                now = float(current.get(parameter.id, parameter.default))
                was = float(base.get(parameter.id, parameter.default))
            except (TypeError, ValueError):
                continue
            if abs(now - was) > 1e-9:
                return True
        return False

    def _update_actions(self) -> None:
        rows = self._checked_rows()
        can_write = is_elevated() and not self.result.any_running
        apply_ready = any(row.actionable for row in rows)
        update_ready = any(self._row_update_needed(row) for row in rows)
        revert_ready = any(row.revertible for row in rows)
        all_apply = [row for row in self.model._rows if row.actionable]
        all_revert = [row for row in self.model._rows if row.revertible]

        self.action_apply.setEnabled(
            not self._busy and can_write and (apply_ready or update_ready)
        )
        self.action_revert.setEnabled(not self._busy and can_write and revert_ready)
        self.apply_all_button.setEnabled(not self._busy and can_write and bool(all_apply))
        self.revert_all_button.setEnabled(not self._busy and can_write and bool(all_revert))

        has_presets = bool(self._presets)
        self.preset_box.setEnabled(not self._busy and has_presets)
        self.preset_load.setEnabled(not self._busy and has_presets)
        self.preset_delete.setEnabled(not self._busy and has_presets)
        self.preset_save.setEnabled(
            not self._busy and any(row.recipe is not None for row in rows)
        )

        if self._busy:
            return
        if apply_ready and update_ready:
            label = "Apply / update checked"
        elif update_ready:
            label = "Update checked"
        else:
            label = "Apply checked"
        self.action_apply.setText(label)
        self.apply_button.setText(label)

        running = self.result.running_labels()
        reason = (
            "Close " + " and ".join(running) + " first"
            if running
            else "Run as administrator to change game files"
        )
        if not rows:
            self.action_apply.setToolTip("Tick the patches you want to apply")
            self.action_revert.setToolTip("Tick the patches you want to revert")
            self.apply_all_button.setToolTip(
                reason
                if not can_write
                else (
                    "Apply every patch that is ready"
                    if all_apply
                    else "No patches are ready to apply"
                )
            )
            self.revert_all_button.setToolTip(
                reason
                if not can_write
                else (
                    "Revert every applied patch"
                    if all_revert
                    else "No patches are applied"
                )
            )
        elif not can_write:
            for action in (self.action_apply, self.action_revert):
                action.setToolTip(reason)
            self.apply_all_button.setToolTip(reason)
            self.revert_all_button.setToolTip(reason)
        else:
            self.action_apply.setToolTip(
                ""
                if (apply_ready or update_ready)
                else "None of the ticked patches can be applied or updated"
            )
            self.action_revert.setToolTip(
                "" if revert_ready else "None of the ticked patches can be reverted"
            )
            self.apply_all_button.setToolTip(
                "Apply every patch that is ready"
                if all_apply
                else "No patches are ready to apply"
            )
            self.revert_all_button.setToolTip(
                "Revert every applied patch"
                if all_revert
                else "No patches are applied"
            )
        self._sync_buttons()

    def _render_details(self, rows: list[scanner.PatchRow]) -> None:
        self.preview.set_preview(None)
        if not rows:
            self.details.setHtml(
                "<p style='color:#8a8f98'>Select a patch to see what it changes.</p>"
            )
            return
        if len(rows) > 1:
            items = "".join(
                f"<li><b>{html.escape(row.name)}</b>: {html.escape(row.label)}</li>"
                for row in rows
            )
            self.details.setHtml(f"<p>{len(rows)} patches selected</p><ul>{items}</ul>")
            return

        row = rows[0]
        recipe = row.recipe
        if recipe is None:
            self.details.setHtml(f"<p>{html.escape(row.detail)}</p>")
            return
        self.preview.set_preview(recipe.preview_path)

        parts = [
            f"<h2 style='margin:0 0 4px 0'>{html.escape(recipe.name)}</h2>",
            f"<p style='margin:0 0 10px 0;color:#8a8f98'>"
            f"{html.escape(recipe.id)} · v{html.escape(recipe.version)}"
            f"{(' · ' + html.escape(', '.join(recipe.authors))) if recipe.authors else ''}"
            f" · {html.escape(row.target_label)}</p>",
            f"<p style='margin:0 0 10px 0'><b>{html.escape(row.label)}</b>"
            f"{(': ' + html.escape(row.detail)) if row.detail else ''}</p>",
        ]
        if recipe.description:
            parts.append(
                f"<p style='margin:0 0 12px 0'>{html.escape(recipe.description)}</p>"
            )

        if recipe.game.is_generic:
            parts.append(
                "<p style='margin:0 0 6px 0'>Works with any game version.</p>"
            )
        else:
            from ..cli import pretty_identifier

            names = ", ".join(
                pretty_identifier(item) for item in recipe.game.compatibility
            )
            parts.append(f"<p style='margin:0 0 6px 0'>Made for {html.escape(names)}.</p>")

        if recipe.requires:
            parts.append(
                f"<p>Requires: {html.escape(', '.join(recipe.requires))}</p>"
            )
        if recipe.conflicts:
            parts.append(
                f"<p>Conflicts with: {html.escape(', '.join(recipe.conflicts))}</p>"
            )
        if recipe.deprecated:
            parts.append(
                "<p style='margin:0 0 6px 0'><b>Deprecated:</b> this patch can no "
                "longer be applied or updated."
                + (
                    " Tick it and click Revert checked to remove it."
                    if row.revertible
                    else ""
                )
                + "</p>"
            )
        elif row.outdated:
            parts.append(
                "<p style='margin:0 0 6px 0'><b>Update available:</b> "
                f"v{html.escape(recipe.version)} "
                f"(applied v{html.escape(row.applied_version)}). "
                "Tick this patch and click Update checked to update it.</p>"
            )

        parts.append("<h3 style='margin:12px 0 4px 0'>What it changes</h3><ul>")
        for change in row.changes:
            location = change["target"]
            if change.get("file"):
                location += "  →  " + change["file"]
            parts.append(
                f"<li>{html.escape(location)}: {html.escape(change.get('summary', ''))}</li>"
            )
        parts.append("</ul>")
        self.details.setHtml("".join(parts))

    # -- patch options ---------------------------------------------------
    def _sync_param_values(self, rows: list[scanner.PatchRow]) -> None:
        """Seed per-patch values once; keep edits across rescans."""
        for row in rows:
            if not row.recipe or not row.recipe.parameters:
                continue
            if row.id not in self._param_values:
                self._param_values[row.id] = dict(row.values or row.recipe.values)

    def _clear_param_rows(self) -> None:
        while self.params_form.count():
            item = self.params_form.takeAt(0)
            widget = item.widget()
            if widget is not None:
                widget.deleteLater()

    def _render_parameters(self, rows: list[scanner.PatchRow]) -> None:
        self._param_row = None
        self._clear_param_rows()
        if len(rows) != 1:
            self.params_box.setVisible(False)
            return
        row = rows[0]
        recipe = row.recipe
        if recipe is None or not recipe.parameters or recipe.deprecated:
            self.params_box.setVisible(False)
            return
        self._param_row = row
        values = self._param_values.setdefault(
            row.id, dict(row.values or recipe.values)
        )
        for parameter in recipe.parameters:
            value = values.get(parameter.id, parameter.default)
            if parameter.type == "integer":
                field = QSpinBox()
                field.setRange(int(parameter.minimum), int(parameter.maximum))
                field.setSingleStep(max(1, int(parameter.step)))
                field.setValue(int(value))
            else:
                field = QDoubleSpinBox()
                field.setRange(float(parameter.minimum), float(parameter.maximum))
                field.setSingleStep(float(parameter.step))
                step = float(parameter.step)
                step_text = f"{step:g}"
                decimals = len(step_text.split(".")[1]) if "." in step_text else 0
                field.setDecimals(max(0, min(4, decimals)))
                field.setValue(float(value))
            if parameter.unit:
                field.setSuffix(" " + parameter.unit)
            if parameter.help:
                field.setToolTip(parameter.help)
            field.setKeyboardTracking(False)
            field.valueChanged.connect(
                lambda changed, pid=parameter.id, patch_id=row.id: self._on_param_changed(
                    patch_id, pid, changed
                )
            )
            self.params_form.addRow(QLabel(parameter.label), field)
        self.params_box.setVisible(True)
        self._update_param_notice()

    def _on_param_changed(self, patch_id: str, param_id: str, value) -> None:
        # Capture the patch id in the signal connection, not from the current
        # selection: a spinbox can lose focus because the user clicked another
        # patch, and that must still store the value on the patch it belongs to.
        self._param_values.setdefault(patch_id, {})[param_id] = value
        self._update_param_notice()
        self._update_actions()

    def _update_param_notice(self) -> None:
        if self._param_row is None:
            self.params_notice.setVisible(False)
            return
        row = self._param_row
        values = self._param_values.get(row.id, {})
        base = row.values or {}
        changed = any(
            abs(
                float(values.get(p.id, p.default))
                - float(base.get(p.id, p.default))
            )
            > 1e-9
            for p in (row.recipe.parameters if row.recipe else [])
        )
        if row.recipe is not None and row.recipe.deprecated:
            self.params_notice.setText(
                "This patch is deprecated. Tick it and click Revert checked to remove it."
                if row.revertible
                else "This patch is deprecated and can no longer be applied or updated."
            )
            self.params_notice.setVisible(True)
            return
        if row.revertible and (changed or row.outdated):
            if row.outdated and changed:
                text = (
                    f"A newer version (v{row.recipe.version}) is available, and "
                    "these options have changed. Tick this patch and click "
                    "Update checked."
                )
            elif row.outdated:
                text = (
                    f"A newer version (v{row.recipe.version}) is available. "
                    "Tick this patch and click Update checked to update it."
                )
            else:
                text = (
                    "This patch is already applied. Tick it and click "
                    "Update checked to apply these options."
                )
            self.params_notice.setText(text)
            self.params_notice.setVisible(True)
        else:
            self.params_notice.setVisible(False)

    def _reset_params(self) -> None:
        row = self._param_row
        if row is None or row.recipe is None:
            return
        self._param_values[row.id] = {
            parameter.id: parameter.default for parameter in row.recipe.parameters
        }
        self._render_parameters([row])
        self._update_actions()

    # -- presets ---------------------------------------------------------
    def _reload_presets(self, select: str | None = None) -> None:
        current = select if select is not None else self.preset_box.currentText()
        with QSignalBlocker(self.preset_box):
            self.preset_box.clear()
            names = sorted(self._presets)
            if names:
                self.preset_box.addItems(names)
                if current in names:
                    self.preset_box.setCurrentText(current)
                else:
                    self.preset_box.setCurrentIndex(0)
            else:
                self.preset_box.addItem("No saved presets")
        self._update_actions()

    def _selected_preset_name(self) -> str | None:
        name = self.preset_box.currentText().strip()
        return name if name in self._presets else None

    def _save_preset(self, name: str, confirm: bool = True) -> bool:
        rows = [row for row in self._checked_rows() if row.recipe is not None]
        if not rows:
            if confirm:
                QMessageBox.information(
                    self,
                    "No patches ticked",
                    "Tick at least one patch before saving a preset.",
                )
            return False
        clean = name.strip()
        if not clean:
            if confirm:
                QMessageBox.warning(
                    self, "Preset name", "Enter a name for the preset."
                )
            return False
        if confirm and clean in self._presets:
            answer = QMessageBox.question(
                self,
                "Replace preset",
                f"A preset called \u201c{clean}\u201d already exists. Replace it?",
            )
            if answer != QMessageBox.Yes:
                return False
        patches: dict[str, dict] = {}
        for row in rows:
            recipe = self._recipe_with_values(row)
            patches[row.id] = (
                dict(recipe.values) if recipe is not None and recipe.parameters else {}
            )
        try:
            saved_name = presets.save(clean, patches, self.preset_path)
            self._presets = presets.load(self.preset_path)
        except (presets.PresetError, OSError) as exc:
            QMessageBox.warning(self, "Could not save preset", str(exc))
            return False
        self._reload_presets(select=saved_name)
        self.statusBar().showMessage(
            f"Saved preset \u201c{saved_name}\u201d ({len(rows)} patch"
            f"{'es' if len(rows) != 1 else ''}).",
            5000,
        )
        return True

    def _save_preset_dialog(self) -> None:
        current = self._selected_preset_name() or ""
        name, ok = QInputDialog.getText(
            self, "Save preset", "Preset name:", QLineEdit.Normal, current
        )
        if not ok:
            return
        self._save_preset(name, confirm=True)

    def _load_preset(self, name: str) -> bool:
        if name not in self._presets:
            return False
        saved = self._presets[name]
        rows_by_id = {row.id: row for row in self.model._rows}
        available_ids = {
            patch_id for patch_id, row in rows_by_id.items() if row.selectable
        }
        present = {patch_id for patch_id in saved if patch_id in available_ids}
        missing = sorted(patch_id for patch_id in saved if patch_id not in available_ids)
        for patch_id, saved_values in saved.items():
            if patch_id not in present:
                continue
            row = rows_by_id.get(patch_id)
            if row is None or row.recipe is None:
                continue
            if row.recipe.parameters:
                values = {}
                for parameter in row.recipe.parameters:
                    raw = saved_values.get(parameter.id, parameter.default)
                    try:
                        values[parameter.id] = parameter.coerce(
                            raw, f"{row.id}.{parameter.id}"
                        )
                    except RecipeError:
                        values[parameter.id] = parameter.default
                self._param_values[row.id] = values
        self.model.set_checked(present)
        self._on_selection()
        self._update_actions()
        message = (
            f"Loaded preset \u201c{name}\u201d ({len(present)} patch"
            f"{'es' if len(present) != 1 else ''})."
        )
        if missing:
            message += (
                f" {len(missing)} patch"
                f"{'es are' if len(missing) != 1 else ' is'} not available here."
            )
        self.statusBar().showMessage(message, 6000)
        return True

    def _load_selected_preset(self) -> None:
        name = self._selected_preset_name()
        if name is not None:
            self._load_preset(name)

    def _delete_preset(self, name: str, confirm: bool = True) -> bool:
        if name not in self._presets:
            return False
        if confirm:
            answer = QMessageBox.question(
                self,
                "Delete preset",
                f"Delete preset \u201c{name}\u201d?",
            )
            if answer != QMessageBox.Yes:
                return False
        try:
            presets.delete(name, self.preset_path)
        except (presets.PresetError, OSError) as exc:
            QMessageBox.warning(self, "Could not delete preset", str(exc))
            return False
        self._presets.pop(name, None)
        self._reload_presets()
        self.statusBar().showMessage(f"Deleted preset \u201c{name}\u201d.", 4000)
        return True

    def _delete_selected_preset(self) -> None:
        name = self._selected_preset_name()
        if name is not None:
            self._delete_preset(name, confirm=True)

    # -- operations ------------------------------------------------------
    def _confirm(self, rows: list[scanner.PatchRow], verb: str, notes: list[str]) -> bool:
        names = "".join(f"<li>{html.escape(row.name)}</li>" for row in rows)
        message = QMessageBox(self)
        message.setWindowTitle(f"{verb.capitalize()} {len(rows)} patch(es)")
        message.setIcon(QMessageBox.Question)
        message.setText(f"{verb.capitalize()} these patches?")
        message.setInformativeText(
            "<ul>" + names + "</ul>"
            + ("<p>" + "<br>".join(html.escape(note) for note in notes) + "</p>" if notes else "")
        )
        confirm = message.addButton(verb.capitalize(), QMessageBox.AcceptRole)
        message.addButton("Cancel", QMessageBox.RejectRole)
        message.exec()
        return message.clickedButton() is confirm

    def _recipe_with_values(self, row: scanner.PatchRow):
        """Return the row's recipe with its current option values resolved."""
        recipe = row.recipe
        if recipe is None or not recipe.parameters:
            return recipe
        values = self._param_values.get(row.id, {})
        values = {
            parameter.id: values.get(parameter.id, parameter.default)
            for parameter in recipe.parameters
        }
        return recipe.with_values(values)

    def _parameter_summary(self, recipe) -> str:
        if recipe is None or not recipe.parameters:
            return ""
        return ", ".join(
            f"{parameter.label} {recipe.values[parameter.id]:g}{parameter.unit}"
            for parameter in recipe.parameters
        )

    def _apply_checked(self, apply_rows: list[scanner.PatchRow], update_rows: list[scanner.PatchRow]) -> None:
        if not apply_rows and not update_rows:
            return
        grouped: dict[str, dict[str, list[scanner.PatchRow]]] = {}
        for row in apply_rows:
            grouped.setdefault(row.target, {"apply": [], "update": []})["apply"].append(row)
        for row in update_rows:
            grouped.setdefault(row.target, {"apply": [], "update": []})["update"].append(row)
        installs = self._installs()
        missing = [target for target in grouped if installs.get(target) is None]
        if missing:
            names = ", ".join(target_mod.target_spec(item).noun for item in missing)
            QMessageBox.warning(
                self,
                "No install folder",
                f"Choose the {names} folder first.",
            )
            return
        notes = []
        for target in grouped:
            spec = target_mod.target_spec(target)
            notes.append(f"{spec.label} folder: {installs[target].directory}")
        notes.append("Your files are backed up automatically, so this can be undone.")
        notes.append("Close the game and dedicated server before continuing.")
        if update_rows:
            notes.append(
                "Applied patches with new versions or options are updated without "
                "changing the original backup."
            )
        recipes_by_target: dict[str, dict[str, list]] = {}
        for target, group in grouped.items():
            apply_recipes = []
            for row in group["apply"]:
                recipe = self._recipe_with_values(row)
                summary = self._parameter_summary(recipe)
                if summary:
                    notes.append(f"{recipe.name}: {summary}")
                apply_recipes.append(recipe)
            update_recipes = []
            for row in group["update"]:
                recipe = self._recipe_with_values(row)
                summary = self._parameter_summary(recipe)
                notes.append(
                    f"{recipe.name}: update to v{recipe.version}"
                    + (f" ({summary})" if summary else "")
                )
                update_recipes.append(recipe)
            recipes_by_target[target] = {
                "apply": apply_recipes,
                "update": update_recipes,
            }

        verb = "Update" if not apply_rows else "Apply"
        if not self._confirm(apply_rows + update_rows, verb, notes):
            return

        self._set_busy(True, "Updating…" if not apply_rows else "Applying…")

        def work():
            results = []
            for target in grouped:
                install = installs[target]
                store = self._store(install)
                recipes = recipes_by_target[target]
                if recipes["apply"]:
                    plans = engine.plan_set(recipes["apply"], install, store.load())
                    results.extend(engine.apply_plans(plans, store))
                for recipe in recipes["update"]:
                    results.append(engine.update_patch(store, recipe, install=install))
            return results

        task = Task(work)
        task.signals.finished.connect(self._on_applied)
        task.signals.failed.connect(self._on_task_failed)
        self.pool.start(task)

    def _apply(self) -> None:
        checked = self._checked_rows()
        self._apply_checked(
            [row for row in checked if row.actionable],
            [row for row in checked if self._row_update_needed(row)],
        )

    def _apply_all(self) -> None:
        self._apply_checked(
            [row for row in self.model._rows if row.actionable], []
        )

    def _on_applied(self, results: list[dict]) -> None:
        self._set_busy(False)
        lines = [f"{r['id']}: {r['status']} {r['detail']}".strip() for r in results]
        failed = [r for r in results if r["status"] in ("failed", "refused")]
        (QMessageBox.warning if failed else QMessageBox.information)(
            self,
            "Apply / update",
            "\n".join(lines) or "nothing to do",
        )
        self.refresh()

    def _revert(self) -> None:
        self._revert_rows([row for row in self._checked_rows() if row.revertible])

    def _revert_all(self) -> None:
        self._revert_rows([row for row in self.model._rows if row.revertible])

    def _revert_rows(self, rows: list[scanner.PatchRow]) -> None:
        if not rows:
            return
        grouped: dict[str, list[scanner.PatchRow]] = {}
        for row in rows:
            grouped.setdefault(row.target, []).append(row)
        installs = self._installs()
        missing = [target for target in grouped if installs.get(target) is None]
        if missing:
            names = ", ".join(target_mod.target_spec(item).noun for item in missing)
            QMessageBox.warning(
                self,
                "No install folder",
                f"Choose the {names} folder first.",
            )
            return
        notes = []
        for target in grouped:
            spec = target_mod.target_spec(target)
            notes.append(f"{spec.label} folder: {installs[target].directory}")
        notes.append("Close the game and dedicated server first.")
        if not self._confirm(rows, "Revert", notes):
            return

        ids_by_target = {
            target: [row.id for row in grouped[target]] for target in grouped
        }
        self._set_busy(True, "Reverting…")

        def work():
            results = []
            for target in grouped:
                install = installs[target]
                store = self._store(install)
                results.extend(
                    engine.revert_patch(store, patch_id)
                    for patch_id in ids_by_target[target]
                )
            return results

        task = Task(work)
        task.signals.finished.connect(self._on_reverted)
        task.signals.failed.connect(self._on_task_failed)
        self.pool.start(task)

    def _on_reverted(self, results: list[dict]) -> None:
        self._set_busy(False)
        lines = [f"{r['id']}: {r['status']} {r['detail']}".strip() for r in results]
        failed = [r for r in results if r["status"] in ("failed", "refused")]
        (QMessageBox.warning if failed else QMessageBox.information)(
            self, "Revert", "\n".join(lines)
        )
        self.refresh()

    # -- patch library ---------------------------------------------------
    def check_patch_updates(self, manual: bool = False) -> None:
        """Look for a newer patches/ commit and install it in the background."""
        if self.library_dir is None or self._library_syncing:
            return
        self._library_syncing = True
        self._library_manual = manual
        self.action_patch_updates.setEnabled(False)
        state_path = self.library_state

        def work():
            return library.load_state(state_path), library.fetch_latest_sha()

        task = Task(work)
        task.signals.finished.connect(self._on_patch_checked)
        task.signals.failed.connect(self._on_patch_check_failed)
        self.pool.start(task)

    def _finish_patch_sync(self) -> None:
        self._library_syncing = False
        self.action_patch_updates.setEnabled(self.library_dir is not None)

    def _on_patch_checked(self, result) -> None:
        state, sha = result
        previous = str(state.get("commit") or "")
        if sha == previous:
            if library.retry_pending(state, __version__):
                # Same commit, but this app version may now understand recipes
                # the last sync skipped. Install silently without asking again.
                self._install_patch_updates(sha)
                return
            manual = self._library_manual
            self._finish_patch_sync()
            if manual:
                QMessageBox.information(
                    self, "Patch updates", "Your patches are already up to date."
                )
            return
        # First launch has nothing saved yet, so install once without asking.
        if previous and not self._ask_patch_update():
            self._finish_patch_sync()
            return
        self._install_patch_updates(sha)

    def _ask_patch_update(self) -> bool:
        box = QMessageBox(self)
        box.setWindowTitle("Patch updates available")
        box.setIcon(QMessageBox.Question)
        box.setText("New or updated patches are available.")
        box.setInformativeText(
            "Download them now? Patches you have applied stay as they are until "
            "you update them."
        )
        update_button = box.addButton("Update patches", QMessageBox.AcceptRole)
        box.addButton("Not now", QMessageBox.RejectRole)
        box.exec()
        return box.clickedButton() is update_button

    def _install_patch_updates(self, sha: str) -> None:
        library_dir = self.library_dir
        bundled_dir = self.bundled_dir
        state_path = self.library_state

        def work():
            return library.install_snapshot(
                sha,
                bundled_root=bundled_dir,
                target_dir=library_dir,
                state_path=state_path,
                app_version=__version__,
            )

        task = Task(work)
        task.signals.finished.connect(self._on_patches_installed)
        task.signals.failed.connect(self._on_patch_install_failed)
        self.pool.start(task)

    def _on_patches_installed(self, report: library.UpdateReport) -> None:
        manual = self._library_manual
        self._finish_patch_sync()
        if self.library_dir is not None:
            self.patch_dirs = library.catalog_dirs(self.bundled_dir, self.library_dir)
        message = report.summary()
        if report.changed:
            self._pending_notice = message
            if self._busy:
                self._pending_rescan = True
            else:
                self.refresh()
        else:
            self.statusBar().showMessage(message, 8000)
            if manual:
                QMessageBox.information(self, "Patch updates", message)

    def _on_patch_check_failed(self, message: str) -> None:
        manual = self._library_manual
        self._finish_patch_sync()
        if manual:
            QMessageBox.warning(
                self,
                "Patch updates",
                f"Could not check for patch updates: {message}",
            )

    def _on_patch_install_failed(self, message: str) -> None:
        manual = self._library_manual
        self._finish_patch_sync()
        if manual:
            QMessageBox.warning(
                self,
                "Patch updates",
                f"Could not install patch updates: {message}",
            )

    # -- misc ------------------------------------------------------------
    def check_for_updates(self) -> None:
        """Check GitHub in the background; stay silent on any failure."""
        task = Task(lambda: updates.check_for_update(__version__))
        task.signals.finished.connect(self._on_update_checked)
        task.signals.failed.connect(lambda _message: None)
        self.pool.start(task)

    def _on_update_checked(self, info: updates.UpdateInfo | None) -> None:
        if info is not None:
            self._show_update_popup(info)

    def _show_update_popup(self, info: updates.UpdateInfo) -> None:
        url = info.releases_url
        box = QMessageBox(self)
        box.setWindowTitle("Update available")
        box.setIcon(QMessageBox.Information)
        box.setTextFormat(Qt.RichText)
        box.setText(
            f"<b>A newer version is available: v{html.escape(info.latest)}</b><br><br>"
            f"You have v{html.escape(info.current)}.<br>"
            f"<a href='{html.escape(url)}'>{html.escape(url)}</a>"
        )
        box.setTextInteractionFlags(Qt.TextBrowserInteraction)
        label = box.findChild(QLabel, "qt_msgbox_label")
        if label is not None:
            label.setOpenExternalLinks(True)
        open_button = box.addButton("Open releases", QMessageBox.ActionRole)
        box.addButton(QMessageBox.Close)
        box.setWindowModality(Qt.NonModal)
        box.setAttribute(Qt.WA_DeleteOnClose, True)
        box.buttonClicked.connect(
            lambda button: QDesktopServices.openUrl(url) if button is open_button else None
        )
        self._update_box = box
        box.show()

    def _open_folder(self) -> None:
        folder = self.patch_dir
        if self.library_dir is not None and self.library_dir.is_dir():
            folder = self.library_dir
        QDesktopServices.openUrl(f"file:///{folder.resolve().as_posix()}")

    def _choose_game_dir(self) -> None:
        chosen = QFileDialog.getExistingDirectory(self, "Select the Assetto Corsa EVO folder")
        if not chosen:
            return
        self.game_dir = chosen
        self.settings.setValue("game_dir", chosen)
        self.refresh()

    def _choose_server_dir(self) -> None:
        chosen = QFileDialog.getExistingDirectory(
            self, "Select the Assetto Corsa EVO Dedicated Server folder"
        )
        if not chosen:
            return
        self.server_dir = chosen
        self.settings.setValue("server_dir", chosen)
        self.refresh()

    def _elevate(self) -> None:
        args: list[str] = []
        # The default catalog is rebuilt from the same paths when the app starts.
        if self.library_dir is None:
            for directory in self.patch_dirs:
                args += ["--patch-dir", str(directory)]
        if self.game_dir:
            args += ["--game-dir", self.game_dir]
        if self.server_dir:
            args += ["--server-dir", self.server_dir]
        if relaunch_elevated(args):
            self.close()
        else:
            QMessageBox.warning(
                self, "Not elevated", "The administrator prompt was declined."
            )

    def _about(self) -> None:
        url = "https://github.com/Blumlaut/acevo-community-patches"
        box = QMessageBox(self)
        box.setWindowTitle("About")
        box.setIcon(QMessageBox.Information)
        box.setTextFormat(Qt.RichText)
        box.setText(
            "<b>AC Evo Community Patches</b><br>"
            f"Version {__version__}<br><br>"
            "Patches for Assetto Corsa EVO and its dedicated server.<br>"
            "Apply what you choose, and undo it whenever you like.<br>"
            "Steam can also restore the original files at any time.<br><br>"
            f"<a href='{url}'>{url}</a>"
        )
        box.setTextInteractionFlags(Qt.TextBrowserInteraction)
        label = box.findChild(QLabel, "qt_msgbox_label")
        if label is not None:
            label.setOpenExternalLinks(True)
        github = box.addButton("Open GitHub", QMessageBox.ActionRole)
        box.addButton(QMessageBox.Close)
        box.exec()
        if box.clickedButton() is github:
            QDesktopServices.openUrl(url)
