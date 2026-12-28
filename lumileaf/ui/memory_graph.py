"""Interactive, three-column graph for a single research run."""

from PySide6.QtCore import QEvent, QPointF, QRectF, Qt, Signal
from PySide6.QtGui import QColor, QFontMetrics, QPainter, QPainterPath, QPen, QTextLayout, QTextOption
from PySide6.QtWidgets import QFrame, QGraphicsItem, QGraphicsScene, QGraphicsView

from lumileaf.research_agent.notebook import KINDS
from .theme import theme_color
from .work_rail import draw_symbol

COLORS = dict(zip(KINDS, ("#4addc7", "#79b7ff", "#bf9afa", "#ffb871")))
SYMBOLS = dict(zip(KINDS, ("target", "idea", "branch", "question")))
SYMBOLS.update({"研究问题": "discussion", "引用来源": "document"})


def color(value):
    return QColor(theme_color(value))


def symbol(p, name, x, y, size, tint):
    p.save()
    p.translate(x, y)
    p.scale(size / 26, size / 26)
    draw_symbol(p, name, color(tint))
    p.restore()


def draw_lines(p, text, x, y, width, count, spacing):
    """Wrap at word boundaries and elide only the final visible line."""
    lines = QTextLayout(text, p.font())
    option = QTextOption()
    option.setWrapMode(QTextOption.WrapMode.WrapAtWordBoundaryOrAnywhere)
    lines.setTextOption(option)
    lines.beginLayout()
    for i in range(count):
        line = lines.createLine()
        if not line.isValid():
            break
        line.setLineWidth(width)
        if i == count - 1:
            # QTextLine offsets are counted in UTF-16 units.
            rest = text.encode("utf-16-le")[line.textStart()*2:].decode("utf-16-le")
            fm = QFontMetrics(p.font())
            p.drawText(x, y + i*spacing + fm.ascent(), fm.elidedText(rest, Qt.TextElideMode.ElideRight, width))
        else:
            line.draw(p, QPointF(x, y + i*spacing))
    lines.endLayout()


class Node(QGraphicsItem):
    def __init__(self, key, title, body, tint, column, width):
        super().__init__()
        self.key, self.title, self.body = key, title, body
        self.tint, self.column = tint, column
        self.width, self.height = width, (108, 82, 66)[column]
        self.ports = set()
        self.setAcceptHoverEvents(True)
        self.setCursor(Qt.CursorShape.PointingHandCursor)

    def boundingRect(self):
        return QRectF(-6, -6, self.width+12, self.height+12)

    def paint(self, p, option, widget):
        selected = self.scene().focus_key == self.key
        source = self.column == 2
        root = self.column == 0
        bright = selected or self.isUnderMouse()
        background = "#10313d" if root else "#111f31"
        border = "#24605f" if root else "#2b4057"
        if source and self.ports:
            background, border = "#132942", "#497caf"
        if bright:
            background = "#10343e" if root else "#14304d"
            border = self.tint
        rect = QRectF(0, 0, self.width, self.height)
        if selected:
            glow = color(self.tint)
            glow.setAlpha(26)
            p.setPen(QPen(glow, 8))
            p.drawRoundedRect(rect, 12, 12)
        p.setBrush(color(background))
        p.setPen(QPen(color(border), 2 if selected else 1))
        p.drawRoundedRect(rect, 12, 12)
        for x in self.ports:
            p.setPen(QPen(color("#79b7ff"), 1.5))
            p.setBrush(color("#79b7ff" if selected else "#091320"))
            p.drawEllipse(QPointF(x, self.height/2), 3.4, 3.4)
        font = p.font()
        font.setBold(True)
        if source:
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(color("#1c3c5d" if self.ports else "#1b3046"))
            p.drawRoundedRect(QRectF(12, 16, 30, 34), 8, 8)
            symbol(p, "document", 18, 24, 18, "#8ac3ff" if self.ports else "#95aec8")
            font.setPixelSize(13)
            p.setFont(font)
            p.setPen(color("#e4ebf5"))
            draw_lines(p, self.title, 52, 14, self.width-62, 1, 18)
            font.setBold(False)
            font.setPixelSize(11 if self.width < 150 else 12)
            p.setFont(font)
            p.setPen(color("#a6b8ce"))
            draw_lines(p, self.body, 52, 36, self.width-58, 1, 16)
            return
        font.setPixelSize(12)
        p.setFont(font)
        symbol(p, SYMBOLS[self.title], 15, 12, 16, self.tint)
        p.setPen(color(self.tint))
        p.drawText(38, 25, self.title)
        font.setBold(root)
        font.setPixelSize(16 if root else 13)
        p.setFont(font)
        p.setPen(color("#e4ebf5"))
        draw_lines(p, self.body, 15, 35, self.width-30, 3 if root else 2, 22 if root else 19)


class MemoryGraph(QGraphicsView):
    chosen = Signal(object)

    def __init__(self):
        super().__init__()
        self.setScene(QGraphicsScene(self))
        self.setFrameShape(QFrame.Shape.NoFrame)
        self.setRenderHint(QPainter.RenderHint.Antialiasing)
        self.setDragMode(QGraphicsView.DragMode.ScrollHandDrag)
        self.setTransformationAnchor(QGraphicsView.ViewportAnchor.NoAnchor)
        self.setResizeAnchor(QGraphicsView.ViewportAnchor.AnchorViewCenter)
        self.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.setAccessibleName("研究、记忆与来源关联图")
        self.edges, self.nodes = [], {}
        self.manual = False
        self.compact = False

    def drawBackground(self, painter, rect):
        painter.fillRect(rect, color("#091320"))
        painter.save()
        painter.resetTransform()
        painter.setPen(QPen(color("#21354a"), 1.3, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap))
        area = self.viewport().rect()
        painter.drawPoints([QPointF(x, y) for x in range(9, area.width(), 18)
                            for y in range(9, area.height(), 18)])
        painter.restore()

    def draw_graph(self, columns, edges):
        self.columns, self.connections = columns, edges
        self.compact = self.viewport().width() < 600
        widths = (123, 181, 144) if self.compact else (174, 250, 183)
        gap = 36 if self.compact else 78
        scene = self.scene()
        scene.clear()
        self.nodes, self.edges = {}, []
        scene.focus_key = None
        height = max(300, min(5, max(map(len, columns))) * 100)
        width = 36 + widths[0] + gap + widths[1] + (gap + widths[2] if columns[2] else 0)
        self.bounds = QRectF(0, 0, width, height)
        for column, col in enumerate(columns):
            spacing = 100 if column != 2 or len(col) <= 5 else 81
            for i, (key, title, body, tint) in enumerate(col):
                node = self.nodes[key] = Node(key, title, body, tint, column, widths[column])
                scene.addItem(node)
                y = (i - (len(col)-1)/2) * spacing
                node.setPos(18 + sum(widths[:column]) + column*gap, self.bounds.center().y()+y-node.height/2)
        for a, b in edges:
            left, right = self.nodes[a], self.nodes[b]
            start = left.pos() + QPointF(left.width, left.height/2)
            end = right.pos() + QPointF(0, right.height/2)
            path = QPainterPath(start)
            reach = QPointF(gap*.54, 0)
            path.cubicTo(start+reach, end-reach, end)
            self.edges.append((a, b, scene.addPath(path)))
        self.content = scene.itemsBoundingRect()
        self.manual = False
        self.initial_view()

    def focus(self, key):
        self.scene().focus_key = key
        for node in self.nodes.values():
            node.ports.clear()
        for a, b, edge in self.edges:
            active = key in (a, b)
            edge.setPen(QPen(color("#79b7ff" if active else "#2e455e"), 2.2 if active else 1.4))
            edge.setZValue(-1 if active else -2)
            if active:
                self.nodes[a].ports.add(self.nodes[a].width)
                self.nodes[b].ports.add(0)
        self.scene().update()

    def initial_view(self):
        size = self.viewport().size()
        factor = max(.58, min(1.2, size.width()/self.bounds.width(), size.height()/self.bounds.height()))
        self.resetTransform()
        self.scale(factor, factor)
        self.update_extent()
        self.centerOn(self.bounds.center())

    def update_extent(self):
        # Allow panning even at low zoom while keeping part of the graph on screen.
        scale = self.transform().m11()
        x = max(0, self.viewport().width()-90)/scale
        y = max(0, self.viewport().height()-90)/scale
        self.scene().setSceneRect(self.content.adjusted(-x, -y, x, y))

    def resizeEvent(self, event):
        super().resizeEvent(event)
        if not self.nodes:
            return
        if self.manual:
            self.update_extent()
        elif self.compact != (self.viewport().width() < 600):
            selected = self.scene().focus_key
            self.draw_graph(self.columns, self.connections)
            self.focus(selected)
        else:
            self.initial_view()

    def zoom(self, factor, point):
        self.manual = True
        before = self.mapToScene(point)
        scale = self.transform().m11()
        change = max(.38, min(3.3, scale*factor))/scale
        self.scale(change, change)
        self.update_extent()
        offset = self.mapFromScene(before)-point
        self.pan(-offset)

    def pan(self, delta):
        self.manual = True
        for bar, step in ((self.horizontalScrollBar(), delta.x()), (self.verticalScrollBar(), delta.y())):
            bar.setValue(bar.value()-step)

    def viewportEvent(self, event):
        if event.type() == QEvent.Type.NativeGesture and event.gestureType() == Qt.NativeGestureType.ZoomNativeGesture:
            self.zoom(1 + event.value(), event.position().toPoint())
            event.accept()
            return True
        return super().viewportEvent(event)

    def wheelEvent(self, event):
        delta = event.pixelDelta()
        if delta.isNull():
            delta = event.angleDelta() / 3
        if event.modifiers() & (Qt.KeyboardModifier.ControlModifier | Qt.KeyboardModifier.MetaModifier):
            self.zoom(1.0035 ** delta.y(), event.position().toPoint())
        else:
            self.pan(delta)
        event.accept()

    def mousePressEvent(self, event):
        node = self.itemAt(event.position().toPoint())
        if isinstance(node, Node) and event.button() == Qt.MouseButton.LeftButton:
            self.chosen.emit(node.key)
            event.accept()
            return
        super().mousePressEvent(event)

    def mouseMoveEvent(self, event):
        if event.buttons() & Qt.MouseButton.LeftButton:
            self.manual = True
        super().mouseMoveEvent(event)
