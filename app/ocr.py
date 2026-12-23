"""화면 글자 찾기 + 읽기. onnxruntime(DirectML)으로 고정 크기 입력만 써서 빠르게 돈다."""
import os, re, threading
import cv2
import numpy as np
import onnxruntime as ort

HANGUL = re.compile('[가-힣ㄱ-ㅣ]')
REC = ((320, 8), (640, 4), (1280, 2))       # (너비, 한 번에 읽는 줄 수)


class Line:
    __slots__ = ('x', 'y', 'w', 'h', 'text', 'score', 'korean', 'thumb')

    def __init__(self, x, y, w, h):
        self.x, self.y, self.w, self.h = x, y, w, h
        self.text, self.score, self.korean, self.thumb = '', 0.0, False, None


def _session(path, dml, n, h, w):
    """크기를 미리 정해 둔 모델. 크기가 바뀌면 매번 다시 준비하느라 몇 배 느려진다."""
    so = ort.SessionOptions()
    so.log_severity_level = 3
    for k, v in (('N', n), ('H', h), ('W', w)):
        so.add_free_dimension_override_by_name(k, v)
    if dml:
        so.enable_mem_pattern = False
        so.execution_mode = ort.ExecutionMode.ORT_SEQUENTIAL
        prov = ['DmlExecutionProvider', 'CPUExecutionProvider']
    else:
        so.intra_op_num_threads = max(2, (os.cpu_count() or 4) // 2)
        prov = ['CPUExecutionProvider']
    s = ort.InferenceSession(path, so, providers=prov)
    s.run(None, {'pixels': np.zeros((n, h, w, 3), np.uint8)})
    return s


class OCR:
    def __init__(self, model_dir, use_gpu=True, det_size=(1600, 896)):
        self.dir, self.lock = model_dir, threading.RLock()
        self._reset(use_gpu, det_size)
        try:
            self._first()
            if use_gpu and self.det_for(det_size).get_providers()[0] != 'DmlExecutionProvider':
                raise RuntimeError('no gpu')
        except Exception as e:
            if not use_gpu:
                raise
            self.why = repr(e)
            self._reset(False, (960, 544))
            self._first()

    def _reset(self, gpu, size):
        self.gpu, self.det_size, self.dets, self.rec, self.keys, self.canvas = gpu, size, {}, {}, {}, {}

    def _first(self):
        self.det_for(self.det_size)
        if self.gpu:
            self.det_for((640, 384))
            self.det_for((960, 544))
        for n, w in (('en', 320), ('ko', 320), ('en', 640), ('ko', 640), ('en', 1280)):     # 불러오는 동안 화면이 멈칫하므로 자주 쓰는 것은 시작할 때 다 해 둔다
            self.rec_for(n, w)

    def _path(self, name):
        return os.path.join(self.dir, *([] if self.gpu else ['cpu']), name + '.onnx')

    def det_for(self, size):
        with self.lock:
            if size not in self.dets:
                self.dets[size] = _session(self._path('det'), self.gpu, 1, size[1], size[0])
            return self.dets[size]

    def rec_for(self, n, w):
        s = self.rec.get((n, w))
        if s is None:
            with self.lock:
                s = self.rec.get((n, w))
                if s is None:
                    s = _session(self._path('rec_' + n), self.gpu, dict(REC)[w], 48, w)
                    if n not in self.keys:
                        self.keys[n] = [''] + s.get_modelmeta().custom_metadata_map['character'].splitlines() + [' ']
                    self.rec[n, w] = s
        return s

    # ---- 찾기
    def find(self, img, area=None):
        """area: 그 자리(x, y, w, h)만 본다. 크기가 det_for에 준비된 것이어야 한다."""
        ax, ay = area[:2] if area else (0, 0)
        if area:
            img = img[ay:ay + area[3], ax:ax + area[2]]
        W, H = size = area[2:] if area else self.det_size
        ih, iw = img.shape[:2]
        r = min(W / iw, H / ih)
        nw, nh = max(1, round(iw * r)), max(1, round(ih * r))
        canvas = self.canvas.get(size)
        if canvas is None:
            canvas = self.canvas[size] = np.zeros((1, H, W, 3), np.uint8)
        canvas[0, nh:] = canvas[0, :, nw:] = 0
        if r == 1:
            canvas[0, :nh, :nw] = img
        else:
            cv2.resize(img, (nw, nh), dst=canvas[0, :nh, :nw], interpolation=cv2.INTER_AREA if r < 0.7 else cv2.INTER_LINEAR)
        with self.lock:                          # 그래픽카드 모델은 한 번에 하나만 돌리거나 불러와야 한다
            p = self.det_for(size).run(None, {'pixels': canvas})[0][0, 0][:nh, :nw]
        m = cv2.threshold(p, 0.3, 1, cv2.THRESH_BINARY)[1].astype(np.uint8)
        # 짧은 글씨가 조각나지 않게 옆으로 살짝 이어 붙인 뒤 덩어리를 센다
        n, _, st, _ = cv2.connectedComponentsWithStats(cv2.dilate(m, np.ones((3, 9), np.uint8)), connectivity=8)
        out = []
        for i in range(1, min(n, 600)):
            bx, by, bw, bh, _ = st[i]
            x2, y2 = bx + bw - (4 if bx + bw < nw else 0), by + bh - (1 if by + bh < nh else 0)
            bx, by = bx + (4 if bx else 0), by + (1 if by else 0)
            bw, bh = x2 - bx, y2 - by
            if bw < 5 or bh < 4:
                continue
            mass = int(m[by:y2, bx:x2].sum())
            if mass < 20:
                continue
            reg, mk = p[by:by + bh, bx:bx + bw], m[by:by + bh, bx:bx + bw]
            if float(reg[mk > 0].mean()) < 0.5:
                continue
            pad = mass * 1.6 / (2 * (bw + bh))      # DB 모델이 글자를 안쪽으로 줄여 찾으므로 다시 넓힌다
            x0, y0 = max(0, (bx - pad) / r), max(0, (by - pad) / r)
            x1, y1 = min(iw, (bx + bw + pad) / r), min(ih, (by + bh + pad) / r)
            w, h = int(x1 - x0), int(y1 - y0)
            if h < 9 or w < 9 or h > (ih * 0.3 if not area else 160) or w < h * 0.6:
                continue
            out.append(Line(int(x0) + ax, int(y0) + ay, w, h))
        return out

    # ---- 읽기
    def _run(self, name, crops):
        res = [None] * len(crops)
        groups = {}
        for i, c in enumerate(crops):
            h, w = c.shape[:2]
            tw = max(8, int(w * 48 / h))
            b = next((v for v, _ in REC if tw <= v), REC[-1][0])
            b = min(b, 640) if name == 'ko' else b
            groups.setdefault(b, []).append((i, min(tw, b)))
        for b, size in REC:
            items = groups.get(b, [])
            for k in range(0, len(items), size):
                part = items[k:k + size]
                x = np.full((size, 48, b, 3), 127, np.uint8)
                for j, (i, tw) in enumerate(part):
                    x[j, :, :tw] = cv2.resize(crops[i], (tw, 48), interpolation=cv2.INTER_CUBIC if crops[i].shape[0] < 48 else cv2.INTER_AREA)
                with self.lock:
                    idx, pr = self.rec_for(name, b).run(None, {'pixels': x})
                idx, pr, keys = idx[:, :, 0], pr[:, :, 0], self.keys[name]
                for j, (i, _) in enumerate(part):
                    keep = idx[j] != 0
                    keep[1:] &= idx[j][1:] != idx[j][:-1]
                    s = pr[j][keep]
                    res[i] = (''.join(keys[c] for c in idx[j][keep] if c < len(keys)).strip(), float(s.mean()) if len(s) else 0.0)
        return res

    def read(self, img, lines):
        if not lines:
            return
        crops = [img[l.y:l.y + l.h, l.x:l.x + l.w] for l in lines]
        rest = []
        for l, c, (t, s) in zip(lines, crops, self._run('en', crops)):
            l.text, l.score = t, s
            if s < 0.93 or len(t) < 2:              # 영어로 또렷이 읽히면 한국어 확인은 건너뛴다
                rest.append((l, c))
        if rest:
            for (l, _), (t, s) in zip(rest, self._run('ko', [c for _, c in rest])):
                if HANGUL.search(t) and s > 0.5:
                    l.text, l.score, l.korean = t, s, True
                elif s > l.score + 0.1:
                    l.text, l.score = t, s
