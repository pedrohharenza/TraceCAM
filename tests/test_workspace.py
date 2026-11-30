"""Multi-layer alignment, mask machining, and self-contained project regressions."""
import os
import math
from pathlib import Path
import tempfile
import unittest
from dataclasses import replace
from unittest.mock import patch

os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')
try:
    from PySide6.QtWidgets import QApplication
    from shapely.geometry import box, Polygon, MultiLineString
    from tracecam.workspace import SourceLayer, MaskSettings, aligned_layers, generate_mask, board_profile
    from tracecam.core import Machine, Travel, Expose
    from tracecam.ui import DEFAULTS, MainWindow, prepare_workspace
    from tracecam.project import save_project, load_project
    AVAILABLE = True
except ImportError:
    AVAILABLE = False


def gerber(function, flashes, polarity='Positive', size=2):
    return (f'%TF.FileFunction,{function}*%\n%TF.FilePolarity,{polarity}*%\n'
            '%FSLAX46Y46*%\n%MOMM*%\n' + f'%ADD10R,{size}X{size}*%\n%LPD*%\nG01*\nD10*\n' +
            ''.join(f'X{round(x*1e6)}Y{round(y*1e6)}D03*\n' for x, y in flashes) + 'M02*\n').encode()


@unittest.skipUnless(AVAILABLE, 'requires UI dependencies')
class WorkspaceTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        self.sources = [SourceLayer.read('copper.gbr', gerber('Copper,L1,Top', [(10, -5), (14, -5)], size=3)),
                        SourceLayer.read('mask.gbr', gerber('Soldermask,Top', [(10, -5), (14, -5)], 'Negative'))]
        self.anchor = (8.5, -6.5)
        self.machine = Machine(**{**DEFAULTS['machine'], 'laser_spot_x': .2, 'laser_spot_y': .1})
        self.settings = MaskSettings(hatch_spacing=.05)

    def test_one_offset_keeps_different_layer_bounds_aligned(self):
        artworks = aligned_layers(self.sources, self.anchor, (5, 5))
        self.assertEqual(artworks[0].geometry.bounds, (5, 5, 12, 8))
        self.assertEqual(artworks[1].geometry.bounds, (5.5, 5.5, 11.5, 7.5))
        self.assertEqual(artworks[0].translation, artworks[1].translation)

    def test_negative_file_polarity_clears_openings_not_surrounding_mask(self):
        artwork = aligned_layers(self.sources, self.anchor, (5, 5))[1]
        job, openings, footprint, warnings = generate_mask(artwork, self.machine, self.settings)
        self.assertTrue(openings.equals(artwork.geometry))
        self.assertLess(footprint.difference(openings).area, 1e-8)
        self.assertGreater(footprint.area / openings.area, .98)
        self.assertEqual(job.title, 'mask-removal')
        self.assertTrue(any(isinstance(m, Travel) for m in job.moves))

    def test_holes_and_disconnected_openings_are_not_bridged_with_laser_on(self):
        artwork = self.sources[1].artwork
        geometry = box(5, 5, 8, 8).difference(box(6, 6, 7, 7)).union(box(12, 10, 12.4, 10.4))
        artwork = replace(artwork, geometry=geometry)
        for angle in (0, 37, 90):
            job, openings, footprint, _ = generate_mask(artwork, self.machine, replace(self.settings, hatch_angle=angle))
            self.assertLess(footprint.difference(openings).area, 1e-8)
            self.assertGreater(footprint.intersection(box(12, 10, 12.4, 10.4)).area, .1)
            self.assertTrue(any(isinstance(m, Expose) for m in job.moves))

    def test_material_polarity_requires_board_profile(self):
        artwork = replace(self.sources[1].artwork, geometry=box(5, 5, 10, 10).difference(box(6, 6, 7, 7)),
                          file_polarity='Positive')
        with self.assertRaisesRegex(ValueError, 'boundary layer'):
            generate_mask(artwork, self.machine, self.settings, inverted=True)
        _, openings, _, _ = generate_mask(artwork, self.machine, self.settings, box(5, 5, 10, 10), inverted=True)
        self.assertTrue(openings.equals(box(6, 6, 7, 7)))

    def test_hatch_threshold_tolerance_preserves_centering_and_bounds(self):
        from tracecam.gerber import TOLERANCE
        machine = replace(self.machine, laser_spot_x=.1, laser_spot_y=.1)
        inset = (.05 + TOLERANCE + .0001) / math.cos(math.pi/64)
        for spacing in (.05, .001):
            allowance = min(.0001, spacing * .01)
            for excess, expected in ((-allowance/2, 4), (allowance/2, 4), (allowance*2, 5)):
                for angle in (0, 90):
                    with self.subTest(spacing=spacing, excess=excess, angle=angle):
                        span = 4 * spacing + excess + 2 * inset
                        geometry = box(5, 5, 5 + span, 5 + span)
                        artwork = replace(self.sources[1].artwork, geometry=geometry)
                        settings = replace(self.settings, hatch_spacing=spacing,
                                           hatch_angle=angle, finish_outline=False)
                        job, openings, footprint, _ = generate_mask(artwork, machine, settings)
                        starts = [m for m in job.moves if isinstance(m, Travel)]
                        self.assertEqual(len(starts), expected)
                        positions = sorted(m.y if angle == 0 else m.x for m in starts)
                        self.assertAlmostEqual((positions[0] + positions[-1])/2,
                                               5 + span/2, delta=.0001)
                        self.assertTrue(openings.equals(geometry))
                        self.assertLess(footprint.difference(geometry).area, 1e-8)

    def test_unknown_type_is_valid_artwork_for_clearing(self):
        artwork = replace(self.sources[1].artwork, file_function=())
        artwork = replace(artwork, geometry=box(5, 5, 7, 7))
        job, _, _, _ = generate_mask(artwork, self.machine, self.settings, inverted=False)
        tagged, _, _, _ = generate_mask(replace(artwork, file_function=('Soldermask', 'Top'), file_polarity='Positive'),
                                       self.machine, self.settings, inverted=False)
        self.assertEqual(job.moves, tagged.moves)

    def test_inverted_clearing_uses_explicit_boundary_regardless_of_roles(self):
        source = SourceLayer.read('generic.gbr', gerber('Legend,Top', [(10, 10)], size=1))
        boundary = SourceLayer.read('another.gbr', gerber('Copper,L1,Top', [(10, 10)], size=4))
        config = {'machine': {**DEFAULTS['machine'], 'laser_spot_x': .2, 'laser_spot_y': .2},
                  'mask': {**DEFAULTS['mask'], 'hatch_spacing': .1, 'interpretation': 'Mask material'}}
        with self.assertRaisesRegex(ValueError, 'boundary layer'):
            prepare_workspace([source, boundary], (8, 8), 0, config, 'inverted')
        result = prepare_workspace([source, boundary], (8, 8), 0, config, 'inverted', boundary_index=1)
        relabeled = [replace(source, role='mask', artwork=replace(source.artwork, file_function=('Soldermask', 'Top'))),
                     replace(boundary, role='reference')]
        same = prepare_workspace(relabeled, (8, 8), 0, config, 'inverted', boundary_index=1)
        self.assertEqual(result['artifacts']['inverted-clearing.gcode'], same['artifacts']['inverted-clearing.gcode'])
        self.assertIn('Board', result['layers'])

    def test_boundary_selection_is_saved_and_not_inferred_from_metadata(self):
        import time
        window = MainWindow()
        try:
            sources = [replace(self.sources[0], role='profile'), self.sources[1]]
            window.install_sources(sources)
            self.assertEqual(window.boundary_index, -1)
            self.assertEqual(window.source_anchor, self.anchor)
            window.mode.setCurrentText('Inverted clearing')
            window.source_selector.setCurrentIndex(1)
            window.boundary_selector.setCurrentIndex(1)
            self.assertEqual(window.boundary_index, 0)
            self.assertEqual(window.config()['mask']['interpretation'], 'Mask material')
            with tempfile.TemporaryDirectory() as folder:
                filename = str(Path(folder) / 'boundary.tracecam')
                with patch('tracecam.ui.QFileDialog.getSaveFileName', return_value=(filename, '')):
                    window.save_project()
                deadline = time.monotonic() + 20
                while window.busy and time.monotonic() < deadline:
                    self.app.processEvents()
                    time.sleep(.01)
                restored = load_project(filename)
                window.restore_project(restored)
                self.assertEqual(window.operation(), 'inverted')
                self.assertEqual(window.source_selector.currentIndex(), 1)
                self.assertEqual(window.boundary_index, 0)
            window.delete_source(0)
            self.assertEqual(window.boundary_index, -1)
        finally:
            window.close()
            window.deleteLater()
            self.app.processEvents()

    def test_legacy_auto_mask_project_migrates_to_explicit_inverted_choice(self):
        source = SourceLayer.read('mask.gbr', gerber('Soldermask,Top', [(10, 10)], polarity='Positive'))
        config = {'machine': DEFAULTS['machine'], 'mask': {**DEFAULTS['mask'], 'interpretation': 'Auto'}}
        view = dict(transform=[1, 0, 0, 1, 0, 0], center=[0, 0], visible={})
        with tempfile.TemporaryDirectory() as directory:
            filename = Path(directory) / 'legacy.tracecam'
            save_project(filename, config, source.name, source.data, None, view)
            restored = load_project(filename)
            self.assertEqual(restored['config']['mask']['interpretation'], 'Mask material')

    def test_clearing_footprint_is_deferred_and_cached_for_both_operations(self):
        from tracecam.workspace import clearing_footprint
        config = {'machine': {**DEFAULTS['machine'], 'laser_spot_x': .2, 'laser_spot_y': .2},
                  'mask': {**DEFAULTS['mask'], 'hatch_spacing': .1}}
        for operation in ('clearing', 'inverted'):
            with self.subTest(operation=operation):
                with patch('tracecam.workspace.clearing_footprint', side_effect=AssertionError('must be deferred')):
                    result = prepare_workspace(self.sources, self.anchor, 1, config, operation,
                                               boundary_index=0 if operation == 'inverted' else -1)
                    self.assertFalse(result['footprint_ready'])
                    self.assertNotIn('Burn footprint', result['layers'])
                    original_gcode = result['gcode_factory']()
                original_path = result['layers']['Exposure']
                with patch('tracecam.workspace.clearing_footprint', wraps=clearing_footprint) as calculate:
                    full = result['footprint_factory']()
                    self.assertTrue(full['footprint_ready'])
                    self.assertTrue(full['preserve_view'])
                    self.assertIn('Burn footprint', full['layers'])
                    self.assertEqual(full['layers']['Exposure'], original_path)
                    self.assertEqual(full['gcode_factory'](), original_gcode)
                    self.assertNotIn('footprint_factory', full)
                    full['artifact_factory']()
                    self.assertEqual(calculate.call_count, 1)

    def test_machining_source_is_shared_across_modes(self):
        window = MainWindow()
        try:
            window.install_sources(self.sources, self.anchor)
            window.source_selector.setCurrentIndex(1)
            for mode in ('Area clearing', 'Inverted clearing', 'Calibration', 'Isolation'):
                window.mode.setCurrentText(mode)
                self.assertEqual(window.source_selector.currentIndex(), 1)
                self.assertEqual(window.selected_sources[window.operation()], 1)
            window.mode.setCurrentText('Inverted clearing')
            window.source_selector.setCurrentIndex(0)
            window.mode.setCurrentText('Area clearing')
            self.assertEqual(window.source_selector.currentIndex(), 0)
        finally:
            window.close()
            window.deleteLater()
            self.app.processEvents()

    def test_saved_clearing_can_calculate_footprint_without_regenerating(self):
        config = {'machine': {**DEFAULTS['machine'], 'laser_spot_x': .2, 'laser_spot_y': .2},
                  'mask': {**DEFAULTS['mask'], 'hatch_spacing': .1}}
        result = prepare_workspace(self.sources, self.anchor, 1, config, 'clearing')
        view = dict(transform=[1, 0, 0, 1, 0, 0], center=[0, 0], visible={})
        with tempfile.TemporaryDirectory() as directory:
            filename = Path(directory) / 'deferred.tracecam'
            for ready in (False, True):
                if ready:
                    result = result['footprint_factory']()
                with patch('tracecam.workspace.clearing_footprint', side_effect=AssertionError('save/load must not calculate')):
                    save_project(filename, config, self.sources[1].name, self.sources[1].data, result, view)
                    restored = load_project(filename)['result']
                self.assertEqual(restored['footprint_ready'], ready)
                self.assertEqual(restored['gcode_factory'](), result['gcode_factory']())
                if not ready:
                    with patch('tracecam.ui.generate_mask', side_effect=AssertionError('must reuse movements')):
                        full = restored['footprint_factory']()
                    self.assertTrue(full['footprint_ready'])
                else:
                    self.assertNotIn('footprint_factory', restored)

    def test_invalid_fill_and_tiny_openings_are_rejected(self):
        artwork = aligned_layers(self.sources, self.anchor, (5, 5))[1]
        with self.assertRaisesRegex(ValueError, 'too small'):
            generate_mask(replace(artwork, geometry=box(5, 5, 5.01, 5.01)), self.machine, self.settings)
        with self.assertRaisesRegex(ValueError, 'max_power'):
            generate_mask(artwork, self.machine, replace(self.settings, power=9999))

    def test_wide_hatch_spacing_allows_export_and_reports_gaps_on_demand(self):
        config = {'machine': {**DEFAULTS['machine'], 'laser_spot_x': .2, 'laser_spot_y': .1},
                  'mask': {**DEFAULTS['mask'], 'hatch_spacing': 1}}
        for operation in ('clearing', 'inverted'):
            for angle in (0, 37, 90):
                config['mask']['hatch_angle'] = angle
                result = prepare_workspace(self.sources, self.anchor, 1, config, operation,
                                           boundary_index=0 if operation == 'inverted' else -1)
                self.assertTrue(result['ready'])
                self.assertTrue(result['gcode_factory']())
                full = result['footprint_factory']()
                self.assertTrue(full['ready'])
                self.assertTrue(any('cannot be cleared' in warning for warning in full['warnings']))

    def test_board_profile_retains_internal_cutouts(self):
        outer, inner = box(1, 1, 20, 20), box(8, 8, 12, 12)
        artwork = replace(self.sources[0].artwork, geometry=Polygon(),
                          outlines=MultiLineString([outer.exterior, inner.exterior]))
        source = replace(self.sources[0], role='profile', artwork=artwork)
        profile = board_profile([source], [artwork])
        self.assertTrue(profile.equals(outer.difference(inner)))

    def test_isolation_uses_imported_profile_instead_of_default_rectangle(self):
        from tracecam.isolation import Isolation, generate_isolation
        artwork = replace(self.sources[0].artwork, geometry=box(5, 5, 7, 7))
        profile = box(4, 4, 9, 9).buffer(.5)
        settings = Isolation(**{**DEFAULTS['isolation'], 'board_x': 100, 'contour_count': 1})
        plan = generate_isolation(artwork, self.machine, settings, include_footprint=False, board=profile)
        self.assertTrue(plan.board.equals(profile))
        self.assertFalse(plan.issues)

    def test_isolation_multilayer_project_keeps_alignment_and_paths(self):
        config = {'machine': DEFAULTS['machine'], 'isolation': {**DEFAULTS['isolation'], 'contour_count': 1}}
        result = prepare_workspace(self.sources, self.anchor, 0, config, 'isolation')
        view = dict(transform=[1, 0, 0, 1, 0, 0], center=[5, 5], visible={})
        workspace = dict(sources=self.sources, anchor=self.anchor, selected={'isolation': 0, 'mask': 1},
                         settings={'isolation': config['isolation'], 'mask': DEFAULTS['mask'],
                                   'calibration': DEFAULTS['calibration']})
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / 'isolation.tracecam'
            save_project(path, config, 'copper.gbr', self.sources[0].data, result, view, workspace)
            restored = load_project(path)
            self.assertEqual(restored['result']['gcode_factory'](), result['gcode_factory']())
            self.assertEqual(restored['result']['layer_colors'], result['layer_colors'])
            self.assertEqual(restored['result']['isolation_snapshot'].copper.translation,
                             result['isolation_snapshot'].copper.translation)

    def test_multifile_project_roundtrip_and_ui_source_selection(self):
        window = MainWindow()
        try:
            window.install_sources(self.sources, self.anchor)
            window.mode.setCurrentText('Area clearing')
            window.source_selector.setCurrentIndex(1)
            window.fields['machine', 'laser_spot_x'].setText('.2')
            window.fields['machine', 'laser_spot_y'].setText('.1')
            window.fields['mask', 'hatch_spacing'].setText('.05')
            window.fields['mask', 'origin_x'].setText('7')
            self.assertEqual(window.fields['isolation', 'origin_x'].text(), '7')
            config = window.config()
            result = prepare_workspace(self.sources, self.anchor, 1, config, 'clearing')
            self.assertIn('area-clearing.gcode', result['artifacts'])
            self.assertNotIn('isolation.gcode', result['artifacts'])
            self.assertEqual(len(result['layer_colors']), 2)
            workspace = dict(sources=self.sources, anchor=self.anchor, selected=window.selected_sources,
                             settings={op: window.config(op)[op] for op in ('isolation', 'mask', 'calibration')})
            view = dict(transform=[1, 0, 0, 1, 0, 0], center=[5, 5], visible={})
            with tempfile.TemporaryDirectory() as folder:
                path = Path(folder) / 'multi.tracecam'
                save_project(path, config, 'mask.gbr', self.sources[1].data, result, view, workspace)
                restored = load_project(path)
                self.assertEqual([s.data for s in restored['workspace']['sources']], [s.data for s in self.sources])
                self.assertEqual(restored['result']['artifacts'], result['artifacts'])
                window.restore_project(restored)
                self.assertEqual(window.operation(), 'clearing')
                self.assertEqual(window.source_selector.currentIndex(), 1)
                self.assertEqual(window.config(), config)
                self.assertEqual(window.sources[0].name, 'copper.gbr')
                window.checks['Source 1: copper.gbr'].setChecked(False)
                self.assertEqual(window.result['artifacts']['area-clearing.gcode'], result['artifacts']['area-clearing.gcode'])
        finally:
            window.close()
            window.deleteLater()
            self.app.processEvents()

    def test_import_dialog_accepts_multiple_files(self):
        import time
        window = MainWindow()
        try:
            with tempfile.TemporaryDirectory() as folder:
                names = []
                for source in self.sources:
                    path = Path(folder) / source.name
                    path.write_bytes(source.data)
                    names.append(str(path))
                with patch('tracecam.ui.QFileDialog.getOpenFileNames', return_value=(names, '')):
                    window.open_gerber()
                deadline = time.monotonic() + 20
                while window.busy and time.monotonic() < deadline:
                    self.app.processEvents()
                    time.sleep(.01)
                self.assertFalse(window.busy)
                self.assertEqual(len(window.sources), 2)
                self.assertEqual(window.selected_sources['clearing'], 0)
                self.assertIsNotNone(window.result)
        finally:
            window.close()
            window.deleteLater()
            self.app.processEvents()

    def test_drag_drop_changes_visual_stack_without_changing_job(self):
        from PySide6.QtCore import QMimeData, QPoint, QPointF, Qt
        from PySide6.QtGui import QDragEnterEvent, QDropEvent
        window = MainWindow()
        try:
            window.install_sources(self.sources, self.anchor)
            result = prepare_workspace(self.sources, self.anchor, 0, window.config(), 'preview')
            window.completed(window.revision, result, '')
            window.show()
            self.app.processEvents()
            stack = window.layer_stack
            copper, mask = 'Source 1: copper.gbr', 'Source 2: mask.gbr'
            self.assertGreater(window.view.layers[mask].zValue(), window.view.layers[copper].zValue())
            revision = window.revision
            selection = dict(window.selected_sources)
            before_pixel = window.view.viewport().grab().toImage().pixelColor(
                window.view.mapFromScene(6.5, -6.5))
            mime = QMimeData()
            mime.setData(stack.mime_type, copper.encode())
            enter = QDragEnterEvent(QPoint(10, 0), Qt.DropAction.MoveAction, mime,
                                    Qt.MouseButton.LeftButton, Qt.KeyboardModifier.NoModifier)
            self.app.sendEvent(stack, enter)
            self.assertTrue(enter.isAccepted())
            drop = QDropEvent(QPointF(10, 0), Qt.DropAction.MoveAction, mime,
                              Qt.MouseButton.LeftButton, Qt.KeyboardModifier.NoModifier)
            self.app.sendEvent(stack, drop)
            self.app.processEvents()
            self.assertTrue(drop.isAccepted())
            self.assertEqual(stack.order()[0], copper)
            self.assertGreater(window.view.layers[copper].zValue(), window.view.layers[mask].zValue())
            after_pixel = window.view.viewport().grab().toImage().pixelColor(
                window.view.mapFromScene(6.5, -6.5))
            self.assertNotEqual(before_pixel, after_pixel)
            self.assertEqual(window.revision, revision)
            self.assertEqual(window.selected_sources, selection)
            self.assertIs(window.result, result)
            window.view.display(result, {})
            self.assertGreater(window.view.layers[copper].zValue(), window.view.layers[mask].zValue())
        finally:
            window.close()
            window.deleteLater()
            self.app.processEvents()

    def test_ui_saves_and_restores_layer_order(self):
        import time
        window = MainWindow()
        try:
            window.install_sources(self.sources, self.anchor)
            names = window.layer_stack.order()
            window.layer_stack.set_order(list(reversed(names)))
            expected = window.layer_stack.order()
            with tempfile.TemporaryDirectory() as directory:
                filename = str(Path(directory) / 'ordered.tracecam')
                with patch('tracecam.ui.QFileDialog.getSaveFileName', return_value=(filename, '')):
                    window.save_project()
                deadline = time.monotonic() + 20
                while window.busy and time.monotonic() < deadline:
                    self.app.processEvents()
                    time.sleep(.01)
                self.assertFalse(window.busy)
                restored = load_project(filename)
                self.assertEqual(restored['view']['layer_order'], expected)
                window.layer_stack.set_order(names)
                window.restore_project(restored)
                self.assertEqual(window.layer_stack.order(), expected)
                self.assertEqual(window.view.layer_order, expected)
        finally:
            window.close()
            window.deleteLater()
            self.app.processEvents()

    def test_delete_menu_preserves_remaining_alignment_order_and_selection(self):
        from PySide6.QtCore import QPoint, QTimer
        from PySide6.QtWidgets import QMenu
        window = MainWindow()
        try:
            window.install_sources(self.sources, self.anchor)
            window.selected_sources['clearing'] = 1
            window.mode.setCurrentText('Area clearing')
            result = prepare_workspace(self.sources, self.anchor, 1, window.config(), 'preview')
            window.completed(window.revision, result, '')
            window.layer_stack.set_order(['Source 2: mask.gbr', 'Exposure', 'Source 1: copper.gbr'])
            window.checks['Source 2: mask.gbr'].setChecked(False)
            before = result['layers']['Source 2: mask.gbr'].boundingRect()
            observed = []
            def choose_delete():
                menu = window.findChildren(QMenu)[-1]
                action = menu.actions()[0]
                observed.append((action.text(), action.isEnabled()))
                menu.close()
                action.trigger()
            QTimer.singleShot(0, choose_delete)
            window.show_source_menu(window.source_rows[0], QPoint(0, 0), 0)
            self.assertEqual(observed, [('Delete', True)])
            self.assertEqual([s.name for s in window.sources], ['mask.gbr'])
            self.assertEqual(window.selected_sources['clearing'], 0)
            self.assertEqual(window.source_selector.currentIndex(), 0)
            self.assertEqual(window.source_anchor, self.anchor)
            self.assertEqual(window.layer_stack.order()[0], 'Source 1: mask.gbr')
            self.assertFalse(window.checks['Source 1: mask.gbr'].isChecked())
            self.assertEqual(window.view.layers['Source 1: mask.gbr'].path().boundingRect(), before)
            self.assertIsNone(window.result)
            self.assertFalse(window.export_button.isEnabled())
            self.assertNotIn('Source 1: copper.gbr', window.view.layers)
            window.delete_source(0)
            self.assertFalse(window.sources)
            self.assertFalse(window.view.layers)
            self.assertIsNone(window.source_anchor)
            self.assertEqual(window.source.text(), '')
        finally:
            window.close()
            window.deleteLater()
            self.app.processEvents()
