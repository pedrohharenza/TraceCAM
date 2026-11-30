"""Cooperative cancellation, late results, and restartable desktop operations."""
import os
from dataclasses import replace
from pathlib import Path
from threading import Event
import time
import unittest
from unittest.mock import patch

os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')
from PySide6.QtWidgets import QApplication
from shapely.geometry import box
from tracecam.cancellation import OperationCancelled, cancellation_scope, checkpoint
from tracecam.core import Machine
from tracecam.workspace import SourceLayer, MaskSettings, clearing_hatch
from tracecam.ui import MainWindow, Worker, DEFAULTS


class CancellationTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def wait(self, predicate, timeout=10):
        deadline = time.monotonic()+timeout
        while not predicate() and time.monotonic() < deadline:
            self.app.processEvents()
            time.sleep(.005)
        self.app.processEvents()
        self.assertTrue(predicate(), 'background operation timed out')

    def test_scope_clears_after_cancel_and_hatching_stops_mid_opening(self):
        event = Event()
        with self.assertRaises(OperationCancelled), cancellation_scope(event):
            lines = clearing_hatch(box(5, 5, 10, 10), MaskSettings(hatch_spacing=.001))
            next(lines)
            event.set()
            next(lines)
        checkpoint()  # Cancellation must not leak into subsequent operations.

    def test_worker_cancel_before_start_never_calls_function(self):
        calls, results = [], []
        worker = Worker(1, lambda: calls.append(True))
        worker.signals.finished.connect(lambda *args: results.append(args))
        worker.cancel()
        worker.run()
        self.assertFalse(calls)
        self.assertEqual(results, [(1, {'cancelled': True}, '')])

    def test_isolation_and_both_clearing_modes_can_cancel_and_restart(self):
        from tracecam import isolation, workspace
        source = SourceLayer.read(Path(__file__).parent/'fixtures/copper-simple.gbr')
        boundary = replace(source, name='boundary.gbr',
                           artwork=replace(source.artwork, geometry=source.artwork.geometry.envelope.buffer(1)))
        for operation, mode in (('isolation', 'Isolation'), ('clearing', 'Area clearing'), ('inverted', 'Inverted clearing')):
            with self.subTest(operation=operation):
                window = MainWindow()
                release, entered = Event(), Event()
                try:
                    window.install_sources([source, boundary])
                    window.mode.setCurrentText(mode)
                    window.fields['isolation', 'contour_count'].setText('2')
                    window.fields['mask', 'hatch_spacing'].setText('.1')
                    if operation == 'inverted':
                        window.boundary_index = 1
                    target = 'tracecam.isolation._optimized_path' if operation == 'isolation' else 'tracecam.workspace.clearing_hatch'
                    original = isolation._optimized_path if operation == 'isolation' else workspace.clearing_hatch
                    def delayed(*args, **kwargs):
                        entered.set()
                        if not release.wait(5):
                            raise RuntimeError('test did not release geometry operation')
                        return original(*args, **kwargs)
                    with patch(target, side_effect=delayed):
                        window.start_generation(operation)
                        self.wait(entered.is_set)
                        self.assertTrue(window.cancel_button.isEnabled())
                        window.cancel_button.click()
                        self.assertTrue(window.busy)
                        self.assertFalse(window.cancel_button.isEnabled())
                        release.set()
                        self.wait(lambda: not window.busy)
                    self.assertIsNone(window.result)
                    self.assertFalse(window.export_button.isEnabled())
                    self.assertNotIn('Exposure', window.view.layers)
                    self.assertTrue(window.generate_button.isEnabled())
                    self.assertIn('Operation cancelled', '\n'.join(window.issues.item(i).text() for i in range(window.issues.count())))
                    window.start_generation(operation)
                    self.wait(lambda: not window.busy)
                    self.assertIsNotNone(window.result)
                    self.assertTrue(window.result['ready'])
                    self.assertFalse(window.cancel_button.isEnabled())
                finally:
                    release.set()
                    self.wait(lambda: not window.busy)
                    window.close()
                    window.deleteLater()
                    self.app.processEvents()

    def test_cancel_discards_queued_success_and_partial_preview(self):
        window = MainWindow()
        finished = Event()
        partial = dict(layers={}, artifacts={}, issues=[], regions=[], ready=True, summary='late result')
        try:
            def result():
                finished.set()
                return partial
            window.submit(result, 'Working', cancellable=True)
            # Do not process Qt completion events before cancelling.
            self.assertTrue(finished.wait(5))
            revision = window.revision
            window.cancel_operation()
            window.paths_ready(revision, partial)
            self.wait(lambda: not window.busy)
            self.assertIsNone(window.result)
            self.assertFalse(window.export_button.isEnabled())
            window.paths_ready(revision, partial)
            self.assertIsNone(window.view.last_display)
        finally:
            self.wait(lambda: not window.busy)
            window.close()
            window.deleteLater()
            self.app.processEvents()

    def test_file_operations_are_not_cancellable(self):
        window = MainWindow()
        release = Event()
        try:
            window.submit(lambda: release.wait(5) and 'saved', 'Saving')
            self.assertFalse(window.cancel_button.isEnabled())
            window.cancel_operation()
            self.assertFalse(window.cancel_pending)
            release.set()
            self.wait(lambda: not window.busy)
        finally:
            release.set()
            self.wait(lambda: not window.busy)
            window.close()
            window.deleteLater()
            self.app.processEvents()
