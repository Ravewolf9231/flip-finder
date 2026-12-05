"""Shared GUI pieces: sortable tables, money fields, small form dialogs."""

from __future__ import annotations

from decimal import ROUND_HALF_UP, Decimal, InvalidOperation
from typing import Any, Callable, Iterable

from PySide6.QtCore import Qt, QUrl
from PySide6.QtGui import QDesktopServices
from PySide6.QtWidgets import (
    QAbstractItemView, QCheckBox, QComboBox, QDialog, QDialogButtonBox, QFormLayout, QHBoxLayout, QHeaderView,
    QLineEdit, QMessageBox, QPushButton, QSpinBox, QTableWidget, QTableWidgetItem, QWidget,
)

from ..imports import parse_date, parse_money


def dollars(cents: int | None) -> str:
    if cents is None:
        return ""
    sign = "-" if cents < 0 else ""
    return f"{sign}${abs(cents) / 100:,.2f}"


def percent(bps: int | None) -> str:
    return "" if bps is None else f"{bps / 100:.0f}%"


def open_url(url: str | None) -> None:
    if url:
        QDesktopServices.openUrl(QUrl(url))


class SortItem(QTableWidgetItem):
    """A table cell that sorts by a hidden key (numbers sort as numbers, blanks last)."""

    def __init__(self, text: str, key: Any = None):
        super().__init__(text)
        self.key = key if key is not None else text
        self.setFlags(self.flags() & ~Qt.ItemFlag.ItemIsEditable)

    def __lt__(self, other: QTableWidgetItem) -> bool:  # type: ignore[override]
        a, b = self.key, getattr(other, "key", other.text())
        if a is None or a == "":
            return False
        if b is None or b == "":
            return True
        try:
            return a < b
        except TypeError:
            return str(a) < str(b)


class DataTable(QTableWidget):
    """Read-only, sortable table. Each row carries an id you can get back with selected_ids()."""

    def __init__(self, headers: list[str], parent: QWidget | None = None, stretch: int | None = None):
        super().__init__(0, len(headers), parent)
        self.setHorizontalHeaderLabels(headers)
        self.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.setAlternatingRowColors(True)
        self.verticalHeader().setVisible(False)
        self.setSortingEnabled(True)
        header = self.horizontalHeader()
        header.setSectionResizeMode(QHeaderView.ResizeMode.Interactive)
        if stretch is not None:
            header.setSectionResizeMode(stretch, QHeaderView.ResizeMode.Stretch)

    def set_rows(self, rows: Iterable[tuple[Any, list[tuple[str, Any] | str]]]) -> None:
        """rows: (row id, [cell text or (cell text, sort key), ...])."""
        sort_col = self.horizontalHeader().sortIndicatorSection()
        sort_order = self.horizontalHeader().sortIndicatorOrder()
        self.setSortingEnabled(False)
        self.setRowCount(0)
        for row_id, cells in rows:
            r = self.rowCount()
            self.insertRow(r)
            for c, cell in enumerate(cells):
                text, key = cell if isinstance(cell, tuple) else (cell, None)
                item = SortItem("" if text is None else str(text), key)
                if c == 0:
                    item.setData(Qt.ItemDataRole.UserRole, row_id)
                if isinstance(key, (int, float)) and item.text()[:1] in "$-0123456789":
                    item.setTextAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
                self.setItem(r, c, item)
        self.setSortingEnabled(True)
        self.sortItems(sort_col, sort_order)
        self.resizeColumnsToContents()
        for c in range(self.columnCount()):
            if self.columnWidth(c) > 380:
                self.setColumnWidth(c, 380)

    def selected_ids(self) -> list[Any]:
        rows = sorted({i.row() for i in self.selectedIndexes()})
        return [self.item(r, 0).data(Qt.ItemDataRole.UserRole) for r in rows if self.item(r, 0)]

    def selected_id(self) -> Any:
        ids = self.selected_ids()
        return ids[0] if ids else None


def button_row(*buttons: tuple[str, Callable[[], None]] | QWidget) -> tuple[QHBoxLayout, dict[str, QPushButton]]:
    layout = QHBoxLayout()
    made = {}
    for b in buttons:
        if isinstance(b, QWidget):
            layout.addWidget(b)
            continue
        label, fn = b
        btn = QPushButton(label)
        btn.clicked.connect(lambda _=False, f=fn: f())
        layout.addWidget(btn)
        made[label] = btn
    layout.addStretch(1)
    return layout, made


class FormDialog(QDialog):
    """A quick form. fields: (key, label, kind, default, options) with kind in
    text, password, money, percent, int, date, check, choice.
    values() returns parsed values: money in cents, percent in basis points."""

    def __init__(self, title: str, fields: list[tuple], parent: QWidget | None = None,
                 required: tuple[str, ...] = ()):
        super().__init__(parent)
        self.setWindowTitle(title)
        self.setMinimumWidth(420)
        self.fields = fields
        self.required = required
        self.widgets: dict[str, QWidget] = {}
        form = QFormLayout(self)
        for key, label, kind, default, *rest in fields:
            options = rest[0] if rest else None
            if kind == "check":
                w = QCheckBox()
                w.setChecked(bool(default))
            elif kind == "choice":
                w = QComboBox()
                for value, text in options:
                    w.addItem(text, value)
                if default is not None:
                    idx = w.findData(default)
                    w.setCurrentIndex(max(0, idx))
            elif kind == "int":
                w = QSpinBox()
                lo, hi = options or (0, 1_000_000)
                w.setRange(lo, hi)
                w.setValue(int(default or 0))
            else:
                w = QLineEdit()
                if kind == "money" and isinstance(default, int):
                    w.setText(f"{default / 100:.2f}")
                elif kind == "percent" and isinstance(default, int):
                    w.setText(f"{default / 100:g}")
                elif default is not None:
                    w.setText(str(default))
                if kind == "money":
                    w.setPlaceholderText("0.00")
                elif kind == "percent":
                    w.setPlaceholderText("e.g. 20 for 20%")
                elif kind == "date":
                    w.setPlaceholderText("YYYY-MM-DD (blank = now)")
                elif kind == "password":
                    w.setEchoMode(QLineEdit.EchoMode.Password)
            self.widgets[key] = w
            form.addRow(label, w)
        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel)
        buttons.accepted.connect(self._accept)
        buttons.rejected.connect(self.reject)
        form.addRow(buttons)

    def _accept(self) -> None:
        try:
            values = self.values()
        except ValueError as e:
            QMessageBox.warning(self, "Check the form", str(e))
            return
        missing = [label for key, label, *_ in self.fields if key in self.required and values.get(key) in (None, "")]
        if missing:
            QMessageBox.warning(self, "Check the form", "Please fill in: " + ", ".join(missing))
            return
        self.accept()

    def values(self) -> dict[str, Any]:
        out: dict[str, Any] = {}
        for key, label, kind, *_ in self.fields:
            w = self.widgets[key]
            if kind == "check":
                out[key] = w.isChecked()  # type: ignore[attr-defined]
            elif kind == "choice":
                out[key] = w.currentData()  # type: ignore[attr-defined]
            elif kind == "int":
                out[key] = w.value()  # type: ignore[attr-defined]
            else:
                text = w.text().strip()  # type: ignore[attr-defined]
                if kind == "money":
                    if text and parse_money(text) is None:
                        raise ValueError(f"{label}: not a dollar amount")
                    out[key] = parse_money(text) if text else None
                elif kind == "percent":
                    out[key] = _percent_bps(text, label) if text else None
                elif kind == "date":
                    if text and parse_date(text) is None:
                        raise ValueError(f"{label}: use YYYY-MM-DD")
                    out[key] = parse_date(text) if text else None
                else:
                    out[key] = text or None
        return out


def _percent_bps(text: str, label: str) -> int:
    try:
        value = Decimal(text.rstrip("%").strip())
    except InvalidOperation:
        raise ValueError(f"{label}: not a percentage") from None
    if not 0 <= value <= 100:
        raise ValueError(f"{label}: must be between 0 and 100")
    return int((value * 100).quantize(Decimal("1"), ROUND_HALF_UP))


def ask(parent: QWidget, title: str, fields: list[tuple], required: tuple[str, ...] = ()) -> dict[str, Any] | None:
    dlg = FormDialog(title, fields, parent, required)
    return dlg.values() if dlg.exec() == QDialog.DialogCode.Accepted else None


def error(parent: QWidget, message: str) -> None:
    QMessageBox.warning(parent, "Flip Finder", message)


def info(parent: QWidget, message: str) -> None:
    QMessageBox.information(parent, "Flip Finder", message)
