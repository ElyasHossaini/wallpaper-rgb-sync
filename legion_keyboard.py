"""
Live per-key colors for the built-in keyboard of a Lenovo Legion S7 Gen 7 laptop.

Uses only the keyboard's temporary "direct" lighting mode. The lighting profiles saved
in the keyboard are never written to, and closing hands control back to them.

The commands were worked out by the OpenRGB and Lenovo Legion Toolkit projects.
"""
import ctypes as C
import ctypes.wintypes as W
import time

import cv2
import numpy as np

VENDOR, PRODUCTS = 0x048D, {0xC977}      # only models this has really been tried on
SIZE = 960                               # every message is this long
DIRECT, KEY_COUNT, KEY_ROW, PROFILE, DIRECT_SWITCH = 0xA1, 0xC4, 0xC5, 0xCA, 0xD0

_setup = C.WinDLL("setupapi")
_hid = C.WinDLL("hid")
_k32 = C.WinDLL("kernel32")
_P = C.c_void_p
_BAD = _P(-1).value


class _Guid(C.Structure):
    _fields_ = [("a", W.DWORD), ("b", W.WORD), ("c", W.WORD), ("d", C.c_ubyte * 8)]


class _Interface(C.Structure):
    _fields_ = [("size", W.DWORD), ("guid", _Guid), ("flags", W.DWORD), ("reserved", _P)]


class _Detail(C.Structure):
    _fields_ = [("size", W.DWORD), ("path", C.c_wchar * 1024)]


_setup.SetupDiGetClassDevsW.restype = _P
_setup.SetupDiGetClassDevsW.argtypes = [_P, _P, _P, W.DWORD]
_setup.SetupDiEnumDeviceInterfaces.argtypes = [_P, _P, _P, W.DWORD, _P]
_setup.SetupDiGetDeviceInterfaceDetailW.argtypes = [_P, _P, _P, W.DWORD, _P, _P]
_setup.SetupDiDestroyDeviceInfoList.argtypes = [_P]
_k32.CreateFileW.restype = _P
_k32.CreateFileW.argtypes = [W.LPCWSTR, W.DWORD, W.DWORD, _P, W.DWORD, W.DWORD, _P]
_k32.CloseHandle.argtypes = [_P]
_hid.HidD_GetPreparsedData.argtypes = _hid.HidP_GetCaps.argtypes = [_P, _P]
_hid.HidD_FreePreparsedData.argtypes = [_P]
for _f in (_hid.HidD_SetFeature, _hid.HidD_GetFeature):
    _f.argtypes, _f.restype = [_P, _P, W.ULONG], C.c_ubyte


def _is_lighting(handle):
    """The controller shows up as several devices; only one takes lighting messages."""
    data, caps = _P(), (W.WORD * 32)()
    if not _hid.HidD_GetPreparsedData(handle, C.byref(data)):
        return False
    _hid.HidP_GetCaps(data, caps)
    _hid.HidD_FreePreparsedData(data)
    return caps[1] == 0xFF89 and caps[4] == SIZE


def _open():
    names = [f"vid_{VENDOR:04x}&pid_{p:04x}" for p in PRODUCTS]
    guid = _Guid()
    _hid.HidD_GetHidGuid(C.byref(guid))
    devices = _setup.SetupDiGetClassDevsW(C.byref(guid), None, None, 0x12)   # present HID devices
    if devices in (None, _BAD):
        return None
    try:
        i = 0
        while True:
            item = _Interface(size=C.sizeof(_Interface))
            if not _setup.SetupDiEnumDeviceInterfaces(devices, None, C.byref(guid), i, C.byref(item)):
                return None
            i += 1
            detail = _Detail(size=8 if C.sizeof(_P) == 8 else 6)
            _setup.SetupDiGetDeviceInterfaceDetailW(devices, C.byref(item), C.byref(detail),
                                                    C.sizeof(detail), None, None)
            if not any(n in detail.path.lower() for n in names):
                continue
            handle = _k32.CreateFileW(detail.path, 0xC0000000, 3, None, 3, 0, None)
            if handle in (None, _BAD):
                continue
            if _is_lighting(handle):
                return handle
            _k32.CloseHandle(handle)
    finally:
        _setup.SetupDiDestroyDeviceInfoList(devices)


class LegionKeyboard:
    """Raises OSError if the keyboard stops answering; just make a new one then."""

    def __init__(self):
        self.handle = _open()
        if not self.handle:
            raise OSError("laptop keyboard not found")
        self.profile = None
        try:
            r = self._ask(KEY_COUNT, 7)
            rows, cols = r[5], r[6]
            if not (0 < rows <= 12 and 0 < cols <= 32):
                raise OSError("unexpected keyboard layout")
            self.grid = np.zeros((rows, cols), int)            # key code at each position
            for y in range(rows):
                r = self._ask(KEY_ROW, 7, y)
                self.grid[y] = [r[7 + 3 * x] | r[8 + 3 * x] << 8 for x in range(cols)]
            self.codes = np.unique(self.grid[self.grid > 0])
            if not 0 < len(self.codes) <= (SIZE - 4) // 5:
                raise OSError("unexpected keyboard layout")
            self.start()
        except Exception:
            self.close()
            raise

    def _put(self, data):
        if not _hid.HidD_SetFeature(self.handle, (C.c_ubyte * SIZE)(*data), SIZE):
            raise OSError("laptop keyboard didn't accept a message")

    def _get(self):
        buf = (C.c_ubyte * SIZE)(7)
        if not _hid.HidD_GetFeature(self.handle, buf, SIZE):
            raise OSError("laptop keyboard didn't answer")
        return bytes(buf)

    def _ask(self, op, *args):
        self._put([7, op, 0xC0, 3, *args])
        for _ in range(12):                                    # it may repeat an older answer first
            time.sleep(0.004)
            r = self._get()
            if r[1] == op and r[4:4 + len(args)] == bytes(args):
                return r
        raise OSError("laptop keyboard gave an unexpected answer")

    def start(self):
        self.profile = self._ask(PROFILE)[4]
        self._put([7, DIRECT_SWITCH, 0xC0, 3, 1, self.profile])

    def fit(self, target):
        """Stretch a rows x columns x 3 picture over this keyboard: one color per key code."""
        rows, cols = self.grid.shape
        img = cv2.resize(target.astype(np.float32), (cols, rows), interpolation=cv2.INTER_LINEAR)
        return np.array([img[self.grid == c].mean(axis=0) for c in self.codes])

    def send(self, colors):
        """colors: one row of R, G, B (0-255) per key code."""
        data = [7, DIRECT, 0xC0, 3]
        for code, (r, g, b) in zip(self.codes.tolist(), colors.tolist()):
            data += (code & 255, code >> 8, r, g, b)
        self._put(data)

    def lost_control(self, colors):
        """True if something (Fn+Space, Vantage) took the keyboard over. colors: the last ones
        sent. Signs: another profile was picked, or it reports black though we sent bright."""
        r = np.frombuffer(self._get(), np.uint8)[4:]
        black = not r[:len(r) // 5 * 5].reshape(-1, 5)[:, 2:].any()
        return (black and colors.max() > 60) or self._ask(PROFILE)[4] != self.profile

    def close(self):
        if not self.handle:
            return
        try:
            if self.profile is not None:
                try:
                    self.profile = self._ask(PROFILE)[4]       # it may have been switched since
                except OSError:
                    pass
                self._put([7, DIRECT_SWITCH, 0xC0, 3, 2, self.profile])
        except OSError:
            pass
        _k32.CloseHandle(self.handle)
        self.handle = None
