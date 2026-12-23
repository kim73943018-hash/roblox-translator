"""게임 창 찾기, 화면 받기, 글자 추적, 번역 칸 만들기."""
import ctypes, itertools, os, re, threading, time
from ctypes import wintypes
import cv2
import numpy as np
import win32gui, win32process, win32api
from ocr import OCR, Line
from translate import worth, clean

ids = itertools.count(1)
# 속도: (글자 찾는 간격 초, 찾는 크기, 화면 받는 간격 ms)
SPEED = {'빠름': (0.07, (1600, 896), 15), '보통': (0.15, (1600, 896), 15), '가벼움': (0.45, (1280, 736), 40)}


def exe_of(hwnd):
    try:
        pid = win32process.GetWindowThreadProcessId(hwnd)[1]
        h = win32api.OpenProcess(0x1000, False, pid)
        try:
            return os.path.basename(win32process.GetModuleFileNameEx(h, 0)).lower()
        finally:
            win32api.CloseHandle(h)
    except Exception:
        return ''


def find_game(title=None):
    out = []
    def cb(h, _):
        if win32gui.IsWindowVisible(h) and win32gui.GetWindowText(h):
            t = win32gui.GetWindowText(h)
            if (title and t == title) or (not title and t == 'Roblox' and exe_of(h) == 'robloxplayerbeta.exe'):
                out.append(h)
    win32gui.EnumWindows(cb, None)
    return out[0] if out else None


def client_rect(h):
    x, y = win32gui.ClientToScreen(h, (0, 0))
    _, _, w, hh = win32gui.GetClientRect(h)
    return x, y, w, hh


def frame_origin(h):
    r = wintypes.RECT()
    ctypes.windll.dwmapi.DwmGetWindowAttribute(wintypes.HWND(h), 9, ctypes.byref(r), ctypes.sizeof(r))
    return r.left, r.top


class Capture:
    """그 창만 찍는다. 위에 덮은 번역이나 다른 창은 찍히지 않는다."""
    def __init__(self, hwnd, gap=15):
        from windows_capture import WindowsCapture
        self.hwnd, self.frame, self.at, self.n, self.closed, self.idle = hwnd, None, 0.0, 0, False, False
        self.new = threading.Event()
        for extra in ({'draw_border': False, 'minimum_update_interval': gap}, {'draw_border': False}, {}):
            try:
                cap = WindowsCapture(cursor_capture=False, window_hwnd=hwnd, **extra)
                self._bind(cap, gap / 1000 * 0.8)
                self.ctl = cap.start_free_threaded()
                time.sleep(0.4)
                if not self.ctl.is_finished():
                    return
            except Exception:
                pass
        raise RuntimeError('capture')

    def _bind(self, cap, gap):
        @cap.event
        def on_frame_arrived(f, ctl):
            now = time.perf_counter()
            if self.idle or now - self.at < gap:
                return
            self.frame = cv2.cvtColor(f.frame_buffer, cv2.COLOR_BGRA2BGR)
            self.at = now
            self.n += 1
            self.new.set()
        @cap.event
        def on_closed():
            self.closed = True

    def get(self):
        f = self.frame
        if f is None:
            return None
        ox, oy = frame_origin(self.hwnd)
        x, y, w, h = client_rect(self.hwnd)
        dx, dy = max(0, x - ox), max(0, y - oy)
        f = f[dy:dy + h, dx:dx + w]
        return np.ascontiguousarray(f) if f.shape[0] > 50 and f.shape[1] > 50 else None

    def stop(self):
        try:
            self.ctl.stop()
        except Exception:
            pass


class Track(Line):
    """x, y, w, h는 지금 화면에서의 자리(실수). bw, bh는 글자를 읽었을 때의 크기."""
    __slots__ = ('id', 'ref', 'pic', 'f', 'bw', 'bh', 'vx', 'vy', 'move_at', 'read_at', 'born', 'state', 'lost', 'miss', 'fg', 'ok', 'wide', 'check')


def crop16(G, x, y, w, h):
    x, y, w, h = round(x), round(y), round(w), round(h)
    if x < 0 or y < 0 or x + w > G.shape[1] or y + h > G.shape[0] or w < 4 or h < 4:
        return None
    return cv2.resize(G[y:y + h, x:x + w], (max(16, min(480, round(16 * w / h))), 16), interpolation=cv2.INTER_AREA)


def compare(ref, g):
    """same: 그대로 / maybe: 글자는 있는 듯하나 바뀜 / gone: 사라짐"""
    if g is None or ref is None or g.shape != ref.shape:
        return 'gone'
    d = cv2.absdiff(ref, g)                    # 흐린 글씨는 숫자 하나가 바뀌어도 차이가 작아서 기준을 낮춘다
    limit = max(4.0, min(13.0, 0.2 * float(cv2.meanStdDev(ref)[1][0, 0])))
    if cv2.resize(d, (-(-d.shape[1] // 8), 1), interpolation=cv2.INTER_AREA).max() < limit:
        return 'same'
    return 'maybe' if float(cv2.matchTemplate(ref, g, cv2.TM_CCOEFF_NORMED)[0, 0]) > 0.6 else 'gone'


def sharp(a):
    """배경의 큰 밝기 변화는 지우고 글자 획만 남긴다. 배경이 바뀌어도 같은 글자로 알아본다."""
    return cv2.addWeighted(a, 1, cv2.blur(a, (9, 9)), -1, 128)


def picture(G, x, y, w, h):
    """따라갈 때 쓸 작은 글자 그림"""
    f = min(1.0, 20 / h)
    c = G[max(0, int(y)):int(y + h), max(0, int(x)):int(x + w)]
    return sharp(cv2.resize(c, None, fx=f, fy=f, interpolation=cv2.INTER_AREA) if f < 1 else c), f


def peak(a, b, c):
    d = a - 2 * b + c
    return 0.0 if abs(d) < 1e-6 else max(-0.5, min(0.5, 0.5 * (a - c) / d))


def chase(G, t, cx, cy, mx, my, scales=(1.0,)):
    """(cx, cy) 근처에서 글자 그림을 다시 찾는다. (점수, x, y, 크기 배율)"""
    H, W = G.shape
    best = (0.0, 0, 0, 1.0)
    now = t.w / t.bw
    for s in scales:
        w, h = t.bw * now * s, t.bh * now * s
        x0, y0 = max(0, int(cx - mx)), max(0, int(cy - my))
        x1, y1 = min(W, int(cx + w + mx) + 1), min(H, int(cy + h + my) + 1)
        f = t.f / (now * s)
        if x1 - x0 < 6 or y1 - y0 < 6:
            continue
        area = G[y0:y1, x0:x1]
        if abs(f - 1) > 0.01:
            area = cv2.resize(area, None, fx=f, fy=f, interpolation=cv2.INTER_AREA if f < 1 else cv2.INTER_LINEAR)
        ph, pw = t.pic.shape
        if area.shape[0] < ph or area.shape[1] < pw:
            continue
        r = cv2.matchTemplate(sharp(area), t.pic, cv2.TM_CCOEFF_NORMED)
        _, v, _, (px, py) = cv2.minMaxLoc(r)
        if v > best[0] and np.isfinite(v):
            sx = peak(r[py, px - 1], v, r[py, px + 1]) if 0 < px < r.shape[1] - 1 else 0.0
            sy = peak(r[py - 1, px], v, r[py + 1, px]) if 0 < py < r.shape[0] - 1 else 0.0
            best = (v, x0 + (px + sx) * (x1 - x0) / area.shape[1], y0 + (py + sy) * (y1 - y0) / area.shape[0], s)
    return best


class Memory:
    """한 번 읽은 글씨의 모양을 기억한다. 같은 모양이 다시 나오면 읽지 않고 바로 안다."""
    MAX = 4000

    def __init__(self):
        self.vec, self.asp = np.zeros((self.MAX, 256), np.float32), np.zeros(self.MAX, np.float32)
        self.info, self.n, self.used, self.clock, self.by = [None] * self.MAX, 0, np.zeros(self.MAX, np.int64), 0, {}

    @staticmethod
    def sign(g):
        v = cv2.resize(g, (32, 8), interpolation=cv2.INTER_AREA).astype(np.float32).ravel()
        v -= v.mean()
        return v / (np.linalg.norm(v) + 1e-3)

    def find(self, g, asp):
        if not self.n or g is None:
            return None
        s = self.vec[:self.n] @ self.sign(g)
        s[np.abs(self.asp[:self.n] / asp - 1) > 0.05] = 0
        for i in np.argsort(s)[-3:][::-1]:
            if s[i] < 0.9:
                break
            ref = self.info[i][0]
            if ref.shape[1] != g.shape[1]:
                ref = cv2.resize(ref, (g.shape[1], 16))
            if g.shape[1] < 24:
                continue
            core = ref[1:-1, 2:-2]                 # 한두 픽셀 어긋나게 잡혀도 맞춰 본다
            _, v, _, (x, y) = cv2.minMaxLoc(cv2.matchTemplate(g, core, cv2.TM_CCOEFF_NORMED))
            if v > 0.9 and compare(core, g[y:y + 14, x:x + core.shape[1]]) == 'same':
                self.clock += 1
                self.used[i] = self.clock
                return self.info[i][1:]
        return None

    def add(self, g, asp, text, score, korean):
        if g is None or g.shape[1] < 24:
            return
        mine = self.by.setdefault(text, [])
        if len(mine) >= 6:                         # 같은 글은 여섯 모양까지만. 배경이 움직여도 다른 글을 밀어내지 않는다
            i = min(mine, key=lambda j: self.used[j])
        elif self.n < self.MAX:
            i, self.n = self.n, self.n + 1
            mine.append(i)
        else:
            i = int(self.used.argmin())
            old = self.by.get(self.info[i][1], [])
            if i in old:
                old.remove(i)
            if not old:
                self.by.pop(self.info[i][1], None)
            self.by.setdefault(text, []).append(i)
        self.clock += 1
        self.used[i] = self.clock
        self.vec[i], self.asp[i], self.info[i] = self.sign(g), asp, (g, text, score, korean)


def overlap(a, b):
    ix = min(a.x + a.w, b.x + b.w) - max(a.x, b.x)
    iy = min(a.y + a.h, b.y + b.h) - max(a.y, b.y)
    return ix * iy / min(a.w * a.h, b.w * b.h) if ix > 0 and iy > 0 else 0.0


def alike(a, b, much):
    """같은 자리의 같은 줄인가. 큰 그림 속의 작은 글씨를 같은 것으로 보지 않는다."""
    return 0.6 < a.h / b.h < 1.67 and overlap(a, b) > much


def join_words(boxes):
    """같은 줄에서 바로 붙어 있는 낱말을 한 줄로 잇는다."""
    boxes = sorted(boxes, key=lambda b: b.x)
    out = []
    for b in boxes:
        for a in out:
            gap = b.x - (a.x + a.w)
            h = min(a.h, b.h)
            if -h < gap < 0.3 * h and h / max(a.h, b.h) > 0.7 and abs((a.y + a.h / 2) - (b.y + b.h / 2)) < 0.25 * h:
                x1, y1 = max(a.x + a.w, b.x + b.w), max(a.y + a.h, b.y + b.h)
                a.y = min(a.y, b.y)
                a.w, a.h = x1 - a.x, y1 - a.y
                break
        else:
            out.append(b)
    return out


def paragraphs(tr):
    """여러 줄로 나뉜 한 문장을 묶는다."""
    tr = sorted(tr, key=lambda t: (t.y, t.x))
    groups, used = [], set()
    for i, t in enumerate(tr):
        if t.id in used:
            continue
        g = [t]
        used.add(t.id)
        for u in tr[i + 1:]:
            p = g[-1]
            if u.id in used or u.y <= p.y:
                continue
            h = min(p.h, u.h)
            gap = u.y - (p.y + p.h)
            if gap > 0.6 * h:
                continue
            if gap < -0.5 * h or h / max(p.h, u.h) < 0.72:
                continue
            left = abs(u.x - p.x) < 0.7 * h
            mid = abs((u.x + u.w / 2) - (p.x + p.w / 2)) < 0.7 * h
            if not (left or mid) or re.search(r'[.!?:]$', p.text):
                continue
            words = len(p.text.split())
            if (u.text[:1].islower() and words >= 2) or (words >= 4 and p.w > 0.75 * u.w and p.w > 9 * p.h) or p.text.endswith(','):
                g.append(u)
                used.add(u.id)
        groups.append(g)
    return groups


def cover(img, x, y, w, h):
    """글자 뒤 배경을 메울 그림. 위아래 가장자리 색을 이어 붙인다."""
    H, W = img.shape[:2]
    x0, y0, x1, y1 = max(0, int(x) - 2), max(0, int(y) - 1), min(W, int(x + w) + 3), min(H, int(y + h) + 2)
    if x1 - x0 < 4 or y1 - y0 < 4:
        return None
    ch, cw = y1 - y0, x1 - x0
    top = img[max(0, y0 - 3):y0 + 1, x0:x1].mean(0, dtype=np.float32)
    bot = img[y1 - 1:min(H, y1 + 3), x0:x1].mean(0, dtype=np.float32)
    ring = np.concatenate([top, bot, img[y0:y1, x0:x0 + 2].reshape(-1, 3), img[y0:y1, x1 - 2:x1].reshape(-1, 3)])
    med = np.median(ring, 0)
    if (np.abs(ring - med).max(1) < 34).mean() > 0.5:
        for r in (top, bot):
            r[np.abs(r - med).max(1) >= 34] = med
    k = max(3, min(cw, 31) | 1)
    two = np.stack([cv2.blur(r[None], (k, 1), borderType=cv2.BORDER_REPLICATE)[0] for r in (top, bot)])
    a = np.linspace(0, 1, ch, dtype=np.float32)[:, None, None]
    patch = (two[:1] * (1 - a) + two[1:] * a).clip(0, 255).astype(np.uint8)
    return patch, (x0, y0, cw, ch)


def ink(img, x, y, w, h):
    """글자색을 뽑는다."""
    c = cover(img, x, y, w, h)
    if c is None:
        return (255, 255, 255)
    patch, (x0, y0, cw, ch) = c
    px = img[y0:y0 + ch, x0:x0 + cw].reshape(-1, 3)
    px = px[::len(px) // 900 + 1].astype(np.float32)
    _, lab, cen = cv2.kmeans(px, 4, None, (3, 10, 1.0), 1, cv2.KMEANS_PP_CENTERS)
    share = np.bincount(lab.ravel(), minlength=4) / len(px)
    K = np.array([0.114, 0.587, 0.299], np.float32)
    lum = cen @ K
    bg = patch.reshape(-1, 3).mean(0)
    bgl = float(bg @ K)
    best, fg = -1, None
    for i in range(4):
        dist = float(np.linalg.norm(cen[i] - bg))
        if share[i] < 0.07 or dist < 60:
            continue
        sc = dist + (lum[i] * 0.7 if bgl < 170 else 0)
        if sc > best:
            best, fg = sc, cen[i]
    if fg is None:
        fg = np.array([255, 255, 255] if bgl < 140 else [30, 30, 30], np.float32)
    f = float(fg @ K)
    if f > bgl and f < 150:                    # 어둡게 뽑힌 색은 살짝 밝혀 읽기 쉽게
        fg = np.clip(fg * (150 / max(f, 30)), 0, 255)
    return int(fg[2]), int(fg[1]), int(fg[0])


class Block:
    """view = (자리, 배경 그림). 한 번에 통째로 바꿔서 그리는 쪽이 섞인 값을 보지 않게 한다."""
    __slots__ = ('key', 'tracks', 'bw', 'bh', 'lh', 'lines', 'align', 'en', 'ko', 'fg', 'view')

    @property
    def rect(self):
        return self.view[0]


def box(g):
    x, y = min(t.x for t in g), min(t.y for t in g)
    return x, y, max(t.x + t.w for t in g) - x, max(t.y + t.h for t in g) - y


class Engine(threading.Thread):
    """이 스레드는 화면이 바뀔 때마다 글자를 따라가고, 글자 찾기와 읽기는 _reader 스레드가 뒤에서 한다."""
    def __init__(self, model_dir, tr, cfg, emit, title=None, moved=None):
        super().__init__(daemon=True)
        self.model_dir, self.tr, self.cfg, self.emit, self.title = model_dir, tr, cfg, emit, title
        self.moved = moved or (lambda: None)
        self.lock = threading.RLock()
        self.tracks, self.blocks = [], []
        self.hwnd, self.cap, self.img, self.gray, self.at = None, None, None, None, 0.0
        self.enabled, self.paused, self.visible = True, False, False
        self.status, self.cycle, self.follow_ms = 'load', 0.0, 0.0
        self.lag, self.posted, self.dirty = 0.03, False, False
        self.quit, self.errors, self.reads, self.reads_at = False, 0, {}, 0.0
        self.memory, self.ocr, self.gen = Memory(), None, 0
        self.speed_now = None
        self.hurry, self.tiny, self.calm, self.scan_tiny, self.scan_at = threading.Event(), None, 4.0, None, 0.0

    @property
    def active(self):
        return self.enabled and not self.paused and self.visible

    def run(self):
        try:
            self.ocr = OCR(self.model_dir, self.cfg.get('gpu', True), SPEED[self.cfg['speed']][1])
        except Exception as e:
            self.status = 'error: ' + repr(e)
            self.emit([])
            return
        threading.Thread(target=self._reader, daemon=True).start()
        n = -1
        while not self.quit:
            try:
                if not self._attach():
                    continue
                cap = self.cap
                cap.idle = not self.active
                if cap.idle:
                    if not self.paused and (self.blocks or self.tracks):
                        self._clear()
                    time.sleep(0.03)
                    continue
                cap.new.wait(0.1)
                cap.new.clear()
                if cap.n == n:
                    continue
                n, at = cap.n, cap.at
                img = cap.get()
                if img is None:
                    continue
                t0 = time.perf_counter()
                self._follow(img, cv2.cvtColor(img, cv2.COLOR_BGR2GRAY), at)
                self.follow_ms = self.follow_ms * 0.9 + (time.perf_counter() - t0) * 100
            except Exception:
                self._trace()
                time.sleep(0.3)

    def _trace(self):
        if self.cfg.get('debug'):
            import traceback
            traceback.print_exc()

    def _clear(self):
        with self.lock:
            self.gen += 1
            self.tracks, self.blocks, self.img, self.gray = [], [], None, None
        self.emit([])

    def _attach(self):
        speed = SPEED[self.cfg['speed']][2]
        if self.hwnd and win32gui.IsWindow(self.hwnd) and self.cap and not self.cap.closed and not self.cap.ctl.is_finished() and speed == self.speed_now:
            self.status = 'run'
            return True
        if self.cap:
            self.cap.stop()
            self.cap = None
            self._clear()
        self.status = 'wait'
        self.hwnd = find_game(self.title)
        if self.hwnd and not win32gui.IsIconic(self.hwnd):
            self.speed_now = speed
            self.cap = Capture(self.hwnd, speed)
            return True
        time.sleep(1.0)
        return False

    # ---- 따라가기 (매 화면)
    def _follow(self, img, G, at):
        with self.lock:
            if self.img is not None and self.img.shape != img.shape:      # 창 크기가 바뀜
                self.tracks, self.blocks = [], []
                self.gen += 1
                self.dirty = True
            dt = min(0.2, max(0.001, at - self.at)) if self.at else 0.016
            self.img, self.gray, self.at = img, G, at
            tiny = cv2.resize(G, (96, 54), interpolation=cv2.INTER_AREA)
            if self.tiny is not None:                                      # 창이 열리는 등 화면이 확 바뀌면 바로 다시 찾는다
                d = float(cv2.absdiff(tiny, self.tiny).mean())
                if d > 2.5 * self.calm + 1.5:
                    self.hurry.set()
                self.calm = self.calm * 0.9 + d * 0.1
            self.tiny = tiny
            hit, lost, shift, gone = set(), [], [], False
            for t in self.tracks:
                if not t.ok:
                    continue
                moving = at - t.move_at < 0.25
                if not moving and not t.lost and not t.wide:
                    s = compare(t.ref, crop16(G, t.x, t.y, t.w, t.h))
                    if s == 'same':
                        t.state = s
                        continue
                px, py = t.x + t.vx * dt, t.y + t.vy * dt
                m = 14 + 0.5 * (abs(t.vx) + abs(t.vy)) * dt
                r = chase(G, t, px, py, m, m)
                if 0.35 < r[0] < 0.86:                                   # 다가가거나 멀어져 크기가 바뀐 글씨
                    r2 = chase(G, t, px, py, m, m, (0.96, 1.04))
                    if r2[0] > r[0] + 0.02:
                        r = r2
                if r[0] >= 0.62:
                    self._put(t, r, at, dt, shift, hit)
                else:
                    lost.append(t)
            if lost:
                mx, my = (float(np.median([s[0] for s in shift])), float(np.median([s[1] for s in shift]))) if shift else (0.0, 0.0)
                for k, t in enumerate(lost):
                    r = chase(G, t, t.x + mx, t.y + my, 26, 20) if shift else (0,)
                    if r[0] < 0.65 and (t.wide or t.lost < 6) and k < 24:
                        r = chase(G, t, t.x, t.y, 110, 60)
                    if r[0] >= 0.68:
                        self._put(t, r, at, dt, [], hit)
                        if not shift:
                            t.vx = t.vy = 0.0         # 한 번에 건너뛴 거리를 속도로 보지 않는다
                    else:
                        t.lost += 1
                        t.vx, t.vy = t.vx * 0.7, t.vy * 0.7
                        gone |= t.lost == 3
                    t.wide = False
            drop = [t for t in self.tracks if t.ok and t.lost > 12]
            if drop:
                self.tracks = [t for t in self.tracks if not (t.ok and t.lost > 12)]
            if gone:
                self.hurry.set()
            if gone or self.dirty:
                self.dirty = False
                self.rebuild()
            elif hit:
                for b in self.blocks:
                    if any(t.id in hit for t in b.tracks):
                        self._view(b, at)
        if hit and not self.posted:
            self.posted = True
            self.moved()

    def _put(self, t, r, at, dt, shift, hit):
        _, x, y, s = r
        dx, dy = x - t.x, y - t.y
        t.lost, t.wide = 0, False
        if s == 1.0 and abs(dx) < 0.8 and abs(dy) < 0.8 and at - t.move_at > 0.25:
            t.state = 'maybe'                     # 제자리인데 배경이나 숫자가 바뀜
            return
        k = 0.6
        if at - t.move_at > 0.25:
            t.vx = t.vy = 0.0
        else:
            t.vx, t.vy = t.vx * (1 - k) + dx / dt * k, t.vy * (1 - k) + dy / dt * k
        if abs(dx) > 0.4 or abs(dy) > 0.4 or s != 1.0:
            t.move_at = at
        t.x, t.y, t.w, t.h = x, y, t.w * s, t.h * s
        t.state = 'move'
        shift.append((dx, dy))
        hit.add(t.id)

    def _view(self, b, at=None):
        """지금 자리와 배경. 움직이는 글씨는 화면에 그려질 때쯤의 자리로 조금 앞서 둔다."""
        x, y, w, h = box(b.tracks)
        t = b.tracks[0]
        moving = at is not None and at - t.move_at < 0.12
        pad = 2 if moving else 0
        c = cover(self.img, x - pad, y - pad, w + 2 * pad, h + 2 * pad)
        if c is None:
            return False
        patch, (cx, cy, cw, ch) = c
        if moving:
            lim = 0.5 * b.lh + 6
            ax, ay = (max(-lim, min(lim, v * self.lag)) for v in (t.vx, t.vy))
            b.view = ((x - pad - 2 + ax, y - pad - 1 + ay, float(cw), float(ch)), patch, pad)
        else:
            b.view = ((cx, cy, cw, ch), patch, 0)
        return True

    # ---- 찾기와 읽기 (뒤에서)
    def _reader(self):
        while not self.quit:
            gap, size, _ = SPEED[self.cfg['speed']]
            t0 = time.perf_counter()
            try:
                cap = self.cap
                if self.active and self.img is not None and cap and self._changed(t0):
                    if self.ocr.gpu:
                        self.ocr.det_size = size
                    self._scan()
                    self.errors = 0
                    self.cycle = time.perf_counter() - t0
                    if not self.ocr.gpu:
                        gap = max(gap, self.cycle * 0.8)
            except Exception:
                self._trace()
                self.errors += 1
                if self.errors >= 3:                 # 그래픽 드라이버가 다시 켜진 경우 등
                    self.errors = 0
                    self._clear()
                    try:
                        self.ocr = OCR(self.model_dir, self.cfg.get('gpu', True), size)
                    except Exception:
                        time.sleep(3)
                time.sleep(0.3)
            time.sleep(0.03 if self.ocr.gpu else 0.1)
            self.hurry.wait(max(0.0, gap - (time.perf_counter() - t0)))
            self.hurry.clear()

    def _changed(self, now):
        """화면이 그대로면 쉬어서 게임에 그래픽카드를 남겨 준다."""
        if self.scan_tiny is None or now - self.scan_at > 0.6 or self._unsure():
            return True
        return float(cv2.absdiff(self.tiny, self.scan_tiny).max()) > 2

    def _unsure(self):
        return any(t.state != 'same' for t in self.tracks) or any(b.ko is None and b.tracks[0].ok for b in self.blocks) or any(t.check for t in self.tracks)

    def _scan(self):
        with self.lock:
            img, G, at, gen = self.img, self.gray, self.at, self.gen
            if img is None:
                return
            self.scan_tiny, self.scan_at = self.tiny, time.perf_counter()
            snap = []
            for t in self.tracks:
                l = Line(t.x, t.y, t.w, t.h)
                snap.append((t, l))
        H, W = img.shape[:2]
        zones = [(a * W, b * H, c * W, d * H) for a, b, c, d in self.cfg['zones']]
        inside = lambda b: any(zx <= b.x + b.w / 2 <= zx + zw and zy <= b.y + b.h / 2 <= zy + zh for zx, zy, zw, zh in zones)
        keep, redo, out = [], [], {t.id for t, l in snap if inside(l)}
        for t, l in snap:
            old = at - t.read_at > 1.0
            if t.id in out:
                continue
            if not t.ok and old and not t.korean:                       # 글이 아닌 것이 자리를 계속 차지하지 않게
                redo.append((t, l))
                continue
            if t.check or (t.ok and old and re.search(r'\d', t.text)):   # 숫자는 1초마다 다시 읽어 확인한다
                t.check = True
                redo.append((t, l))
                continue
            s = compare(t.ref, crop16(G, l.x, l.y, l.w, l.h))
            if s == 'same' or (t.ok and at - t.move_at < 0.3 and at - t.read_at < 0.5 and not t.lost):
                keep.append((t, l))
            else:
                redo.append((t, l))
        found = []
        for b in join_words(self.ocr.find(img)):
            if not inside(b):
                found.append(b)
        new = [b for b in found if not any(alike(b, l, 0.6) and l.w > b.w * 0.8 for _, l in keep)]
        drop = {t.id for t, l in keep if any(alike(b, l, 0.6) for b in new)} | out     # 더 길게 다시 잡힌 글자
        seen = {t.id for t, l in redo if any(alike(b, l, 0.5) for b in found)}
        doubt = [l for t, l in redo if t.check]
        # 본 적 있는 모양은 바로 알고, 처음 보는 것만 읽는다
        known, unread = [], []
        for b in new:
            b.thumb = crop16(G, b.x, b.y, b.w, b.h)
            m = None if any(alike(b, l, 0.5) for l in doubt) else self.memory.find(b.thumb, b.w / b.h)
            if m:
                b.text, b.score, b.korean = m
                known.append(b)
            else:
                unread.append(b)
        olds = [(t, l) for t, l in redo]
        self._merge(img, G, at, gen, known, olds, drop, True)
        if time.time() - self.reads_at > 4:
            self.reads, self.reads_at = {}, time.time()
        cell = lambda b: (int(b.x + b.w / 2) // 60, int(b.y + b.h / 2) // 40)
        unread.sort(key=lambda b: (self.reads.get(cell(b), 0), -b.h * min(b.w, 600)))
        for k in range(0, min(len(unread), 72), 24):
            part = unread[k:k + 24]
            self.ocr.read(img, part)
            for b in part:
                self.reads[cell(b)] = self.reads.get(cell(b), 0) + 1
                if b.score > 0.9 and len(b.text) > 1:
                    self.memory.add(b.thumb, b.w / b.h, b.text, b.score, b.korean)
            self._merge(img, G, at, gen, part, olds, set(), False)
        with self.lock:
            if gen != self.gen:
                return
            out = set()
            for t, l in redo:
                if t.id in seen:
                    t.miss = 0
                elif at - t.read_at > 0:
                    t.miss += 1
                    if t.miss >= (3 if t.ok else 1):
                        out.add(t.id)
            if out:
                self.tracks = [t for t in self.tracks if t.id not in out]
            self._dedupe()
            self.rebuild()

    def _dedupe(self):
        ok = [t for t in self.tracks if t.ok]
        out = set()
        for i, a in enumerate(ok):
            for b in ok[i + 1:]:
                if a.id not in out and b.id not in out and overlap(a, b) > 0.6:
                    out.add(min((a, b), key=lambda t: (t.read_at, t.id)).id)
        if out:
            self.tracks = [t for t in self.tracks if t.id not in out]

    def _merge(self, img, G, at, gen, part, olds, drop, guess):
        """읽은 글자를 지금 따라가고 있는 글자들과 합친다. 읽는 사이 움직인 만큼은 옮겨 준다."""
        if not part and not drop:
            return
        prep = []
        for b in part:
            ok = not b.korean and (worth(b.text, b.score) or (b.score > 0.6 and self.tr.has(b.text)))
            prep.append((b, ok, crop16(G, b.x, b.y, b.w, b.h), picture(G, b.x, b.y, b.w, b.h), ink(img, b.x, b.y, b.w, b.h) if ok else (255, 255, 255)))
        with self.lock:
            if gen != self.gen:
                return
            live = {t.id for t in self.tracks}
            drop = set(drop)
            fast = [t for t in self.tracks if t.ok and self.at - t.move_at < 0.2]
            for b, ok, ref, (pic, f), fg in prep:
                same = None
                near = [(t, l) for t, l in olds if t.id in live and t.id not in drop and alike(b, l, 0.5)]
                for t, l in near:
                    if same is None and t.ok == ok and clean(t.text).lower() == clean(b.text).lower():
                        same = (t, l)
                    else:
                        drop.add(t.id)
                if same:
                    t, l = same
                    if abs(l.w - b.w) > 3 or abs(l.h - b.h) > 3:          # 크기가 바뀐 글씨
                        t.x, t.y = t.x + b.x - l.x, t.y + b.y - l.y
                        t.w, t.h = b.w, b.h
                        t.bw, t.bh = b.w, b.h
                        t.ref, t.pic, t.f = ref, pic, f
                    else:
                        r = crop16(G, l.x, l.y, l.w, l.h)
                        if r is not None:
                            t.ref = r
                            t.pic, t.f = picture(G, round(l.x), round(l.y), round(l.w), round(l.h))
                            t.bw, t.bh = t.w, t.h
                    t.fg = fg if ok else t.fg
                    t.miss, t.score = 0, max(t.score, b.score)
                    if not guess:
                        t.read_at, t.check = at, False
                    if not t.lost:
                        t.state = 'same'
                    continue
                t = Track(float(b.x), float(b.y), float(b.w), float(b.h))
                if near:
                    o, l = near[0]
                    dx, dy, t.vx, t.vy, t.move_at = o.x - l.x, o.y - l.y, o.vx, o.vy, o.move_at
                elif fast:
                    o = min(fast, key=lambda o: abs(o.x - b.x) + abs(o.y - b.y))
                    k = self.at - at
                    dx, dy, t.vx, t.vy, t.move_at = o.vx * k, o.vy * k, o.vx, o.vy, o.move_at
                else:
                    dx = dy = t.vx = t.vy = t.move_at = 0.0
                t.x, t.y = t.x + dx, t.y + dy
                t.text, t.score, t.korean, t.ok = b.text, b.score, b.korean, ok
                t.id, t.ref, t.pic, t.f, t.bw, t.bh, t.fg = next(ids), ref, pic, f, t.w, t.h, fg
                t.born, t.read_at, t.lost, t.miss, t.wide = time.perf_counter(), at, 0, 0, True
                # 숫자는 모양이 비슷해서, 기억으로 먼저 띄우고 한 번은 다시 읽어 확인한다
                t.state, t.check = 'same', guess and bool(re.search(r'\d', b.text))
                self.tracks.append(t)
            self.tracks = [t for t in self.tracks if t.id not in drop]
            self.rebuild()

    def rebuild(self):
        """글자는 그대로 두고 번역만 다시 붙인다. 단어장을 고치면 바로 부른다."""
        with self.lock:
            if self.img is None:
                return
            now = time.perf_counter()
            old = {b.key: b for b in self.blocks}
            here = [t for t in self.tracks if t.lost < 3]
            eng = [t for t in here if not t.korean and re.search('[A-Za-z]', t.text)]
            for t in eng:
                t.ok = worth(t.text, t.score) or (t.score > 0.6 and self.tr.has(t.text))
            good = [t for t in eng if t.ok]
            other = [[t] for t in eng if not t.ok and len(t.text) > 1]           # 고치기 화면에서만 보인다
            blocks = []
            for g in paragraphs(good) + other:
                b, x, y = Block(), *box(g)[:2]
                b.key, b.tracks = tuple(t.id for t in g), g
                b.bw, b.bh = box(g)[2:]
                b.lh, b.lines, b.fg = sum(t.h for t in g) / len(g), len(g), g[0].fg
                b.en = clean(' '.join(t.text for t in g))
                stable = all(now - t.born > 0.2 for t in g)
                b.ko = self.tr.lookup(b.en, ask=stable) if g[0].ok else None
                o = old.get(b.key)
                if o:                                                             # 같은 글이면 정렬과 크기를 바꾸지 않는다
                    b.align = o.align
                    if abs(o.bw - b.bw) < 0.03 * b.bw + 1:
                        b.bw, b.bh, b.lh = o.bw, o.bh, o.lh
                elif len(g) > 1:
                    b.align = 'left' if max(t.x for t in g) - x < 0.5 * b.lh else 'center'
                else:
                    b.align = 'left' if any(t.id not in b.key and abs(t.x - x) <= 4 and abs(t.y - y) < 5 * b.lh for t in here) else 'center'
                if o and all(t.state == 'same' for t in g) and o.view[2] == 0 and abs(o.rect[0] - x + 2) < 2 and abs(o.rect[1] - y + 1) < 2:
                    b.view = o.view
                elif not self._view(b, self.at):
                    continue
                blocks.append(b)
            self.blocks = blocks
        self.emit(blocks)
