"""
A small icon near the clock, for running without a window. Click it for a menu.
Plain Windows calls, so there is nothing extra to install.
"""
import ctypes as C
import ctypes.wintypes as W
import os
import threading

import cv2
import numpy as np

_user = C.WinDLL("user32", use_last_error=True)
_shell = C.WinDLL("shell32")
_kernel = C.WinDLL("kernel32")

CLASS_NAME = "WallpaperRgbSyncTray"
CLICKED = 0x8001                         # our own message: something happened on the icon
STOP, OPEN_LOG = 1, 2                    # menu choices
_LRESULT = C.c_ssize_t
_WNDPROC = C.WINFUNCTYPE(_LRESULT, W.HWND, W.UINT, W.WPARAM, W.LPARAM)


class _WndClass(C.Structure):
    _fields_ = [("style", W.UINT), ("proc", _WNDPROC), ("cls_extra", C.c_int),
                ("wnd_extra", C.c_int), ("instance", W.HINSTANCE), ("icon", W.HICON),
                ("cursor", W.HANDLE), ("brush", W.HBRUSH), ("menu", W.LPCWSTR), ("name", W.LPCWSTR)]


class _IconData(C.Structure):
    _fields_ = [("size", W.DWORD), ("hwnd", W.HWND), ("id", W.UINT), ("flags", W.UINT),
                ("message", W.UINT), ("icon", W.HICON), ("tip", W.WCHAR * 128),
                ("state", W.DWORD), ("state_mask", W.DWORD), ("info", W.WCHAR * 256),
                ("version", W.UINT), ("info_title", W.WCHAR * 64), ("info_flags", W.DWORD),
                ("guid", C.c_byte * 16), ("balloon_icon", W.HICON)]


def _declare(fn, result, *args):
    fn.restype, fn.argtypes = result, args


_declare(_kernel.GetModuleHandleW, W.HMODULE, W.LPCWSTR)
_declare(_user.RegisterClassW, W.ATOM, C.POINTER(_WndClass))
_declare(_user.CreateWindowExW, W.HWND, W.DWORD, W.LPCWSTR, W.LPCWSTR, W.DWORD, C.c_int, C.c_int,
         C.c_int, C.c_int, W.HWND, W.HMENU, W.HINSTANCE, W.LPVOID)
_declare(_user.DefWindowProcW, _LRESULT, W.HWND, W.UINT, W.WPARAM, W.LPARAM)
_declare(_user.DestroyWindow, W.BOOL, W.HWND)
_declare(_user.SetTimer, C.c_size_t, W.HWND, C.c_size_t, W.UINT, W.LPVOID)
_declare(_user.GetMessageW, C.c_int, C.POINTER(W.MSG), W.HWND, W.UINT, W.UINT)
_declare(_user.DispatchMessageW, _LRESULT, C.POINTER(W.MSG))
_declare(_user.CreatePopupMenu, W.HMENU)
_declare(_user.AppendMenuW, W.BOOL, W.HMENU, W.UINT, C.c_size_t, W.LPCWSTR)
_declare(_user.TrackPopupMenu, W.BOOL, W.HMENU, W.UINT, C.c_int, C.c_int, C.c_int, W.HWND, W.LPVOID)
_declare(_user.DestroyMenu, W.BOOL, W.HMENU)
_declare(_user.SetForegroundWindow, W.BOOL, W.HWND)
_declare(_user.CreateIconFromResourceEx, W.HICON, C.c_char_p, W.DWORD, W.BOOL, W.DWORD,
         C.c_int, C.c_int, W.UINT)
_declare(_shell.Shell_NotifyIconW, W.BOOL, W.DWORD, C.POINTER(_IconData))


def draw_icon(size=64):
    """Three rows of keys running from pink through purple to blue (B, G, R, alpha)."""
    img = np.zeros((size, size, 4), np.uint8)
    cols, rows, gap = 4, 3, size // 16
    w, h = (size - gap) // cols - gap, (size * 3 // 4) // rows - gap
    top = (size - rows * (h + gap) + gap) // 2
    for r in range(rows):
        for c in range(cols):
            t = c / (cols - 1)
            x, y = gap + c * (w + gap), top + r * (h + gap)
            color = (int(120 + 135 * t), int(60 + 90 * t), int(255 - 215 * t), 255)
            cv2.rectangle(img, (x, y), (x + w - 1, y + h - 1), color, -1)
    return img


class TrayIcon:
    """Runs in its own thread. Sets `stop` when Stop is chosen or Windows is shutting down."""

    def __init__(self, title, stop, done, log_path, log=print):
        self.title, self.stop, self.done = title, stop, done
        self.log_path, self.log = log_path, log
        self.shown = False
        self.thread = threading.Thread(target=self._run, daemon=True)
        self.thread.start()

    def _run(self):
        try:
            png = cv2.imencode(".png", draw_icon())[1].tobytes()
            self.icon = _user.CreateIconFromResourceEx(png, len(png), True, 0x30000, 0, 0, 0)
            self.explorer_restarted = _user.RegisterWindowMessageW("TaskbarCreated")
            self.proc = _WNDPROC(self._message)              # keep a reference while in use
            instance = _kernel.GetModuleHandleW(None)
            cls = _WndClass(proc=self.proc, instance=instance, name=CLASS_NAME)
            _user.RegisterClassW(C.byref(cls))
            self.hwnd = _user.CreateWindowExW(0, CLASS_NAME, self.title, 0, 0, 0, 0, 0,
                                              None, None, instance, None)       # never shown
            if not self.hwnd:
                raise C.WinError(C.get_last_error())
            self._show()
            _user.SetTimer(self.hwnd, 1, 250, None)
            msg = W.MSG()
            while _user.GetMessageW(C.byref(msg), None, 0, 0) > 0:
                _user.DispatchMessageW(C.byref(msg))
        except Exception as e:
            self.log(f"Couldn't show the icon near the clock ({e!r}); the lights still work.")

    def _data(self):
        return _IconData(size=C.sizeof(_IconData), hwnd=self.hwnd, id=1, flags=1 | 2 | 4,
                         message=CLICKED, icon=self.icon, tip=self.title)

    def _show(self):
        self.shown = bool(_shell.Shell_NotifyIconW(0, C.byref(self._data())))

    def _menu(self):
        menu = _user.CreatePopupMenu()
        _user.AppendMenuW(menu, 2, 0, self.title)            # greyed-out heading
        _user.AppendMenuW(menu, 0x800, 0, None)              # line
        _user.AppendMenuW(menu, 0, OPEN_LOG, "Open log")
        _user.AppendMenuW(menu, 0, STOP, "Stop")
        at = W.POINT()
        _user.GetCursorPos(C.byref(at))
        _user.SetForegroundWindow(self.hwnd)                 # so clicking elsewhere closes it
        _user.TrackPopupMenu(menu, 0x20, at.x, at.y, 0, self.hwnd, None)
        _user.DestroyMenu(menu)

    def _message(self, hwnd, msg, wp, lp):
        try:
            if msg == 0x113:                                 # timer
                if self.stop.is_set():
                    _user.DestroyWindow(hwnd)
                elif not self.shown:                         # taskbar wasn't ready at sign-in
                    self._show()
                return 0
            if msg == CLICKED and lp in (0x202, 0x205):      # left or right click
                self._menu()
                return 0
            if msg == 0x111:                                 # menu choice
                if wp & 0xFFFF == STOP:
                    self.log("Stopped from the icon near the clock.")
                    self.stop.set()
                elif wp & 0xFFFF == OPEN_LOG:
                    os.startfile(self.log_path)
                return 0
            if msg == 0x16 and wp:                           # shutting down or signing out
                self.stop.set()
                self.done.wait(4)
                return 0
            if msg == self.explorer_restarted:
                self._show()
                return 0
            if msg == 2:                                     # window closing
                _shell.Shell_NotifyIconW(2, C.byref(self._data()))
                _user.PostQuitMessage(0)
                return 0
        except Exception as e:
            self.log(f"icon error: {e!r}")
        return _user.DefWindowProcW(hwnd, msg, wp, lp)
