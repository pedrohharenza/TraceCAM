"""Desktop viewer; computation/export share the command-line workflow."""

from dataclasses import asdict
from datetime import datetime
import json
import math
from pathlib import Path
import sys

from PySide6.QtCore import QObject, QPointF, QRunnable, QRectF, Qt, QThreadPool, Signal, Slot
from PySide6.QtGui import QColor, QPainter, QPainterPath, QPalette, QPen
from PySide6.QtWidgets import (
    QApplication, QCheckBox, QComboBox, QFileDialog, QFormLayout, QGraphicsScene,
    QGraphicsView, QHBoxLayout, QInputDialog, QLabel, QLineEdit, QListWidget,
    QListWidgetItem, QMainWindow, QProgressBar, QPushButton,
    QScrollArea, QSplitter, QTabWidget, QVBoxLayout, QWidget,
)
from shapely.affinity import scale
from shapely.geometry import LineString, box
from shapely.ops import unary_union

from .cli import build_isolation, isolation_artifacts, parse_isolation_config, publish_artifacts
from .core import Calibration, Expose, Machine, generate
from .export import gcode, svg
from .gerber import load_copper


DEFAULTS = {
    'machine': dict(controller='grbl-1.1', width=220, height=220, max_power=1000,
                    laser_mode='M4', max_travel_x=220, max_travel_y=220,
                    laser_spot_x=0.02, laser_spot_y=0.01),
    'isolation': dict(board_x=4, board_y=4, board_width=26, board_height=36,
                      origin_x=5, origin_y=5, feed=600, power=200,
                      contour_count=2, contour_offset=0.005, passes=1),
    'calibration': dict(speeds=[300, 600, 900], powers=[100, 200, 300], origin_x=10,
                        origin_y=10, square_size=5, gap=3, hatch_spacing=0.1, passes=1),
}
LABELS = {
    'width': 'Work width (mm)', 'height': 'Work height (mm)', 'max_power': 'Maximum S value',
    'max_travel_x': 'Maximum X travel (mm)', 'max_travel_y': 'Maximum Y travel (mm)',
    'laser_spot_x': 'Spot X diameter (mm)', 'laser_spot_y': 'Spot Y diameter (mm)',
    'board_x': 'Board X (mm)', 'board_y': 'Board Y (mm)', 'board_width': 'Board width (mm)',
    'board_height': 'Board height (mm)', 'origin_x': 'Artwork origin X (mm)',
    'origin_y': 'Artwork origin Y (mm)', 'feed': 'Feed (mm/min)', 'power': 'Power (S)',
    'contour_count': 'Contour count', 'contour_offset': 'Contour offset (mm)',
    'passes': 'Burn repetitions', 'speeds': 'Feeds (mm/min, comma separated)',
    'powers': 'Powers (S, comma separated)', 'square_size': 'Square size (mm)',
    'gap': 'Gap (mm)', 'hatch_spacing': 'Hatch spacing (mm)',
}
COLORS = {'Board': '#76889a', 'Copper': '#bb7b42', 'Burn footprint': '#eeb252',
          'Exposure': '#db3e3e', 'Travel': '#548bc4', 'Problems': '#e52fca'}


def painter_path(geometry):
    """Render holes faithfully; invert Y only for screen coordinates."""
    path = QPainterPath()
    path.setFillRule(Qt.FillRule.OddEvenFill)

    def ring(coords, close=False):
        points = list(coords)
        if not points:
            return
        path.moveTo(points[0][0], -points[0][1])
        for x, y in points[1:]:
            path.lineTo(x, -y)
        if close:
            path.closeSubpath()

    def add(shape):
        if shape.is_empty:
            return
        if shape.geom_type == 'Polygon':
            ring(shape.exterior.coords, True)
            for hole in shape.interiors:
                ring(hole.coords, True)
        elif shape.geom_type in ('LineString', 'LinearRing'):
            ring(shape.coords)
        elif hasattr(shape, 'geoms'):
            for child in shape.geoms:
                add(child)
    add(geometry)
    return path


def motion_paths(job):
    exposure, travel = QPainterPath(), QPainterPath()
    previous = None
    for move in job.moves:
        if previous is not None:
            path = exposure if isinstance(move, Expose) else travel
            path.moveTo(round(previous.x, 4), -round(previous.y, 4))
            path.lineTo(round(move.x, 4), -round(move.y, 4))
        previous = move
    return exposure, travel


def problem_regions(geometry):
    if geometry.is_empty:
        return []
    if hasattr(geometry, 'geoms'):
        return [bounds for child in geometry.geoms for bounds in problem_regions(child)]
    return [geometry.bounds]


def prepare(source, config, operation):
    """Worker-only pipeline. Returned artifacts are a snapshot of this job."""
    if operation == 'preview':
        machine, settings = parse_isolation_config(config)
        copper = load_copper(source, origin=(settings.origin_x, settings.origin_y))
        board = box(settings.board_x, settings.board_y, settings.board_x + settings.board_width,
                    settings.board_y + settings.board_height)
        return dict(layers={'Board': painter_path(board), 'Copper': painter_path(copper.geometry)},
                    artifacts={}, issues=[], regions=[], ready=False,
                    summary=f'{copper.object_count} Gerber objects • Copper preview only; generate isolation to validate.')
    if operation == 'isolation':
        copper, plan, settings = build_isolation(source, config)
        layers = {'Board': painter_path(plan.board), 'Copper': painter_path(plan.copper),
                  'Burn footprint': painter_path(plan.footprint), 'Problems': painter_path(plan.inaccessible)}
        layers['Exposure'], layers['Travel'] = motion_paths(plan.job)
        return dict(layers=layers, artifacts=isolation_artifacts(source, copper, plan, settings),
                    issues=list(plan.issues), regions=problem_regions(plan.inaccessible), ready=not plan.issues,
                    summary=f'{plan.contour_count} contour levels • {len(plan.paths)} loops • {len(plan.job.moves):,} movements')
    if not isinstance(config, dict) or set(config) != {'machine', 'calibration'}:
        raise ValueError('config must contain exactly machine and calibration objects')
    try:
        machine, settings = Machine(**config['machine']), Calibration(**config['calibration'])
    except TypeError as error:
        raise ValueError(f'invalid configuration fields: {error}') from error
    job = generate(machine, settings)
    segments = []
    for a, b in zip(job.moves, job.moves[1:]):
        if isinstance(b, Expose):
            segments.append(LineString([(round(a.x, 4), round(a.y, 4)), (round(b.x, 4), round(b.y, 4))]))
    rx, ry = machine.laser_spot_x / 2, machine.laser_spot_y / 2
    footprint = scale(scale(unary_union(segments), xfact=1/rx, yfact=1/ry, origin=(0, 0)).buffer(1),
                      xfact=rx, yfact=ry, origin=(0, 0))
    exposure, travel = motion_paths(job)
    return dict(layers={'Exposure': exposure, 'Travel': travel, 'Burn footprint': painter_path(footprint)},
                artifacts={'calibration.gcode': gcode(job), 'calibration.svg': svg(job),
                           'settings.json': json.dumps({'machine': asdict(machine), 'calibration': asdict(settings)}, indent=2) + '\n'},
                issues=[], regions=[], ready=True, samples=[(s.index, s.x, s.y) for s in job.samples],
                summary=f'Calibration • {len(job.samples)} samples • {len(job.moves):,} movements')


class WorkerSignals(QObject):
    finished = Signal(int, object, str)


class Worker(QRunnable):
    def __init__(self, revision, function):
        super().__init__()
        self.revision, self.function = revision, function
        self.signals = WorkerSignals()

    @Slot()
    def run(self):
        try:
            self.signals.finished.emit(self.revision, self.function(), '')
        except Exception as error:
            self.signals.finished.emit(self.revision, None, str(error))


class BoardView(QGraphicsView):
    position = Signal(str)

    def __init__(self):
        super().__init__()
        self.setScene(QGraphicsScene(self))
        self.setRenderHint(QPainter.RenderHint.Antialiasing)
        self.setBackgroundBrush(QColor('#f7f9fc'))
        self.setDragMode(QGraphicsView.DragMode.ScrollHandDrag)
        self.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.setTransformationAnchor(QGraphicsView.ViewportAnchor.AnchorUnderMouse)
        self.setMouseTracking(True)
        self.layers = {}

    def expand_pan_area(self):
        # Keep scrollable space around the viewport, even when artwork fits.
        # Grow as the user drags instead of constraining navigation to artwork.
        visible = self.mapToScene(self.viewport().rect()).boundingRect()
        margin_x, margin_y = max(visible.width(), 1), max(visible.height(), 1)
        self.setSceneRect(self.sceneRect().united(
            visible.adjusted(-margin_x, -margin_y, margin_x, margin_y)))

    def grid_spacing(self):
        target = 35 / max(abs(self.transform().m11()), 0.000001)
        base = 10 ** math.floor(math.log10(target))
        return next(factor * base for factor in (1, 2, 5, 10) if factor * base >= target)

    def drawBackground(self, painter, rect):
        painter.fillRect(rect, QColor('#f7f9fc'))
        spacing = self.grid_spacing()
        painter.save()
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, False)
        for vertical, low, high in ((True, rect.left(), rect.right()),
                                    (False, rect.top(), rect.bottom())):
            for index in range(math.ceil(low / spacing), math.floor(high / spacing) + 1):
                value = index * spacing
                color = '#8c9caf' if index == 0 else '#c5d0dd' if index % 5 == 0 else '#e1e7ef'
                pen = QPen(QColor(color))
                pen.setCosmetic(True)
                painter.setPen(pen)
                if vertical:
                    painter.drawLine(QPointF(value, rect.top()), QPointF(value, rect.bottom()))
                else:
                    painter.drawLine(QPointF(rect.left(), value), QPointF(rect.right(), value))
        painter.restore()

    def drawForeground(self, painter, rect):
        painter.save()
        painter.resetTransform()
        painter.setPen(QColor('#506176'))
        painter.drawText(12, self.viewport().height() - 12, f'Grid: {self.grid_spacing():g} mm')
        painter.restore()

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self.expand_pan_area()

    def wheelEvent(self, event):
        self.expand_pan_area()
        factor = 1.25 if event.angleDelta().y() > 0 else 0.8
        if 0.01 < self.transform().m11() * factor < 100000:
            self.scale(factor, factor)
        self.expand_pan_area()
        event.accept()

    def mouseMoveEvent(self, event):
        self.expand_pan_area()
        p = self.mapToScene(event.position().toPoint())
        self.position.emit(f'X {p.x():.4f}   Y {-p.y():.4f} mm')
        super().mouseMoveEvent(event)

    def fit(self):
        rect = self.scene().itemsBoundingRect()
        if not rect.isEmpty():
            self.fitInView(rect.adjusted(-1, -1, 1, 1), Qt.AspectRatioMode.KeepAspectRatio)
            self.expand_pan_area()

    def focus_bounds(self, bounds):
        x0, y0, x1, y1 = bounds
        self.fitInView(QRectF(x0-.25, -y1-.25, max(x1-x0, .01)+.5, max(y1-y0, .01)+.5),
                       Qt.AspectRatioMode.KeepAspectRatio)
        self.expand_pan_area()

    def display(self, result, visible):
        self.scene().clear()
        self.layers = {}
        for name in COLORS:
            if name not in result['layers']:
                continue
            pen = QPen(QColor(COLORS[name]))
            pen.setCosmetic(True)
            pen.setWidthF(2 if name == 'Problems' else 1)
            if name == 'Travel':
                pen.setStyle(Qt.PenStyle.DashLine)
            filled = name in ('Copper', 'Burn footprint')
            item = self.scene().addPath(result['layers'][name], QPen(Qt.PenStyle.NoPen) if filled else pen)
            if filled:
                item.setBrush(QColor(COLORS[name]))
            item.setVisible(visible.get(name, True))
            self.layers[name] = item
        for index, x, y in result.get('samples', []):
            label = self.scene().addSimpleText(f'#{index}')
            label.setPos(x, -y)
            label.setScale(.12)
        bounds = self.scene().itemsBoundingRect().adjusted(-5, -5, 5, 5)
        self.scene().setSceneRect(bounds)
        self.setSceneRect(bounds)
        self.fit()


class MainWindow(QMainWindow):
    def __init__(self):
        super().__init__()
        self.setWindowTitle('TraceCAM — PCB laser workspace')
        self.resize(1280, 850)
        self.revision = 0
        self.result = None
        self.busy = False
        self.closing = False
        self.worker = None
        self.pool = QThreadPool(self)
        self.pool.setMaxThreadCount(1)
        self.fields = {}
        palette = QPalette()
        for role, color in (
            (QPalette.ColorRole.Window, '#eef2f6'),
            (QPalette.ColorRole.Base, '#ffffff'),
            (QPalette.ColorRole.AlternateBase, '#f8fafc'),
            (QPalette.ColorRole.Button, '#ffffff'),
            (QPalette.ColorRole.WindowText, '#243247'),
            (QPalette.ColorRole.Text, '#243247'),
            (QPalette.ColorRole.ButtonText, '#243247'),
            (QPalette.ColorRole.Highlight, '#d5eeea'),
            (QPalette.ColorRole.HighlightedText, '#134e4a'),
            (QPalette.ColorRole.PlaceholderText, '#64748b'),
        ):
            palette.setColor(role, QColor(color))
        for role in (QPalette.ColorRole.WindowText, QPalette.ColorRole.Text, QPalette.ColorRole.ButtonText):
            palette.setColor(QPalette.ColorGroup.Disabled, role, QColor('#94a3b8'))
        self.setPalette(palette)
        self.setStyleSheet('''
            QWidget { font-size: 12px; color: #243247; background-color: #eef2f6; }
            QLabel { color: #243247; background: transparent; }
            QWidget#settingsPanel, QWidget#settingsViewport { background: #f8fafc; }
            QPushButton { background: #ffffff; color: #334155; border: 1px solid #cbd5e1;
                border-radius: 5px; padding: 7px 12px; }
            QPushButton:hover { background: #e8f2f1; border-color: #6a9c96; }
            QPushButton:pressed { background: #d5eeea; }
            QPushButton:focus { border: 1px solid #0f766e; }
            QPushButton:disabled { background: #e8edf2; color: #94a3b8; border-color: #d8e0e8; }
            QPushButton#generate { background: #0f766e; color: #ffffff;
                border-color: #0f766e; font-weight: bold; padding: 11px; }
            QPushButton#generate:hover { background: #115e59; }
            QPushButton#generate:pressed { background: #134e4a; }
            QPushButton#generate:disabled { background: #a7c6c2; border-color: #a7c6c2; color: #f8fafc; }
            QLineEdit, QComboBox { background: #ffffff; color: #243247;
                border: 1px solid #cbd5e1; border-radius: 4px; padding: 5px; }
            QLineEdit:focus, QComboBox:focus { border: 1px solid #0f766e; }
            QLineEdit:disabled, QComboBox:disabled { background: #e8edf2; color: #94a3b8; }
            QTabWidget::pane { background: #f8fafc; border: 1px solid #cbd5e1; border-radius: 4px; }
            QTabBar::tab { background: #e2e8f0; color: #475569; padding: 8px 12px;
                border-bottom: 2px solid transparent; }
            QTabBar::tab:selected { background: #ffffff; color: #115e59; border-bottom-color: #0f766e; }
            QTabBar::tab:disabled { color: #94a3b8; }
            QScrollArea { border: none; background: #f8fafc; }
            QGraphicsView, QListWidget { background: #ffffff; color: #243247;
                border: 1px solid #cbd5e1; border-radius: 4px; }
            QListWidget::item { padding: 4px; }
            QListWidget::item:selected { background: #d5eeea; color: #134e4a; }
            QSplitter::handle { background: #eef2f6; }
            QStatusBar { background: #e2e8f0; color: #475569; }
            QProgressBar { border: none; background: #e2e8f0; max-height: 5px; }
            QProgressBar::chunk { background: #0f766e; }
            QToolTip { background: #243247; color: #ffffff; border: none; padding: 5px; }
        ''')
        root = QWidget()
        self.setCentralWidget(root)
        layout = QVBoxLayout(root)
        toolbar = QHBoxLayout()
        for text, action in [('Open Gerber…', self.open_gerber), ('Load settings…', self.load_settings),
                             ('Save settings…', self.save_settings)]:
            button = QPushButton(text)
            button.clicked.connect(action)
            toolbar.addWidget(button)
        self.mode = QComboBox()
        self.mode.addItems(['Isolation', 'Calibration'])
        self.mode.currentIndexChanged.connect(self.mode_changed)
        toolbar.addStretch()
        toolbar.addWidget(QLabel('Operation'))
        toolbar.addWidget(self.mode)
        layout.addLayout(toolbar)
        self.source = QLineEdit()
        self.source.setPlaceholderText('Open a top-copper Gerber file, or paste its path here')
        self.source.textChanged.connect(self.invalidate)
        layout.addWidget(self.source)
        split = QSplitter()
        layout.addWidget(split, 1)
        left = QWidget()
        left_layout = QVBoxLayout(left)
        self.tabs = QTabWidget()
        for section, defaults in DEFAULTS.items():
            content = QWidget()
            content.setObjectName('settingsPanel')
            form = QFormLayout(content)
            for key, value in defaults.items():
                if key in ('controller', 'laser_mode'):
                    field = QComboBox()
                    field.addItems(['grbl-1.1'] if key == 'controller' else ['M3', 'M4'])
                    field.setCurrentText(value)
                    field.currentTextChanged.connect(self.invalidate)
                else:
                    field = QLineEdit(', '.join(map(str, value)) if isinstance(value, list) else str(value))
                    field.textChanged.connect(self.invalidate)
                self.fields[section, key] = field
                form.addRow(LABELS.get(key, key.replace('_', ' ').title()), field)
            scroll = QScrollArea()
            scroll.viewport().setObjectName('settingsViewport')
            scroll.setWidgetResizable(True)
            scroll.setWidget(content)
            self.tabs.addTab(scroll, section.title())
        left_layout.addWidget(self.tabs)
        note = QLabel('Example values are not calibrated settings.\nOrigin places the lower-left copper extent.\nContour offset is in mm; repetitions burn in place.')
        note.setWordWrap(True)
        left_layout.addWidget(note)
        self.preview_button = QPushButton('Preview copper')
        self.preview_button.clicked.connect(lambda: self.start_generation('preview'))
        self.generate_button = QPushButton('Generate isolation')
        self.generate_button.clicked.connect(lambda: self.start_generation(self.mode.currentText().lower()))
        self.generate_button.setObjectName('generate')
        left_layout.addWidget(self.preview_button)
        left_layout.addWidget(self.generate_button)
        self.export_button = QPushButton('Export job…')
        self.export_button.setEnabled(False)
        self.export_button.clicked.connect(lambda: self.export_result(False))
        self.diagnostics_button = QPushButton('Save diagnostic preview…')
        self.diagnostics_button.setEnabled(False)
        self.diagnostics_button.clicked.connect(lambda: self.export_result(True))
        left_layout.addWidget(self.export_button)
        left_layout.addWidget(self.diagnostics_button)
        split.addWidget(left)
        right = QWidget()
        right_layout = QVBoxLayout(right)
        view_toolbar = QHBoxLayout()
        self.checks = {}
        for name, color in COLORS.items():
            check = QCheckBox(name)
            checked_icon = (Path(__file__).parent / 'assets/checkbox-checked.svg').as_posix()
            check.setStyleSheet(f'''
                QCheckBox {{ color: #334155; spacing: 6px; }}
                QCheckBox::indicator {{ width: 16px; height: 16px;
                    background: white; border: 1px solid #64748b; border-radius: 2px; }}
                QCheckBox::indicator:checked {{ image: url("{checked_icon}"); }}
                QCheckBox::indicator:hover {{ border-color: #1f2937; }}
            ''')
            check.setChecked(name != 'Travel')
            check.toggled.connect(lambda checked, layer=name: self.toggle_layer(layer, checked))
            self.checks[name] = check
            layer_control = QWidget()
            layer_layout = QHBoxLayout(layer_control)
            layer_layout.setContentsMargins(0, 0, 0, 0)
            layer_layout.setSpacing(5)
            layer_layout.addWidget(check)
            swatch = QLabel()
            swatch.setFixedSize(8, 8)
            swatch.setStyleSheet(f'background: {color}; border-radius: 2px;')
            swatch.setToolTip(f'{name} preview color')
            layer_layout.addWidget(swatch)
            view_toolbar.addWidget(layer_control)
        fit = QPushButton('Fit')
        fit.clicked.connect(lambda: self.view.fit())
        view_toolbar.addWidget(fit)
        right_layout.addLayout(view_toolbar)
        self.view = BoardView()
        right_layout.addWidget(self.view, 1)
        self.coordinates = QLabel('Scroll to zoom • Drag to pan • +X right, +Y up • no mirroring')
        self.view.position.connect(self.coordinates.setText)
        right_layout.addWidget(self.coordinates)
        self.summary = QLabel('Open a Gerber to begin. Calibration does not require a Gerber.')
        self.summary.setWordWrap(True)
        right_layout.addWidget(self.summary)
        self.issues = QListWidget()
        self.issues.setWordWrap(True)
        self.issues.setMaximumHeight(150)
        self.issues.currentItemChanged.connect(self.focus_issue)
        right_layout.addWidget(QLabel('Diagnostics — select a location to zoom'))
        right_layout.addWidget(self.issues)
        split.addWidget(right)
        split.setSizes([360, 920])
        self.progress = QProgressBar()
        self.progress.setRange(0, 0)
        self.progress.hide()
        layout.addWidget(self.progress)
        self.statusBar().showMessage('Ready. Initial machine position is unknown; no machine connection.')
        # Repository defaults are convenient; installed apps also have defaults.
        example = Path(__file__).resolve().parents[1] / 'examples/isolation.json'
        if example.exists():
            try:
                self.apply_config(json.loads(example.read_text(encoding='utf-8')))
            except (ValueError, TypeError):
                pass
        self.mode_changed()
        self.summary.setText('Open a Gerber to begin. Calibration does not require a Gerber.')

    def invalidate(self, *_):
        self.revision += 1
        self.result = None
        if hasattr(self, 'export_button'):
            self.export_button.setEnabled(False)
            self.diagnostics_button.setEnabled(False)
            self.summary.setText('Settings changed — displayed geometry is stale. Regenerate before export.')

    def mode_changed(self, *_):
        calibration = self.mode.currentText() == 'Calibration'
        self.tabs.setTabEnabled(1, not calibration)
        self.tabs.setTabEnabled(2, calibration)
        self.tabs.setCurrentIndex(2 if calibration else 1)
        self.source.setEnabled(not calibration)
        self.preview_button.setEnabled(not calibration and not self.busy)
        self.generate_button.setText('Generate calibration' if calibration else 'Generate isolation')
        self.invalidate()

    def config(self):
        operation = self.mode.currentText().lower()
        config = {}
        for section in ('machine', operation):
            values = {}
            for key, default in DEFAULTS[section].items():
                field = self.fields[section, key]
                text = field.currentText() if isinstance(field, QComboBox) else field.text().strip()
                try:
                    if isinstance(default, str):
                        value = text
                    elif isinstance(default, list):
                        value = [float(v.strip()) for v in text.split(',')]
                    elif key in ('contour_count', 'passes'):
                        value = int(text)
                    else:
                        value = float(text)
                except ValueError:
                    raise ValueError(f'{LABELS.get(key, key)}: enter a valid number' +
                                     (' (whole number required)' if key in ('contour_count', 'passes') else '')) from None
                values[key] = value
            config[section] = values
        self.validate_config(config)
        return config

    @staticmethod
    def validate_config(config):
        if 'isolation' in config:
            parse_isolation_config(config)
        elif isinstance(config, dict) and set(config) == {'machine', 'calibration'}:
            try:
                Machine(**config['machine'])
                Calibration(**config['calibration'])
            except TypeError as error:
                raise ValueError(f'invalid configuration fields: {error}') from error
        else:
            raise ValueError('Expected machine and isolation or calibration settings')

    def apply_config(self, config):
        self.validate_config(config)  # Do not partially apply invalid files.
        self.mode.setCurrentText('Isolation' if 'isolation' in config else 'Calibration')
        for section, values in config.items():
            # Include dataclass defaults for optional fields omitted in JSON.
            for key, value in {**DEFAULTS[section], **values}.items():
                field = self.fields[section, key]
                if isinstance(field, QComboBox):
                    field.setCurrentText(value)
                else:
                    field.setText(', '.join(map(str, value)) if isinstance(value, list) else str(value))

    def open_gerber(self):
        name, _ = QFileDialog.getOpenFileName(self, 'Open top copper', '', 'Gerber (*.gbr *.gtl *.ger);;All files (*)')
        if name:
            self.mode.setCurrentText('Isolation')
            self.source.setText(name)
            if not self.busy:
                self.start_generation('preview')

    def load_settings(self):
        name, _ = QFileDialog.getOpenFileName(self, 'Load settings', '', 'JSON (*.json)')
        if name:
            try:
                self.apply_config(json.loads(Path(name).read_text(encoding='utf-8')))
            except (ValueError, OSError) as error:
                self.show_error(str(error))

    def save_settings(self):
        try:
            config = self.config()
            name, _ = QFileDialog.getSaveFileName(self, 'Save settings', 'settings.json', 'JSON (*.json)')
            if name:
                Path(name).write_text(json.dumps(config, indent=2) + '\n', encoding='utf-8')
        except (ValueError, OSError) as error:
            self.show_error(str(error))

    def start_generation(self, operation):
        if self.busy:
            return
        self.invalidate()
        try:
            config = self.config()
            source = self.source.text().strip()
            if operation != 'calibration' and not Path(source).is_file():
                raise ValueError('Select an existing top-copper Gerber file first.')
        except ValueError as error:
            self.show_error(str(error))
            return
        self.submit(lambda: prepare(source, config, operation), 'Generating…')

    def submit(self, function, message):
        self.busy = True
        self.generate_button.setEnabled(False)
        self.preview_button.setEnabled(False)
        self.export_button.setEnabled(False)
        self.diagnostics_button.setEnabled(False)
        self.progress.show()
        self.statusBar().showMessage(message)
        self.worker = Worker(self.revision, function)
        self.worker.signals.finished.connect(self.completed)
        self.pool.start(self.worker)

    @Slot(int, object, str)
    def completed(self, revision, result, error):
        self.busy = False
        self.progress.hide()
        self.generate_button.setEnabled(True)
        self.preview_button.setEnabled(self.mode.currentText() == 'Isolation')
        if self.closing:
            self.close()
            return
        if revision != self.revision:
            self.statusBar().showMessage('Settings changed during processing. Generate again to use the new settings.')
            return
        if error:
            self.show_error(error)
            return
        if isinstance(result, str):
            self.statusBar().showMessage(f'Exported to {result}')
        else:
            self.result = result
            self.view.display(result, {name: check.isChecked() for name, check in self.checks.items()})
            self.summary.setText(result['summary'] + (' • G-code blocked' if result['issues'] else ''))
            self.issues.clear()
            for message in result['issues']:
                self.issues.addItem(message)
            for index, bounds in enumerate(result['regions'], 1):
                x0, y0, x1, y1 = bounds
                item = QListWidgetItem(f'Location {index}: X {(x0+x1)/2:.4f}, Y {(y0+y1)/2:.4f} mm')
                item.setData(Qt.ItemDataRole.UserRole, bounds)
                self.issues.addItem(item)
            if not result['issues']:
                self.issues.addItem('Geometry checks passed. Use calibrated process settings.' if result['ready'] else 'Generate isolation to check paths and accessibility.')
            elif not result['regions']:
                self.issues.addItem('No localized boundary available for this diagnostic; inspect the full board.')
            self.statusBar().showMessage('G-code blocked; diagnostic preview can be saved.' if result['issues'] else 'Ready')
        self.export_button.setEnabled(bool(self.result and self.result['ready']))
        self.diagnostics_button.setEnabled(bool(self.result and self.result['artifacts']))

    def export_result(self, diagnostics):
        if self.busy or not self.result or (not diagnostics and not self.result['ready']):
            return
        parent = QFileDialog.getExistingDirectory(self, 'Choose parent folder for a NEW export directory')
        if not parent:
            return
        name, ok = QInputDialog.getText(self, 'New export directory', 'Folder name:',
                                       text='tracecam-' + datetime.now().strftime('%Y%m%d-%H%M%S'))
        if not ok:
            return
        if not name or name in ('.', '..') or any(c in name for c in '/\\:'):
            self.show_error('Enter a folder name, not a path.')
            return
        output = Path(parent) / name
        artifacts = dict(self.result['artifacts'])
        if diagnostics:
            artifacts = {key: value for key, value in artifacts.items() if not key.endswith('.gcode')}
            if 'report.json' in artifacts:
                report = json.loads(artifacts['report.json'])
                report['gcode_exported'] = False
                artifacts['report.json'] = json.dumps(report, indent=2) + '\n'
        def save():
            publish_artifacts(artifacts, output)
            return str(output)
        self.submit(save, 'Exporting generated snapshot…')

    def toggle_layer(self, name, visible):
        if name in self.view.layers:
            self.view.layers[name].setVisible(visible)

    def focus_issue(self, item, previous=None):
        if item and (bounds := item.data(Qt.ItemDataRole.UserRole)):
            self.checks['Problems'].setChecked(True)
            self.view.focus_bounds(bounds)

    def show_error(self, message):
        self.summary.setText(message)
        self.statusBar().showMessage('Operation failed. Adjust settings and try again.')
        self.issues.clear()
        self.issues.addItem(message)

    def closeEvent(self, event):
        if self.busy:
            self.closing = True
            self.statusBar().showMessage('Finishing current operation before closing…')
            event.ignore()
        else:
            event.accept()


def main():
    app = QApplication.instance() or QApplication([sys.argv[0]])
    app.setStyle('Fusion')
    window = MainWindow()
    window.show()
    return app.exec()


if __name__ == '__main__':
    raise SystemExit(main())
