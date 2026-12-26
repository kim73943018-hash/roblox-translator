"""게임 창 받기와 번역 그리기를 그래픽카드 안에서 한다. 윈도우에 들어 있는 기능(D3D11, 화면 캡처, DirectComposition)만 쓴다.
화면 전체를 메모리로 옮기지 않고 흑백 그림만 받아서, 옮기는 양이 4분의 1이고 바로 다음 화면에 그려진다."""
import ctypes, sys, threading, time
from collections import deque
from ctypes import POINTER, Structure, WINFUNCTYPE, byref, c_byte, c_float, c_int, c_int64, c_long, c_size_t, c_uint, c_ulong, c_ushort, c_void_p, c_wchar_p, wintypes
import cv2
import numpy as np

HR = c_long
P, U, I, F = c_void_p, c_uint, c_int, c_float


class GUID(Structure):
    _fields_ = [('a', c_ulong), ('b', c_ushort), ('c', c_ushort), ('d', c_byte * 8)]

    def __init__(self, s):
        super().__init__()
        ctypes.oledll.ole32.CLSIDFromString(c_wchar_p('{' + s + '}'), byref(self))


class SIZE(Structure):
    _fields_ = [('w', c_int), ('h', c_int)]


class TEX(Structure):
    _fields_ = [(n, U) for n in ('w', 'h', 'mips', 'array', 'format', 'count', 'quality', 'usage', 'bind', 'cpu', 'misc')]


class BUF(Structure):
    _fields_ = [(n, U) for n in ('size', 'usage', 'bind', 'cpu', 'misc', 'stride')]


class SRV(Structure):
    _fields_ = [(n, U) for n in ('format', 'dim', 'first', 'n', 'x', 'y')]


class MAPPED(Structure):
    _fields_ = [('data', P), ('row', U), ('depth', U)]


class BOX(Structure):
    _fields_ = [(n, U) for n in ('l', 't', 'f', 'r', 'b', 'k')]


class VIEW(Structure):
    _fields_ = [(n, F) for n in ('x', 'y', 'w', 'h', 'a', 'b')]


class SAMPLER(Structure):
    _fields_ = [('filter', U), ('u', U), ('v', U), ('w', U), ('bias', F), ('aniso', U), ('cmp', U), ('border', F * 4), ('lo', F), ('hi', F)]


class SHOT(Structure):
    _fields_ = [('at', c_int64), ('mouse', c_int64), ('n', U), ('coalesced', I), ('masked', I), ('x', c_long), ('y', c_long), ('shown', I), ('meta', U), ('shape', U)]


class RTB(Structure):
    _fields_ = [(n, U) for n in ('on', 'src', 'dst', 'op', 'srca', 'dsta', 'opa', 'mask')]


class BLEND(Structure):
    _fields_ = [('cover', U), ('each', U), ('rt', RTB * 8)]


class CHAIN(Structure):
    _fields_ = [(n, U) for n in ('w', 'h', 'format', 'stereo', 'count', 'quality', 'usage', 'buffers', 'scaling', 'swap', 'alpha', 'flags')]


class MSG(Structure):
    _fields_ = [('hwnd', P), ('msg', U), ('w', c_size_t), ('l', c_size_t), ('t', U), ('x', c_long), ('y', c_long), ('p', U)]


def method(i, *types):
    """COM 물체의 i번째 기능을 부르는 함수를 만든다."""
    proto, memo = WINFUNCTYPE(HR, P, *types), {}
    def call(obj, *args):
        at = ctypes.cast(ctypes.cast(obj, POINTER(P))[0], POINTER(P))[i]
        f = memo.get(at)
        if f is None:
            f = memo[at] = proto(at)
        r = f(obj, *args)
        if r < 0:
            raise OSError(0, '%d: %08X' % (i, r & 0xFFFFFFFF), None, r)
        return r
    return call


def void(i, *types):
    proto, memo = WINFUNCTYPE(None, P, *types), {}
    def call(obj, *args):
        at = ctypes.cast(ctypes.cast(obj, POINTER(P))[0], POINTER(P))[i]
        f = memo.get(at)
        if f is None:
            f = memo[at] = proto(at)
        f(obj, *args)
    return call


PP = POINTER(P)
query, release = method(0, P, PP), method(2)
# ID3D11Device
new_buffer, new_tex, new_srv, new_rtv = method(3, P, P, PP), method(5, P, P, PP), method(7, P, P, PP), method(9, P, P, PP)
new_vs, new_ps, new_blend, new_sampler = method(12, P, c_size_t, P, PP), method(15, P, c_size_t, P, PP), method(20, P, PP), method(23, P, PP)
removed = method(39)
# ID3D11DeviceContext
ps_srv, ps_set, ps_samp, vs_set, vs_srv = void(8, U, U, P), void(9, P, P, U), void(10, U, U, P), void(11, P, P, U), void(25, U, U, P)
vs_cb, ps_cb = void(7, U, U, P), void(16, U, U, P)
map_, unmap, topology, targets, blend = method(14, P, U, U, U, P), void(15, P, U), void(24, U), void(33, U, P, P), void(35, P, P, U)
draw, draw_many, viewport, copy_box, copy_all, update, clear, flush = (void(13, U, U), void(21, U, U, U, U), void(44, U, P), void(46, P, U, U, U, U, P, U, P), void(47, P, P),
                                                                      void(48, P, U, P, P, U, U), void(50, P, P), void(111))


def out(f, obj, *args):
    p = P()
    f(obj, *args, byref(p))
    return p


def ask(obj, iid):
    return out(query, obj, byref(GUID(iid)))


def free(*objs):
    for o in objs:
        if o:
            try:
                release_(o)
            except Exception:
                pass


_rel = WINFUNCTYPE(c_ulong, P)


def release_(o):
    _rel(ctypes.cast(ctypes.cast(o, POINTER(P))[0], POINTER(P))[2])(o)


def factory(name, iid):
    cb = ctypes.windll.combase
    h, p = P(), P()
    cb.WindowsCreateString.argtypes = [c_wchar_p, U, PP]
    cb.WindowsDeleteString.argtypes = [P]
    cb.RoGetActivationFactory.argtypes = [P, P, PP]
    ctypes.oledll.combase.WindowsCreateString(c_wchar_p(name), U(len(name)), byref(h))
    r = cb.RoGetActivationFactory(h, byref(GUID(iid)), byref(p))
    cb.WindowsDeleteString(h)
    if r < 0:
        raise OSError('factory %08X' % (r & 0xFFFFFFFF))
    return p


HLSL = '''
Texture2D<float4> game : register(t0);
Texture2D<float4> atlas : register(t1);
SamplerState lin : register(s0);
cbuffer C : register(b0) { float2 size; float2 off; };
struct Item { float4 at; float4 uv; float4 med; float4 opt; };
StructuredBuffer<Item> items : register(t2);

float4 full(uint i : SV_VertexID) : SV_Position { return float4(i == 1 ? 3 : -1, i == 2 ? -3 : 1, 0, 1); }
float gray(float4 p : SV_Position) : SV_Target { return dot(game.Load(int3(p.xy + off, 0)).bgr, float3(0.114, 0.587, 0.299)); }

struct V { float4 p : SV_Position; float2 q : TEXCOORD0; nointerpolation uint i : TEXCOORD1; };
V box(uint v : SV_VertexID, uint i : SV_InstanceID) {
    Item t = items[i];
    float2 q = float2(v & 1, v >> 1), s = t.at.xy + q * t.at.zw;
    V o; o.p = float4(s.x / size.x * 2 - 1, 1 - s.y / size.y * 2, 0, 1); o.q = q; o.i = i;
    return o;
}
float3 pick(float2 p, Item t) {
    // opt.zw: 그림을 가져올 자리와 그릴 자리의 차이
    float3 c = game.Load(int3(clamp(p - t.opt.zw, 0, size - 1) + off, 0)).rgb;
    return t.med.a > 0.5 && any(abs(c - t.med.rgb) > 0.133) ? t.med.rgb : c;      // 바탕이 한 가지 색이면 튀는 색(옆 글씨)은 뺀다
}
float3 edge(float x, float y, Item t) {
    float3 sum = 0; float x0 = t.at.x, x1 = t.at.x + t.at.z - 1;
    [unroll] for (int k = -4; k <= 4; k++) sum += pick(float2(clamp(x + k * 3.5, x0, x1), y), t);
    return sum / 9;
}
float3 side(float x, float y, Item t) {
    float3 sum = 0; float y0 = t.at.y, y1 = t.at.y + t.at.w - 1;
    [unroll] for (int k = -2; k <= 2; k++) sum += pick(float2(x, clamp(y + k, y0, y1)), t);
    return sum / 5;
}
float4 paint(V v) : SV_Target {
    Item t = items[v.i];
    if (t.opt.x > 0.5 && t.opt.x < 1.5) return atlas.Sample(lin, (t.uv.xy + v.q * t.uv.zw) / 2048);
    float2 p = v.q * t.at.zw, d = min(p, t.at.zw - p);
    float r = 4, m = d.x < r && d.y < r ? r - length(r - d) : min(d.x, d.y);      // 둥근 모서리, 끝은 부드럽게
    float w = saturate(m / t.opt.y);
    if (t.opt.x > 1.5) return float4(game.Load(int3(clamp(v.p.xy - t.opt.zw, 0, size - 1) + off, 0)).rgb * w, w);      // 게임 화면 그대로
    float3 a, b; float s;
    if (t.uv.x > 0.5) {
        a = (side(t.at.x - 1, v.p.y, t) + side(t.at.x - 2, v.p.y, t)) / 2;
        b = (side(t.at.x + t.at.z, v.p.y, t) + side(t.at.x + t.at.z + 1, v.p.y, t)) / 2; s = v.q.x;
    } else {
        a = (edge(v.p.x, t.at.y - 1, t) + edge(v.p.x, t.at.y - 2, t)) / 2;
        b = (edge(v.p.x, t.at.y + t.at.w, t) + edge(v.p.x, t.at.y + t.at.w + 1, t)) / 2; s = v.q.y;
    }
    return float4(lerp(a, b, s) * w, w);
}
'''


class Window:
    """마우스와 키보드가 그대로 통과하는 투명한 창"""
    def __init__(self):
        self.hwnd, self.ready = None, threading.Event()
        threading.Thread(target=self._run, daemon=True).start()
        self.ready.wait(5)
        if not self.hwnd:
            raise OSError('window')

    def _run(self):
        import win32api, win32con, win32gui
        try:
            wc = win32gui.WNDCLASS()
            wc.hInstance, wc.lpszClassName = win32api.GetModuleHandle(None), 'RobloxTranslatorScreen%d' % id(self)
            wc.lpfnWndProc = {win32con.WM_NCHITTEST: lambda *a: -1, win32con.WM_MOUSEACTIVATE: lambda *a: 3}
            win32gui.RegisterClass(wc)
            ex = win32con.WS_EX_LAYERED | win32con.WS_EX_TRANSPARENT | win32con.WS_EX_NOACTIVATE | win32con.WS_EX_TOOLWINDOW | win32con.WS_EX_TOPMOST | 0x00200000
            self.hwnd = win32gui.CreateWindowEx(ex, wc.lpszClassName, 'RobloxTranslatorOverlay', win32con.WS_POPUP, 0, 0, 16, 16, 0, 0, wc.hInstance, None)
            win32gui.SetLayeredWindowAttributes(self.hwnd, 0, 255, win32con.LWA_ALPHA)
        finally:
            self.ready.set()
        if self.hwnd:
            win32gui.PumpMessages()

    def close(self):
        ctypes.windll.user32.PostMessageW(wintypes.HWND(self.hwnd), 0x10, 0, 0)


class Arrived:
    """새 화면이 왔다고 알려 주는 COM 물체"""
    def __init__(self, event):
        self.keep = [WINFUNCTYPE(HR, P, P, PP)(self._query), WINFUNCTYPE(c_ulong, P)(lambda s: 2), WINFUNCTYPE(c_ulong, P)(lambda s: 1),
                     WINFUNCTYPE(HR, P, P, P)(lambda s, a, b: event.set() or 0)]
        self.table = (P * 4)(*[ctypes.cast(f, P) for f in self.keep])
        self.obj = (P * 1)(ctypes.cast(self.table, P))
        self.ptr = ctypes.cast(self.obj, P)
        Arrived.alive = getattr(Arrived, 'alive', []) + [self]      # 끄는 중에 늦게 불려도 안전하게 계속 둔다

    def _query(self, me, iid, res):
        res[0] = me
        return 0


class Screen:
    """한 스레드(따라가기)에서만 부른다. color()만 읽기 스레드에서 불러도 된다."""
    ATLAS, native = 2048, True

    def __init__(self, hwnd):
        ctypes.windll.combase.RoInitialize(1)
        self.hwnd, self.new, self.closed, self.idle = hwnd, threading.Event(), False, False
        self.n, self.at, self.size, self.off, self.have = 0, 0.0, None, (0, 0), None
        self.dev = self.ctx = self.swap = self.pool = self.session = self.win = None
        self.made, self.views, self.slots, self.shelf, self.color_ready = {}, {}, {}, [0, 0, 0], None
        self.clock, self.bufs, self.paper, self.times = threading.Lock(), [], None, deque(maxlen=12)
        self.turned = 0
        self.desk, self.dup, self.last, self.eye, self.desk_at, self.desk_lock = None, None, None, None, 0.0, threading.Lock()
        try:
            self._device()
            self._capture()
            self._overlay()
            if self.desk:
                try:
                    self._watch()
                except OSError:                                # 안 되면 테두리가 보여도 창을 직접 받는다
                    self._undesk()
                    self._begin()
        except Exception:
            self.stop()
            raise

    def alive(self):
        """그래픽 장치가 사라졌으면 오류를 낸다."""
        removed(self.dev)

    # ---- 준비
    def _device(self):
        dev, ctx = P(), P()
        f = ctypes.oledll.d3d11.D3D11CreateDevice
        f.argtypes = [P, U, P, U, P, U, U, PP, P, PP]
        f(None, 1, None, 0x20, None, 0, 7, byref(dev), None, byref(ctx))
        self.dev, self.ctx = dev, ctx
        mt = ask(ctx, '9B7E4E00-342C-4106-A19F-4F2704F689F0')
        WINFUNCTYPE(c_int, P, c_int)(ctypes.cast(ctypes.cast(mt, POINTER(P))[0], POINTER(P))[5])(mt, 1)
        release_(mt)
        self.dxgi = ask(dev, '54EC77FA-1377-44E6-8C32-88FD5F44C84C')
        try:
            method(10, I)(self.dxgi, 7)                      # 게임이 그래픽카드를 꽉 써도 우리 작은 일은 먼저 끝나게
        except OSError:
            pass
        comp = ctypes.oledll.d3dcompiler_47.D3DCompile
        comp.argtypes = [P, c_size_t, P, P, P, ctypes.c_char_p, ctypes.c_char_p, U, U, PP, PP]
        src = HLSL.encode()
        self.shader = {}
        for name, kind in (('full', 'vs'), ('gray', 'ps'), ('box', 'vs'), ('paint', 'ps')):
            blob, err = P(), P()
            comp(src, len(src), None, None, None, name.encode(), (kind + '_5_0').encode(), 0, 0, byref(blob), byref(err))
            t = ctypes.cast(ctypes.cast(blob, POINTER(P))[0], POINTER(P))
            data, n = WINFUNCTYPE(P, P)(t[3])(blob), WINFUNCTYPE(c_size_t, P)(t[4])(blob)
            self.shader[name] = out(new_vs if kind == 'vs' else new_ps, dev, data, n, None)
            release_(blob)
        s = SAMPLER(0x15, 3, 3, 3, 0, 1, 1, (F * 4)(), 0, 3e38)
        self.sampler = out(new_sampler, dev, byref(s))
        b = BLEND()
        b.rt[0] = RTB(1, 2, 6, 1, 2, 6, 1, 15)                # 미리 곱한 투명도
        self.mix = out(new_blend, dev, byref(b))
        self.cb = out(new_buffer, dev, byref(BUF(16, 2, 4, 0x10000, 0, 0)), None)
        self.items = out(new_buffer, dev, byref(BUF(64 * 512, 2, 8, 0x10000, 64, 64)), None)
        self.items_v = out(new_srv, dev, self.items, byref(SRV(0, 1, 0, 512, 0, 0)))
        self.atlas = self._tex(self.ATLAS, self.ATLAS, 87, 0, 8)
        self.atlas_v = out(new_srv, dev, self.atlas, None)

    def _tex(self, w, h, fmt, usage, bind, cpu=0):
        return out(new_tex, self.dev, byref(TEX(w, h, 1, 1, fmt, 1, 0, usage, bind, cpu, 0)), None)

    def _capture(self):
        inter = factory('Windows.Graphics.Capture.GraphicsCaptureItem', '3628E81B-3CAC-4C60-B7F4-23CE0E0C3356')
        self.item = P()
        method(3, P, P, PP)(inter, self.hwnd, byref(GUID('79C3F95B-31F7-4EC2-A464-632EF5D30760')), byref(self.item))
        insp = P()
        g = ctypes.oledll.d3d11.CreateDirect3D11DeviceFromDXGIDevice
        g.argtypes = [P, PP]
        g(self.dxgi, byref(insp))
        self.rt_dev = ask(insp, 'A37624AB-8D5F-4650-9D3E-9EAE3D9BC670')
        self.cap_size = SIZE()
        method(7, P)(self.item, byref(self.cap_size))
        st = factory('Windows.Graphics.Capture.Direct3D11CaptureFramePool', '589B103F-6BBC-5DF5-A991-02E28B3B66D5')
        self.pool = P()
        method(6, P, I, I, SIZE, PP)(st, self.rt_dev, 87, 2, self.cap_size, byref(self.pool))
        self.hook, token = Arrived(self.new), c_int64()
        method(8, P, P)(self.pool, self.hook.ptr, byref(token))
        self.session = out(method(10, P, PP), self.pool, self.item)
        if not self._borderless():                            # 윈도우 10은 게임 둘레에 노란 테두리를 두르고 끌 수도 없다. 바탕화면에서 받는다
            try:
                self._desktop()
            except OSError:
                self._undesk()
        free(inter, st, insp)
        if not self.desk:
            self._begin()

    def _begin(self):
        try:
            s = ask(self.session, '2C39AE40-7D2E-5044-804E-8B6799D4CF9E')      # 마우스 커서
            method(7, c_byte)(s, 0)
            release_(s)
        except OSError:
            pass
        try:
            s = ask(self.session, '67C0EA62-1F85-5061-925A-239BE0AC09CB')      # 그냥 두면 1초에 60번까지만 준다
            method(7, c_int64)(s, 10000)
            release_(s)
        except OSError:
            pass
        method(6)(self.session)

    def _borderless(self):
        """창 둘레의 테두리를 끈다. 정말 꺼졌는지 돌려준다."""
        for again in (0, 1):
            try:
                s = ask(self.session, 'F2CDD966-22AE-5EA1-9596-3A289344C3BE')
            except OSError:
                return False
            try:
                on = c_byte(1)
                method(7, c_byte)(s, 0)
                method(6, P)(s, byref(on))
                if not on.value:
                    return True
            except OSError:
                pass
            finally:
                release_(s)
            if not again:
                self._permit()
        return False

    @staticmethod
    def _permit():
        """테두리 없이 받아도 되는지 윈도우에 물어본다."""
        f = op = info = None
        try:
            f = factory('Windows.Graphics.Capture.GraphicsCaptureAccess', '743ED370-06EC-5040-A58A-901F0F757095')
            op = out(method(6, I, PP), f, 0)
            info, st, end = ask(op, '00000036-0000-0000-C000-000000000046'), I(0), time.perf_counter() + 1
            while not st.value and time.perf_counter() < end:
                method(7, P)(info, byref(st))
                time.sleep(0.01)
        except OSError:
            pass
        finally:
            free(info, op, f)

    # ---- 바탕화면에서 받기 (테두리를 끌 수 없는 윈도우)
    def _desktop(self):
        if sys.getwindowsversion().build < 19041:             # 번역 창을 빼고 받는 기능이 없으면 번역을 다시 읽게 된다
            raise OSError('old windows')
        self.mon = ctypes.windll.user32.MonitorFromWindow(wintypes.HWND(self.hwnd), 2)
        adapter = out(method(7, PP), self.dxgi)
        try:
            for i in range(16):
                o = P()
                method(7, U, PP)(adapter, i, byref(o))        # 더 없으면 오류가 난다
                d = (c_byte * 96)()
                try:
                    method(7, P)(o, byref(d))
                    if (ctypes.cast(ctypes.addressof(d) + 88, POINTER(P))[0] or 0) & 0xFFFFFFFF == self.mon & 0xFFFFFFFF:
                        x0, y0, x1, y1 = (ctypes.cast(ctypes.addressof(d) + 64, POINTER(c_long))[k] for k in range(4))
                        self.screen, self.desk = ask(o, '00CDDEA8-939B-4B83-A340-A685226666CC'), (x0, y0, x1, y1)
                        self._duplicate()
                        self.last = self._tex(x1 - x0, y1 - y0, 87, 0, 8)
                        return
                finally:
                    release_(o)
            raise OSError('monitor')
        finally:
            release_(adapter)

    def _duplicate(self):
        free(self.dup)
        self.dup = None
        self.dup = out(method(22, P, PP), self.screen, self.dev)

    def _undesk(self):
        free(self.dup, self.last, getattr(self, 'screen', None))
        self.desk = self.dup = self.last = self.screen = None

    def _watch(self):
        user = ctypes.windll.user32
        user.SetWindowDisplayAffinity(wintypes.HWND(self.win.hwnd), 0x11)      # 번역 창은 빼고 받는다
        was = U(0)
        user.GetWindowDisplayAffinity(wintypes.HWND(self.win.hwnd), byref(was))
        if was.value != 0x11:
            raise OSError('affinity')
        self.eye = threading.Thread(target=self._look, daemon=True)
        self.eye.start()

    def _look(self):
        """바탕화면이 바뀔 때마다 마지막 그림을 옮겨 둔다."""
        lost, tick = 0, c_int64()
        ctypes.windll.kernel32.QueryPerformanceFrequency(byref(tick))
        while not self.closed:
            if self.idle:                                      # 게임이 뒤에 있으면 쉰다. 다시 부르면 그동안 바뀐 것을 한꺼번에 준다
                time.sleep(0.03)
                continue
            try:
                if not self.dup:
                    self._duplicate()
                info, res = SHOT(), P()
                acquire(self.dup, 0, byref(info), byref(res))      # 여기서 기다리면 그동안 그리기까지 막힌다
                lost = 0
                try:
                    if info.at:                                # 0이면 마우스만 움직인 것
                        tex = ask(res, '6F15AAF2-D208-4E89-9AB4-489535D34F9C')
                        with self.desk_lock:
                            copy_all(self.ctx, self.last, tex)
                            self.desk_at = info.at / tick.value
                        release_(tex)
                        self.new.set()
                finally:
                    release_(res)
                    method(14)(self.dup)
            except OSError as e:
                if (e.winerror or 0) & 0xFFFFFFFF == 0x887A0027:                # 아직 바뀐 것이 없다
                    time.sleep(0.002)
                    continue
                lost += 1                                      # 화면 설정이 바뀌거나 잠금 화면이 떴다
                free(self.dup)
                self.dup = None
                if lost > 20:
                    self.closed = True
                    self.new.set()
                time.sleep(0.1)

    def _overlay(self):
        self.win = Window()
        self.dcomp = P()
        f = ctypes.oledll.dcomp.DCompositionCreateDevice
        f.argtypes = [P, P, PP]
        f(self.dxgi, byref(GUID('C37EA93A-E7AA-450D-B16F-9746CB0407F3')), byref(self.dcomp))
        self.target = P()
        method(6, P, I, PP)(self.dcomp, self.win.hwnd, 1, byref(self.target))
        self.visual = out(method(7, PP), self.dcomp)

    def _resize(self, w, h):
        free(*[self.made.pop(k) for k in list(self.made)])
        self.size, self.views = (w, h), {}
        m = self.made
        m['gray'] = self._tex(w, h, 61, 0, 0x20)
        m['gray_r'] = out(new_rtv, self.dev, m['gray'], None)
        m['read'] = self._tex(w, h, 61, 3, 0, 0x20000)
        m['color'] = self._tex(w, h, 87, 3, 0, 0x20000)
        m['frame'] = self._tex(w, h, 87, 0, 8)                 # 그릴 때 바탕색을 가져올 마지막 화면
        m['frame_v'] = out(new_srv, self.dev, m['frame'], None)
        if self.swap:
            method(13, U, U, U, U, U)(self.swap, 2, w, h, 87, 0)
        else:
            adapter = out(method(7, PP), self.dxgi)
            fac = P()
            method(6, P, PP)(adapter, byref(GUID('50C83A1C-E072-4C48-87B0-3630FA36A6D0')), byref(fac))
            self.swap = P()
            method(24, P, P, P, PP)(fac, self.dev, byref(CHAIN(w, h, 87, 0, 1, 0, 0x20, 2, 0, 3, 1, 0)), None, byref(self.swap))
            method(15, P)(self.visual, self.swap)
            method(3, P)(self.target, self.visual)
            method(3)(self.dcomp)
            free(adapter, fac)
        back = P()
        method(9, U, P, PP)(self.swap, 0, byref(GUID('6F15AAF2-D208-4E89-9AB4-489535D34F9C')), byref(back))
        m['back_r'] = out(new_rtv, self.dev, back, None)
        release_(back)
        self.shown = 1                                         # 다음에 그릴 것이 없어도 한 번은 지운다

    # ---- 화면 받기
    def grab(self, origin, rect):
        """가장 새로운 화면의 흑백 그림. 없으면 None"""
        if self.desk:
            return self._grab_desk(rect)
        frame, t = None, c_int64()
        while True:
            f = P()
            method7(self.pool, byref(f))
            if not f:
                break
            if frame:
                self._drop(frame)
            frame = f
            method7(frame, byref(t))
            self.times.append(t.value / 1e7)
        if frame is None:
            return None
        try:
            sz = SIZE()
            method8(frame, byref(sz))
            if (sz.w, sz.h) != (self.cap_size.w, self.cap_size.h) and sz.w > 0:
                self.cap_size = sz
                method(6, P, I, I, SIZE)(self.pool, self.rt_dev, 87, 2, sz)
                return None
            surf = out(method6, frame)
            acc = ask(surf, 'A9B3D012-3DF2-4EE3-B8D1-8695F457D3C1')
            tex = P()
            method3(acc, byref(TEX2D), byref(tex))
            try:
                dx, dy = max(0, rect[0] - origin[0]), max(0, rect[1] - origin[1])
                return self._gray(tex, dx, dy, min(rect[2], sz.w - dx), min(rect[3], sz.h - dy), t.value / 1e7)
            finally:
                free(tex, acc, surf)
        finally:
            self._drop(frame)

    def _grab_desk(self, rect):
        if ctypes.windll.user32.MonitorFromWindow(wintypes.HWND(self.hwnd), 2) != self.mon:      # 다른 모니터로 옮겼으면 처음부터 다시
            self.closed = True
            return None
        x0, y0, x1, y1 = self.desk
        with self.desk_lock:
            if self.desk_at == self.at:
                return None
            self.times.append(self.desk_at)
            dx, dy = max(0, rect[0] - x0), max(0, rect[1] - y0)
            return self._gray(self.last, dx, dy, min(rect[2], x1 - x0 - dx), min(rect[3], y1 - y0 - dy), self.desk_at)

    def _gray(self, tex, dx, dy, w, h, at):
        if w < 50 or h < 50:
            return None
        if self.size != (w, h):
            with self.clock:
                self.color_ready = None
                self._resize(w, h)
        m, c = self.made, self.ctx
        copy_box(c, m['frame'], 0, 0, 0, 0, tex, 0, byref(BOX(dx, dy, 0, dx + w, dy + h, 1)))
        self._const(w, h)
        rtv, srv, cb = (P * 1)(m['gray_r']), (P * 1)(m['frame_v']), (P * 1)(self.cb)
        targets(c, 1, rtv, None)
        viewport(c, 1, byref(VIEW(0, 0, w, h, 0, 1)))
        blend(c, None, None, 0xFFFFFFFF)
        vs_set(c, self.shader['full'], None, 0)
        ps_set(c, self.shader['gray'], None, 0)
        ps_srv(c, 0, 1, srv)
        ps_cb(c, 0, 1, cb)
        topology(c, 4)
        draw(c, 3, 0)
        targets(c, 1, (P * 1)(None), None)
        copy_all(c, m['read'], m['gray'])
        p = MAPPED()
        map_(c, m['read'], 0, 1, 0, byref(p))
        G = next((b for b in self.bufs if sys.getrefcount(b) <= 3 and b.shape == (h, w)), None)      # 다 쓴 그림 자리를 다시 쓴다
        if G is None:
            G = np.empty((h, w), np.uint8)
            self.bufs = [b for b in self.bufs if b.shape == (h, w)][-7:] + [G]
        np.copyto(G, np.ctypeslib.as_array(ctypes.cast(p.data, POINTER(ctypes.c_uint8)), (h, p.row))[:, :w])
        unmap(c, m['read'], 0)
        self.at, self.n = at, self.n + 1
        return G

    @staticmethod
    def _drop(frame):
        try:
            c = ask(frame, '30D5A829-7FA4-4026-83BB-D75BAE4EA99E')
            method(6)(c)
            release_(c)
        finally:
            release_(frame)

    def snap(self):
        """마지막으로 받은 화면의 색 그림을 부탁한다."""
        with self.clock:
            copy_all(self.ctx, self.made['color'], self.made['frame'])
            flush(self.ctx)
            self.color_ready = self.size

    def color(self, area=None):
        """부탁해 둔 색 그림 (BGR). 그래픽카드가 다 옮길 때까지 기다리되 따라가기는 막지 않는다. area만 채울 수도 있다."""
        end = time.perf_counter() + 0.3
        while time.perf_counter() < end:
            with self.clock:
                if not self.color_ready:
                    return None
                (w, h), p = self.color_ready, MAPPED()
                try:
                    map_(self.ctx, self.made['color'], 0, 1, 0x100000, byref(p))
                except OSError as e:
                    if (e.winerror or 0) & 0xFFFFFFFF != 0x887A000A:      # 아직 그리는 중이 아니라 진짜 오류
                        raise
                    p = None
                if p:
                    try:
                        a = np.ctypeslib.as_array(ctypes.cast(p.data, POINTER(ctypes.c_uint8)), (h, p.row // 4, 4))[:, :w]
                        if self.paper is None or self.paper.shape[:2] != (h, w) or sys.getrefcount(self.paper) > 2:
                            self.paper = np.empty((h, w, 3), np.uint8)
                        y0, y1, x0, x1 = (max(0, area[1] - 8), area[1] + area[3] + 8, max(0, area[0] - 8), area[0] + area[2] + 8) if area else (0, h, 0, w)
                        self.paper[y0:y1, x0:x1] = cv2.cvtColor(a[y0:y1, x0:x1], cv2.COLOR_BGRA2BGR)
                        return self.paper
                    finally:
                        unmap(self.ctx, self.made['color'], 0)
            time.sleep(0.0005)
        return None

    def step(self):
        """게임이 새 화면을 그리는 간격 (초)"""
        t = list(self.times)
        d = sorted(b - a for a, b in zip(t, t[1:]) if 0.002 < b - a < 0.1)
        return d[len(d) // 2] if d else 1 / 60

    # ---- 그리기
    def _const(self, w, h):
        p = MAPPED()
        map_(self.ctx, self.cb, 0, 4, 0, byref(p))
        ctypes.memmove(p.data, (F * 4)(w, h, 0, 0), 16)
        unmap(self.ctx, self.cb, 0)

    def slot(self, key, img):
        """번역 글씨 그림을 그래픽카드에 올려 둔 자리. img는 (h, w, 4) 미리 곱한 BGRA"""
        s = self.slots.get(key)
        if s:
            return s
        h, w = min(img.shape[0], self.ATLAS - 2), min(img.shape[1], self.ATLAS - 2)
        x, y, tall = self.shelf
        if x + w + 2 > self.ATLAS:
            x, y, tall = 0, y + tall, 0
        if y + h + 2 > self.ATLAS:                            # 다 차면 비우고 지금 쓰는 것부터 다시 올린다
            self.slots.clear()
            self.turned += 1
            x = y = tall = 0
        a = np.zeros((h + 2, w + 2, 4), np.uint8)             # 옆 글씨가 번져 들어오지 않게 한 칸 비운다
        a[1:-1, 1:-1] = img[:h, :w]
        update(self.ctx, self.atlas, 0, byref(BOX(x, y, 0, x + w + 2, y + h + 2, 1)), a.ctypes.data, (w + 2) * 4, 0)
        self.shelf = [x + w + 2, y, max(tall, h + 2)]
        s = self.slots[key] = (x + 1, y + 1, w, h)
        return s

    def paint(self, items):
        """items: (N, 16) 실수. 바탕 칸을 먼저, 글씨를 나중에."""
        if not self.swap:
            return
        c, m, n = self.ctx, self.made, min(len(items), 512)
        if not n and not self.shown:
            return
        targets(c, 1, (P * 1)(m['back_r']), None)
        clear(c, m['back_r'], (F * 4)())
        if n:
            p = MAPPED()
            map_(c, self.items, 0, 4, 0, byref(p))
            a = np.ascontiguousarray(items[:n], np.float32)
            ctypes.memmove(p.data, a.ctypes.data, n * 64)
            unmap(c, self.items, 0)
            cb, sv = (P * 1)(self.cb), (P * 3)(m['frame_v'], self.atlas_v, self.items_v)
            viewport(c, 1, byref(VIEW(0, 0, *self.size, 0, 1)))
            blend(c, self.mix, None, 0xFFFFFFFF)
            vs_set(c, self.shader['box'], None, 0)
            ps_set(c, self.shader['paint'], None, 0)
            vs_cb(c, 0, 1, cb)
            ps_cb(c, 0, 1, cb)
            vs_srv(c, 2, 1, (P * 1)(self.items_v))
            ps_srv(c, 0, 3, sv)
            ps_samp(c, 0, 1, (P * 1)(self.sampler))
            topology(c, 5)
            draw_many(c, 4, n, 0, 0)
            ps_srv(c, 0, 3, (P * 3)())
        method8uu(self.swap, 0, 0)
        self.shown = n

    def stop(self):
        self.closed = True
        if self.eye:
            self.eye.join(2)
        with self.clock:
            self.closed, self.color_ready = True, None
            for o in (self.session, self.pool):
                try:
                    c = ask(o, '30D5A829-7FA4-4026-83BB-D75BAE4EA99E')
                    method(6)(c)
                    release_(c)
                except Exception:
                    pass
            if self.win:
                self.win.close()
            free(*self.made.values())
            self.made = {}
            get = lambda *names: [getattr(self, n, None) for n in names]
            self._undesk()
            free(*get('target', 'visual', 'swap', 'dcomp', 'session', 'pool', 'item', 'rt_dev', 'items_v', 'items', 'atlas_v', 'atlas', 'cb', 'mix', 'sampler'))
            free(*getattr(self, 'shader', {}).values(), *get('dxgi', 'ctx', 'dev'))
            self.swap = None


acquire = method(8, U, P, PP)
TEX2D = GUID('6F15AAF2-D208-4E89-9AB4-489535D34F9C')
method3, method6, method7, method8, method8uu = method(3, P, PP), method(6, PP), method(7, P), method(8, P), method(8, U, U)
