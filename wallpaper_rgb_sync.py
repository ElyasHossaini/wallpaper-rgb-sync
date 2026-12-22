"""
Screen -> SteelSeries RGB bridge
--------------------------------
Paints the main colors of your screen onto a SteelSeries keyboard through
SteelSeries GG's local GameSense API.

* Follows whatever is on screen (apps, games, your Wallpaper Engine wallpaper).
* When the desktop is showing, desktop icons/shortcuts are ignored.
* Only the screen's MAIN colors are used (main + secondary by default); small
  details are dropped. Each color sits roughly where it is on screen.
* Colors are compared, mixed and faded in OKLab, a color space built to match
  human vision, so hues stay true and fades look even.

Main threads:   icons   -> where the visible desktop icons are
                capture -> screenshots -> target colors
                sender  -> fades toward the target and talks to GG
plus one for the built-in keyboard of a supported Legion laptop (legion_keyboard.py).

Defaults are set for an Apex Pro TKL (18 key columns, per-key lighting).
Full-size keyboard: --columns 22      Apex 3 and other zoned boards: --keyboard zoned

Requirements: Windows 10 2004+ / 11, SteelSeries GG running, Python 3,
              pip install mss windows-capture comtypes numpy opencv-python requests
Run:   python wallpaper_rgb_sync.py            (Ctrl+C or close the window to stop)
       python wallpaper_rgb_sync.py --help     (tuning options)
"""
import argparse
import ctypes
import ctypes.wintypes as W
import json
import os
import sys
import threading
import time

ctypes.windll.shcore.SetProcessDpiAwareness(2)   # work in real pixels, not scaled ones

import cv2
import numpy as np
import requests

user32 = ctypes.windll.user32
user32.WindowFromPoint.argtypes = [W.POINT]
user32.WindowFromPoint.restype = W.HWND
user32.GetAncestor.argtypes = [W.HWND, ctypes.c_uint]
user32.GetAncestor.restype = W.HWND

GAME = "WALLPAPER_RGB_SYNC"
GRID_COLS, ROWS = 22, 6                 # GameSense per-key bitmap size
SUB = 8                                 # sub-samples per key in each direction
ZONE_COUNTS = [2, 3, 4, 5, 6, 7, 8, 9, 10, 11, 12]
ZONE_NAMES = ["one", "two", "three", "four", "five", "six", "seven", "eight",
              "nine", "ten", "eleven", "twelve"]
QUICK = 0.8                             # how much of the smoothing a real change skips
DESKTOP_CLASSES = {"Progman", "WorkerW"}


# ---------------------------------------------------------------- color math
def srgb_to_lin(x):
    x = np.clip(x, 0, 1)
    return np.where(x <= 0.04045, x / 12.92, np.power((x + 0.055) / 1.055, 2.4))


def lin_to_srgb(x):
    x = np.clip(x, 0, 1)
    return np.where(x <= 0.0031308, x * 12.92, 1.055 * np.power(x, 1 / 2.4) - 0.055)


SRGB_TO_LIN = srgb_to_lin(np.arange(256) / 255.0).astype(np.float32)

_M1 = np.array([[0.4122214708, 0.5363325363, 0.0514459929],
                [0.2119034982, 0.6806995451, 0.1073969566],
                [0.0883024619, 0.2817188376, 0.6299787005]])
_M2 = np.array([[0.2104542553, 0.7936177850, -0.0040720468],
                [1.9779984951, -2.4285922050, 0.4505937099],
                [0.0259040371, 0.7827717662, -0.8086757660]])
_M1I, _M2I = np.linalg.inv(_M1), np.linalg.inv(_M2)


def lin_to_oklab(rgb):
    return np.cbrt(np.maximum(rgb, 0) @ _M1.T) @ _M2.T


def oklab_to_lin(lab):
    return (lab @ _M2I.T) ** 3 @ _M1I.T


def boost_chroma(rgb, amount):
    """Strengthen linear-RGB colors at constant perceived hue, limited to what LEDs can show."""
    lab = lin_to_oklab(rgb)
    lo, hi = np.zeros(lab.shape[:-1] + (1,)), np.full(lab.shape[:-1] + (1,), float(amount))
    out = lab.copy()
    out[..., 1:] = lab[..., 1:] * hi
    if (oklab_to_lin(out) < -1e-4).any():
        for _ in range(10):                                        # strongest boost that fits
            mid = (lo + hi) / 2
            out[..., 1:] = lab[..., 1:] * mid
            fits = (oklab_to_lin(out) >= -1e-4).all(-1, keepdims=True)
            lo, hi = np.where(fits, mid, lo), np.where(fits, hi, mid)
        full = lab.copy()
        full[..., 1:] = lab[..., 1:] * amount
        ok = (oklab_to_lin(full) >= -1e-4).all(-1, keepdims=True)
        out[..., 1:] = lab[..., 1:] * np.where(ok, amount, lo)
    return np.maximum(oklab_to_lin(out), 0)


def keep_reds_red(rgb):
    """LEDs make reds with a hint of blue look pink, so lean those toward pure red.
    True pinks and purples (hue below 0 degrees in OKLab) are left alone."""
    lab = lin_to_oklab(rgb)
    hue = np.degrees(np.arctan2(lab[..., 2], lab[..., 1]))
    red, span = 29.2, 29.2
    x = np.clip((red - hue) / span, 0, 1)
    turn = np.radians(np.where((hue > 0) & (hue < red), span * (x - x ** 3), 0))
    a, b = lab[..., 1].copy(), lab[..., 2].copy()
    lab[..., 1] = a * np.cos(turn) - b * np.sin(turn)
    lab[..., 2] = a * np.sin(turn) + b * np.cos(turn)
    return np.maximum(oklab_to_lin(lab), 0)


def smoothstep(x, a, b):
    t = np.clip((x - a) / (b - a), 0, 1)
    return t * t * (3 - 2 * t)


LOG_PATH = os.path.join(os.path.dirname(os.path.abspath(__file__)), "wallpaper_rgb_sync.log")


def log(msg):
    """Print and keep a small log file next to the script (for troubleshooting)."""
    line = time.strftime("%Y-%m-%d %H:%M:%S ") + msg
    print(line, flush=True)
    try:
        if os.path.exists(LOG_PATH) and os.path.getsize(LOG_PATH) > 512_000:
            os.replace(LOG_PATH, LOG_PATH + ".old")
        with open(LOG_PATH, "a", encoding="utf-8") as f:
            f.write(line + "\n")
    except OSError:
        pass


# ---------------------------------------------------------------- SteelSeries GG
def gg_address():
    path = os.path.join(os.environ.get("PROGRAMDATA", r"C:\ProgramData"),
                        "SteelSeries", "SteelSeries Engine 3", "coreProps.json")
    with open(path, encoding="utf-8") as f:
        return "http://" + json.load(f)["address"]


class GameSense:
    def __init__(self, keyboard="perkey"):
        self.keyboard = keyboard
        self.base = None
        self.s = requests.Session()              # used by one thread at a time
        self.events = []
        self.value = 0
        self.sent = 0

    def post(self, endpoint, payload, timeout=3):
        try:
            return self.s.post(f"{self.base}/{endpoint}", json=payload,
                               timeout=timeout).status_code == 200
        except requests.RequestException:
            return False

    def moved(self):
        """True if GG restarted and now listens on a different address."""
        try:
            return gg_address() != self.base
        except (OSError, KeyError, ValueError):
            return False

    def connect(self):
        """(Re)register with GG. GG picks a new address each start, so look it up every time."""
        try:
            self.base = gg_address()
        except (OSError, KeyError, ValueError):
            return False
        if not self.post("game_metadata", {
                "game": GAME, "game_display_name": "Wallpaper RGB Sync",
                "developer": "local script", "deinitialize_timer_length_ms": 5000}):
            return False
        binds = {}
        if self.keyboard in ("both", "perkey"):
            binds["BITMAP"] = [{"device-type": "rgb-per-key-zones", "mode": "bitmap"}]
        if self.keyboard in ("both", "zoned"):
            for n in ZONE_COUNTS:
                binds[f"ZONES_{n}"] = [{"device-type": f"rgb-{n}-zone", "zone": ZONE_NAMES[i],
                                        "mode": "context-color", "context-frame-key": f"z{i}"}
                                       for i in range(n)]
        self.events = [ev for ev, h in binds.items() if self.post("bind_game_event", {
            "game": GAME, "event": ev, "value_optional": True, "handlers": h}, timeout=15)]
        return bool(self.events)

    def send(self, keys):
        """keys: ROWS x columns x 3, integers 0-255."""
        self.value = self.value % 100 + 1        # value must change for GG to repaint
        cols, payload = keys.shape[1], []
        for ev in self.events:
            if ev == "BITMAP":                   # columns this keyboard lacks repeat the edge
                full = np.pad(keys, ((0, 0), (0, GRID_COLS - cols), (0, 0)), mode="edge")
                frame = {"bitmap": full.reshape(-1, 3).tolist()}
            else:
                n = int(ev.split("_")[1])
                frame = {}
                for i in range(n):
                    a = i * cols // n
                    b = max((i + 1) * cols // n, a + 1)
                    r, g, bl = keys[:, a:b].reshape(-1, 3).mean(axis=0).round().astype(int).tolist()
                    frame[f"z{i}"] = {"red": r, "green": g, "blue": bl}
            payload.append({"event": ev, "data": {"value": self.value, "frame": frame}})
        ok = self.post("multiple_game_events", {"game": GAME, "events": payload})
        self.sent += ok
        return ok


# ---------------------------------------------------------------- desktop geometry
def monitors():
    """Monitor rectangles in physical pixels, primary first."""
    out = []
    PROC = ctypes.WINFUNCTYPE(W.BOOL, W.HMONITOR, W.HDC, ctypes.POINTER(W.RECT), W.LPARAM)

    def cb(_h, _dc, r, _):
        r = r.contents
        out.append((r.left, r.top, r.right, r.bottom))
        return True
    user32.EnumDisplayMonitors(None, None, PROC(cb), 0)
    out.sort(key=lambda m: (m[0] != 0 or m[1] != 0, m[0], m[1]))
    return out


def pick_monitor(n):
    mons = monitors()
    return mons[min(max(n, 1), len(mons)) - 1]


def window_rect(hwnd):
    r = W.RECT()
    user32.GetWindowRect(hwnd, ctypes.byref(r))
    return r.left, r.top, r.right, r.bottom


def progman():
    return user32.FindWindowW("Progman", None)


def is_desktop_at(x, y):
    """True if the desktop (not an app window) is what's visible at screen point x,y."""
    h = user32.WindowFromPoint(W.POINT(int(x), int(y)))
    if not h:
        return False
    root = user32.GetAncestor(h, 2)          # GA_ROOT
    buf = ctypes.create_unicode_buffer(64)
    user32.GetClassNameW(root or h, buf, 64)
    return buf.value in DESKTOP_CLASSES


# ---------------------------------------------------------------- capture sources
class ScreenCapture:
    """Everything on screen (like before)."""

    def __init__(self, monitor):
        import mss
        self.sct = getattr(mss, "MSS", mss.mss)()
        self.monitor = monitor
        self.alive = True
        self.n = 0

    def start(self):
        pass

    def latest(self):
        l, t, r, b = pick_monitor(self.monitor)
        shot = self.sct.grab({"left": l, "top": t, "width": r - l, "height": b - t})
        self.n += 1
        return np.asarray(shot)[:, :, :3], self.n, (l, t)

    def stop(self):
        pass


class WallpaperCapture:
    """Only the desktop window (wallpaper + icons), never other apps."""

    def __init__(self, monitor):
        self.monitor = monitor
        self.lock = threading.Lock()
        self.frame, self.frame_id = None, 0
        self.alive = False
        self.control = None

    def start(self):
        from windows_capture import WindowsCapture
        hwnd = progman()
        if not hwnd:
            raise RuntimeError("desktop window not found")
        cap = WindowsCapture(cursor_capture=False, draw_border=False, window_hwnd=hwnd)

        @cap.event
        def on_frame_arrived(frame, _ctl):
            buf = frame.frame_buffer
            with self.lock:
                self.frame = buf[:, :, :3].copy()
                self.frame_id += 1

        @cap.event
        def on_closed():
            self.alive = False

        self.control = cap.start_free_threaded()
        self.alive = True

    def latest(self):
        with self.lock:
            frame, fid = self.frame, self.frame_id
        if frame is None:
            return None, fid, (0, 0)
        mon = pick_monitor(self.monitor)
        dl, dt, _, _ = window_rect(progman())
        x0, y0 = max(mon[0] - dl, 0), max(mon[1] - dt, 0)
        x1, y1 = min(mon[2] - dl, frame.shape[1]), min(mon[3] - dt, frame.shape[0])
        img = frame[y0:y1, x0:x1]
        if img.size == 0:
            return frame, fid, (dl, dt)
        return img, fid, (x0 + dl, y0 + dt)

    def stop(self):
        try:
            if self.control:
                self.control.stop()
        except Exception:
            pass


class DesktopIcons:
    """Tracks which desktop icons are actually showing (via UI Automation)."""

    def __init__(self, check_cover, refresh=2.0):
        self.rects = []                          # every icon
        self.visible = []                        # only the ones not covered by an app
        self.check_cover = check_cover
        self.refresh = refresh
        self.running = True
        threading.Thread(target=self._loop, daemon=True).start()

    def _loop(self):
        try:
            import comtypes
            import comtypes.client
            comtypes.CoInitialize()
            comtypes.client.GetModule("UIAutomationCore.dll")
            from comtypes.gen import UIAutomationClient as UIA
            uia = comtypes.client.CreateObject(UIA.CUIAutomation, interface=UIA.IUIAutomation)
            cond = uia.CreatePropertyCondition(UIA.UIA_ControlTypePropertyId,
                                               UIA.UIA_ListItemControlTypeId)
        except Exception as e:
            log(f"can't read desktop icons ({e!r}); they'll be included in the colors.")
            return
        next_scan = 0.0
        while self.running:
            try:
                if time.perf_counter() < next_scan:
                    self.visible = self._visible_rects()     # cheap check, several times a second
                    time.sleep(0.2)
                    continue
                next_scan = time.perf_counter() + self.refresh
                dv = user32.FindWindowExW(progman(), None, "SHELLDLL_DefView", None)
                if not dv:   # older Windows: icons live under a WorkerW
                    h = None
                    while True:
                        h = user32.FindWindowExW(None, h, "WorkerW", None)
                        if not h:
                            break
                        dv = user32.FindWindowExW(h, None, "SHELLDLL_DefView", None)
                        if dv:
                            break
                lv = user32.FindWindowExW(dv, None, "SysListView32", None) if dv else None
                rects = []
                if lv and user32.IsWindowVisible(lv):          # icons hidden -> nothing to mask
                    items = uia.ElementFromHandle(lv).FindAll(2, cond)   # 2 = TreeScope_Children
                    for i in range(items.Length):
                        r = items.GetElement(i).CurrentBoundingRectangle
                        if r.right > r.left and r.bottom > r.top:
                            rects.append((r.left, r.top, r.right, r.bottom))
                self.rects = rects
            except Exception:
                time.sleep(0.5)

    def _visible_rects(self):
        if not self.check_cover:
            return list(self.rects)
        out = []
        for l, t, r, b in self.rects:
            pts = ((l + r) // 2, (t + b) // 2), (l + 4, t + 4), (r - 4, b - 4)
            if any(is_desktop_at(x, y) for x, y in pts):
                out.append((l, t, r, b))
        return out


# ---------------------------------------------------------------- color processing
class ColorEngine:
    """Screenshot -> target color for every key (linear RGB, 0..1)."""

    def __init__(self, a):
        self.a = a
        self.cols = a.columns
        self.gain = 1.0
        self.centers = None
        self.avg = None                          # briefly averaged screen (hides sparkles)
        self.pal = None                          # current main colors, OKLab
        self.last_t = None
        self.dt = 0.06
        self.cut = False

    def _alpha(self, tau):
        """How far to move toward the new value this frame, for a time constant of tau seconds."""
        return 1.0 if tau <= 0 else 1.0 - float(np.exp(-self.dt / tau))

    # -- step 1: shrink the picture in linear light, icons left out
    def sample(self, img, icon_rects=()):
        """img: HxWx3 BGR uint8. icon_rects: (l, t, r, b) in image pixels."""
        now = time.perf_counter()
        self.dt = 0.06 if self.last_t is None else min(max(now - self.last_t, 0.001), 0.5)
        self.last_t = now
        h, w = img.shape[:2]
        gw, gh = self.cols * SUB, ROWS * SUB
        mid = cv2.resize(img, (gw * 4, gh * 4), interpolation=cv2.INTER_AREA)
        small = cv2.resize(cv2.LUT(mid, SRGB_TO_LIN), (gw, gh),
                           interpolation=cv2.INTER_AREA)[:, :, ::-1]
        valid = np.ones((gh, gw), np.float32)
        pad = 6
        for l, t, r, b in icon_rects:            # any cell touching an icon is ignored
            x0, x1 = int((l - pad) * gw // w), int(-(-(r + pad) * gw // w))
            y0, y1 = int((t - pad) * gh // h), int(-(-(b + pad) * gh // h))
            valid[max(y0, 0):max(y1, 0), max(x0, 0):max(x1, 0)] = 0

        # Averaging hides sparkles and particles; a real scene change skips the wait.
        self.cut = False
        if self.avg is None or self.avg.shape != small.shape:
            self.avg, self.cut = small.astype(np.float64), True
        else:
            diff = np.abs(lin_to_srgb(small[::2, ::2]) - lin_to_srgb(self.avg[::2, ::2])).max(-1)
            self.cut = float(np.average(diff, weights=valid[::2, ::2] + 1e-6)) > 0.18
            # Sparkles cancel out over a large area, a real change doesn't: speed up for those.
            gap = cv2.resize(((small - self.avg) * valid[:, :, None]).astype(np.float32), (4, 2),
                             interpolation=cv2.INTER_AREA)
            base = cv2.resize(self.avg.astype(np.float32), (4, 2), interpolation=cv2.INTER_AREA)
            moved = float(np.abs(lin_to_srgb(base + gap) - lin_to_srgb(base)).max(-1).mean())
            tau = self.a.settle * (1 - QUICK * float(smoothstep(moved, 0.02, 0.07)))
            self.avg += (small - self.avg) * (1.0 if self.cut else self._alpha(tau))
        return self.avg, valid

    def key_means(self, px, valid):
        wk = valid[:, :, None]
        num = (px * wk).reshape(ROWS, SUB, self.cols, SUB, 3).sum(axis=(1, 3))
        den = wk.reshape(ROWS, SUB, self.cols, SUB, 1).sum(axis=(1, 3))
        keys = num / np.maximum(den, 1e-6)
        self._fill_holes(keys, den[:, :, 0] > SUB * SUB * 0.08)
        return keys

    @staticmethod
    def _fill_holes(keys, ok):
        """Keys fully covered by icons borrow the color of their neighbours."""
        if ok.all() or not ok.any():
            return
        for _ in range(keys.shape[1]):
            missing = np.argwhere(~ok)
            if len(missing) == 0:
                break
            new_ok = ok.copy()
            for r, c in missing:
                nb = [(r + dr, c + dc) for dr, dc in ((-1, 0), (1, 0), (0, -1), (0, 1))
                      if 0 <= r + dr < ROWS and 0 <= c + dc < keys.shape[1] and ok[r + dr, c + dc]]
                if nb:
                    keys[r, c] = np.mean([keys[p] for p in nb], axis=0)
                    new_ok[r, c] = True
            ok[:] = new_ok

    # -- step 2: find the screen's main colors
    def palette(self, lin, valid):
        a = self.a
        keep = valid.reshape(-1) > 0.5
        px = lin.reshape(-1, 3)
        px = lin_to_oklab(px[keep] if keep.sum() > 50 else px)[::2]
        chroma = np.hypot(px[:, 1], px[:, 2])
        weight = 0.25 + 3.0 * chroma + 0.3 * px[:, 0]              # favor vivid over grey/black
        scale = np.array([0.6, 1.6, 1.6])                          # hue matters more than lightness
        q = px * scale

        k = a.colors + 4                                           # extras soak up small stuff
        if self.centers is None or self.cut:                       # spread-out, repeatable start
            c = [q[int(np.argmax(weight))]]
            d = ((q - c[0]) ** 2).sum(-1)
            for _ in range(k - 1):
                c.append(q[int(np.argmax(d * weight))])
                d = np.minimum(d, ((q - c[-1]) ** 2).sum(-1))
            c, rounds = np.array(c), 10
        else:
            c, rounds = self.centers.copy(), 3
        qq = (q ** 2).sum(-1)[:, None]
        for _ in range(rounds):
            lab = (qq - 2 * q @ c.T + (c ** 2).sum(-1)).argmin(1)
            tot = np.bincount(lab, weights=weight, minlength=k)
            for ch in range(3):
                s = np.bincount(lab, weights=weight * q[:, ch], minlength=k)
                c[:, ch] = np.where(tot > 0, s / np.maximum(tot, 1e-9), c[:, ch])
        self.centers = c
        cen, share = c / scale, tot / tot.sum()

        # Shades of one color count as one color, so "secondary" is genuinely different.
        def differ(x, y):
            return np.sqrt((0.35 * (x[0] - y[0])) ** 2 + ((x[1:] - y[1:]) ** 2).sum())

        # Colors already on the keyboard get a head start, so near-ties don't flip-flop.
        known = np.array([self.pal is not None and not self.cut and
                          min(differ(x, p) for p in self.pal) < 0.06 for x in cen])
        groups = []                                                # [total share, color, known]
        for j in np.argsort(-share * np.where(known, 1.35, 1.0)):
            near = min(groups, key=lambda g: differ(cen[j], g[1]), default=None)
            if near is not None and differ(cen[j], near[1]) < a.min_difference:
                near[0] += share[j]
            elif share[j] > 0:
                groups.append([share[j], cen[j], known[j]])
        groups.sort(key=lambda g: -g[0] * (1.35 if g[2] else 1.0))
        groups = [g for i, g in enumerate(groups[:a.colors])
                  if i == 0 or g[0] >= a.min_share * (0.65 if g[2] else 1.0)]
        pal = np.array([g[1] for g in groups])

        # Let each main color drift to its new value rather than jump.
        if self.pal is not None and not self.cut:
            for i in range(len(pal)):
                d = [differ(pal[i], p) for p in self.pal]
                j = int(np.argmin(d))
                if d[j] < 0.12:
                    tau = a.palette_settle * (1 - QUICK * float(smoothstep(d[j], 0.01, 0.05)))
                    pal[i] = self.pal[j] + (pal[i] - self.pal[j]) * self._alpha(tau)
        self.pal = pal
        return pal, np.array([g[0] for g in groups])

    # -- step 3: paint the keys with only those colors, each in its place
    def paint(self, keys_lin, pal):
        keys = lin_to_oklab(keys_lin)
        diff = (keys[:, :, None, :] - pal[None, None]) * np.array([0.35, 1.6, 1.6])
        d = (diff ** 2).sum(-1)
        wts = np.exp(-(d - d.min(-1, keepdims=True)) / (2 * 0.05 ** 2))
        wts /= wts.sum(-1, keepdims=True)
        # A little of the picture's own light and shade, softened, keeps it from looking flat.
        shade = np.clip(keys[..., 0] / np.maximum(wts @ pal[:, 0], 0.05), 0.4, 1.15)
        shade = 1 + (shade - 1) * self.a.depth
        if self.a.blend > 0:
            blur = lambda x: cv2.GaussianBlur(x, (0, 0), self.a.blend, borderType=cv2.BORDER_REPLICATE)
            wts, shade = np.atleast_3d(blur(wts)), blur(shade)
        # Boost the main colors first and mix them after, so the transition between two
        # colors stays soft instead of turning into a vivid third color.
        tint, v = self.split(np.maximum(oklab_to_lin(pal), 0))
        mixed = oklab_to_lin(wts @ lin_to_oklab(tint))
        return self.light(np.clip(mixed, 0, 1), (wts @ v) * shade[..., None])

    # -- step 4: LED color and brightness
    def split(self, lin):
        """Color at full power (brightest channel = 1), and brightness as the eye sees it."""
        peak = lin.max(axis=-1, keepdims=True)
        tint = np.where(peak > 1e-5, lin / np.maximum(peak, 1e-5), 1.0)
        tint = boost_chroma(keep_reds_red(tint), self.a.saturation)
        return tint / np.maximum(tint.max(axis=-1, keepdims=True), 1e-5), lin_to_srgb(peak)

    def light(self, tint, v):
        a = self.a
        toe = smoothstep(v, a.black_level * 0.4, a.black_level * 4)       # near-black fades to off
        if a.auto_bright:                                          # lift dark screens
            target = min(a.max_gain, max(1.0, 0.95 / max(float(np.percentile(v, 90)), 1e-3)))
            self.gain += (target - self.gain) * (1.0 if self.cut else self._alpha(0.8))
        v = np.power(np.clip(v * self.gain, 0, 1), 1.0 / a.brightness) * toe
        return np.clip(v * tint * np.array(a.white_balance), 0, 1)

    def target(self, img, icon_rects=()):
        lin, valid = self.sample(img, icon_rects)
        keys = self.key_means(lin, valid)
        if self.a.style == "mosaic":
            return self.light(*self.split(keys))
        pal, _ = self.palette(lin, valid)
        return self.paint(keys, pal)


class Fader:
    """Glides the keys toward the target: eases in and out, never overshoots."""

    def __init__(self, seconds):
        self.rate = 4.0 / seconds if seconds > 0 else None         # ~90% there after `seconds`
        self.pos = self.vel = None

    def step(self, target, dt):
        goal = lin_to_oklab(target)
        if self.pos is None:
            self.pos, self.vel = np.zeros_like(goal), np.zeros_like(goal)     # fade in from dark
        if self.rate is None:
            self.pos = goal
        else:                                                      # critically damped spring
            off = self.pos - goal
            tmp = (self.vel + self.rate * off) * dt
            decay = np.exp(-self.rate * dt)
            self.pos = goal + (off + tmp) * decay
            self.vel = (self.vel - self.rate * tmp) * decay
        return np.clip(oklab_to_lin(self.pos), 0, 1)


# ---------------------------------------------------------------- threads
class Shared:
    def __init__(self):
        self.stop = threading.Event()
        self.target = None


def capture_loop(a, shared):
    icons = None if a.include_icons else DesktopIcons(check_cover=a.source == "screen")
    engine, cap, errors, last_id = ColorEngine(a), None, 0, -1
    while not shared.stop.is_set():
        t0 = time.perf_counter()
        try:
            if cap is None or not cap.alive:
                cap = (ScreenCapture if a.source == "screen" else WallpaperCapture)(a.monitor)
                cap.start()
                last_id = -1
            img, fid, (ox, oy) = cap.latest()
            if img is not None and img.size and fid != last_id:
                last_id = fid
                rects = [(l - ox, t - oy, r - ox, b - oy)
                         for l, t, r, b in (icons.visible if icons else ())]
                out = engine.target(np.ascontiguousarray(img), rects)
                if np.isfinite(out).all():
                    shared.target = out[:, ::-1] if a.mirror else out
            if errors >= 10:
                log("Screen capture is working again.")
            errors = 0
        except Exception as e:           # lock screen, resolution change...: keep the last colors
            errors += 1
            if errors == 10:
                log(f"Can't read the screen right now ({e!r}); will keep trying.")
            if errors % 5 == 0:
                engine, cap = ColorEngine(a), None                 # start fresh
            shared.stop.wait(0.5 if errors > 5 else 0.05)
        shared.stop.wait(max(1.0 / a.fps - (time.perf_counter() - t0), 0.001))
    if icons:
        icons.running = False
    if cap:
        cap.stop()


def sender_loop(a, shared, gs):
    fader = Fader(a.fade)
    last_keys, last_sent, last_step, fails = None, 0.0, time.perf_counter(), 0
    while not shared.stop.is_set():
        try:
            now = time.perf_counter()
            dt, last_step = min(now - last_step, 0.25), now
            cost = 0.0
            if shared.target is not None:
                keys = np.rint(fader.step(shared.target, dt) * 255).astype(int)
                # Only send visible changes, plus a heartbeat so GG keeps our lighting.
                if last_keys is None or (keys != last_keys).any() or now - last_sent > 1.0:
                    if gs.send(keys):
                        if fails >= 3:
                            log("SteelSeries GG is responding again.")
                        last_keys, last_sent, fails = keys, now, 0
                    else:                                          # one slow reply is normal
                        fails += 1
                        if gs.moved() and gs.connect():
                            log("SteelSeries GG restarted; reconnected.")
                            last_keys, fails = None, 0
                        if fails == 3:
                            log("SteelSeries GG isn't responding; will keep retrying...")
                        if fails >= 3:
                            shared.stop.wait(min(2 * (fails - 2), 10))
                            gs.connect()
                            last_keys = None
                    cost = time.perf_counter() - now
            # Always leave GG some rest between updates: if it slows down, so do we.
            shared.stop.wait(max(1.0 / a.max_updates - cost, cost / 2, 0.001))
        except Exception as e:                                     # never let the sender die
            log(f"sender error: {e!r}")
            shared.stop.wait(1)


def laptop_loop(a, shared):
    """Same colors and fade on a supported laptop's own keyboard. Separate from the
    SteelSeries sender, so trouble with one keyboard never holds up the other."""
    try:
        from legion_keyboard import LegionKeyboard
        kb = LegionKeyboard()
    except Exception as e:
        if a.laptop == "only":
            log(f"Can't use the laptop keyboard: {e}")
            shared.stop.set()
        return                                                     # most PCs don't have one
    log("Laptop keyboard found; lighting it too.")
    fader, last, last_sent, last_check = Fader(a.fade), None, 0.0, 0.0
    last_step, down = time.perf_counter(), False
    while not shared.stop.is_set():
        now = time.perf_counter()
        try:
            if kb is None:                                         # e.g. after sleep
                kb, last = LegionKeyboard(), None
            if now - last_step > 5:                                # the PC was asleep
                kb.start()
                last = None
            dt, last_step = min(now - last_step, 0.25), now
            if shared.target is not None:
                colors = np.rint(kb.fit(fader.step(shared.target, dt)) * 255).astype(int)
                if last is None or (colors != last).any() or now - last_sent > 1.0:
                    if last is not None and now - last_check > 2:
                        last_check = now
                        if kb.lost_control(last):
                            kb.start()
                    kb.send(colors)
                    last, last_sent = colors, now
                if down:
                    log("Laptop keyboard is working again.")
                    down = False
            shared.stop.wait(max(1.0 / a.max_updates - (time.perf_counter() - now), 0.005))
        except Exception as e:
            if not down:
                log(f"Laptop keyboard stopped answering ({e}); will keep trying.")
                down = True
            if kb:
                kb.close()
                kb = None
            shared.stop.wait(3)
    if kb:
        kb.close()                                                 # back to its saved lighting


# ---------------------------------------------------------------- start / stop
kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
kernel32.CreateMutexW.restype = kernel32.CreateEventW.restype = W.HANDLE
kernel32.WaitForSingleObject.argtypes = [W.HANDLE, W.DWORD]
kernel32.SetEvent.argtypes = kernel32.ResetEvent.argtypes = [W.HANDLE]


def become_only_copy(stop):
    """Two copies would fight over the keys, so a new one asks the old one to quit."""
    mutex = kernel32.CreateMutexW(None, False, "WallpaperRgbSync.Running")
    quit_event = kernel32.CreateEventW(None, True, False, "WallpaperRgbSync.Quit")
    if kernel32.WaitForSingleObject(mutex, 0) not in (0, 0x80):
        print("Another copy is running; replacing it...")
        kernel32.SetEvent(quit_event)
        if kernel32.WaitForSingleObject(mutex, 8000) not in (0, 0x80):
            sys.exit("The other copy didn't close. Close its window and try again.")
    kernel32.ResetEvent(quit_event)

    def watch():
        while not stop.is_set():
            if kernel32.WaitForSingleObject(quit_event, 500) == 0:
                log("Replaced by a newer copy.")
                stop.set()
    threading.Thread(target=watch, daemon=True).start()
    return mutex


@ctypes.WINFUNCTYPE(W.BOOL, W.DWORD)
def _console_event(kind):
    """Ctrl+C, Ctrl+Break, closing the window, logging off. Windows ends us once this returns."""
    _console_event.stop.set()
    if kind >= 2:
        _console_event.done.wait(4)
    return True


def parse_args(argv=None):
    ap = argparse.ArgumentParser(description="Mirror your screen's main colors onto a SteelSeries keyboard.")
    add = ap.add_argument
    add("--source", choices=["screen", "wallpaper"], default="screen",
        help="screen = follow whatever is showing (default); wallpaper = wallpaper only")
    add("--style", choices=["palette", "mosaic"], default="palette",
        help="palette = only the main colors (default); mosaic = per-key picture")
    add("--colors", type=int, default=2,
        help="how many main colors to use (default 2: main + secondary)")
    add("--min-share", type=float, default=0.12,
        help="a color must cover this much of the screen to count (default 0.12)")
    add("--min-difference", type=float, default=0.09,
        help="how different the secondary color must be from the main (default 0.09)")
    add("--blend", type=float, default=1.1,
        help="how softly colors blend across keys; 0 = sharp (default 1.1)")
    add("--depth", type=float, default=0.35,
        help="how much of the screen's light and shade to keep; 0 = flat (default 0.35)")
    add("--saturation", type=float, default=1.25,
        help="color strength; 1 = true to the screen (default 1.25)")
    add("--brightness", type=float, default=1.2,
        help="lifts darker parts; 1 = as-is, 2 = much brighter (default 1.2)")
    add("--no-auto-bright", dest="auto_bright", action="store_false",
        help="don't lift dark screens")
    add("--max-gain", type=float, default=2.0,
        help="most a dark screen may be lifted (default 2)")
    add("--black-level", type=float, default=0.04,
        help="how dark the screen must be for keys to fade to off (default 0.04)")
    add("--white-balance", type=float, nargs=3, default=[1.0, 1.0, 1.0], metavar=("R", "G", "B"),
        help="LED color correction, e.g. 1 0.85 0.8 if whites look blue/green")
    add("--fade", "--smooth", dest="fade", type=float, default=0.5,
        help="seconds to fade to a new color; 0 = instant (default 0.5)")
    add("--settle", type=float, default=0.4,
        help="seconds of screen averaged together, hides quick flicker (default 0.4)")
    add("--palette-settle", type=float, default=0.4,
        help="seconds for a main color to drift to a new shade (default 0.4)")
    add("--fps", type=float, default=15, help="screenshots per second (default 15)")
    add("--max-updates", type=float, default=25,
        help="most keyboard updates per second; slows down by itself if GG does (default 25)")
    add("--keyboard", choices=["perkey", "zoned", "both"], default="perkey",
        help="perkey = Apex Pro/7/5 style (default), zoned = Apex 3 style")
    add("--laptop", choices=["auto", "off", "only"], default="auto",
        help="built-in keyboard of a supported Legion laptop: auto = light it too if there is "
             "one (default), off = leave it alone, only = just the laptop, no SteelSeries")
    add("--columns", type=int, default=18,
        help="key columns: 18 = TKL (default), 22 = full size with numpad")
    add("--monitor", type=int, default=1, help="monitor number (1 = primary)")
    add("--include-icons", action="store_true", help="don't remove desktop icons from the colors")
    add("--mirror", action="store_true", help="flip left/right")
    a = ap.parse_args(argv)
    a.colors = max(1, min(a.colors, 6))
    a.columns = max(6, min(a.columns, GRID_COLS))
    a.fps, a.max_updates = max(a.fps, 1), max(a.max_updates, 1)
    a.brightness = max(a.brightness, 0.1)
    a.black_level = max(a.black_level, 1e-4)
    return a


def main():
    a = parse_args()
    shared, done = Shared(), threading.Event()
    _console_event.stop, _console_event.done = shared.stop, done
    kernel32.SetConsoleCtrlHandler(_console_event, True)
    mutex = become_only_copy(shared.stop)

    started = time.perf_counter()
    capture = threading.Thread(target=capture_loop, args=(a, shared), daemon=True)
    laptop = threading.Thread(target=laptop_loop, args=(a, shared), daemon=True)
    capture.start()
    if a.laptop != "off":                        # doesn't need GG, so it needn't wait for it
        laptop.start()

    gs, sender = None, None
    if a.laptop != "only":
        print("Connecting to SteelSeries GG...", flush=True)
        gs, waiting = GameSense(a.keyboard), False
        while not shared.stop.is_set() and not gs.connect():
            if not waiting:
                log("Can't reach SteelSeries GG yet. Start GG if it's closed; will keep trying.")
                waiting = True
            shared.stop.wait(3)
        if not shared.stop.is_set():
            sender = threading.Thread(target=sender_loop, args=(a, shared, gs), daemon=True)
            sender.start()
    if not shared.stop.is_set():
        log(f"Started: {a.source}, {a.style}, {a.colors} colors.")
        print("Ctrl+C or close this window to stop.", flush=True)
    while not shared.stop.wait(0.5):
        pass

    if laptop.ident:
        laptop.join(1)                           # finish the last update, then hand back
    rate = ""
    if sender:
        sender.join(2.5)
        gs.post("stop_game", {"game": GAME}, timeout=2)
        rate = f" ({gs.sent / max(time.perf_counter() - started, 1e-3):.0f} keyboard updates/s)"
    log(f"Stopped after {time.perf_counter() - started:.0f}s{rate}. "
        "Keyboard returned to its normal lighting.")
    kernel32.ReleaseMutex(W.HANDLE(mutex))
    done.set()
    os._exit(0)                                  # don't wait on Windows capture threads


if __name__ == "__main__":
    main()
