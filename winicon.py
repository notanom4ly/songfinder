"""Give the Edge/Chrome app window SongFinder's own taskbar icon (Windows only).

Edge app-mode windows often show a generic globe in the taskbar. We find our window
(title "SongFinder"), set its window icon (WM_SETICON) and give it its own
AppUserModelID with a relaunch icon, so the taskbar groups and draws it as SongFinder.
"""
from __future__ import annotations

import ctypes
import os
import shutil
import threading
import time
from ctypes import wintypes

APP_ID = "SongFinder.App"
TITLE = "SongFinder"


class GUID(ctypes.Structure):
    _fields_ = [("Data1", wintypes.DWORD), ("Data2", wintypes.WORD),
                ("Data3", wintypes.WORD), ("Data4", ctypes.c_ubyte * 8)]

    def __init__(self, s):
        import uuid
        u = uuid.UUID(s)
        super().__init__(u.time_low, u.time_mid, u.time_hi_version, (ctypes.c_ubyte * 8)(*u.bytes[8:]))


class PROPERTYKEY(ctypes.Structure):
    _fields_ = [("fmtid", GUID), ("pid", wintypes.DWORD)]


class PROPVARIANT(ctypes.Structure):
    _fields_ = [("vt", ctypes.c_ushort), ("r1", ctypes.c_ushort), ("r2", ctypes.c_ushort),
                ("r3", ctypes.c_ushort), ("pwszVal", ctypes.c_wchar_p), ("pad", ctypes.c_void_p)]


VT_LPWSTR = 31
FMTID_APPUSERMODEL = "9F4C2855-9F79-4B39-A8D0-E1D42DE1D5F3"
PKEY_ID = 5
PKEY_RELAUNCH_COMMAND = 2
PKEY_RELAUNCH_ICON = 3
PKEY_RELAUNCH_NAME = 4
IID_IPropertyStore = "886D8EEB-8CF2-4446-8D02-CDBA1DBDCF99"
WM_SETICON = 0x0080
ICON_SMALL, ICON_BIG = 0, 1
IMAGE_ICON = 1
LR_LOADFROMFILE = 0x10
GCLP_HICON, GCLP_HICONSM = -14, -34


def _set_props(hwnd, icon_path, exe_path):
    shell32 = ctypes.windll.shell32
    store = ctypes.c_void_p()
    iid = GUID(IID_IPropertyStore)
    if shell32.SHGetPropertyStoreForWindow(wintypes.HWND(hwnd), ctypes.byref(iid), ctypes.byref(store)) != 0:
        return False
    vtbl = ctypes.cast(ctypes.cast(store, ctypes.POINTER(ctypes.c_void_p))[0], ctypes.POINTER(ctypes.c_void_p))
    # IPropertyStore vtable: 0 QI, 1 AddRef, 2 Release, 3 GetCount, 4 GetAt, 5 GetValue, 6 SetValue, 7 Commit
    SetValue = ctypes.WINFUNCTYPE(ctypes.HRESULT, ctypes.c_void_p, ctypes.POINTER(PROPERTYKEY),
                                  ctypes.POINTER(PROPVARIANT))(vtbl[6])
    Commit = ctypes.WINFUNCTYPE(ctypes.HRESULT, ctypes.c_void_p)(vtbl[7])
    Release = ctypes.WINFUNCTYPE(ctypes.c_ulong, ctypes.c_void_p)(vtbl[2])
    try:
        for pid, val in ((PKEY_RELAUNCH_ICON, icon_path + ",0"), (PKEY_RELAUNCH_COMMAND, f'"{exe_path}"'),
                         (PKEY_RELAUNCH_NAME, TITLE), (PKEY_ID, APP_ID)):
            key = PROPERTYKEY(GUID(FMTID_APPUSERMODEL), pid)
            pv = PROPVARIANT(vt=VT_LPWSTR, pwszVal=val)
            try:
                SetValue(store, ctypes.byref(key), ctypes.byref(pv))
            except OSError:
                pass
        try:
            Commit(store)
        except OSError:
            pass
    finally:
        Release(store)
    return True


def _load_icons(icon_path):
    user32 = ctypes.windll.user32
    user32.LoadImageW.restype = wintypes.HANDLE
    big = user32.LoadImageW(None, icon_path, IMAGE_ICON, user32.GetSystemMetrics(11),
                            user32.GetSystemMetrics(12), LR_LOADFROMFILE)
    small = user32.LoadImageW(None, icon_path, IMAGE_ICON, user32.GetSystemMetrics(49),
                              user32.GetSystemMetrics(50), LR_LOADFROMFILE)
    return big, small


def find_windows():
    user32 = ctypes.windll.user32
    found = []

    @ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
    def cb(hwnd, _):
        if user32.IsWindowVisible(hwnd):
            n = user32.GetWindowTextLengthW(hwnd)
            buf = ctypes.create_unicode_buffer(n + 1)
            user32.GetWindowTextW(hwnd, buf, n + 1)
            if buf.value == TITLE or buf.value.startswith(TITLE + " "):
                found.append(hwnd)
        return True
    user32.EnumWindows(cb, 0)
    return found


def apply(hwnd, icon_path, exe_path, icons):
    user32 = ctypes.windll.user32
    user32.SendMessageW.argtypes = [wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM]
    big, small = icons
    if big:
        user32.SendMessageW(hwnd, WM_SETICON, ICON_BIG, big)
    if small:
        user32.SendMessageW(hwnd, WM_SETICON, ICON_SMALL, small)
    return _set_props(hwnd, icon_path, exe_path)


def install_icon_file(src_ico, data_dir):
    """Copy the icon to a permanent place (the taskbar may reference it after we exit)."""
    dst = os.path.join(data_dir, "SongFinder.ico")
    try:
        if not os.path.exists(dst) or os.path.getsize(dst) != os.path.getsize(src_ico):
            shutil.copyfile(src_ico, dst)
        return dst
    except OSError:
        return src_ico


def watch(src_ico, data_dir, exe_path, stop: threading.Event):
    """Keep our icon on SongFinder windows (Edge may reset it when the page reloads)."""
    if os.name != "nt" or not os.path.exists(src_ico):
        return
    try:
        ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID(APP_ID)
    except Exception:  # noqa: BLE001
        pass
    icon_path = install_icon_file(src_ico, data_dir)
    icons = _load_icons(icon_path)
    start = time.time()
    while not stop.is_set():
        try:
            for hwnd in find_windows():
                apply(hwnd, icon_path, exe_path, icons)
        except Exception:  # noqa: BLE001
            pass
        stop.wait(0.3 if time.time() - start < 20 else 2.0)
