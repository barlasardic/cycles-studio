"""Scalable vector artwork for the virtual instrument enclosure."""

import math

from PySide6.QtCore import QPointF, QRectF, Qt
from PySide6.QtGui import QColor, QFont, QLinearGradient, QPainter, QPen, QRadialGradient
from PySide6.QtWidgets import QWidget

WIDTH = 608
HEIGHT = 405

# Face positions in enclosure units. Input IDs still come from the profile.
KEY_POSITIONS = {
    "BACK": (42, 181, 38),
    "SETTINGS": (97, 181, 38),
    "TEMPO": (152, 181, 38),
    "RECORD": (42, 227, 38),
    "PLAY": (97, 227, 38),
    "STOP": (152, 227, 38),
    "FUNCTION": (49, 271, 49),
    "RETRIG": (145, 271, 49),
    "PATTERN": (49, 310, 49),
    "TRACK": (145, 310, 49),
    "MACHINE": (205, 107, 40),
    "PUNCH": (205, 154, 40),
    "GATE": (205, 201, 40),
    "LFO": (205, 248, 40),
    "PAGE": (555, 311, 43),
}
ENCODER_ROWS = (
    ("PITCH", "DECAY", "COLOR", "SHAPE", "VOLUME"),
    ("SWEEP", "CONTOUR", "DELAY SEND", "REVERB SEND", "REVERB SIZE"),
    ("LFO SPEED", "VOL+DIST", "SWING", "CHANCE", "DELAY TIME"),
)
ENCODER_POSITIONS = {
    label: (276 + 70 * column, 108 + 69 * row)
    for row, entries in enumerate(ENCODER_ROWS)
    for column, label in enumerate(entries)
}
ENCODER_POSITIONS["LEVEL/DATA"] = (42, 111)


def gradient(rect, top, bottom):
    fill = QLinearGradient(rect.topLeft(), rect.bottomLeft())
    fill.setColorAt(0, QColor(top))
    fill.setColorAt(1, QColor(bottom))
    return fill


def rounded(painter, rect, radius, fill, stroke=None):
    painter.setBrush(fill if not isinstance(fill, str) else QColor(fill))
    painter.setPen(QPen(QColor(stroke), 0.65) if stroke else Qt.PenStyle.NoPen)
    painter.drawRoundedRect(rect, radius, radius)


def type_line(painter, rect, text, size, color, *, bold=False, left=False):
    font = QFont(painter.font())
    # Convert face units to points at the 96 dpi logical baseline.
    font.setPointSizeF(size * 0.75)
    font.setWeight(QFont.Weight.DemiBold if bold else QFont.Weight.Medium)
    font.setStretch(94)
    painter.setFont(font)
    painter.setPen(QColor(color))
    alignment = Qt.AlignmentFlag.AlignVCenter
    alignment |= Qt.AlignmentFlag.AlignLeft if left else Qt.AlignmentFlag.AlignHCenter
    painter.drawText(rect, alignment, text)


def paint_key(widget, kind, caption, symbol, held, lit, has_led):
    height = {"pad": 50, "trig": 38, "mode-key": 38}.get(kind, 43)
    painter = QPainter(widget)
    painter.setRenderHint(QPainter.RenderHint.Antialiasing)
    size = widget.height() / height
    painter.scale(size, size)
    width = widget.width() / size
    cap_height = {"pad": 40, "trig": 29, "mode-key": 27, "key": 30}.get(kind, 27)
    face = QRectF(3, 2 + (2.5 if held else 0), width - 6, cap_height)
    shadow = face.adjusted(-1, 2, 1, 4)
    rounded(painter, shadow, 5, QColor(40, 33, 29, 48))
    if kind == "pad":
        top, bottom, edge = "#545652", "#303230", "#171918"
    elif kind == "trig":
        top, bottom, edge = "#575954", "#353633", "#20211f"
    else:
        top, bottom, edge = "#4c4e4b", "#282b29", "#1f211f"
    if held:
        top, bottom = "#6b6f69", "#434843"
    elif widget.underMouse() and widget.isEnabled():
        top = "#656962"
    rounded(painter, face, 5, edge, "#252723")
    bevel = face.adjusted(1.2, 0.8, -1.2, -2.5)
    rounded(painter, bevel, 4, gradient(bevel, top, bottom))
    rounded(
        painter,
        QRectF(bevel.x() + 2, bevel.y() + 1, bevel.width() - 4, 1),
        0.6,
        QColor(246, 245, 235, 36),
    )
    if widget.hasFocus():
        rounded(painter, face.adjusted(-1.3, -1.3, 1.3, 1.3), 6, Qt.BrushStyle.NoBrush, "#167674")
    legend = symbol or caption
    type_line(
        painter, face.translated(0, 0.5), legend, 10 if symbol else 7.15, "#f4f2e9", bold=True
    )
    if has_led:
        dot = QPointF(face.right() - 5.6, face.y() + 5.6)
        if lit:
            glow = QRadialGradient(dot, 7)
            glow.setColorAt(0, QColor(255, 97, 72, 185))
            glow.setColorAt(1, QColor(255, 97, 72, 0))
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(glow)
            painter.drawEllipse(dot, 7, 7)
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(QColor("#ff7863" if lit else "#232521"))
        painter.drawEllipse(dot, 1.8, 1.8)
    if symbol:
        type_line(
            painter,
            QRectF(0, cap_height + 5, width, height - cap_height - 5),
            caption,
            7.15,
            "#373731",
            bold=True,
        )


def paint_encoder(widget, caption, variant, held):
    painter = QPainter(widget)
    painter.setRenderHint(QPainter.RenderHint.Antialiasing)
    scale = widget.height() / 57
    painter.scale(scale, scale)
    width = widget.width() / scale
    center = QPointF(width / 2, 20)
    # The ribbed sides and highlight are fixed. No parameter position is drawn.
    shadow = QRadialGradient(center + QPointF(1.5, 5.5), 23)
    shadow.setColorAt(0.6, QColor(44, 37, 31, 107))
    shadow.setColorAt(1, QColor(44, 37, 31, 0))
    painter.setPen(Qt.PenStyle.NoPen)
    painter.setBrush(shadow)
    painter.drawEllipse(center + QPointF(1.5, 5.5), 23, 21)
    top, bottom, rim = {
        "data": ("#557b94", "#294c67", "#294760"),
        "volume": ("#f1eee0", "#bcb8a7", "#b5ae9e"),
        "standard": ("#62635e", "#383a37", "#282a27"),
    }[variant]
    y = 1.8 if held else 0
    side = center + QPointF(0, 3.1)
    painter.setBrush(QColor(rim))
    painter.drawEllipse(side, 17.5, 17.4)
    painter.setPen(QPen(QColor(22, 22, 19, 100), 0.65))
    for degrees in range(10, 180, 13):
        angle = math.radians(degrees)
        p = center + QPointF(math.cos(angle) * 17.0, math.sin(angle) * 16.1)
        painter.drawLine(p + QPointF(0, 1 + y), p + QPointF(0.2, 3.2))
    face = QRectF(center.x() - 17, center.y() - 17 + y, 34, 34)
    painter.setPen(QPen(QColor(rim), 0.8))
    painter.setBrush(gradient(face, top, bottom))
    painter.drawEllipse(face)
    painter.setBrush(Qt.BrushStyle.NoBrush)
    painter.setPen(QPen(QColor(247, 245, 234, 75), 0.8))
    painter.drawArc(face.adjusted(1, 1, -1, -1), 20 * 16, 152 * 16)
    if widget.hasFocus():
        painter.setPen(QPen(QColor("#167674"), 1.4))
        painter.drawEllipse(face.adjusted(-3, -3, 3, 3))
    type_line(painter, QRectF(0, 44, width, 12), caption, 7.4, "#373731", bold=True)


class Enclosure(QWidget):
    def __init__(self, title, model):
        super().__init__()
        self.title, self.model = title, model
        self.parts = {}
        self.setMinimumSize(720, 480)

    def place(self, widget, x, y, width, height):
        widget.setParent(self)
        self.parts[widget] = QRectF(x - width / 2, y - height / 2, width, height)
        return widget

    def _geometry(self):
        scale = min((self.width() - 20) / WIDTH, (self.height() - 20) / HEIGHT)
        x = (self.width() - WIDTH * scale) / 2
        y = (self.height() - HEIGHT * scale) / 2 - 2
        return x, y, scale

    def resizeEvent(self, event):
        x, y, scale = self._geometry()
        for widget, rect in self.parts.items():
            widget.setGeometry(
                round(x + scale * rect.x()),
                round(y + scale * rect.y()),
                round(scale * rect.width()),
                round(scale * rect.height()),
            )

    def paintEvent(self, event):
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        x, y, scale = self._geometry()
        painter.translate(x, y)
        painter.scale(scale, scale)

        outer = QRectF(0, 0, WIDTH, HEIGHT)
        for spread in range(7, 0, -1):
            shade = outer.adjusted(-spread, -spread, spread, spread).translated(1, 4)
            rounded(painter, shade, 17 + spread, QColor(58, 45, 32, 7))
        rounded(painter, outer, 17, gradient(outer, "#f3f0e8", "#c4beb2"), "#b6afa2")
        inner = outer.adjusted(1.1, 1, -1.1, -4.6)
        rounded(painter, inner, 16, gradient(inner, "#f5f2eb", "#d8d3c8"), "#f7f4ed")
        well = QRectF(16, 67, WIDTH - 32, HEIGHT - 83)
        rounded(painter, well, 9, "#f0ece1", "#e9e4d9")
        deck = well.adjusted(0.9, 1, -0.9, -1.6)
        rounded(painter, deck, 8.6, gradient(deck, "#d3cdc1", "#e3ded4"), "#b4aea2")
        line = QPen(QColor("#bbb5a9"), 0.65)
        painter.setPen(line)
        painter.drawLine(QPointF(234, 78), QPointF(234, 275))
        painter.drawLine(QPointF(25, 339), QPointF(583, 339))
        for x in (163.2, 302.8, 442.4):
            painter.drawLine(QPointF(x, 350), QPointF(x, 376))
        # Recessed fasteners at the edge of the enclosure.
        for x in (28, 580):
            painter.setPen(QPen(QColor("#a7a094"), 0.6))
            painter.setBrush(QColor("#ded9cf"))
            painter.drawEllipse(QPointF(x, 53), 2.6, 2.6)
            painter.drawLine(QPointF(x - 1, 54), QPointF(x + 1, 52))
        type_line(painter, QRectF(33, 17, 240, 29), self.title, 19, "#2f3431", bold=True, left=True)
        type_line(painter, QRectF(68, 142, 116, 15), self.model, 9.6, "#44443e", bold=True)
