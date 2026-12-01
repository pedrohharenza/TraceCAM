"""Measure native GPU exposure stroke pixels at multiple requested widths."""
import sys
import os
from pathlib import Path
os.environ['QT_QPA_PLATFORM'] = 'windows'
os.environ['TRACECAM_RENDERER'] = 'gpu'
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from PySide6.QtWidgets import QApplication
from PySide6.QtGui import QPainterPath
from PySide6.QtCore import QPointF
from tracecam.ui import BoardView, gpu_display

app = QApplication([])
view = BoardView()
view.resize(800, 600)
view.show()
app.processEvents()
assert view.gpu_enabled, view.backend_message
path = QPainterPath()
path.moveTo(0, 0)
path.lineTo(10, 0)
view.display(gpu_display({'layers': {'Exposure': path}}, {}), {})
view.resetTransform()
view.scale(40, 40)
view.centerOn(5, 0)
for width in (3, 7, 21):
    view.layers['Exposure'].width = width
    for _ in range(5):
        app.processEvents()
        view.viewport().repaint()
    image = view.screen().grabWindow(view.winId()).toImage()
    point = view.viewport().mapTo(view, view.mapFromScene(QPointF(5, 0)))
    dpr = view.viewport().devicePixelRatioF()
    x, y = round(point.x()*dpr), round(point.y()*dpr)
    rows = []
    for delta in range(-40, 41):
        color = image.pixelColor(x, y+delta)
        if color.red() > color.green()+50:
            rows.append(delta)
    print({'requested': width, 'colored_rows': len(rows), 'dpr': dpr,
           'error': view.viewport().error}, flush=True)
    assert not view.viewport().error, view.viewport().error
    assert abs(len(rows) - width*dpr) <= 2, (width, len(rows), dpr)
view.close()
