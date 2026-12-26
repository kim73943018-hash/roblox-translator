"""게임 창 찾기, 화면 받기, 글자 추적, 번역 칸 만들기."""
import copy, ctypes, itertools, os, re, sys, threading, time
from collections import Counter
from ctypes import wintypes
import cv2
import numpy as np
import win32gui, win32process, win32api
from ocr import OCR, Line
from translate import worth, clean, known

ids = itertools.count(1)
# 속도: (전체 찾는 간격 초, 찾는 크기, 움직일 때 따라가는 간격 초, 그래픽카드를 쓰는 비율)
SPEED = {'빠름': (0.12, (1600, 896), 0.0, 0.2), '보통': (0.25, (1600, 896), 0.004, 0.15), '가벼움': (0.6, (1280, 736), 0.02, 0.06)}
PATCH = ((640, 384), (960, 544))                          # 조금만 바뀌었을 때 그 자리만 보는 크기
TILE = 16
BUILD = 4                                                 # 그리는 방식이 바뀌면 올린다. 앞 방식에서 꺼졌던 기록은 버린다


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


LOST = {0x887A0005, 0x887A0006, 0x887A0007, 0x887A0020, 0x887A0026}       # 그래픽 장치가 사라졌다


class Old:
    """새 방식(gpu.py)이 안 되는 컴퓨터에서 쓰는 예전 방식. 화면을 통째로 받아서 창에 그린다."""
    native = False

    def __init__(self, hwnd, gap=15):
        from windows_capture import WindowsCapture
        self.hwnd, self.frame, self.at, self.n, self.closed, self.idle, self.img = hwnd, None, 0.0, 0, False, False, None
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
            self.new.set()
        @cap.event
        def on_closed():
            self.closed = True

    def grab(self, origin, rect):
        f, self.frame = self.frame, None
        if f is None:
            return None
        x, y, w, h = rect
        dx, dy = max(0, x - origin[0]), max(0, y - origin[1])
        f = f[dy:dy + h, dx:dx + w]
        if f.shape[0] < 50 or f.shape[1] < 50:
            return None
        self.img, self.n = np.ascontiguousarray(f), self.n + 1
        return cv2.cvtColor(self.img, cv2.COLOR_BGR2GRAY)

    def snap(self):
        self.kept = self.img

    def color(self, area=None):
        return self.kept

    def stop(self):
        try:
            self.ctl.stop()
        except Exception:
            pass


class Track(Line):
    """x, y, w, h는 지금 화면에서의 자리(실수). bw, bh는 글자를 읽었을 때의 크기."""
    __slots__ = ('id', 'ref', 'pic', 'f', 'bw', 'bh', 'vx', 'vy', 'move_at', 'read_at', 'born', 'state', 'lost', 'miss', 'fg', 'ok', 'wide', 'check', 'hot', 'med', 'flat', 'side', 'lum', 'world')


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


OPEN = re.compile(r"(?:^|\s)(?:a|an|the|of|and|or|to|with|for|in|on|by|per|from|at|your|his|her|their|its|each|every|when|while|that|than|if|is|are|gains?|deals?|has|have|be|as|into|within|after|before|without|no|not|can|can't|will|you|it|\+|&|,)$", re.I)
TAIL = re.compile(r'^(?:[a-z(+\-~%&]|x?\d)')


def follows(a, b, p, u, wide):
    """a 다음 줄이 b로 이어지는 한 문장인가. p, u는 두 줄의 자리(x, y, w, h)."""
    words = len(a.split())
    if a.count('(') > a.count(')'):
        return True
    if re.search(r'[.!?:]["\')]*$', a):
        return False
    if (words > 2 or not re.search(r' (?:on|in|it|you|will|can)$', a, re.I)) and OPEN.search(a) or a.endswith(','):
        return True
    if not (words >= 4 and re.search(r'[a-z] [A-Z][a-z]+$', a)) and len(b.split()) > 2 and re.match(r"^[A-Z][a-z']* (?:[A-Z]|[a-z]+)\b", b) and not re.match(r'^[A-Z][a-z]+ [A-Z][a-z]', b):   # 채팅처럼 새로 시작하는 문장
        return False
    if TAIL.match(b) and not re.match(r'^x?[\d.,/%:+\-]+[A-Za-z]?$', b):       # 다음 줄이 소문자로 이어진다
        return words >= 2 or p[2] > 3 * p[3] or b[:1].islower() and len(b.split()) > 1
    return words >= 4 and p[2] > 0.8 * wide and p[2] > 9 * p[3]


def paragraphs(tr):
    """여러 조각, 여러 줄로 나뉜 한 문장을 묶는다. [줄마다 [글자들]]"""
    rows = []
    for t in sorted(tr, key=lambda t: t.x):                      # 색이 다른 낱말처럼 한 줄에서 끊긴 조각
        for r in rows:
            a = r[-1]
            h, gap = min(a.h, t.h), t.x - (a.x + a.w)
            if (-0.6 * h < gap < 0.75 * h and h / max(a.h, t.h) > 0.66 and abs((a.y + a.h / 2) - (t.y + t.h / 2)) < 0.28 * h and
                    (gap < 0.42 * h or t.text[:1].islower() or OPEN.search(a.text)) and not re.search(r'[.!?:]$', a.text)):
                r.append(t)
                break
        else:
            rows.append([t])
    rows = sorted(([r, box(r), ' '.join(t.text for t in r)] for r in rows), key=lambda r: (r[1][1], r[1][0]))
    groups, used = [], set()
    for i, (r, b, s) in enumerate(rows):
        if i in used:
            continue
        used.add(i)
        g, (px, py, pw, ph), text, wide, step = [r], b, s, b[2], None
        for j in range(i + 1, len(rows)):
            r2, (x, y, w, h), s2 = rows[j]
            if j in used or y <= py + 0.4 * ph:
                continue
            low = min(ph, h)
            if y - (py + ph) > 0.75 * low:
                if y - (py + ph) > 3 * ph:
                    break
                continue
            d = (y + h / 2) - (py + ph / 2)                       # 줄 간격이 일정해야 한 글이다
            if low / max(ph, h) < 0.66 or (step and abs(d - step) > 0.3 * low):
                continue
            left, mid = abs(x - px) < 0.8 * low, abs((x + w / 2) - (px + pw / 2)) < 0.8 * low
            if not (left or mid) or not follows(text, s2, (px, py, pw, ph), (x, y, w, h), max(wide, w)):
                continue
            g.append(r2)
            used.add(j)
            px, py, pw, ph, text, wide, step = x, y, w, h, s2, max(wide, w), d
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


def ground(img, x, y, w, h):
    """글자 둘레의 바탕색과, 바탕이 거의 한 가지 색인지"""
    H, W = img.shape[:2]
    x0, y0, x1, y1 = max(0, int(x) - 2), max(0, int(y) - 1), min(W, int(x + w) + 3), min(H, int(y + h) + 2)
    ring = np.concatenate([img[max(0, y0 - 2):y0 + 1, x0:x1].reshape(-1, 3), img[y1 - 1:y1 + 2, x0:x1].reshape(-1, 3), img[y0:y1, x0:x0 + 2].reshape(-1, 3), img[y0:y1, max(0, x1 - 2):x1].reshape(-1, 3)])
    ring = ring[::len(ring) // 600 + 1].astype(np.float32)
    med = np.median(ring, 0)
    # 단추처럼 위아래 색이 다르면 양옆 색으로 메운다
    col = lambda a: img[y0:y1, max(0, min(W - 1, a))].astype(np.float32)
    row = lambda a: img[max(0, min(H - 1, a)), x0:x1].astype(np.float32)
    l, r = col(x0 - 1), col(x1)
    mid, far = (l + r)[len(l) // 4:len(l) * 3 // 4 + 1].mean(0) / 2, max(np.abs(l - col(x0 - 4)).mean(), np.abs(r - col(x1 + 3)).mean())
    ends = max(float(np.abs(row(a).mean(0) - mid).max()) for a in (y0 - 1, y1))
    side = float(np.abs(l - r).mean()) < 14 and far < 14 and ends > 14
    return med, not side and bool((np.abs(ring - med).max(1) < 34).mean() > 0.5), side


def around(G, x, y, w, h):
    """글자 위아래 줄의 밝기. 바탕이 바뀌었는지 볼 때 쓴다."""
    H, W = G.shape
    a, b = max(0, int(x)), min(W, int(x + w))
    return tuple(float(np.median(G[max(0, min(H - 1, r)), a:b:3])) for r in (int(y) - 3, int(y + h) + 2)) if b - a > 3 else (0.0, 0.0)


def changed(G, t):
    """바탕만 바뀐 것이 아니라 글자가 바뀌었나. 토막마다 견주어 하나라도 전혀 다르면 바뀐 것이다."""
    c, _ = picture(G, round(t.x), round(t.y), round(t.w), round(t.h))
    p = t.pic
    if abs(c.shape[0] - p.shape[0]) > 2 or abs(c.shape[1] - p.shape[1]) > 4:
        return False
    if c.shape != p.shape:
        c = cv2.resize(c, (p.shape[1], p.shape[0]))
    h, w = p.shape
    n = max(1, round(w / (2 * h)))
    for i in range(n):
        a, b = w * i // n, w * (i + 1) // n
        q = p[1:-1, a + 1:b - 1]
        if q.shape[1] > 5 and q.std() > 12 and cv2.matchTemplate(c[:, a:b], q, cv2.TM_CCOEFF_NORMED).max() < 0.25:
            return True
    return False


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
    """view는 고치기 화면과 예전 방식에서 쓰는 (자리, 배경 그림)"""
    __slots__ = ('key', 'tracks', 'bw', 'bh', 'lh', 'lines', 'align', 'en', 'ko', 'fg', 'line', 'view', 'art')

    @property
    def rect(self):
        return self.view[0]


def box(g):
    x, y = min(t.x for t in g), min(t.y for t in g)
    return x, y, max(t.x + t.w for t in g) - x, max(t.y + t.h for t in g) - y


def same_text(a, b):
    return clean(a).lower().replace(' ', '') == clean(b).lower().replace(' ', '')


def inside_text(small, big):
    """가려지거나 어두워져서 앞이나 뒤만 읽힌 것인가"""
    s, b = (re.sub('[^a-z0-9]', '', t.lower()) for t in (small, big))
    return 3 <= len(s) < len(b) and (b.startswith(s) or b.endswith(s) or (len(s) > 4 and (b.startswith(s[:-1]) or b.endswith(s[1:]))))


class Engine(threading.Thread):
    """이 스레드는 화면이 바뀔 때마다 글자를 따라가서 그리고, 글자 찾기와 읽기는 _reader 스레드가 뒤에서 한다."""
    def __init__(self, model_dir, tr, cfg, emit, title=None, moved=None, letters=None):
        super().__init__(daemon=True)
        self.model_dir, self.tr, self.cfg, self.emit, self.title = model_dir, tr, cfg, emit, title
        self.moved, self.letters = moved or (lambda: None), letters
        self.lock = threading.RLock()
        self.tracks, self.blocks, self.arts = [], [], {}
        self.hwnd, self.scr, self.img, self.gray, self.thin, self.at, self.rect = None, None, None, None, None, 0.0, None
        self.enabled, self.paused, self.visible, self.under = True, False, False, 0
        self.status, self.cycle, self.follow_ms = 'load', 0.0, 0.0
        self.lag, self.dirty, self.redraw, self.again, self.left, self.turn = 0.02, False, False, False, 0.0, 0.0
        self.quit, self.errors, self.reads, self.reads_at = False, 0, {}, 0.0
        self.memory, self.ocr, self.gen, self.past, self.spots, self.peek = Memory(), None, 0, [], {}, None
        self.hurry, self.calm, self.heat, self.usual = threading.Event(), 4.0, None, None
        self.want, self.shot, self.shot_ev, self.full_at, self.ask_at = False, None, threading.Event(), 0.0, 0.0
        self.d, self.trail, self.roll, self.rolled, self.snapped, self.no_gpu, self.beat, self.top_at, self.scans = None, None, None, 0.0, [], False, 1 / 60, 0.0, 0
        self.shoot_lock = threading.Lock()
        self.zoned = False
        self.fails, self.trying, self.try_at, self.mon, self.part_at = 0, False, 0.0, None, 0.0
        self.todo, self.art_ev, self.art_busy = {}, threading.Event(), threading.Lock()

    @property
    def native(self):
        return self.scr is not None and self.scr.native

    @property
    def active(self):
        return self.enabled and not self.paused and self.visible

    def run(self):
        ctypes.windll.winmm.timeBeginPeriod(1)
        sys.setswitchinterval(0.0005)                  # 읽는 스레드가 계산하는 중에도 따라가기가 바로 끼어들게
        cv2.setNumThreads(2)
        try:
            self.ocr = OCR(self.model_dir, self.cfg.get('gpu', True), SPEED[self.cfg['speed']][1])
        except Exception as e:
            self.status = 'error: ' + repr(e)
            self.emit([])
            return
        threading.Thread(target=self._reader, daemon=True).start()
        threading.Thread(target=self._artist, daemon=True).start()
        k = ctypes.windll.kernel32
        k.GetCurrentThread.restype = ctypes.c_void_p
        k.SetThreadPriority(ctypes.c_void_p(k.GetCurrentThread()), 1)
        after, bad = 0.0, 0
        while not self.quit:
            try:
                if not self._attach():
                    continue
                s = self.scr
                if self.trying and (s.n > 90 or time.perf_counter() - self.try_at > 8):
                    self._try(0)
                s.idle = not self.active
                if s.idle:
                    self._rest()
                    time.sleep(0.015)
                    continue
                now = time.perf_counter()
                s.new.wait(0.004 if self.redraw or self.again else max(0.0, min(0.05, self.turn - now)) if self.turn else 0.05)
                s.new.clear()
                if self.want and self.gray is not None:                    # 읽는 쪽이 기다리니 먼저 넘겨 준다
                    self._snap()
                self._place()
                now = time.perf_counter()
                if self.turn and now >= self.turn - 0.0005:            # 게임이 다음 화면을 그릴 차례에 맞춰 미리 옮긴다
                    self._draw()
                elif after > now and not self.redraw:
                    time.sleep(after - now)
                t0 = time.perf_counter()
                G = s.grab(frame_origin(self.hwnd), self.rect)
                if G is not None:
                    self._follow(G, s.at)
                elif self.again and self.gray is not None:
                    self._follow(self.gray, self.at)
                if self.redraw:
                    self._draw()
                t1 = time.perf_counter()
                self.follow_ms = self.follow_ms * 0.9 + (t1 - t0) * 100
                gap = SPEED[self.cfg['speed']][2]
                after = t0 + (gap if any(self.at - t.move_at < 0.25 for t in self.tracks) else max(0.016, gap))
                bad = max(0, bad - 0.05)
            except Exception as e:
                self._trace()
                bad += 1
                if bad > 5 or (getattr(e, 'winerror', None) or 0) & 0xFFFFFFFF in LOST:                              # 그래픽 드라이버가 다시 켜진 경우 등: 처음부터 다시 잇는다
                    bad = 0
                    self._detach()
                time.sleep(0.1)
        if self.trying:
            self._try(0)
        self._detach()

    def _trace(self):
        if self.cfg.get('debug'):
            import traceback
            traceback.print_exc()

    def _clear(self):
        with self.lock:
            self.gen += 1
            self.tracks, self.blocks, self.img, self.gray, self.heat, self.past, self.spots, self.peek = [], [], None, None, None, [], {}, None
            self.full_at, self.redraw = 0.0, True
            if self.scr:
                self.scr.new.set()
        self.emit([])

    def _rest(self):
        """게임이 뒤로 가면 숨긴다. 금방 돌아오면 번역이 그대로 다시 뜨게 잠깐은 기억해 둔다."""
        if self.rect is not None:
            self.rect, self.left, self.turn = None, time.perf_counter(), 0.0
            if self.scr.native:
                win32gui.ShowWindow(self.scr.win.hwnd, 0)
        if self.tracks and not self.paused and time.perf_counter() - self.left > 20:
            self._clear()

    def _place(self):
        """번역 창을 게임 창에 딱 맞춘다. 게임 창을 끌 때도 같이 움직인다."""
        r, first = client_rect(self.hwnd), self.rect is None
        now = time.perf_counter()
        if r == self.rect and now - self.top_at < 0.5:
            return
        self.rect, self.top_at = r, now
        if self.scr.native:
            self.scr.alive()
            mon = win32api.MonitorFromWindow(self.hwnd, 2)
            if mon != self.mon:                                        # 게임이 떠 있는 모니터의 주사율에 맞춘다
                self.mon = mon
                self.beat = 1 / max(30, win32api.EnumDisplaySettings(win32api.GetMonitorInfo(mon)['Device'], -1).DisplayFrequency)
            me = self.scr.win.hwnd
            if self.under:
                win32gui.SetWindowPos(me, -2, *r, 0x10 | 0x4000)
                win32gui.SetWindowPos(me, self.under, *r, 0x10 | 0x4000)
            else:
                at = self.cfg.get('layer', -1)
                win32gui.SetWindowPos(me, at, *r, 0x10 | 0x4000)
                if at == -1 and not win32gui.GetWindowLong(me, -20) & 8:      # 윈도우가 올렸다고 하고 안 올릴 때가 있다
                    win32gui.SetWindowPos(me, -1, *r, 0x10 | 0x200)
            if first:
                self.scr.paint(np.zeros((0, 16), np.float32))
                win32gui.ShowWindow(me, 8)
                self.redraw = True

    def _detach(self):
        if self.scr:
            s, self.scr = self.scr, None
            self.shot_ev.set()
            s.stop()
            self.rect = None
            self._clear()

    def _attach(self):
        if self.hwnd and self.scr and win32gui.IsWindow(self.hwnd) and not self.scr.closed:
            self.status = 'run'
            return True
        self._detach()
        self.status = 'wait'
        self.hwnd = find_game(self.title)
        if self.hwnd and not win32gui.IsIconic(self.hwnd):
            self.arts = {}
            if not self.no_gpu and self.letters:
                self.mon = None
                if self._try(1) > 2:                                   # 지난번에 켜다가 두 번이나 꺼졌으면 예전 방식으로
                    self.no_gpu = True
                else:
                    try:
                        from gpu import Screen
                        self.scr = Screen(self.hwnd)
                        self.tr.warm()
                        self.fails = 0
                        return True
                    except Exception:
                        self._trace()
                        self._try(-1)
                        self.fails += 1
                        self.no_gpu = self.fails > 3
                        time.sleep(0.7)
                        return False
            self.scr = Old(self.hwnd)
            return True
        time.sleep(0.5)
        return False

    def _try(self, step):
        """그래픽카드로 바로 그리다가 프로그램이 통째로 꺼진 적이 있는지 센다. 1 시작한다, -1 그냥 실패, 0 잘 된다"""
        p = os.path.join(self.tr.dir, 'gpu_try')
        try:
            with open(p) as f:
                ver, n = map(int, f.read().split())
        except (OSError, ValueError):
            ver, n = BUILD, 0
        n = 0 if step == 0 else max(0, (n if ver == BUILD else 0) + step)
        self.trying, self.try_at = step == 1, time.perf_counter()
        try:
            with open(p, 'w') as f:
                f.write('%d %d' % (BUILD, n))
        except OSError:
            pass
        return n

    # ---- 따라가기 (매 화면)
    def _follow(self, G, at):
        with self.lock:
            H, W = G.shape
            old, thin = self.gray, G[::2, ::2].copy()
            if old is None or old.shape != G.shape:                        # 처음이거나 창 크기가 바뀜
                if old is not None:
                    self.tracks, self.blocks = [], []
                    self.gen += 1
                    self.redraw = True
                d = np.full((H // TILE, W // TILE), 255, np.uint8)
                self.heat, self.usual = d.copy(), np.zeros(d.shape, np.float32)
                self.hurry.set()
            else:
                d = cv2.resize(cv2.absdiff(thin, self.thin), (W // TILE, H // TILE), interpolation=cv2.INTER_AREA)
                self.heat = np.maximum(self.heat, d)
                m = float(d.mean())
                if m > 2.5 * self.calm + 1.5:                              # 창이 열리는 등 화면이 확 바뀌면 바로 다시 찾는다
                    self.hurry.set()
                self.calm = self.calm * 0.9 + m * 0.1
            dt = min(0.2, max(0.001, at - self.at)) if self.at else 0.016
            self.gray, self.thin, self.at, self.again = G, thin, at, False
            hit, lost, shift, gone, live, jobs, out, self.d = set(), [], [], False, False, [], [], d
            self.trail = d if self.trail is None or self.trail.shape != d.shape else np.maximum(d, (self.trail * 0.7).astype(np.uint8))
            for t in self.tracks:
                if not t.lost and not t.wide:
                    y0, x0 = max(0, int(t.y) // TILE), max(0, int(t.x) // TILE)
                    if not d[y0:int(t.y + t.h) // TILE + 1, x0:int(t.x + t.w) // TILE + 1].any() and at - t.move_at > 0.25:
                        continue                                           # 이 자리는 하나도 안 바뀌었다
                    t.hot = True
                if not t.ok:
                    continue
                live = True
                if at - t.move_at >= 0.25 and not t.lost and not t.wide:
                    if compare(t.ref, crop16(G, t.x, t.y, t.w, t.h)) == 'same':
                        t.state = 'same'
                        continue
                jobs.append(t)
            same = Counter(t.text for t in self.tracks if t.ok)
            solved = []                                                    # 이번 화면에서 찾은 글자들이 움직인 거리
            def close(t, n):
                return sorted(solved, key=lambda s: abs(s[0] - t.x) * 0.5 + abs(s[1] - t.y))[:n]
            jobs.sort(key=lambda t: (same[t.text] > 1, -t.w))
            for t in jobs:
                # 옆 글자가 움직인 만큼 같이 움직였는지부터 본다. 빠르고, 똑같은 글씨(OFF, OFF)끼리 헷갈리지 않는다.
                own, side = (t.vx * dt, t.vy * dt), [s[2:4] for s in close(t, 2)]
                r, tried = (0.0, 0, 0, 1.0), []
                for g in side + [own, (0.0, 0.0)] if same[t.text] > 1 else [own] + side + [(0.0, 0.0)]:
                    if any(abs(g[0] - q[0]) < 2 and abs(g[1] - q[1]) < 2 for q in tried):
                        continue
                    tried.append(g)
                    r = max(r, chase(G, t, t.x + g[0], t.y + g[1], 4, 4), key=lambda a: a[0])
                    if r[0] > 0.86:
                        break
                if r[0] < 0.75:
                    m = 14 + 0.5 * (abs(t.vx) + abs(t.vy)) * dt
                    r2 = chase(G, t, t.x + own[0], t.y + own[1], m, m)
                    r3 = chase(G, t, t.x + own[0], t.y + own[1], m, m, (0.96, 1.04)) if 0.35 < r2[0] < 0.86 else r2      # 다가가거나 멀어져 크기가 바뀐 글씨
                    r2 = r3 if r3[0] > r2[0] + 0.02 else r2
                    if r2[0] > r[0] + (0.1 if same[t.text] > 1 else 0):
                        r = r2
                if r[0] >= (0.72 if at - t.move_at < 0.25 and t.world <= 0.5 else 0.62):      # 목록 끝에서 잘려 나가는 글씨는 빨리 뗀다
                    if r[0] > 0.75 and len(solved) < 16:
                        solved.append((t.x, t.y, r[1] - t.x, r[2] - t.y))
                    still = at - t.move_at > 0.25
                    self._put(t, r, at, dt, shift, hit)
                    if still and t.state == 'maybe' and r[0] < 0.92 and not re.search(r'\d', t.text) and changed(G, t):
                        t.lost, gone = 3, True                             # 그 자리의 글이 다른 글로 바뀌었다
                        out.append(t)
                else:
                    lost.append((t, r[0]))
            for k, (t, v) in enumerate(lost):
                r = (0,)
                if (t.wide or t.lost < 4 and same[t.text] < 2) and k < 8:
                    r = chase(G, t, t.x, t.y, 110, 60)
                if r[0] >= 0.75:
                    self._put(t, r, at, dt, [], hit)
                    t.vx = t.vy = 0.0                                      # 한 번에 건너뛴 거리를 속도로 보지 않는다
                else:
                    was = t.lost
                    for s in close(t, 1):                                  # 못 찾은 동안에도 옆 글자를 따라간다
                        if abs(s[2]) + abs(s[3]) > 0.8:
                            t.x, t.y, t.move_at = t.x + s[2], t.y + s[3], at
                    t.lost += 2 if max(v, r[0]) > 0.5 else 3               # 흔적도 없으면 바로 지운다
                    if was < 3 <= t.lost:
                        gone = True
                        out.append(t)
                    self.again |= t.lost < 3
                t.wide = False
            if any(t.lost > 12 for t in self.tracks):
                self.tracks = [t for t in self.tracks if not (t.ok and t.lost > 12)]
            if gone:
                self._keep(out)
                self.hurry.set()
            if self.spots and (self.trail > 1).any():
                self.dirty |= self._recall(G, self.trail > 1)            # 바뀐 뒤 몇 장면 동안은 계속 확인한다
            if gone or self.dirty:
                self.dirty = False
                self.rebuild()
            self.redraw |= bool(hit) or live or self.zoned
            if hit and not self.scr.native:
                for b in self.blocks:
                    if any(t.id in hit for t in b.tracks):
                        self._view(b, at)

    def _keep(self, gone):
        """제자리에 있다가 사라진 글은 잠깐 기억한다. 가려져서 반만 읽히면 이것으로 채운다."""
        self.past = [p for p in self.past if self.at - p[5] < 8][-60:] + [(t.x, t.y, t.w, t.h, t.text, self.at, t.score) for t in gone if self.at - t.move_at > 1 and t.score > 0.85]

        self._spot([t for t in gone if self.at - t.move_at > 0.3])

    def _spot(self, seen, fresh=False):
        """제자리에 있던 글의 자리와 모양을 적어 둔다. 메뉴를 다시 열면 찾고 읽을 것 없이 그 자리에 바로 띄운다."""
        for t in seen:
            if t.ok and t.score > 0.85 and t.ref is not None and t.ref.shape[1] >= 18:
                k = re.sub(r'\d+', '#', t.text), round(t.x / 4), round(t.y / 4), *(int(v) // 64 for v in t.med)
                o = self.spots.get(k)
                if o is None or o.text != t.text or abs(o.x - t.x) + abs(o.y - t.y) > 0.3 or abs(o.w - t.w) > 1:
                    s = copy.copy(t)                                   # 따라가는 글과 따로 둔다
                    if fresh and self.gray is not None:
                        s.ref = crop16(self.gray, t.x, t.y, t.w, t.h)  # 지금 자리에서 본 모양
                        if s.ref is None or compare(t.ref, s.ref) == 'gone':
                            continue
                    self.spots.pop(k, None)
                    self.spots[k] = s
                    self.peek = None
        while len(self.spots) > 500:
            self.spots.pop(next(iter(self.spots)))
            self.peek = None

    def _recall(self, G, d):
        H, W = G.shape
        if self.peek is None or self.peek[0] != (H, W):          # 글자마다 점 24개만 먼저 견주어 거의 다 걸러 낸다
            here = [s for s in self.spots.values() if s.x >= 0 and s.y >= 0 and round(s.x) + round(s.w) <= W and round(s.y) + round(s.h) <= H]
            if not here:
                return False
            k = (np.arange(24) * 0.618) % 1
            at = np.array([(np.clip(s.y + (np.arange(24) + 0.5) / 24 * s.h, 0, H - 1), np.clip(s.x + k * s.w, 0, W - 1)) for s in here]).astype(np.int32)
            ref = np.array([[s.ref[min(15, int((i + 0.5) / 24 * 16)), min(s.ref.shape[1] - 1, int(k[i] * s.ref.shape[1]))] for i in range(24)] for s in here], np.float32)
            self.peek = (H, W), at[:, 0], at[:, 1], ref, here
        _, ys, xs, ref, here = self.peek
        close = np.abs(G[ys, xs] - ref).mean(1) < 32
        found = False
        for i in sorted(np.nonzero(close)[0], key=lambda i: -here[i].w):
            s = here[i]
            beyond = lambda a, b: 0 <= a and b < W and G[int(s.y):int(s.y + s.h), int(a):int(b)].std() > 25
            if beyond(s.x + s.w + 2, s.x + s.w + 0.6 * s.h + 2) or beyond(s.x - 0.6 * s.h - 2, s.x - 2):      # 더 긴 글의 일부다
                continue
            if not d[int(s.y) // TILE:int(s.y + s.h) // TILE + 1, int(s.x) // TILE:int(s.x + s.w) // TILE + 1].any():
                continue
            if any(overlap(s, t) > 0.3 for t in self.tracks if t.ok and t.lost < 3):
                continue
            if compare(s.ref, crop16(G, s.x, s.y, s.w, s.h)) != 'same' and (chase(G, s, s.x, s.y, 3, 3)[0] < 0.9 or re.search(r'\d', s.text) or changed(G, s)):
                continue
            t = Track(s.x, s.y, s.w, s.h)
            for n in ('ref', 'pic', 'f', 'bw', 'bh', 'fg', 'med', 'flat', 'side', 'lum', 'world', 'text', 'score', 'korean', 'ok'):
                setattr(t, n, getattr(s, n))
            t.id, t.vx, t.vy, t.move_at, t.lost, t.miss, t.wide, t.hot = next(ids), 0.0, 0.0, 0.0, 0, 0, False, False
            t.born, t.read_at, t.state, t.check = time.perf_counter(), self.at, 'same', bool(re.search(r'\d', s.text))
            self.tracks = [o for o in self.tracks if o.ok and o.lost < 3 or overlap(s, o) <= 0.3] + [t]
            found = True
        return found

    def _put(self, t, r, at, dt, shift, hit):
        _, x, y, s = r
        dx, dy = x - t.x, y - t.y
        t.lost, t.wide = 0, False
        if s == 1.0 and abs(dx) < 0.8 and abs(dy) < 0.8 and at - t.move_at > 0.25:
            t.state = 'maybe'                     # 제자리인데 배경이나 숫자가 바뀜
            return
        k = 0.75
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

    # ---- 그리기
    def _draw(self):
        """지금 자리에 번역을 그린다. 움직이는 글씨는 화면에 나올 때쯤의 자리로 조금 앞서 둔다."""
        with self.lock:
            self.redraw, self.turn = False, 0.0
            if not self.scr.native:
                self.moved()
                return
            now, moving = time.perf_counter(), False
            step = self.scr.step()
            seen = (np.ceil((now + 0.001 - self.at) / self.beat) + 1) * self.beat    # 지금 그리면 화면에 나올 때 (윈도우가 한 차례 묶어서 낸다)
            ahead = max(0, min(5, int(seen / step + 0.2)))                        # 그때 게임은 몇 화면 앞서 있나
            self.lag = ahead * step
            zones, zone = self._zones()
            self.zoned = bool(zones)
            for again in (1, 0):
                # 움직이는 곳은 글씨만이 아니라 그 둘레의 게임 화면까지 한 장으로 같이 그린다. 그래서 영어와 번역이 따로 놀지 않는다.
                turned, low, high = self.scr.turned, [], []
                for x0, y0, x1, y1, ax, ay in zones:
                    low.append((x0 + ax, y0 + ay, x1 - x0, y1 - y0, 0, 0, 0, 0, 0, 0, 0, 0, 2, 3, ax, ay))
                    moving |= bool(ax or ay)
                for b in self.blocks:
                    if not b.ko or not b.art:
                        continue
                    x, y, w, h = box(b.tracks)
                    t, (key, img, ox, oy) = b.tracks[0], b.art
                    k = w / b.bw
                    k = 1.0 if abs(k - 1) < 0.03 else k
                    ax = ay = 0
                    if t.id in zone:
                        ax, ay = zones[zone[t.id]][4:]
                        x, y = x + ax, y + ay
                    else:
                        x, y = round(x), round(y)
                    u, v, iw, ih = self.scr.slot(key, img)
                    g, flat = t.med, t.flat
                    if flat and t.hot and self.gray is not None:                  # 뒤의 바탕이 바뀌었으면 읽을 때의 색을 쓰지 않는다
                        flat = min(abs(p - q) for p, q in zip(around(self.gray, x - ax, y - ay, w, h), t.lum)) < 9
                    low.append((x - 3, y - 2, w + 7, h + 5, float(t.side and b.lines == 1), 0, 0, 0, g[2] / 255, g[1] / 255, g[0] / 255, float(flat), 0, 2, ax, ay))
                    tx, ty = x - 2 + ox * k, y - 1 + oy * k
                    high.append((tx, ty, iw * k, ih * k, u, v, iw, ih, 0, 0, 0, 0, 1, 0, 0, 0))
                if self.scr.turned == turned:                          # 글씨 판이 차서 비웠으면 자리를 처음부터 다시 받는다
                    break
        self.scr.paint(np.array(low + high, np.float32).reshape(-1, 16))
        if moving and ahead < 5:
            self.turn = max(self.at + (ahead + 1) * step - 2 * self.beat + 0.001, time.perf_counter() + 0.0005)

    def _widen(self, x0, y0, x1, y1):
        """단추나 칸이 경계에서 잘려 어긋나 보이지 않게, 안 움직이는 곳이 나올 때까지 칸을 넓힌다."""
        if self.trail is None:
            return x0, y0, x1, y1
        m = self.trail
        h, w = m.shape
        a, b, c, d = max(0, int(x0) // TILE), max(0, int(y0) // TILE), min(w - 1, int(x1) // TILE), min(h - 1, int(y1) // TILE)
        def out(line, at, step, end, far):
            """그쪽으로 조용한 줄이 나오는 곳. 다 움직이면 그중 가장 덜 움직이는 줄."""
            best, low = at, 1e9
            for i in range(far):
                j = at + step * i
                v = float(line(j).mean())
                if v < low * 0.8:
                    best, low = j, v
                if j == end or v < 0.4:
                    break
            return best
        a, c = out(lambda j: m[b:d + 1, j], a, -1, 0, 16), out(lambda j: m[b:d + 1, j], c, 1, w - 1, 16)
        b, d = out(lambda j: m[j, a:c + 1], b, -1, 0, 7), out(lambda j: m[j, a:c + 1], d, 1, h - 1, 7)
        return min(x0, a * TILE), min(y0, b * TILE), max(x1, (c + 1) * TILE), max(y1, (d + 1) * TILE)

    def _zones(self):
        """움직이는 글자들이 있는 칸. [(x0, y0, x1, y1, 앞서 그릴 거리)], {글자 번호: 칸}"""
        H, W = self.gray.shape if self.gray is not None else (1, 1)
        shown = {t.id for b in self.blocks if b.ko and b.art for t in b.tracks}
        out = []
        for t in self.tracks:
            if not t.ok or t.lost >= 3 or self.at - t.move_at > 0.25:
                continue
            mx, my = min(90, abs(t.vx) * 0.03) + 10, min(90, abs(t.vy) * 0.03) + 7
            r = [t.x - mx, t.y - my, t.x + t.w + mx, t.y + t.h + my]
            x0, y0, x1, y1 = (max(0, int(v) // TILE + k) for v, k in zip(r, (-6, -4, 6, 4)))
            if self.d is not None:                          # 멀리 둘레까지 다 움직이면 게임 속 글씨, 아니면 목록을 굴리는 중
                v = float((self.d[y0:y1 + 1, x0:x1 + 1] > 1).mean() > 0.85)
                t.world = v if t.world < 0 else 0.85 * t.world + 0.15 * v
            c = [*r, t.vx, t.vy, t.world, {t.id}]
            again = True
            while again:
                again = False
                for o in out:
                    u = [min(c[0], o[0]), min(c[1], o[1]), max(c[2], o[2]), max(c[3], o[3])]
                    touch = c[0] < o[2] and o[0] < c[2] and c[1] < o[3] and o[1] < c[3]
                    alike_v = abs(c[4] - o[4]) + abs(c[5] - o[5]) < 150
                    if touch or alike_v and c[6] < 0.5 and o[6] < 0.5 and (u[2] - u[0]) * (u[3] - u[1]) < 0.3 * W * H:
                        out.remove(o)
                        c = [*u, *((c if len(c[7]) >= len(o[7]) else o)[4:6]), min(c[6], o[6]), c[7] | o[7]]
                        again = True
                        break
            out.append(c)
        zones, zone = [], {}
        for x0, y0, x1, y1, vx, vy, world, ids_ in out:
            if not ids_ & shown:
                continue
            if world <= 0.5:
                x0, y0, x1, y1 = self._widen(x0, y0, x1, y1)
            hud = any(t.ok and t.lost < 3 and t.id not in ids_ and self.at - t.move_at > 0.25 and t.x < x1 and t.x + t.w > x0 and t.y < y1 and t.y + t.h > y0 for t in self.tracks)
            ax, ay = (round(max(-60, min(60, v * self.lag))) if world > 0.5 and not hud else 0 for v in (vx, vy))
            zone.update((i, len(zones)) for i in ids_)
            if world <= 0.5 and abs(vx) + abs(vy) > 30 and len(ids_) > 2:
                self.roll = (x0, y0, x1, y1), self.at
                if self.at - self.rolled > 0.12:
                    self.rolled = self.at
                    self.hurry.set()
            zones.append((max(0, round(x0)), max(0, round(y0)), min(W, round(x1)), min(H, round(y1)), ax, ay))
        return zones, zone

    def _view(self, b, at=None):
        x, y, w, h = box(b.tracks)
        t = b.tracks[0]
        moving = at is not None and at - t.move_at < 0.12
        pad = 2 if moving else 0
        img = self.img if self.scr is None or self.scr.native or self.scr.img is None else self.scr.img
        c = cover(img, x - pad, y - pad, w + 2 * pad, h + 2 * pad)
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

    def freeze(self):
        """고치기 화면에 쓸 지금 화면. 보이는 글마다 배경 그림도 만든다."""
        shot = self._shoot(0.5)
        with self.lock:
            if shot is None:
                return None
            self.img = shot[0]
            self.blocks = [b for b in self.blocks if self._view(b)]
            return self.img

    # ---- 찾기와 읽기 (뒤에서)
    def _snap(self):
        with self.lock:
            self.want = False
            self.scr.snap()
            snap = []
            for t in self.tracks:
                snap.append((t, Line(t.x, t.y, t.w, t.h)))
            self.shot = (self.gray, self.at, self.gen, snap)
        self.shot_ev.set()

    def _shoot(self, wait=0.3, area=None):
        """지금 화면과 글자들의 자리. area가 있으면 색 그림은 그 자리만 채워져 있다."""
        s = self.scr
        if not s:
            return None
        with self.shoot_lock:                          # 읽는 쪽과 고치기 화면이 같이 부를 수 있다
            self.shot, self.want = None, True
            self.shot_ev.clear()
            s.new.set()
            if not self.shot_ev.wait(wait):
                return None
            shot = self.shot
            if not shot:
                return None
            img = s.color(area)
        return None if img is None or img.shape[:2] != shot[0].shape else (img, *shot)

    def _reader(self):
        while not self.quit:
            gap, size, _, share = SPEED[self.cfg['speed']]
            try:
                if self.active and self.scr and self.gray is not None:
                    self.ocr.det_size = size if self.ocr.gpu else self.ocr.det_size
                    now = time.perf_counter()
                    if self.ask_at and now > self.ask_at:                  # 잠깐 기다렸다 물어보기로 한 글
                        self.ask_at = 0.0
                        self.rebuild()
                    area = self._plan(now, max(gap, self.cycle * ((1 / share - 1) if self.ocr.gpu else 1.2)))
                    if area is not False:
                        t0 = time.perf_counter()
                        done, took = self._scan(area), time.perf_counter() - t0
                        if done and area is None:
                            self.cycle = self.cycle * 0.7 + took * 0.3
                        elif done:
                            self.part_at = time.perf_counter() + took * (1 / share - 1)
                        self.errors = 0
            except Exception as e:
                self._trace()
                self.errors += (getattr(e, 'winerror', None) or 0) & 0xFFFFFFFF not in LOST      # 화면 쪽 장치가 사라진 것은 따라가기 쪽이 다시 잇는다
                if self.errors >= 3:                 # 그래픽 드라이버가 다시 켜진 경우 등
                    self.errors = 0
                    self._clear()
                    try:
                        self.ocr = OCR(self.model_dir, self.cfg.get('gpu', True), size)
                    except Exception:
                        time.sleep(3)
                time.sleep(0.3)
            self.hurry.wait(0.03 if self.ocr.gpu else 0.1)
            self.quit or time.sleep(0.005)

    def _plan(self, now, gap):
        """어디를 볼까: None 전체, (x, y, w, h) 그 자리만, False 쉬기. 화면이 그대로면 쉬어서 게임에 그래픽카드를 남겨 준다."""
        with self.lock:
            if self.heat is None:
                return False
            H, W = self.gray.shape
            fast = self.hurry.is_set()
            self.hurry.clear()
            hot = self.heat > 1
            want = [(t.x, t.y, t.w, t.h) for t in self.tracks if (t.state == 'maybe' and t.hot and self.at - t.read_at > 0.3) or t.check]
            if not hot.any() and not want:
                return False
            if now - self.full_at > max(gap, 1.0):
                return None
            if not fast and now < self.part_at:
                return False
            if self.roll and self.at - self.roll[1] < 0.3 and self.ocr.gpu:       # 목록을 굴리는 중이면 그 칸만 자주 본다
                x0, y0, x1, y1 = self.roll[0]
                for pw, ph in PATCH:
                    if x1 - x0 <= pw < W and y1 - y0 <= ph < H:
                        return int(max(0, min(W - pw, (x0 + x1 - pw) / 2))), int(max(0, min(H - ph, (y0 + y1 - ph) / 2))), pw, ph
            new = hot & (self.usual < 0.5)
            ys, xs = np.nonzero(new)
            if len(xs):
                want.append((xs.min() * TILE, ys.min() * TILE, (xs.max() - xs.min() + 1) * TILE, (ys.max() - ys.min() + 1) * TILE))
            if want:
                x0, y0 = min(a[0] for a in want) - 24, min(a[1] for a in want) - 16
                x1, y1 = max(a[0] + a[2] for a in want) + 24, max(a[1] + a[3] for a in want) + 16
                for pw, ph in PATCH if self.ocr.gpu else ():
                    if x1 - x0 <= pw < W and y1 - y0 <= ph < H:
                        return int(max(0, min(W - pw, (x0 + x1 - pw) / 2))), int(max(0, min(H - ph, (y0 + y1 - ph) / 2))), pw, ph
            if fast and now - self.full_at > 0.06:
                return None
            return None if now - self.full_at > gap else False

    def _scan(self, area=None):
        with self.lock:
            if self.heat is None:
                return False
            hot, heat, full = self.heat > 1, self.heat.copy(), self.full_at
            if area is None:
                self.usual = self.usual * 0.8 + hot * 0.2
                self.heat[:] = 0
                self.full_at = time.perf_counter()
            else:
                x, y, w, h = area
                self.heat[y // TILE:(y + h) // TILE + 1, x // TILE:(x + w) // TILE + 1] = 0
        shot = self._shoot(area=area)
        if shot is None:                                # 못 받았으면 바뀐 자리를 잊지 않고 다시 본다
            with self.lock:
                if self.heat is not None and self.heat.shape == heat.shape:
                    self.heat, self.full_at = np.maximum(self.heat, heat), full
            return False
        self.scans += 1
        img, G, at, gen, snap = shot
        self.snapped = snap
        H, W = img.shape[:2]
        zones = [(a * W, b * H, c * W, d * H) for a, b, c, d in self.cfg['zones']]
        inside = lambda b: any(zx <= b.x + b.w / 2 <= zx + zw and zy <= b.y + b.h / 2 <= zy + zh for zx, zy, zw, zh in zones)
        if area:                                       # 이 자리에 다 들어온 글만 다룬다
            ax, ay, aw, ah = area
            here = lambda l: l.x >= ax + 3 and l.y >= ay + 3 and l.x + l.w <= ax + aw - 3 and l.y + l.h <= ay + ah - 3
            snap = [(t, l) for t, l in snap if l.x < ax + aw and l.x + l.w > ax and l.y < ay + ah and l.y + l.h > ay]
            edge = [l for t, l in snap if not here(l)]
            snap = [(t, l) for t, l in snap if here(l)]
        keep, redo, out = [], [], {t.id for t, l in snap if inside(l)}
        for t, l in snap:
            old = at - t.read_at > 1.0
            if t.id in out:
                continue
            if not t.ok and old and t.hot and not t.korean:             # 글이 아닌 것이 자리를 계속 차지하지 않게
                redo.append((t, l))
                continue
            if t.check or (t.ok and old and t.hot and re.search(r'\d', t.text)):   # 숫자는 바뀐 듯하면 다시 읽어 확인한다
                t.check = True
                redo.append((t, l))
                continue
            s = compare(t.ref, crop16(G, l.x, l.y, l.w, l.h))
            if s == 'same' or (t.ok and at - t.move_at < 0.3 and at - t.read_at < 0.5 and not t.lost):
                keep.append((t, l))
            else:
                redo.append((t, l))
        found = []
        for b in join_words(self.ocr.find(img, area)):
            if not inside(b) and not (area and (not here(b) or any(overlap(b, l) > 0.3 for l in edge))):
                found.append(b)
        for t, l in keep[:]:                           # 앞뒤가 잘린 채 잡혔던 글은 넓게 다시 읽는다
            if t.ok and at - t.read_at > 0.3 and any(alike(b, l, 0.8) and (b.w > l.w + max(6, 0.5 * l.h) or b.h > l.h * 1.2 + 2) for b in found):
                keep.remove((t, l))
                redo.append((t, l))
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
                return False
            out = set()
            for t, l in redo:
                if t.id in seen:
                    t.miss = 0
                elif at - t.read_at > 0:
                    t.miss += 1
                    if t.miss >= (3 if t.ok else 1):
                        out.add(t.id)
            if out:
                self._spot([t for t in self.tracks if t.id in out and self.at - t.move_at > 0.3])
                self.tracks = [t for t in self.tracks if t.id not in out]
            self._dedupe()
            self._spot([t for t in self.tracks if not t.lost and not t.check and t.state == 'same' and self.at - t.move_at > 0.4], True)
            self.rebuild()
        return True

    def _dedupe(self):
        ok = [t for t in self.tracks if t.ok and not t.lost]
        out = set()
        for i, a in enumerate(ok):
            for b in ok[i + 1:]:
                if a.id not in out and b.id not in out and overlap(a, b) > 0.6:
                    out.add(min((a, b), key=lambda t: (t.read_at, t.id)).id)
        if out:
            self.tracks = [t for t in self.tracks if t.id not in out]

    def _mend(self, b, olds):
        """어두워지거나 가려져 반만 읽힌 글을 조금 전에 다 읽어 둔 글로 채운다."""
        if b.korean or len(b.text) < 3 or self.tr.has(b.text):
            return
        ws = re.findall("[A-Za-z']+", b.text)
        if b.score > 0.85 and ws and known(ws[0]) and known(ws[-1]):      # 또렷하고 잘린 낱말도 없으면 정말 바뀐 글이다 (Unequip -> Equip)
            return
        for x, y, w, h, text, when, score in self.past[::-1]:
            if re.search(r'\d', b.text) or re.search(r'\d', text):      # 숫자는 지어내지 않는다
                continue
            if (0.6 < b.h / h < 1.5 and abs((b.y + b.h / 2) - (y + h / 2)) < 0.35 * h and b.x > x - 0.6 * h and b.x + b.w < x + w + 0.6 * h
                    and b.w < w * 0.95 and inside_text(b.text, text)):
                b.x, b.y, b.w, b.h, b.text, b.score = int(x), int(y), int(w), int(h), text, score
                b.thumb = None
                return

    def _merge(self, img, G, at, gen, part, olds, drop, guess):
        """읽은 글자를 지금 따라가고 있는 글자들과 합친다. 읽는 사이 움직인 만큼은 옮겨 준다."""
        if not part and not drop:
            return
        prep = []
        for b in part:
            self._mend(b, olds)
            if not b.korean:
                was, b.text = b.text, self.tr.mend(b.text)
                more = len(b.text) - len(was)
                if 0 < more < 4 and len(was) > 3:                          # 빠진 글자를 채웠으면 그만큼 자리도 넓힌다
                    wide = int(more * b.w / len(was) + 0.3 * b.h)
                    if b.text.lower().endswith(was.lower()):
                        x = max(0, b.x - wide)
                        b.w, b.x = b.w + b.x - x, x
                    elif b.text.lower().startswith(was.lower()):
                        b.w = min(G.shape[1] - b.x, b.w + wide)
            if not b.korean and len(b.text) < 4 and b.text.isupper() and b.w < 0.5 * b.h * len(b.text):      # ON의 N만 잡힌 칸: 버리고 다시 찾는다
                with self.lock:
                    if self.heat is not None:
                        self.heat[int(b.y) // TILE:int(b.y + b.h) // TILE + 1, int(b.x) // TILE:int(b.x + b.w) // TILE + 1] = 255
                continue
            ok = not b.korean and (worth(b.text, b.score) or (b.score > 0.6 and self.tr.has(b.text)))
            prep.append((b, ok, crop16(G, b.x, b.y, b.w, b.h), picture(G, b.x, b.y, b.w, b.h), ink(img, b.x, b.y, b.w, b.h) if ok else (255, 255, 255), ground(img, b.x, b.y, b.w, b.h) if ok else ((0, 0, 0), False, False)))
        with self.lock:
            if gen != self.gen:
                return
            live = {t.id for t in self.tracks}
            drop = set(drop)
            fast = [(t, l) for t, l in self.snapped if t.ok and not t.lost and t.id in live and self.at - t.move_at < 0.3]
            for b, ok, ref, (pic, f), fg, (med, flat, side) in prep:
                same = None
                near = [(t, l) for t, l in olds if t.id in live and t.id not in drop and alike(b, l, 0.5)]
                for t, l in near:
                    if same is None and t.ok == ok and same_text(t.text, b.text):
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
                    if ok:
                        t.fg = fg if max(abs(p - q) for p, q in zip(fg, t.fg)) > 40 else t.fg      # 색이 조금씩 떨리지 않게
                        t.med, t.flat, t.side, t.lum = med, flat, side, around(G, b.x, b.y, b.w, b.h)
                    t.miss, t.score, t.hot = 0, max(t.score, b.score), False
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
                    o, l = min(fast, key=lambda o: abs(o[1].x - b.x) * 0.5 + abs(o[1].y - b.y))
                    dx, dy, t.vx, t.vy, t.move_at = o.x - l.x, o.y - l.y, o.vx, o.vy, o.move_at
                else:
                    dx = dy = t.vx = t.vy = t.move_at = 0.0
                t.x, t.y = t.x + dx, t.y + dy
                t.text, t.score, t.korean, t.ok = b.text, b.score, b.korean, ok
                t.id, t.ref, t.pic, t.f, t.bw, t.bh, t.fg, t.med, t.flat, t.side, t.lum, t.world = next(ids), ref, pic, f, t.w, t.h, fg, med, flat, side, around(G, b.x, b.y, b.w, b.h), -1.0
                t.born, t.read_at, t.lost, t.miss, t.wide, t.hot = time.perf_counter(), at, 0, 0, self.at > at, False
                # 숫자는 모양이 비슷해서, 기억으로 먼저 띄우고 한 번은 다시 읽어 확인한다
                t.state, t.check = 'same', guess and bool(re.search(r'\d', b.text))
                if fast and not near and ok:                                 # 같이 움직이는 글인지 가만히 있는 글인지 지금 화면에서 확인한다
                    s = max((chase(self.gray, t, *p, 5, 5) for p in ((t.x, t.y), (float(b.x), float(b.y)))), key=lambda a: a[0])
                    if s[0] > 0.75:
                        t.x, t.y, t.wide = s[1], s[2], False
                        if abs(t.x - b.x) + abs(t.y - b.y) < 1.5:
                            t.vx = t.vy = t.move_at = 0.0
                self.tracks.append(t)
            self.tracks = [t for t in self.tracks if t.id not in drop]
            self.rebuild()

    def _art(self, k, b):
        if len(self.arts) > 800:
            self.arts = {}
        self.arts[k] = (k, *self.letters(b))

    def _artist(self):
        """번역 글씨 그림을 그린다. 그리는 동안에도 따라가기는 멈추지 않는다."""
        while not self.quit:
            self.art_ev.wait(1)
            self.art_ev.clear()
            while self.todo and not self.quit:
                with self.lock:
                    if not self.todo:
                        break
                    k, b = self.todo.popitem()
                try:
                    with self.art_busy:
                        self._art(k, b)
                except Exception:
                    self._trace()
                    continue
                with self.lock:
                    b.art, self.redraw = self.arts.get(k), True
                    if self.scr:
                        self.scr.new.set()

    def rebuild(self):
        """글자는 그대로 두고 번역만 다시 붙인다. 번역이 오면 바로 부른다."""
        with self.lock:
            if self.gray is None:
                return
            now = time.perf_counter()
            old = {b.key: b for b in self.blocks}
            here = [t for t in self.tracks if t.lost < 3]
            eng = [t for t in here if not t.korean and re.search('[A-Za-z]', t.text)]
            for t in eng:
                t.ok = worth(t.text, t.score) or (t.score > 0.6 and self.tr.has(t.text))
            good = [t for t in eng if t.ok]
            loose = [t for t in eng if not t.ok and len(t.text) > 1]
            still = lambda t: self.at - t.move_at > 0.3
            def beside(b, g, x, y):
                if all(t.side for t in g):                                        # 단추 글씨는 가운데
                    return 'center'
                return 'left' if any(t.id not in b.key and still(t) == still(g[0]) and abs(t.x - x) <= max(4, 0.45 * b.lh) and abs(t.y - y) < 5 * b.lh for t in here) else 'center'
            blocks, todo = [], {}
            for rows in paragraphs(good) + [[[t]] for t in loose]:                 # 뒤의 것은 고치기 화면에서만 보인다
                g = [t for r in rows for t in r]
                b, x, y = Block(), *box(g)[:2]
                b.key, b.tracks = tuple(t.id for t in g), g
                b.bw, b.bh = box(g)[2:]
                b.lh, b.lines, b.fg = sum(t.h for t in g) / len(g), len(rows), max(g, key=lambda t: t.w).fg
                m = max(g, key=lambda t: t.w).med                                 # 밝은 바탕의 어두운 글씨에는 테두리를 두르지 않는다
                lf = b.fg[0] * .3 + b.fg[1] * .59 + b.fg[2] * .11
                b.line = lf > 95 and float(m[2]) * .3 + float(m[1]) * .59 + float(m[0]) * .11 - lf < 80
                b.en = clean(' '.join(t.text for t in g))
                sure = all(t.score > 0.92 or now - t.born > 0.25 for t in g)       # 또렷하게 읽혔으면 바로 물어본다
                b.ko = self.tr.lookup(b.en, ask=sure) if g[0].ok else None
                if b.ko is None and g[0].ok and not sure:
                    self.ask_at = now + 0.26
                o = old.get(b.key)
                if o:                                                             # 같은 글이면 정렬과 크기를 바꾸지 않는다
                    b.align = o.align if o.align == 'left' or len(rows) > 1 else beside(b, g, x, y)
                    if abs(o.bw - b.bw) < 0.03 * b.bw + 1:
                        b.bw, b.bh, b.lh = o.bw, o.bh, o.lh
                elif len(rows) > 1:
                    b.align = 'left' if max(r[0].x for r in rows) - x < 0.5 * b.lh else 'center'
                else:
                    b.align = beside(b, g, x, y)
                b.art, b.view = None, o.view if o else ((x - 2, y - 1, b.bw + 4, b.bh + 2), None, 0)
                if self.scr is None:
                    return
                if self.scr.native and self.paused:
                    if b.view[1] is None and not self._view(b):
                        continue
                elif self.scr.native:
                    if b.ko:
                        k = (b.ko, round(b.bw), round(b.bh), round(b.lh), b.lines, b.align, b.fg, b.line, self.cfg['size'])
                        if k not in self.arts and time.perf_counter() - now < 0.004 and self.art_busy.acquire(False):
                            try:                                               # 몇 개는 바로 그리고, 많으면 _artist가 이어서 그린다
                                self._art(k, b)
                            finally:
                                self.art_busy.release()
                        b.art = self.arts.get(k)
                        if not b.art:
                            b.art = o.art if o else None
                            todo[k] = b
                elif not (o and o.view[1] is not None and all(t.state == 'same' for t in g) and o.view[2] == 0 and abs(o.rect[0] - x + 2) < 2 and abs(o.rect[1] - y + 1) < 2) and not self._view(b, self.at):
                    continue
                blocks.append(b)
            self.blocks, self.redraw, self.todo = blocks, True, todo
            if todo:
                self.art_ev.set()
            if self.scr:
                self.scr.new.set()
        if self.paused or not self.native:
            self.emit(blocks)
