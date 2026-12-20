"""Table model and filtering for the patch list."""

from __future__ import annotations

from PySide6.QtCore import QAbstractTableModel, QModelIndex, QSortFilterProxyModel, Qt
from PySide6.QtGui import QColor

from . import scanner

COLUMNS = ["", "Patch", "Target", "Status", "Changes", "Version"]

CHECK_COLUMN = 0
TARGET_COLUMN = 2
STATUS_COLUMN = 3
CHANGES_COLUMN = 4
VERSION_COLUMN = 5
SORT_ROLE = Qt.UserRole + 1
ROW_ROLE = Qt.UserRole + 2


class PatchTableModel(QAbstractTableModel):
    def __init__(self, colors: dict[str, str] | None = None):
        super().__init__()
        self._rows: list[scanner.PatchRow] = []
        self._colors = colors or {}
        self._checked: set[str] = set()

    # -- population ------------------------------------------------------
    def set_rows(self, rows: list[scanner.PatchRow]) -> None:
        self.beginResetModel()
        self._rows = list(rows)
        present = {row.id for row in self._rows if row.selectable}
        self._checked &= present
        self.endResetModel()

    # -- checkboxes ------------------------------------------------------
    def checked_ids(self) -> set[str]:
        return set(self._checked)

    def is_checked(self, row: scanner.PatchRow) -> bool:
        return row.selectable and row.id in self._checked

    def set_checked(self, ids) -> None:
        unavailable = {row.id for row in self._rows if not row.selectable}
        self._checked = {i for i in ids if i not in unavailable}
        if self._rows:
            self.dataChanged.emit(
                self.index(0, CHECK_COLUMN),
                self.index(len(self._rows) - 1, CHECK_COLUMN),
                [Qt.CheckStateRole],
            )

    def toggle(self, row: scanner.PatchRow) -> None:
        if not row.selectable:
            return
        if row.id in self._checked:
            self._checked.discard(row.id)
        else:
            self._checked.add(row.id)
        index = self.index(self._rows.index(row), CHECK_COLUMN)
        self.dataChanged.emit(index, index, [Qt.CheckStateRole])

    def set_colors(self, colors: dict[str, str]) -> None:
        self._colors = colors
        if self._rows:
            top = self.index(0, STATUS_COLUMN)
            bottom = self.index(len(self._rows) - 1, STATUS_COLUMN)
            self.dataChanged.emit(top, bottom, [Qt.ForegroundRole])

    def row_at(self, index: QModelIndex) -> scanner.PatchRow | None:
        if not index.isValid():
            return None
        source = index
        model = index.model()
        if isinstance(model, QSortFilterProxyModel):
            source = model.mapToSource(index)
        if 0 <= source.row() < len(self._rows):
            return self._rows[source.row()]
        return None

    # -- Qt interface ----------------------------------------------------
    def rowCount(self, parent=QModelIndex()) -> int:  # noqa: B008 - Qt signature
        return 0 if parent.isValid() else len(self._rows)

    def columnCount(self, parent=QModelIndex()) -> int:  # noqa: B008
        return 0 if parent.isValid() else len(COLUMNS)

    def flags(self, index):
        base = Qt.ItemIsEnabled | Qt.ItemIsSelectable
        if not index.isValid():
            return base
        row = self._rows[index.row()]
        if not row.selectable:
            return base
        if index.column() == CHECK_COLUMN:
            return base | Qt.ItemIsUserCheckable
        return base

    def setData(self, index, value, role=Qt.EditRole):
        if not index.isValid() or index.column() != CHECK_COLUMN:
            return False
        if role != Qt.CheckStateRole:
            return False
        # Views and delegates hand this back as a plain int, and PySide6 enums
        # are strict, so 2 != Qt.CheckState.Checked. Coerce, and never raise out
        # of a method Qt calls from C++ - an exception there crashes the process.
        try:
            state = value if isinstance(value, Qt.CheckState) else Qt.CheckState(value)
        except (TypeError, ValueError):
            return False
        if 0 <= index.row() < len(self._rows):
            row = self._rows[index.row()]
            if not row.selectable:
                return False
            if state == Qt.CheckState.Checked:
                self._checked.add(row.id)
            else:
                self._checked.discard(row.id)
            self.dataChanged.emit(index, index, [Qt.CheckStateRole])
        return True

    def headerData(self, section, orientation, role=Qt.DisplayRole):
        if role != Qt.DisplayRole or orientation != Qt.Horizontal:
            return None
        return COLUMNS[section]

    def data(self, index, role=Qt.DisplayRole):
        if not index.isValid():
            return None
        row = self._rows[index.row()]
        column = index.column()
        unavailable = not row.selectable

        if role == Qt.CheckStateRole and column == CHECK_COLUMN:
            if unavailable:
                return None
            return Qt.Checked if row.id in self._checked else Qt.Unchecked

        if role == Qt.DisplayRole:
            if column == CHECK_COLUMN:
                return None
            if column == 1:
                return row.name
            if column == TARGET_COLUMN:
                return row.target_short
            if column == STATUS_COLUMN:
                return row.label
            if column == CHANGES_COLUMN:
                return str(len(row.recipe.all_changes)) if row.recipe else "-"
            if column == VERSION_COLUMN:
                return row.version
            return None

        if role == Qt.ForegroundRole:
            if unavailable:
                color = self._colors.get(scanner.KIND_UNAVAILABLE)
            elif column == STATUS_COLUMN:
                color = self._colors.get(row.kind)
            else:
                color = None
            return QColor(color) if color else None

        if role == Qt.ToolTipRole:
            if unavailable:
                return f"{row.label}: {row.detail} ({row.target_label})"
            if row.detail:
                return f"{row.label}: {row.detail}"
            return row.label

        if role == SORT_ROLE:
            if column == STATUS_COLUMN:
                return row.label.casefold()
            if column == CHANGES_COLUMN:
                return len(row.recipe.all_changes) if row.recipe else 0
            return str(self.data(index, Qt.DisplayRole) or "").casefold()

        if role == ROW_ROLE:
            return row

        if role == Qt.TextAlignmentRole and column in (CHANGES_COLUMN,):
            return int(Qt.AlignCenter)

        return None

    def sort(self, column: int, order=Qt.AscendingOrder) -> None:
        reverse = order == Qt.DescendingOrder
        self.beginResetModel()
        self._rows.sort(
            key=lambda row: (
                str(self._sort_key(row, column)),
            ),
            reverse=reverse,
        )
        self.endResetModel()

    @staticmethod
    def _sort_key(row: scanner.PatchRow, column: int):
        if column == STATUS_COLUMN:
            return row.label.casefold()
        if column == CHANGES_COLUMN:
            return len(row.recipe.all_changes) if row.recipe else 0
        if column == 1:
            return row.name.casefold()
        if column == TARGET_COLUMN:
            return row.target_short.casefold()
        if column == VERSION_COLUMN:
            return row.version.casefold()
        return ""


class FilterProxy(QSortFilterProxyModel):
    """Search text + a status filter, without hiding rows from the details pane."""

    def __init__(self):
        super().__init__()
        self._text = ""
        self._kinds: set[str] | None = None
        self.setSortRole(SORT_ROLE)
        self.setDynamicSortFilter(True)

    def set_text(self, text: str) -> None:
        self._text = text.strip().casefold()
        self.invalidateFilter()

    def set_kinds(self, kinds: set[str] | None) -> None:
        self._kinds = kinds
        self.invalidateFilter()

    def filterAcceptsRow(self, row: int, parent) -> bool:
        model = self.sourceModel()
        if model is None:
            return True
        row_data = model._rows[row]
        if self._kinds is not None and row_data.kind not in self._kinds:
            return False
        if not self._text:
            return True
        haystack = " ".join(
            [
                row_data.name,
                row_data.id,
                row_data.label,
                row_data.target_short,
                row_data.target_label,
                row_data.targets,
                row_data.authors,
                row_data.detail,
                row_data.recipe.description if row_data.recipe else "",
            ]
        ).casefold()
        return self._text in haystack
