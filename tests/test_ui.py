import os
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtCore import QMimeData, QPoint, QPointF, Qt, QTimer, QUrl
from PySide6.QtGui import QDragEnterEvent, QDropEvent
from PySide6.QtWidgets import QApplication
from PIL import Image

from app import Window
from engine import Options, run, validate_options


class UiTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def test_new_window_starts_with_defaults(self):
        previous = Window()
        previous.source.setText("已选择 1 张")
        previous.output.setText("C:/previous/output")
        previous.input_kind = "files"
        previous.file_selection = [Path("C:/previous/image.png")]
        previous.unit.setCurrentIndex(1)
        previous.mb.setValue(750)
        previous.output_format.setCurrentIndex(1)
        previous.width.setValue(800)
        previous.close()

        window = Window()
        self.assertEqual(window.source.text(), "")
        self.assertEqual(window.output.text(), "")
        self.assertIsNone(window.input_kind)
        self.assertIsNone(window.source_folder)
        self.assertEqual(window.file_selection, [])
        self.assertTrue(window.overwrite.isChecked())
        self.assertEqual(window.overwrite.text(), "自动生成新文件夹保存（推荐）")
        self.assertEqual(window.separate.text(), "输出到指定文件夹")
        self.assertIn("qradialgradient", window.overwrite.styleSheet())
        self.assertIn("#202020", window.overwrite.styleSheet())
        self.assertFalse(window.output.isEnabled())
        self.assertEqual(window.unit.currentText(), "MB")
        self.assertEqual(window.mb.value(), 1)
        self.assertEqual(window.output_format.currentIndex(), 0)
        self.assertEqual(window.width.value(), 0)
        window.close()

    def test_unit_switch_preserves_byte_limit(self):
        window = Window()
        window.input_kind = "folder"
        window.source_folder = Path.cwd()
        window.unit.setCurrentIndex(0)
        window.mb.setValue(1.5)
        self.assertEqual(window.options().target_bytes, 1_500_000)
        window.unit.setCurrentIndex(1)
        self.assertEqual(window.mb.value(), 1500)
        self.assertEqual(window.options().target_bytes, 1_500_000)
        window.mb.setValue(750)
        window.unit.setCurrentIndex(0)
        self.assertEqual(window.mb.value(), 0.75)
        self.assertEqual(window.options().target_bytes, 750_000)
        window.close()

    def test_close_waits_for_worker_then_exits(self):
        with tempfile.TemporaryDirectory() as tmp:
            source = Path(tmp) / "source"
            source.mkdir()
            window = Window()
            window.input_kind = "folder"
            window.source_folder = source
            window.source.setText(str(source))
            window.output.setText(str(Path(tmp) / "output"))
            window.output_format.setCurrentIndex(0)
            window.separate.setChecked(True)
            window.png_jpg.setChecked(False)
            window.show()

            def fake_run(options, progress, cancelled):
                time.sleep(0.2)
                self.assertTrue(cancelled())
                return [], None

            with patch("app.run", fake_run):
                window.start_run()
                QTimer.singleShot(10, window.close)
                QTimer.singleShot(3000, self.app.quit)
                self.app.exec()
            self.assertIsNone(window.worker)
            self.assertFalse(window.isVisible())

    def test_single_picker_sets_files_or_folder(self):
        with tempfile.TemporaryDirectory() as tmp:
            paths = [Path(tmp) / "a.png", Path(tmp) / "b.jpg"]
            for path in paths:
                Image.new("RGB", (10, 10), "red").save(path)
            window = Window()
            with patch("app.select_input", return_value=("files", paths)):
                window.choose_input()
            self.assertEqual(window.input_kind, "files")
            self.assertTrue(window.overwrite.isChecked())
            self.assertEqual(window.overwrite.text(), "自动生成新文件夹保存（推荐）")
            self.assertFalse(window.options().overwrite)
            self.assertEqual(window.options().output.parent, Path(tmp))
            self.assertEqual(window.options().selected_files, tuple(paths))
            window.output_format.setCurrentIndex(1)
            self.assertTrue(window.overwrite.isEnabled())
            self.assertTrue(window.overwrite.isChecked())
            window.output_format.setCurrentIndex(2)
            self.assertTrue(window.overwrite.isEnabled())
            window.output_format.setCurrentIndex(1)
            validate_options(window.options())
            window.separate.setChecked(True)
            window.output.setText(str(Path(tmp) / "other"))
            self.assertEqual(window.options().output, Path(tmp) / "other")
            with patch("app.select_input", return_value=("folder", Path(tmp))):
                window.choose_input()
            self.assertEqual(window.input_kind, "folder")
            self.assertEqual(window.source_folder, Path(tmp))
            self.assertEqual(window.options().selected_files, ())
            self.assertTrue(window.overwrite.isEnabled())
            window.output_format.setCurrentIndex(0)
            window.overwrite.setChecked(True)
            self.assertFalse(window.options().overwrite)
            self.assertEqual(window.options().output.parent, Path(tmp).parent)
            self.assertEqual(window.overwrite.text(), "自动生成新文件夹保存（推荐）")
            window.close()

    def test_drag_drop_updates_input_and_preserves_previous_selection_on_invalid_drop(self):
        with tempfile.TemporaryDirectory() as tmp:
            folder = Path(tmp) / "测试图片"
            folder.mkdir()
            images = [folder / "图片一.PNG", folder / "图片二.jpg"]
            for path in images:
                Image.new("RGB", (10, 10)).save(path)
            window = Window()

            def drop(paths):
                mime = QMimeData()
                mime.setUrls([QUrl.fromLocalFile(str(path)) for path in paths])
                actions = Qt.DropAction.CopyAction | Qt.DropAction.MoveAction
                button = Qt.MouseButton.LeftButton
                modifiers = Qt.KeyboardModifier.NoModifier
                enter = QDragEnterEvent(QPoint(5, 5), actions, mime, button, modifiers)
                QApplication.sendEvent(window.source, enter)
                self.assertTrue(enter.isAccepted())
                event = QDropEvent(QPointF(5, 5), actions, mime, button, modifiers)
                QApplication.sendEvent(window.source, event)
                self.assertEqual(event.dropAction(), Qt.DropAction.CopyAction)

            drop(images[:1])
            self.assertEqual(window.options().selected_files, tuple(images[:1]))
            drop(images)
            self.assertEqual(window.options().selected_files, tuple(images))
            drop([folder])
            self.assertEqual(window.options().source, folder)
            self.assertEqual(window.options().selected_files, ())
            with patch("app.QMessageBox.warning") as warning:
                drop([folder, images[0]])
                warning.assert_called_once()
            self.assertEqual(window.input_kind, "folder")
            self.assertEqual(window.options().source, folder)
            window.close()

    def test_auto_folder_handles_jpg_and_png_for_files_and_folder(self):
        for kind in ("files", "folder"):
            for format_index, suffix in ((1, ".jpg"), (2, ".png")):
                with self.subTest(kind=kind, suffix=suffix), tempfile.TemporaryDirectory() as tmp:
                    source = Path(tmp) / "source"
                    source.mkdir()
                    path = source / "image.png"
                    Image.new("RGB", (20, 10), "red").save(path)
                    original = path.read_bytes()
                    window = Window()
                    with patch("app.select_input", return_value=(kind, [path] if kind == "files" else source)):
                        window.choose_input()
                    window.output_format.setCurrentIndex(format_index)
                    self.assertTrue(window.overwrite.isEnabled())
                    self.assertTrue(window.overwrite.isChecked())
                    options = window.options()
                    validate_options(options)
                    self.assertEqual(options.output.parent, source if kind == "files" else source.parent)
                    rows, backup = run(options)
                    self.assertIsNone(backup)
                    self.assertIn(rows[0]["status"], ("成功", "跳过"))
                    self.assertTrue((options.output / ("image" + suffix)).exists())
                    self.assertEqual(path.read_bytes(), original)
                    window.close()

    def test_completed_job_opens_result_folder(self):
        with tempfile.TemporaryDirectory() as tmp:
            source = Path(tmp) / "source"
            result = Path(tmp) / "result"
            source.mkdir()
            result.mkdir()
            window = Window()
            row = {"status": "成功", "before_bytes": 100, "after_bytes": 50}
            window.active_options = Options(source, output=result)
            with patch("app.QDesktopServices.openUrl", return_value=True) as open_url:
                window.on_complete([row], "", False)
                self.assertEqual(Path(open_url.call_args.args[0].toLocalFile()), result)
                window.on_complete([row], "", True)
                self.assertEqual(open_url.call_count, 1)
                window.active_options = Options(source, overwrite=True)
                window.on_complete([row], str(Path(tmp) / "backup"), False)
                self.assertEqual(Path(open_url.call_args.args[0].toLocalFile()), source)
            window.close()

if __name__ == "__main__":
    unittest.main()
