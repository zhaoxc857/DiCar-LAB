"""Keyboard navigation and the workspace viewport."""
from PySide6.QtCore import QRect, QSize, Qt, Signal
from PySide6.QtGui import QColor
from PySide6.QtWidgets import (
    QLayout, QLineEdit, QStackedWidget, QStyle, QStyledItemDelegate, QTreeWidget,
)

from ui.icons import icon


class PageStack(QStackedWidget):
    """Let the surrounding scroll area respond only to the current page."""

    def __init__(self):
        super().__init__()
        layout = self.layout()
        if layout is not None:
            layout.setSizeConstraint(QLayout.SizeConstraint.SetNoConstraint)
        self.currentChanged.connect(self.updateGeometry)

    def minimumSizeHint(self):
        page = self.currentWidget()
        if page is None:
            return QSize(0, 0)
        return page.minimumSizeHint().expandedTo(page.minimumSize())

    def sizeHint(self):
        return self.minimumSizeHint()

    def heightForWidth(self, width):
        # QStackedLayout normally reports the tallest hidden word-wrapped page.
        return self.minimumSizeHint().height()


class PageSearch(QLineEdit):
    cancelled = Signal()

    def keyPressEvent(self, event):
        if event.key() == Qt.Key.Key_Escape:
            self.clear()
            self.cancelled.emit()
            return
        super().keyPressEvent(event)


class NavigationDelegate(QStyledItemDelegate):
    """The tree still provides native selection, accessibility and key handling."""

    def __init__(self, tree: QTreeWidget, names):
        super().__init__(tree)
        self.icons = {name: (icon(name, "#afc7e7"), icon(name, "#ffffff")) for name in names}
        self.arrows = (icon("收起", "#99b2d3"), icon("展开", "#99b2d3"))

    def sizeHint(self, option, index):
        return QSize(150, 35 if index.parent().isValid() else 33)

    def paint(self, painter, option, index):
        painter.save()
        painter.setRenderHint(painter.RenderHint.Antialiasing)
        item = index.parent().isValid()
        name = index.data()
        flags = QStyle.StateFlag
        selected = bool(option.state & flags.State_Selected) and item
        hover = bool(option.state & flags.State_MouseOver)
        rect = option.rect.adjusted(0, 1, -3, -1)
        if hover or selected or option.state & flags.State_HasFocus:
            painter.setBrush(QColor("#2c61df" if selected else "#203653"))
            painter.setPen(QColor("#99bbff") if option.state & flags.State_HasFocus else Qt.PenStyle.NoPen)
            painter.drawRoundedRect(rect, 7, 7)
        center = rect.center().y()
        font = option.font
        font.setPixelSize(14 if item else 12)
        font.setBold(selected or not item)
        painter.setFont(font)
        if item:
            self.icons[name][int(selected)].paint(painter, QRect(13, center - 9, 18, 18))
            painter.setPen(QColor("#ffffff" if selected else "#e1ebfa"))
        else:
            arrow = self.arrows[int(bool(option.state & flags.State_Open))]
            arrow.paint(painter, QRect(rect.right() - 24, center - 7, 14, 14))
            painter.setPen(QColor("#9bb3d2"))
        align = Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter
        painter.drawText(rect.adjusted(43 if item else 10, 0, -3, 0), align, name)
        painter.restore()
