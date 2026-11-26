"""Native GPU visual and lifecycle checks; run separately from benchmarks."""
import os
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
os.environ['QT_QPA_PLATFORM'] = 'windows'
os.environ['TRACECAM_RENDERER'] = 'gpu'

from PySide6.QtCore import QPoint, QPointF, Qt
from PySide6.QtGui import QColor, QPainterPath, QWheelEvent
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication
from shapely.geometry import box
from tracecam.ui import BoardView, COLORS, gpu_display, painter_path


def main():
    app = QApplication([])
    view = BoardView()
    view.resize(800, 600)
    view.show()
    QTest.qWaitForWindowExposed(view)
    app.processEvents()
    assert view.gpu_enabled, view.backend_message
    geometry = box(0, 0, 10, 10).difference(box(2, 2, 8, 8)).union(box(4, 4, 6, 6))
    lines = QPainterPath()
    lines.moveTo(3, -3)
    lines.lineTo(7, -3)
    lines.moveTo(3, -7)
    lines.lineTo(7, -7)
    result = gpu_display({'layers': {'Copper': painter_path(geometry), 'Exposure': lines}}, {'Copper': geometry})
    assert 'gpu_error' not in result, result.get('gpu_error')
    view.display(result, {})

    def settle():
        for _ in range(3):
            view.viewport().repaint()
            app.processEvents()
        assert not view.viewport().error, view.viewport().error
        return view.screen().grabWindow(view.winId()).toImage()

    def pixel(image, x, y):
        point = view.viewport().mapTo(view, view.mapFromScene(QPointF(x, -y)))
        dpr = image.devicePixelRatio()
        return image.pixelColor(round(point.x()*dpr), round(point.y()*dpr))

    image = settle()
    for x, y in ((1, 1), (5, 5), (9, 9)):
        assert pixel(image, x, y).name() == COLORS['Copper'], (x, y, pixel(image, x, y).name())
    for x, y in ((3.5, 4.5), (7.5, 5.5)):
        assert pixel(image, x, y).name() != COLORS['Copper'], 'Hole filled'
    # A laser line should be visible inside the hole, with no connector between subpaths.
    color = pixel(image, 5, 3)
    assert color.red() > color.green()+30, color.name()
    assert pixel(image, 3, 5).name() != COLORS['Exposure'], 'Travel bridge drawn'
    original_buffer_ids = {key: value.bufferId() for key, value in view.viewport().buffers.items()}
    point = view.mapFromScene(QPointF(5, -5))
    target = view.mapToScene(point)
    wheel = QWheelEvent(QPointF(point), QPointF(view.viewport().mapToGlobal(point)), QPoint(), QPoint(0, 120),
                        Qt.NoButton, Qt.NoModifier, Qt.NoScrollPhase, False)
    app.sendEvent(view.viewport(), wheel)
    settle()
    assert (view.mapFromScene(target)-point).manhattanLength() <= 2
    assert original_buffer_ids == {key: value.bufferId() for key, value in view.viewport().buffers.items()}, 'Zoom reuploaded buffers'
    view.layers['Copper'].setVisible(False)
    image = settle()
    assert pixel(image, 1, 1).name() != COLORS['Copper'], 'Layer toggle failed'
    # Replacing a job must discard old buffers, and expose the new geometry only.
    replacement = box(20, 20, 22, 22)
    view.display(gpu_display({'layers': {'Copper': painter_path(replacement)}}, {'Copper': replacement}), {})
    image = settle()
    assert len(view.viewport().buffers) == 1
    assert pixel(image, 21, 21).name() == COLORS['Copper']
    # Exercise runtime fallback rather than silently accepting a blank preview.
    view.gpu_failed('validation: simulated device failure')
    app.processEvents()
    assert not view.gpu_enabled
    assert 'Copper' in view.layers
    view.close()
    view.deleteLater()
    app.processEvents()
    print('GPU visual, hole, line, layer, cursor zoom, buffer reuse/replacement and CPU fallback checks passed.')


if __name__ == '__main__':
    main()
