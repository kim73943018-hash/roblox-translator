"""로블록스 화면 번역기"""
import ctypes, json, os, sys, threading, time
from ctypes import wintypes
import numpy as np
import win32con, win32gui
from PySide6.QtCore import Qt, QObject, QPointF, QRect, QRectF, QTimer, Signal
from PySide6.QtGui import QColor, QFont, QFontDatabase, QFontMetricsF, QGuiApplication, QIcon, QImage, QPainter, QPainterPath, QPen, QPixmap, QRegion
from PySide6.QtWidgets import (QApplication, QCheckBox, QComboBox, QFrame, QGridLayout, QHBoxLayout, QLabel, QLineEdit,
                               QMenu, QPushButton, QSlider, QSystemTrayIcon, QVBoxLayout, QWidget)

FROZEN = getattr(sys, 'frozen', False)
RES = getattr(sys, '_MEIPASS', os.path.dirname(os.path.abspath(__file__)))
DATA = os.path.join(os.path.expanduser('~'), 'Documents', 'RobloxTranslator', 'data') if FROZEN else os.path.join(RES, 'data')
sys.path.insert(0, RES)
from engine import Engine, client_rect, SPEED
from translate import Translator
from online import Online
try:
    import boot                                    # 나눠 준 번역기에만 있다. 스스로 새 버전으로 바꾼다
except ImportError:
    boot = None
if FROZEN:
    boot = None

VK = {**{'F%d' % i: 0x6F + i for i in range(1, 11)}, 'Insert': 0x2D, 'Home': 0x24, 'End': 0x23, 'Page Up': 0x21, 'Page Down': 0x22}
DEFAULT = {'speed': '보통', 'size': 100, 'zones': [], 'keys': {'toggle': 'F6', 'edit': 'F7', 'words': 'F8'}, 'gpu': True}
CSS = '''
* { font-family: "Malgun Gothic"; font-size: 14px; color: #EDEFF5; }
QWidget#main { background: #17191F; }
QLineEdit, QComboBox { background: #262A35; border: 2px solid #333847; border-radius: 8px; padding: 8px 10px; selection-background-color: #3D8BFF; }
QLineEdit:focus, QComboBox:focus { border-color: #3D8BFF; }
QComboBox QAbstractItemView { background: #262A35; selection-background-color: #3D8BFF; }
QPushButton { background: #333847; border: 0; border-radius: 8px; padding: 9px 16px; font-weight: 700; }
QPushButton:hover { background: #404659; }
QPushButton#go { background: #2F7BF0; } QPushButton#go:hover { background: #4A90FF; }
QPushButton#power { font-size: 18px; border-radius: 12px; padding: 12px 30px; background: #333847; }
QPushButton#power:checked { background: #18A558; }
QCheckBox::indicator { width: 20px; height: 20px; border-radius: 5px; background: #10131A; border: 2px solid #4A5063; }
QCheckBox::indicator:checked { background: #3D8BFF; border-color: #3D8BFF; }
QSlider::groove:horizontal { height: 6px; background: #333847; border-radius: 3px; }
QSlider::handle:horizontal { width: 20px; margin: -7px 0; border-radius: 10px; background: #3D8BFF; }
QScrollBar:vertical { background: transparent; width: 10px; } QScrollBar::handle:vertical { background: #3A4050; border-radius: 5px; min-height: 30px; }
QScrollBar::add-line, QScrollBar::sub-line { height: 0; } QScrollBar::add-page, QScrollBar::sub-page { background: transparent; }
QFrame#pop { background: #1B1E27; border: 2px solid #3D8BFF; border-radius: 12px; }
'''


class Config(dict):
    def __init__(self):
        super().__init__(json.loads(json.dumps(DEFAULT)))
        self.path = os.path.join(DATA, 'settings.json')
        try:
            with open(self.path, encoding='utf-8') as f:
                d = json.load(f)
            self['keys'].update(d.pop('keys', {}))
            self.update({k: v for k, v in d.items() if k in DEFAULT})
        except (OSError, ValueError, AttributeError):
            pass
        if self['speed'] not in SPEED:
            self['speed'] = '보통'

    def save(self):
        os.makedirs(DATA, exist_ok=True)
        with open(self.path, 'w', encoding='utf-8') as f:
            json.dump({k: v for k, v in self.items() if k in DEFAULT}, f, ensure_ascii=False, indent=1)


class Bus(QObject):
    blocks = Signal(object)
    moved = Signal()
    words = Signal()
    net = Signal()
    hotkey = Signal(str)


class Hotkeys(threading.Thread):
    """게임이나 번역기가 앞에 있을 때만 키를 잡는다. 스튜디오 F7, F8은 그대로 쓸 수 있다."""
    def __init__(self, cfg, bus):
        super().__init__(daemon=True)
        self.cfg, self.bus, self.want, self.stale = cfg, bus, False, False

    def run(self):
        u, msg, on = ctypes.windll.user32, wintypes.MSG(), False
        names = ['toggle', 'edit', 'words']
        while True:
            if on and (not self.want or self.stale):
                for i in range(3):
                    u.UnregisterHotKey(None, i + 1)
                on = False
            self.stale = False
            if self.want and not on:
                for i, n in enumerate(names):
                    u.RegisterHotKey(None, i + 1, 0x4000, VK.get(self.cfg['keys'][n], 0))
                on = True
            while u.PeekMessageW(ctypes.byref(msg), None, 0, 0, 1):
                if msg.message == 0x0312:
                    self.bus.hotkey.emit(names[msg.wParam - 1])
            time.sleep(0.03)


def layout_text(font, text, width):
    """한국어 줄바꿈: 띄어쓰기에서 자르고, 안 되면 글자에서 자른다."""
    fm, lines, cur = QFontMetricsF(font), [], ''
    for word in text.split(' '):
        t = (cur + ' ' + word).strip()
        if fm.horizontalAdvance(t) <= width or not cur:
            cur = t
        else:
            lines.append(cur)
            cur = word
    lines.append(cur)
    return lines, fm


def letters(b, family, percent):
    """번역 글씨 그림. (그림, 왼쪽, 위) 바탕 칸의 왼쪽 위에서 잰 자리"""
    w, h = b.bw + 4, b.bh + 2
    big = b.lh * 0.82 * percent / 100
    f = QFont(family)
    def lay(size):
        f.setPixelSize(max(1, int(size)))
        lines, fm = layout_text(f, b.ko, w - 2 if b.lines > 1 else 1e9)
        step = fm.height() * 0.95
        return max(fm.horizontalAdvance(s) for s in lines) <= w + 2 and step * len(lines) <= max(h, step) + 3, lines, fm, step
    lo, hi = 0, max(0, int(np.ceil(big - 12)))        # 칸에 들어가는 가장 큰 글씨. 1씩 줄이지 않고 반씩 좁혀 찾는다
    while lo < hi:
        mid = (lo + hi) // 2 if lo else 0
        if lay(big - mid)[0]:
            hi = mid
        else:
            lo = mid + 1
    size = big - lo
    _, lines, fm, step = lay(size)
    path = QPainterPath()
    top = (h - step * len(lines)) / 2 + fm.ascent() * 0.97 + b.lh * 0.05
    for i, s in enumerate(lines):
        sx = 0.28 * b.lh if b.align == 'left' else (w - fm.horizontalAdvance(s)) / 2
        path.addText(sx, top + i * step, f, s)
    fg, m = QColor(*b.fg), 4
    r = path.boundingRect().adjusted(-m, -m, m, m).toAlignedRect()
    img = QImage(r.size(), QImage.Format_ARGB32_Premultiplied)
    img.fill(Qt.transparent)
    p = QPainter(img)
    p.setRenderHint(QPainter.Antialiasing)
    p.translate(-r.topLeft())
    if fg.red() * .3 + fg.green() * .59 + fg.blue() * .11 > 95:
        p.strokePath(path, QPen(QColor(12, 12, 18, 215), max(2.0, size * 0.13), Qt.SolidLine, Qt.RoundCap, Qt.RoundJoin))
    p.fillPath(path, fg)
    p.end()
    return img, float(r.x()), float(r.y())


def letters_raw(b, family, percent):
    img, x, y = letters(b, family, percent)
    a = np.frombuffer(img.constBits(), np.uint8).reshape(img.height(), img.bytesPerLine() // 4, 4)[:, :img.width()].copy()
    return a, x, y


class Editor(QFrame):
    def __init__(self, ov):
        super().__init__(ov)
        self.ov = ov
        self.setObjectName('pop')
        self.setAttribute(Qt.WA_NoMousePropagation)
        self.en, self.ko = QLineEdit(), QLineEdit()
        self.ko.setStyleSheet('font-size: 18px; font-weight: 700;')
        self.word, self.share = QCheckBox('다른 문장 속에서도 이 말로'), QCheckBox('친구들한테도 보내기')
        self.share.setVisible(bool(ov.app.net.owner))
        save, keep, undo = QPushButton('저장'), QPushButton('영어 그대로'), QPushButton('자동 번역으로')
        save.setObjectName('go')
        for b, f in ((save, self.save), (keep, self.keep), (undo, self.undo)):
            b.clicked.connect(f)
            b.setFocusPolicy(Qt.NoFocus)
        self.ko.returnPressed.connect(self.save)
        self.en.returnPressed.connect(self.save)
        v, h = QVBoxLayout(self), QHBoxLayout()
        v.setContentsMargins(16, 16, 16, 16)
        v.setSpacing(10)
        for w in (self.en, self.ko, self.word, self.share):
            v.addWidget(w)
        for b in (save, keep, undo):
            h.addWidget(b)
        v.addLayout(h)
        self.setFixedWidth(420)
        self.hide()

    def open(self, block, rect):
        self.src = block.en
        m = self.ov.app.tr.get_mine(block.en)
        self.en.setText(block.en)
        self.ko.setText(block.ko or '')
        self.word.setChecked(bool(m and m.get('word')))
        self.share.setChecked(bool(m and m.get('share')))
        self.adjustSize()
        x = min(max(8, rect.x()), self.ov.width() - self.width() - 8)
        y = rect.bottom() + 8
        if y + self.height() > self.ov.height() - 8:
            y = max(8, rect.top() - self.height() - 8)
        self.move(int(x), int(y))
        self.show()
        self.raise_()
        self.ko.setFocus()
        self.ko.selectAll()

    def save(self):
        QGuiApplication.inputMethod().commit()      # 쓰던 한글 마지막 글자까지 넣는다
        if not self.ko.text().strip():
            self.ko.setFocus()
            return
        self.hide()
        self.ov.app.tr.set_mine(self.en.text(), self.ko.text(), self.word.isChecked(), self.share.isChecked())
        self.ov.setFocus()

    def keep(self):
        self.hide()
        self.ov.app.tr.set_mine(self.en.text(), '')

    def undo(self):
        self.hide()
        self.ov.app.tr.del_mine(self.src)


class Overlay(QWidget):
    def __init__(self, app):
        super().__init__(None, Qt.FramelessWindowHint | Qt.WindowStaysOnTopHint | Qt.Tool | Qt.WindowDoesNotAcceptFocus)
        self.app, self.blocks, self.edit, self.cache = app, [], False, {}
        self.drawn, self.wide, self.hold, self.views, self.top_at = {}, {}, [], [], 0.0
        self.setAttribute(Qt.WA_TranslucentBackground)
        self.setAttribute(Qt.WA_ShowWithoutActivating)
        self.setMouseTracking(True)
        self.setWindowTitle('RobloxTranslatorOverlay')
        self.drag, self.hover, self.still = None, None, None
        self.ed = Editor(self)
        self.done = QPushButton('끝내기 (Esc)', self)
        self.done.setObjectName('go')
        self.done.setFocusPolicy(Qt.NoFocus)
        self.done.clicked.connect(lambda: self.set_edit(False))
        self.done.hide()
        self.click_through(True)

    def click_through(self, on):
        h = int(self.winId())
        s = win32gui.GetWindowLong(h, win32con.GWL_EXSTYLE)
        both = win32con.WS_EX_TRANSPARENT | win32con.WS_EX_NOACTIVATE
        s = (s | both | win32con.WS_EX_LAYERED) if on else (s & ~both)
        win32gui.SetWindowLong(h, win32con.GWL_EXSTYLE, s)

    def follow(self, rect, under=0):
        """게임 창에 딱 맞춘다. 좌표는 실제 픽셀이다."""
        flags = win32con.SWP_NOACTIVATE | win32con.SWP_NOOWNERZORDER
        me = int(self.winId())
        l, t, r, b = win32gui.GetWindowRect(me)
        if under:                                 # 단어장 창 바로 아래에 둬서 고치면서 볼 수 있게
            win32gui.SetWindowPos(me, win32con.HWND_NOTOPMOST, *rect, flags)
            win32gui.SetWindowPos(me, under, *rect, flags)
        elif (l, t, r - l, b - t) != tuple(rect) or (not self.edit and time.time() - self.top_at > 0.5):
            self.top_at = time.time()
            win32gui.SetWindowPos(me, win32con.HWND_TOPMOST, *rect, flags)

    def set_blocks(self, blocks):
        self.blocks = blocks
        self.repaint_changed()

    def repaint_changed(self):
        """바뀐 자리만 다시 그린다."""
        self.views = [(b, b.view) for b in self.blocks]        # 그리는 동안 따라가기가 값을 바꿔도 섞이지 않게
        if self.edit:
            self.update()
            return
        s = 1 / self.dpr()
        now = {(b.key, b.ko, b.fg, id(v)): v[0] for b, v in self.views if b.ko}
        reg = QRegion()
        for k in now.keys() ^ self.drawn.keys():
            x, y, w, h = now.get(k) or self.drawn[k]
            m = 0.3 * h + 6
            wide = self.wide.get(k[:3], 0)
            reg += QRect(int((x - m - wide) * s), int((y - m) * s), int((w + 2 * m + 2 * wide) * s) + 2, int((h + 2 * m) * s) + 2)
        self.drawn = now
        self.hold = self.views                             # id()가 다시 쓰이지 않게 잡아 둔다
        if not reg.isEmpty():
            self.update(reg)

    def set_edit(self, on, back=True):
        if on == self.edit:
            return
        eng = self.app.engine
        if on and not (eng.hwnd and eng.active):
            return
        if on:
            i = eng.freeze()                      # 고치는 동안은 화면을 멈춘 그림으로 보여준다
            if i is None:
                return
        self.edit = eng.paused = on
        self.ed.hide()
        self.hover = self.drag = self.still = None
        self.done.setVisible(on)
        if on:
            self.still = QImage(i.tobytes(), i.shape[1], i.shape[0], i.shape[1] * 3, QImage.Format_BGR888).copy()
            self.set_blocks(eng.blocks)
        self.setWindowFlag(Qt.WindowDoesNotAcceptFocus, not on)
        self.show()
        self.click_through(not on)
        if not (eng.hwnd and win32gui.IsWindow(eng.hwnd)):
            self.hide()
            return
        self.follow(client_rect(eng.hwnd))
        if on:
            self.done.adjustSize()
            self.done.move(self.width() // 2 - self.done.width() // 2, 14)
            self.activateWindow()
            try:
                win32gui.SetForegroundWindow(int(self.winId()))
            except Exception:
                pass
            self.setFocus()
        else:
            if eng.native:
                self.hide()
            if back:
                try:
                    win32gui.SetForegroundWindow(eng.hwnd)
                except Exception:
                    pass
        self.update()

    # ---- 그리기
    def dpr(self):
        return self.devicePixelRatioF()

    def fit(self, b):
        """번역 글씨를 그림으로 미리 만들어 둔다. 움직일 때는 자리만 옮겨 그린다."""
        k = (b.ko, round(b.bw), round(b.bh), round(b.lh), b.lines, b.align, b.fg, self.app.cfg['size'])
        if k in self.cache:
            return self.cache[k]
        img, x, y = letters(b, self.app.family, self.app.cfg['size'])
        out = (QPixmap.fromImage(img), x, y, b.bw + 4)
        if len(self.cache) > 600:
            self.cache.clear()
        self.cache[k] = out
        return out

    def paintEvent(self, ev):
        p = QPainter(self)
        p.setRenderHints(QPainter.Antialiasing | QPainter.TextAntialiasing | QPainter.SmoothPixmapTransform)
        s = 1 / self.dpr()
        p.save()
        p.scale(s, s)
        if self.edit:
            full = QRectF(0, 0, self.width() / s, self.height() / s)
            if self.still:
                p.drawImage(full, self.still)
            p.fillRect(full, QColor(0, 0, 0, 80))
        area = QRectF(ev.region().boundingRect())
        area = QRectF(area.x() / s, area.y() / s, area.width() / s, area.height() / s)
        if len(self.wide) > 2000:
            self.wide.clear()
        for b, (rect, patch, pad) in self.views:
            r = QRectF(*rect)
            if b.ko:
                text, ox, oy, bw = self.fit(b)
                k = (rect[2] - 2 * pad) / bw
                k = 1.0 if abs(k - 1) < 0.03 else k
                over = max(0.0, text.width() * k - rect[2])
                self.wide[b.key, b.ko, b.fg] = over
                if not area.intersects(r.adjusted(-over - 8, -12, over + 8, 12)):
                    continue
                ph, pw = patch.shape[:2]
                img = QImage(patch.data, pw, ph, pw * 3, QImage.Format_BGR888)
                clip = QPainterPath()
                clip.addRoundedRect(r, 4, 4)
                p.save()
                p.setClipPath(clip, Qt.IntersectClip)
                p.drawImage(r, img)
                p.restore()
                p.drawPixmap(QRectF(r.x() + pad + ox * k, r.y() + pad + oy * k, text.width() * k, text.height() * k), text, QRectF(text.rect()))
            if self.edit:
                hot = b is self.hover
                mine = self.app.tr.get_mine(b.en) is not None
                p.setBrush(QColor(61, 139, 255, 70) if hot else Qt.NoBrush)
                p.setPen(QPen(QColor('#FFC93D') if mine else QColor('#3D8BFF') if b.ko else QColor('#B8BECC'), 2))
                p.drawRoundedRect(r.adjusted(-3, -3, 3, 3), 5, 5)
        if self.edit:
            for z in self.zones():
                p.setPen(QPen(QColor('#FF4D5E'), 2, Qt.DashLine))
                p.setBrush(QColor(255, 77, 94, 45))
                p.drawRect(z)
                c = self.cross(z)
                p.setPen(Qt.NoPen)
                p.setBrush(QColor('#FF4D5E'))
                p.drawRoundedRect(c, 6, 6)
                p.setPen(QPen(Qt.white, 3))
                p.drawLine(c.topLeft() + QPointF(8, 8), c.bottomRight() - QPointF(8, 8))
                p.drawLine(c.topRight() + QPointF(-8, 8), c.bottomLeft() + QPointF(8, -8))
            if self.drag and self.drag[1]:
                p.setPen(QPen(QColor('#FF4D5E'), 2))
                p.setBrush(QColor(255, 77, 94, 60))
                p.drawRect(QRectF(self.drag[0], self.drag[1]).normalized())
        p.restore()

    # ---- 고치기 화면
    def zones(self):
        W, H = self.width() * self.dpr(), self.height() * self.dpr()
        return [QRectF(a * W, b * H, c * W, d * H) for a, b, c, d in self.app.cfg['zones']]

    @staticmethod
    def cross(z):
        return QRectF(z.right() - 32, z.top() + 4, 28, 28)

    def at(self, pos):
        return next((b for b in self.blocks if QRectF(*b.rect).adjusted(-4, -4, 4, 4).contains(pos)), None)

    def mousePressEvent(self, e):
        if not self.edit:
            return
        pos = e.position() * self.dpr()
        for i, z in enumerate(self.zones()):
            if self.cross(z).contains(pos):
                del self.app.cfg['zones'][i]
                self.app.cfg.save()
                self.update()
                return
        b = self.at(pos)
        if b:
            s = 1 / self.dpr()
            x, y, w, h = b.rect
            self.ed.open(b, QRect(int(x * s), int(y * s), int(w * s), int(h * s)))
        elif self.ed.isVisible():
            self.ed.hide()
        else:
            self.drag = [pos, None]
        self.update()

    def mouseMoveEvent(self, e):
        if not self.edit:
            return
        pos = e.position() * self.dpr()
        if self.drag:
            self.drag[1] = pos
        hot = self.at(pos)
        if hot is not self.hover or self.drag:
            self.hover = hot
            self.setCursor(Qt.PointingHandCursor if hot else Qt.CrossCursor)
            self.update()

    def mouseReleaseEvent(self, e):
        if self.drag and self.drag[1]:
            r = QRectF(self.drag[0], self.drag[1]).normalized()
            if r.width() > 24 and r.height() > 16:
                W, H = self.width() * self.dpr(), self.height() * self.dpr()
                self.app.cfg['zones'].append([r.x() / W, r.y() / H, r.width() / W, r.height() / H])
                self.app.cfg.save()
                eng = self.app.engine
                with eng.lock:
                    eng.tracks = [t for t in eng.tracks if not r.contains(t.x + t.w / 2, t.y + t.h / 2)]
                eng.rebuild()
                eng.dirty = True
        self.drag = None
        self.update()

    def keyPressEvent(self, e):
        if e.key() == Qt.Key_Escape:
            if self.ed.isVisible():
                self.ed.hide()
                self.setFocus()
            else:
                self.set_edit(False)


class Main(QWidget):
    def __init__(self, app):
        super().__init__()
        self.app = app
        self.setObjectName('main')
        self.setWindowTitle('로블록스 번역기')
        self.setMinimumWidth(460)
        v = QVBoxLayout(self)
        v.setContentsMargins(20, 18, 20, 18)
        v.setSpacing(12)
        head = QHBoxLayout()
        self.power = QPushButton('번역 켜짐')
        self.power.setObjectName('power')
        self.power.setCheckable(True)
        self.power.setChecked(True)
        self.power.toggled.connect(app.set_enabled)
        self.state = QLabel()
        self.state.setStyleSheet('font-size: 16px; font-weight: 700;')
        head.addWidget(self.power)
        head.addSpacing(8)
        head.addWidget(self.state, 1)
        self.new = QPushButton()
        self.new.setObjectName('go')
        self.new.clicked.connect(app.update_now)
        self.new.hide()
        head.addWidget(self.new)
        v.addLayout(head)
        g = QGridLayout()
        g.setContentsMargins(4, 14, 4, 0)
        g.setVerticalSpacing(16)
        g.setColumnStretch(1, 1)
        v.addLayout(g)
        cfg = app.cfg
        size = QSlider(Qt.Horizontal)
        size.setRange(70, 140)
        size.setValue(cfg['size'])
        size.valueChanged.connect(lambda n: app.set_cfg('size', n))
        speed = QComboBox()
        speed.addItems(list(SPEED))
        speed.setCurrentText(cfg['speed'])
        speed.currentTextChanged.connect(lambda t: app.set_cfg('speed', t))
        r = 0
        for name, x in (('글씨 크기', size), ('번역 속도', speed)):
            g.addWidget(QLabel(name), r, 0)
            g.addWidget(x, r, 1)
            r += 1
        self.keys = {}
        for name, k in (('켜기 / 끄기', 'toggle'), ('바로 고치기', 'edit'), ('이 창 열기', 'words')):
            c = QComboBox()
            c.addItems(list(VK))
            c.setCurrentText(cfg['keys'][k])
            c.currentTextChanged.connect(lambda t, k=k: self.set_key(k, t))
            self.keys[k] = c
            g.addWidget(QLabel(name), r, 0)
            g.addWidget(c, r, 1)
            r += 1
        z = QPushButton('번역 안 하는 구역 모두 지우기')
        z.clicked.connect(lambda: app.set_cfg('zones', []))
        g.addWidget(z, r, 0, 1, 2)
        if boot:
            r += 1
            g.addWidget(QLabel('버전'), r, 0)
            g.addWidget(QLabel(str(boot.version())), r, 1)
        self.sent = QLabel()
        self.sent.hide()
        v.addWidget(self.sent)
        v.addStretch(1)

    def set_key(self, k, t):
        keys = self.app.cfg['keys']
        other = next((o for o in keys if o != k and keys[o] == t), None)
        if other:                               # 같은 키를 고르면 서로 바꾼다
            keys[other] = keys[k]
            self.keys[other].blockSignals(True)
            self.keys[other].setCurrentText(keys[k])
            self.keys[other].blockSignals(False)
        keys[k] = t
        self.app.cfg.save()
        self.app.hot.stale = True

    def closeEvent(self, e):
        e.accept()
        self.app.quit()                           # X를 누르면 프로그램이 완전히 꺼진다


def make_icon():
    pm = QPixmap(256, 256)
    pm.fill(Qt.transparent)
    p = QPainter(pm)
    p.setRenderHint(QPainter.Antialiasing)
    p.setPen(Qt.NoPen)
    p.setBrush(QColor('#2F7BF0'))
    p.drawRoundedRect(8, 8, 160, 160, 34, 34)
    p.setBrush(QColor('#FFFFFF'))
    p.drawRoundedRect(92, 92, 156, 156, 34, 34)
    f = QFont('Malgun Gothic', weight=QFont.Black)
    f.setPixelSize(100)
    p.setFont(f)
    p.setPen(QColor('#FFFFFF'))
    p.drawText(QRect(8, 0, 110, 118), Qt.AlignCenter, 'A')
    p.setPen(QColor('#17191F'))
    p.drawText(QRect(92, 88, 156, 156), Qt.AlignCenter, '가')
    p.end()
    return pm


class App:
    def __init__(self, title=None, debug=False):
        self.qt = QApplication.instance() or QApplication(sys.argv)
        self.qt.setQuitOnLastWindowClosed(False)
        self.qt.setStyleSheet(CSS)
        i = QFontDatabase.addApplicationFont(os.path.join(RES, 'fonts', 'Jua-Regular.ttf'))
        self.family = QFontDatabase.applicationFontFamilies(i)[0] if i >= 0 else 'Malgun Gothic'
        self.icon = QIcon(make_icon())
        self.qt.setWindowIcon(self.icon)
        self.cfg, self.bus, self.edit_at = Config(), Bus(), 0.0
        self.cfg['debug'] = debug
        self.tr = Translator(os.path.join(RES, 'base_words.txt'), DATA, self.bus.words.emit)
        self.net = Online(self.tr, DATA, RES, boot, self.bus.net.emit)
        if self.net.owner:
            self.tr.on_share = self.net.later
        self.started = time.time()
        self.engine = Engine(os.path.join(RES, 'models'), self.tr, self.cfg, self.bus.blocks.emit, title, self.bus.moved.emit,
                             lambda b: letters_raw(b, self.family, self.cfg['size']))
        self.bus.blocks.connect(self.on_blocks)
        self.bus.words.connect(self.on_words)
        self.bus.net.connect(self.on_net)
        self.bus.moved.connect(self.on_moved)
        self.bus.hotkey.connect(self.on_hotkey)
        self.hot = Hotkeys(self.cfg, self.bus)
        self.overlay = Overlay(self)
        self.main = Main(self)
        self.tray = QSystemTrayIcon(self.icon)
        m = self.menu = QMenu()
        m.setStyleSheet('QMenu { background: #1F222B; padding: 6px; } QMenu::item { padding: 8px 24px; } QMenu::item:selected { background: #2F7BF0; }')
        m.addAction('열기', self.show_main)
        m.addAction('끝내기', self.quit)
        self.tray.setContextMenu(m)
        self.tray.activated.connect(lambda r: self.show_main() if r == QSystemTrayIcon.Trigger else None)
        self.tray.show()
        self.from_game = False
        self.show_ev = ctypes.windll.kernel32.CreateEventW(None, False, False, 'RobloxScreenTranslatorShow')
        self.timer = QTimer()
        self.timer.timeout.connect(self.tick)
        self.timer.start(60)
        self.hot.start()
        self.engine.start()
        self.net.start()

    def show_main(self):
        self.main.showNormal()
        self.main.raise_()
        self.main.activateWindow()

    def on_net(self):
        m, n = self.main, self.net
        m.new.setText({'ready': '새 버전으로 바꾸기', 'setup': '새 설치 파일 받기'}.get(n.new, ''))
        m.new.setVisible(bool(n.new))
        m.sent.setText(n.sent)
        m.sent.setStyleSheet('font-weight: 700; color: %s;' % ('#FF4D5E' if '못' in n.sent else '#3DDC84'))
        m.sent.setVisible(bool(n.sent))

    def update_now(self):
        if self.net.new == 'ready':
            boot.restart()
            self.quit()
        else:
            os.startfile(self.net.repo['web'] + '/releases/latest')

    def quit(self):
        if boot and self.engine.status in ('wait', 'run'):
            boot.ok()
        self.timer.stop()
        self.overlay.hide()
        self.engine.quit = True
        self.engine.join(1)
        self.tr.flush()
        self.tray.hide()
        self.qt.processEvents()
        os._exit(0)

    def set_enabled(self, on):
        if not on:
            self.overlay.set_edit(False)
        self.engine.enabled = on
        self.main.power.setText('번역 켜짐' if on else '번역 꺼짐')

    def set_cfg(self, k, v):
        self.cfg[k] = v
        self.cfg.save()
        self.engine.rebuild()

    def on_blocks(self, _):
        blocks = self.engine.blocks                       # 늦게 도착한 옛 목록을 쓰지 않는다
        self.overlay.set_blocks(blocks)

    def on_moved(self):
        e = self.engine
        at = e.at
        self.overlay.repaint_changed()
        self.qt.sendPostedEvents(self.overlay)            # 다음 차례를 기다리지 않고 바로 그린다
        e.lag = e.lag * 0.9 + min(0.06, time.perf_counter() - at + 0.012) * 0.1

    def on_words(self):
        self.engine.rebuild()

    def on_hotkey(self, n):
        if n == 'toggle':
            self.main.power.toggle()
        elif n == 'edit':
            self.edit_at = time.time()
            self.overlay.set_edit(not self.overlay.edit)
        else:
            self.overlay.set_edit(False)
            self.main.hide() if self.main.isActiveWindow() else self.show_main()

    def tick(self):
        e = self.engine
        if boot and self.started and time.time() - self.started > 5 and e.status != 'load':
            self.started = 0
            if e.status.startswith('error') and boot.recover():      # 새 버전에서 글자 인식이 안 켜지면 앞 버전으로
                boot.restart()
                return self.quit()
            boot.ok()                                    # 잘 켜졌으니 새 버전을 그대로 쓴다
        fg = win32gui.GetForegroundWindow()
        game = bool(e.hwnd) and win32gui.IsWindow(e.hwnd) and not win32gui.IsIconic(e.hwnd)
        me, ours = int(self.main.winId()), fg in (int(self.overlay.winId()), int(self.main.winId()))
        if fg and not ours:
            self.from_game = fg == e.hwnd
        if self.overlay.edit and (not game or not ours) and time.time() - self.edit_at > 0.6:
            self.overlay.set_edit(False, back=False)     # 다른 창으로 넘어가면 고치기를 끝낸다
        under = fg == me and self.from_game
        e.visible = bool(game and (fg == e.hwnd or self.overlay.edit or under))
        if ctypes.windll.kernel32.WaitForSingleObject(self.show_ev, 0) == 0:
            self.show_main()
        self.hot.want = bool(game and (fg == e.hwnd or ours))
        e.under = me if under else 0
        if e.visible and e.enabled and (self.overlay.edit or not e.native):
            self.overlay.follow(client_rect(e.hwnd), me if under else 0)
            if not self.overlay.isVisible():
                self.overlay.show()
                self.overlay.click_through(not self.overlay.edit)
        else:
            if self.overlay.edit:
                self.overlay.set_edit(False)
            if self.overlay.isVisible():
                self.overlay.hide()
        if self.main.isVisible():
            s = {'load': ('준비 중', '#FFC93D'), 'wait': ('로블록스를 켜 주세요', '#FFC93D'), 'run': ('로블록스 연결됨', '#3DDC84')}.get(e.status, ('글자 인식을 켜지 못했어요', '#FF4D5E'))
            if e.status == 'run' and not self.tr.online:
                s = ('인터넷 번역 연결 안 됨', '#FF4D5E')
            if self.main.state.text() != s[0]:
                self.main.state.setText(s[0])
                self.main.state.setStyleSheet('font-size: 16px; font-weight: 700; color: %s;' % s[1])


def check(path):
    """창을 띄우지 않고 실제 게임 창에서 잘 도는지만 잰다. 글은 인터넷으로 보내지 않는다."""
    look = Translator.lookup
    Translator.lookup = lambda s, t, ask=True: look(s, t, False)
    Hotkeys.start = QSystemTrayIcon.show = Online.start = lambda s: None
    app = App()
    app.timer.stop()
    e, log = app.engine, []
    app.cfg['layer'] = 1                          # 맨 뒤에 둬서 보이지 않게
    e.visible = True
    t0 = time.time()
    while time.time() - t0 < 14:
        app.qt.processEvents()
        time.sleep(0.02)
        if e.cycle and (not log or log[-1] != round(e.cycle, 3)):
            log.append(round(e.cycle, 3))
    with open(path, 'w', encoding='utf-8') as f:
        json.dump({'status': e.status, 'gpu': getattr(getattr(e, 'ocr', None), 'gpu', None), 'font': app.family, 'frames': e.scr.n if e.scr else 0, 'native': e.native, 'scans': e.scans, 'follow_ms': round(e.follow_ms, 2), 'memory': e.memory.n,
                   'cycle': log, 'tracks': len(e.tracks), 'text': [(b.en, b.ko) for b in e.blocks]}, f, ensure_ascii=False)
    os._exit(0)


def main():
    if '--check' in sys.argv:
        return check(sys.argv[sys.argv.index('--check') + 1])
    mtx = ctypes.windll.kernel32.CreateMutexW(None, False, 'RobloxScreenTranslator')
    if ctypes.windll.kernel32.GetLastError() == 183:
        k = ctypes.windll.kernel32                # 이미 켜져 있으면 그 창을 띄운다
        k.SetEvent(k.CreateEventW(None, False, False, 'RobloxScreenTranslatorShow'))
        return
    title = sys.argv[sys.argv.index('--title') + 1] if '--title' in sys.argv else None
    app = App(title, '--debug' in sys.argv)
    app.show_main()
    sys.exit(app.qt.exec())


if __name__ == '__main__':
    main()
