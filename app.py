from __future__ import annotations

import sys
from datetime import datetime
from pathlib import Path

from PySide6.QtCore import Qt, QThread, QUrl, Signal
from PySide6.QtGui import QDesktopServices
from PySide6.QtWidgets import (QApplication, QButtonGroup, QCheckBox, QComboBox,
    QDoubleSpinBox, QFileDialog, QFormLayout, QGridLayout,
    QGroupBox, QHBoxLayout, QLabel,
    QLineEdit, QMainWindow, QMessageBox, QProgressBar, QPushButton,
    QRadioButton, QSpinBox, QTextEdit, QVBoxLayout, QWidget)

from engine import EXTENSIONS, Options, run
from 系统文件选择器 import select_input


class InputField(QLineEdit):
    urls_dropped = Signal(list)

    def __init__(self):
        super().__init__()
        self.setReadOnly(True)
        self.setAcceptDrops(True)
        self.setPlaceholderText("将图片或一个文件夹拖到这里")

    def dragEnterEvent(self, event):
        self.dragMoveEvent(event)

    def dragMoveEvent(self, event):
        if event.mimeData().hasUrls() and event.possibleActions() & Qt.DropAction.CopyAction:
            event.setDropAction(Qt.DropAction.CopyAction)
            event.accept()
        else:
            event.ignore()

    def dropEvent(self, event):
        self.dragMoveEvent(event)
        if event.isAccepted():
            self.urls_dropped.emit(event.mimeData().urls())


class Worker(QThread):
    progress = Signal(int, int, object)
    completed = Signal(object, str, bool)
    error = Signal(str)

    def __init__(self, options: Options):
        super().__init__()
        self.options = options
        self._cancel = False

    def cancel(self):
        self._cancel = True

    def run(self):
        try:
            rows, backup = run(self.options,
                progress=lambda i, n, row: self.progress.emit(i, n, row),
                cancelled=lambda: self._cancel)
            self.completed.emit(rows, str(backup or ""), self._cancel)
        except Exception as exc:
            self.error.emit(str(exc))


class Window(QMainWindow):
    def __init__(self):
        super().__init__()
        self.setWindowTitle("图片批量压缩")
        self.resize(760, 680)
        self.worker = None
        self.active_options = None
        self._close_pending = False
        central = QWidget()
        self.setCentralWidget(central)
        layout = QVBoxLayout(central)

        files = QGroupBox("文件")
        grid = QGridLayout(files)
        self.input_kind = None
        self.source_folder = None
        self.file_selection = []
        self.source = InputField()
        self.source.urls_dropped.connect(self.drop_input)
        self.output = QLineEdit()
        self.source_button = QPushButton("选择图片或文件夹…")
        output_button = QPushButton("选择…")
        self.source_button.clicked.connect(self.choose_input)
        output_button.clicked.connect(self.choose_output)
        grid.addWidget(QLabel("输入"), 0, 0)
        grid.addWidget(self.source, 0, 1)
        grid.addWidget(self.source_button, 0, 2)
        grid.addWidget(QLabel("输出文件夹"), 1, 0)
        grid.addWidget(self.output, 1, 1)
        grid.addWidget(output_button, 1, 2)
        self.separate = QRadioButton("输出到指定文件夹")
        self.overwrite = QRadioButton("自动生成新文件夹保存（推荐）")
        self.output_group = QButtonGroup(files)
        self.output_group.addButton(self.separate)
        self.output_group.addButton(self.overwrite)
        indicator_style = """
            QRadioButton::indicator { width: 15px; height: 15px; border: 1px solid #89929b;
                border-radius: 8px; background: white; }
            QRadioButton::indicator:checked { border-color: #89929b;
                background: qradialgradient(cx: 0.5, cy: 0.5, radius: 0.5,
                    fx: 0.5, fy: 0.5, stop: 0 #202020, stop: 0.45 #202020,
                    stop: 0.46 white, stop: 1 white); }
            QRadioButton::indicator:disabled { border-color: #b6bdc4; background: #e9ecef; }
        """
        for button in (self.overwrite, self.separate):
            button.setStyleSheet(indicator_style)
        self.overwrite.setChecked(True)
        grid.addWidget(self.overwrite, 2, 1)
        grid.addWidget(self.separate, 3, 1)
        self.overwrite.toggled.connect(lambda checked: self.output.setEnabled(not checked))
        output_button.setObjectName("output_button")
        self.overwrite.toggled.connect(lambda checked: output_button.setEnabled(not checked))
        self.output.setEnabled(False)
        output_button.setEnabled(False)
        layout.addWidget(files)

        controls = QGroupBox("压缩设置")
        form = QFormLayout(controls)
        self.mb = QDoubleSpinBox()
        self.mb.setRange(0.001, 10000)
        self.mb.setDecimals(3)
        self.mb.setValue(1)
        self.unit = QComboBox()
        self.unit.addItems(["MB", "KB"])
        self._unit_index = 0
        self.unit.currentIndexChanged.connect(self.update_unit)
        limit_row = QHBoxLayout()
        limit_row.addWidget(self.mb)
        limit_row.addWidget(self.unit)
        form.addRow("每张图片最大文件大小", limit_row)
        self.output_format = QComboBox()
        self.output_format.addItems(["保留原格式", "统一输出 JPG", "统一输出 PNG"])
        form.addRow("输出格式", self.output_format)
        self.mode = QComboBox()
        self.mode.addItems(["保持原始尺寸", "自定义宽高", "设置最长边", "按百分比缩放"])
        form.addRow("尺寸", self.mode)
        size_row = QHBoxLayout()
        self.width = QSpinBox()
        self.height = QSpinBox()
        for field in (self.width, self.height):
            field.setRange(0, 100000)
            field.setSpecialValueText("自动")
        size_row.addWidget(QLabel("宽"))
        size_row.addWidget(self.width)
        size_row.addWidget(QLabel("高"))
        size_row.addWidget(self.height)
        self.fit = QComboBox()
        self.fit.addItems(["等比留白", "等比裁剪"])
        size_row.addWidget(self.fit)
        form.addRow("自定义尺寸（像素）", size_row)
        self.longest = QSpinBox()
        self.longest.setRange(1, 100000)
        self.longest.setValue(2048)
        form.addRow("最长边（像素）", self.longest)
        self.percent = QDoubleSpinBox()
        self.percent.setRange(0.1, 1000)
        self.percent.setValue(100)
        self.percent.setSuffix(" %")
        form.addRow("缩放比例", self.percent)
        self.mode.currentIndexChanged.connect(self.update_size_controls)
        self.allow_quantize = QCheckBox("PNG 无损优化仍不达标时，允许颜色量化")
        self.png_jpg = QCheckBox("非透明 PNG 仍不达标时，允许转 JPG（扩展名改为 .jpg）")
        self.quality = QComboBox()
        self.quality.addItems(["画质优先（JPG 搜索最佳质量）", "无损优先（不重编码 JPG，不量化或转 JPG）"])
        form.addRow("处理模式", self.quality)
        form.addRow(self.allow_quantize)
        form.addRow(self.png_jpg)
        layout.addWidget(controls)
        self.update_size_controls()
        self.output_format.currentIndexChanged.connect(self.update_format_controls)
        self.quality.currentIndexChanged.connect(self.update_format_controls)
        self.png_jpg.toggled.connect(self.update_format_controls)

        buttons = QHBoxLayout()
        self.start = QPushButton("开始处理")
        self.cancel = QPushButton("取消")
        self.cancel.setEnabled(False)
        self.start.clicked.connect(self.start_run)
        self.cancel.clicked.connect(self.cancel_run)
        buttons.addWidget(self.start)
        buttons.addWidget(self.cancel)
        layout.addLayout(buttons)
        self.bar = QProgressBar()
        layout.addWidget(self.bar)
        self.summary = QLabel("准备就绪。1 MB = 1000 KB = 1,000,000 字节。")
        layout.addWidget(self.summary)
        self.log = QTextEdit()
        self.log.setReadOnly(True)
        layout.addWidget(self.log, 1)
        self.update_format_controls()

    def update_size_controls(self):
        mode = self.mode.currentIndex()
        for widget in (self.width, self.height, self.fit):
            widget.setEnabled(mode == 1)
        self.longest.setEnabled(mode == 2)
        self.percent.setEnabled(mode == 3)

    def update_unit(self, index):
        previous_factor = (1_000_000, 1_000)[self._unit_index]
        target_bytes = round(self.mb.value() * previous_factor)
        self._unit_index = index
        self.configure_limit_unit()
        self.mb.setValue(target_bytes / (1_000_000, 1_000)[index])

    def configure_limit_unit(self):
        if self._unit_index == 0:
            self.mb.setDecimals(3)
            self.mb.setRange(0.001, 10000)
        else:
            self.mb.setDecimals(0)
            self.mb.setRange(1, 10_000_000)

    def update_format_controls(self):
        original = self.output_format.currentIndex() == 0
        self.png_jpg.setEnabled(original and self.quality.currentIndex() == 0)
        self.allow_quantize.setEnabled(self.output_format.currentIndex() != 1 and self.quality.currentIndex() == 0)
        self.overwrite.setToolTip("文件夹任务在原文件夹同级建结果文件夹；图片文件任务在图片所在目录内建结果文件夹。原图不会覆盖。")

    def choose_input(self):
        initial = self.source_folder or (self.file_selection[0].parent if self.file_selection else Path.home())
        try:
            choice = select_input(int(self.winId()), initial)
        except Exception as exc:
            QMessageBox.critical(self, "选择失败", str(exc))
            return
        if choice is None:
            return
        self.set_input(*choice)

    def drop_input(self, urls):
        paths = [Path(url.toLocalFile()) for url in urls if url.isLocalFile() and url.toLocalFile()]
        if len(paths) == len(urls) and paths:
            if len(paths) == 1 and paths[0].is_dir():
                self.set_input("folder", paths[0])
                return
            if all(path.suffix.lower() in EXTENSIONS and path.is_file() for path in paths):
                if all(path.parent.resolve() == paths[0].parent.resolve() for path in paths):
                    self.set_input("files", paths)
                    return
                QMessageBox.warning(self, "无法导入", "请一次拖入同一文件夹里的图片。")
                return
        QMessageBox.warning(self, "无法导入", "请拖入一个文件夹，或一张或多张 PNG、JPG、JPEG 图片。")

    def set_input(self, kind, selected):
        self.input_kind = kind
        if kind == "folder":
            self.source_folder = selected
            self.file_selection = []
            self.source.setText(str(selected))
            self.source.setToolTip(str(selected))
        else:
            self.source_folder = None
            self.file_selection = selected
            self.source.setText(f"已选择 {len(selected)} 张：" + "、".join(path.name for path in selected[:3]))
            self.source.setToolTip("\n".join(str(path) for path in selected))
        self.update_format_controls()

    def choose_output(self):
        initial = self.output.text() or str(self.source_folder or (self.file_selection[0].parent if self.file_selection else Path.home()))
        value = QFileDialog.getExistingDirectory(self, "选择输出文件夹", initial)
        if value:
            self.output.setText(value)

    def options(self) -> Options:
        mode = ("original", "dimensions", "longest", "percent")[self.mode.currentIndex()]
        if self.input_kind is None:
            raise ValueError("请先选择图片或文件夹")
        if self.input_kind == "files" and not self.file_selection:
            raise ValueError("请先选择图片")
        if self.input_kind == "folder" and self.source_folder is None:
            raise ValueError("请先选择文件夹")
        selected_files = tuple(self.file_selection) if self.input_kind == "files" else ()
        source = selected_files[0].parent if selected_files else self.source_folder
        output_text = self.output.text().strip()
        primary = self.overwrite.isChecked()
        if primary:
            parent = source if selected_files else source.parent
            stem = "图片修改结果" if selected_files else source.name + "_修改结果"
            output = parent / f"{stem}_{datetime.now():%Y%m%d-%H%M%S-%f}"
            counter = 2
            while output.exists():
                output = parent / f"{stem}_{datetime.now():%Y%m%d-%H%M%S-%f}_{counter}"
                counter += 1
        else:
            output = Path(output_text) if output_text else source.parent / (source.name + "_压缩结果")
        return Options(source=source, output=output, overwrite=False,
            target_bytes=round(self.mb.value() * (1_000_000, 1_000)[self.unit.currentIndex()]), size_mode=mode,
            width=self.width.value(), height=self.height.value(), longest=self.longest.value(),
            percent=self.percent.value(), fit="pad" if self.fit.currentIndex() == 0 else "crop",
            allow_png_to_jpg=self.png_jpg.isChecked() and self.output_format.currentIndex() == 0,
            allow_quantize=self.allow_quantize.isChecked(),
            quality_priority=self.quality.currentIndex() == 0,
            output_format=("original", "JPEG", "PNG")[self.output_format.currentIndex()],
            selected_files=selected_files)

    def start_run(self):
        if self.worker is not None:
            return
        try:
            options = self.options()
            from engine import validate_options
            validate_options(options)
        except Exception as exc:
            QMessageBox.warning(self, "设置有误", str(exc))
            return
        self.log.clear()
        self.bar.setValue(0)
        self.start.setEnabled(False)
        self.cancel.setEnabled(True)
        self.active_options = options
        self.worker = Worker(options)
        self.worker.progress.connect(self.on_progress)
        self.worker.completed.connect(self.on_complete)
        self.worker.error.connect(self.on_error)
        self.worker.finished.connect(self.on_worker_finished)
        self.worker.start()

    def on_progress(self, index, total, row):
        self.bar.setMaximum(max(total, 1))
        self.bar.setValue(index)
        self.summary.setText(f"已处理 {index}/{total} 张")
        self.log.append(f"{row['status']}：{Path(row['source']).name}  {row['reason']}")

    def on_complete(self, rows, backup, cancelled):
        self.cancel.setEnabled(False)
        counts = {status: sum(r["status"] == status for r in rows) for status in ("成功", "跳过", "失败")}
        old = sum(int(r["before_bytes"]) for r in rows)
        new = sum(int(r["after_bytes"]) for r in rows if r["after_bytes"] != "")
        label = "已取消" if cancelled else "处理完成"
        folder = self.active_options.source if self.active_options.overwrite else self.active_options.output
        self.summary.setText(f"{label}：成功 {counts['成功']}，跳过 {counts['跳过']}，失败 {counts['失败']}；"
                             f"已输出 {new:,} / 原始 {old:,} 字节" +
                             (f"；输出：{folder}" if folder and folder.is_dir() else "") +
                             (f"；备份：{backup}" if backup else ""))
        self.log.append(self.summary.text())
        if not cancelled and not self._close_pending and counts["成功"] + counts["跳过"] > 0:
            if folder and folder.is_dir():
                QDesktopServices.openUrl(QUrl.fromLocalFile(str(folder)))

    def on_error(self, message):
        self.cancel.setEnabled(False)
        self.summary.setText("处理未完成：" + message)
        if not self._close_pending:
            QMessageBox.critical(self, "处理失败", message)

    def on_worker_finished(self):
        worker = self.worker
        self.worker = None
        if worker is not None:
            worker.wait()
            worker.deleteLater()
        if self._close_pending:
            self.close()
        else:
            self.start.setEnabled(True)

    def cancel_run(self):
        if self.worker:
            self.worker.cancel()
            self.cancel.setEnabled(False)
            self.summary.setText("正在取消，将在当前图片处理完后停止…")

    def closeEvent(self, event):
        if self.worker is not None:
            self._close_pending = True
            self.cancel_run()
            event.ignore()
            return
        event.accept()


def main():
    app = QApplication(sys.argv)
    window = Window()
    window.show()
    sys.exit(app.exec())


if __name__ == "__main__":
    main()
