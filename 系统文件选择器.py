"""Windows native file dialog for choosing images or a folder in one window."""
from __future__ import annotations

import ctypes as c
from pathlib import Path

from comtypes import COMObject, GUID, HRESULT, IUnknown, STDMETHOD

_OPEN_CLASS = GUID("{DC1C5A9C-E88A-4DDE-A5A1-60F82A20AEF7}")
_OPEN_INTERFACE = GUID("{D57C7288-D4AD-4768-BE02-9D969532D960}")
_CUSTOMIZE_INTERFACE = GUID("{E6FDD21A-163F-4975-9C8C-A69F1BA37034}")
_SHELL_ITEM_INTERFACE = GUID("{43826D1E-E718-42EE-BC55-A1E261C37BFE}")
_FOLDER_BUTTON = 1001
_CANCELLED = 0x800704C7


class _DialogEvents(IUnknown):
    _iid_ = GUID("{973510DB-7D7F-452B-8975-74A85828D354}")
    _methods_ = [
        STDMETHOD(HRESULT, "OnFileOk", [c.c_void_p]),
        STDMETHOD(HRESULT, "OnFolderChanging", [c.c_void_p, c.c_void_p]),
        STDMETHOD(HRESULT, "OnFolderChange", [c.c_void_p]),
        STDMETHOD(HRESULT, "OnSelectionChange", [c.c_void_p]),
        STDMETHOD(HRESULT, "OnShareViolation", [c.c_void_p, c.c_void_p, c.c_void_p]),
        STDMETHOD(HRESULT, "OnTypeChange", [c.c_void_p]),
        STDMETHOD(HRESULT, "OnOverwrite", [c.c_void_p, c.c_void_p, c.c_void_p]),
    ]


class _ControlEvents(IUnknown):
    _iid_ = GUID("{36116642-D713-4B97-9B83-7484A9D00433}")
    _methods_ = [
        STDMETHOD(HRESULT, "OnItemSelected", [c.c_void_p, c.c_uint, c.c_uint]),
        STDMETHOD(HRESULT, "OnButtonClicked", [c.c_void_p, c.c_uint]),
        STDMETHOD(HRESULT, "OnCheckButtonToggled", [c.c_void_p, c.c_uint, c.c_int]),
        STDMETHOD(HRESULT, "OnControlActivating", [c.c_void_p, c.c_uint]),
    ]


class _FilterSpec(c.Structure):
    _fields_ = [("name", c.c_wchar_p), ("pattern", c.c_wchar_p)]


class _CallError(OSError):
    def __init__(self, method: int, result: int):
        self.code = result & 0xFFFFFFFF
        super().__init__(f"系统选择窗口调用失败（{method}: 0x{self.code:08X}）")


def _call(pointer, method: int, *arguments, types=()):
    table = c.cast(pointer, c.POINTER(c.POINTER(c.c_void_p))).contents
    function = c.WINFUNCTYPE(c.c_long, c.c_void_p, *types)(table[method])
    result = function(pointer, *arguments)
    if result < 0:
        raise _CallError(method, result)
    return result


def _release(pointer):
    if pointer:
        _call(pointer, 2)


def _path_of(item) -> Path:
    text = c.c_void_p()
    _call(item, 5, 0x80058000, c.byref(text), types=(c.c_uint, c.POINTER(c.c_void_p)))
    try:
        return Path(c.wstring_at(text.value))
    finally:
        c.windll.ole32.CoTaskMemFree(text)


def _item_for(path: Path):
    item = c.c_void_p()
    shell = c.windll.shell32
    shell.SHCreateItemFromParsingName.argtypes = [c.c_wchar_p, c.c_void_p, c.POINTER(GUID), c.POINTER(c.c_void_p)]
    shell.SHCreateItemFromParsingName.restype = c.c_long
    result = shell.SHCreateItemFromParsingName(str(path), None, c.byref(_SHELL_ITEM_INTERFACE), c.byref(item))
    if result < 0:
        raise _CallError(-1, result)
    return item


def _selected_files(dialog) -> list[Path]:
    items = c.c_void_p()
    _call(dialog, 27, c.byref(items), types=(c.POINTER(c.c_void_p),))
    try:
        count = c.c_uint()
        _call(items, 7, c.byref(count), types=(c.POINTER(c.c_uint),))
        files = []
        for index in range(count.value):
            item = c.c_void_p()
            _call(items, 8, index, c.byref(item), types=(c.c_uint, c.POINTER(c.c_void_p)))
            try:
                files.append(_path_of(item))
            finally:
                _release(item)
        return files
    finally:
        _release(items)


class _Events(COMObject):
    _com_interfaces_ = [_DialogEvents, _ControlEvents]

    def __init__(self, dialog):
        super().__init__()
        self.dialog = dialog
        self.folder = None
        self.error = None

    def OnFileOk(self, this, dialog): return 0
    def OnFolderChanging(self, this, dialog, folder): return 0
    def OnFolderChange(self, this, dialog): return 0
    def OnSelectionChange(self, this, dialog): return 0
    def OnTypeChange(self, this, dialog): return 0
    def OnItemSelected(self, this, customize, control, item): return 0
    def OnCheckButtonToggled(self, this, customize, control, checked): return 0
    def OnControlActivating(self, this, customize, control): return 0

    def OnShareViolation(self, this, dialog, item, response):
        if response:
            c.cast(response, c.POINTER(c.c_uint))[0] = 0
        return 0

    def OnOverwrite(self, this, dialog, item, response):
        if response:
            c.cast(response, c.POINTER(c.c_uint))[0] = 0
        return 0

    def OnButtonClicked(self, this, customize, control):
        if control != _FOLDER_BUTTON:
            return 0
        item = c.c_void_p()
        try:
            try:
                _call(self.dialog, 14, c.byref(item), types=(c.POINTER(c.c_void_p),))
                candidate = _path_of(item)
            except OSError:
                candidate = None
            finally:
                _release(item)
            item = c.c_void_p()
            if candidate is None or not candidate.is_dir():
                item = c.c_void_p()
                _call(self.dialog, 13, c.byref(item), types=(c.POINTER(c.c_void_p),))
                candidate = _path_of(item)
            self.folder = candidate
        except Exception as exc:
            self.error = exc
        finally:
            _release(item)
            try:
                _call(self.dialog, 23, 0, types=(c.c_long,))
            except OSError as exc:
                self.error = self.error or exc
        return 0


def select_input(owner_handle: int, initial: Path) -> tuple[str, Path | list[Path]] | None:
    """Return ('files', paths), ('folder', path), or None when cancelled."""
    ole = c.windll.ole32
    ole.CoCreateInstance.argtypes = [c.POINTER(GUID), c.c_void_p, c.c_uint, c.POINTER(GUID), c.POINTER(c.c_void_p)]
    ole.CoCreateInstance.restype = c.c_long
    dialog = c.c_void_p()
    customize = c.c_void_p()
    cookie = c.c_uint()
    advised = False
    result = ole.CoCreateInstance(c.byref(_OPEN_CLASS), None, 1, c.byref(_OPEN_INTERFACE), c.byref(dialog))
    if result < 0:
        raise _CallError(0, result)
    try:
        options = 0x200 | 0x40 | 0x800 | 0x1000 | 0x2000000  # multiselect, filesystem, existing files, no Recent entry
        _call(dialog, 9, options, types=(c.c_uint,))
        filters = (_FilterSpec * 1)(_FilterSpec("图片文件", "*.png;*.jpg;*.jpeg"))
        _call(dialog, 4, 1, filters, types=(c.c_uint, c.POINTER(_FilterSpec)))
        _call(dialog, 17, "选择图片或文件夹", types=(c.c_wchar_p,))
        if initial.is_dir():
            folder_item = _item_for(initial)
            try:
                _call(dialog, 12, folder_item, types=(c.c_void_p,))
            finally:
                _release(folder_item)
        _call(dialog, 0, c.byref(_CUSTOMIZE_INTERFACE), c.byref(customize),
              types=(c.POINTER(GUID), c.POINTER(c.c_void_p)))
        _call(customize, 5, _FOLDER_BUTTON, "选择所选/当前文件夹", types=(c.c_uint, c.c_wchar_p))
        events = _Events(dialog)
        events_pointer = events.QueryInterface(_DialogEvents)
        _call(dialog, 7, c.cast(events_pointer, c.c_void_p), c.byref(cookie),
              types=(c.c_void_p, c.POINTER(c.c_uint)))
        advised = True
        try:
            _call(dialog, 3, owner_handle, types=(c.c_void_p,))
        except _CallError as exc:
            if exc.code == _CANCELLED:
                return None
            raise
        if events.error:
            raise events.error
        if events.folder:
            return "folder", events.folder
        files = _selected_files(dialog)
        if not files or any(not path.is_file() or path.suffix.lower() not in {".png", ".jpg", ".jpeg"} for path in files):
            raise ValueError("请选择 PNG、JPG 或 JPEG 图片")
        return "files", files
    finally:
        if advised:
            _call(dialog, 8, cookie.value, types=(c.c_uint,))
        _release(customize)
        _release(dialog)
