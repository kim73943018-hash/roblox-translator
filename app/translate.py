"""번역 담당: 내 단어장 > 기본 게임 용어 > 저장해 둔 번역 > 구글 번역 순서로 찾는다."""
import html, json, os, re, shutil, threading, time
from concurrent.futures import ThreadPoolExecutor
import requests

NUM = re.compile(r'\d+(?:[.,]\d+)*')
HANGUL = re.compile('[가-힣]')
KEEP = {'hp', 'mp', 'xp', 'exp', 'ui', 'ok', 'vip', 'fps', 'afk', 'dps', 'pvp', 'pve', 'npc', 'ms', 'lol', 'gg', 'robux', 'roblox'}


def clean(t):
    t = re.sub(r'\s+', ' ', t).strip()
    t = re.sub(r'(?<=\d)[Oo](?![A-Za-z])|(?<![A-Za-z])[Oo](?=\d)|(?<=[a-z] )O(?=$|/)', '0', t)      # 숫자 0을 글자 O로 읽은 것
    if '_' not in t and not re.search(r'\d', t):
        t = re.sub(r'(?<=[a-z]{2})(?=[A-Z][a-z])', ' ', t)
    return t


def key(t):
    """띄어쓰기, 문장 부호, 대소문자, 숫자가 달라도 같은 글로 본다."""
    t = NUM.sub('#', re.sub(r'\{\d+\}', '#', t)).lower()
    t = re.sub(r'(?<![\w#])-\s?(?=[$]?#)', '~', t)          # +50%와 -50%는 다른 글이다
    t = re.sub(r'\+(?!\s?[$]?#)|(?<!#)%', '', t)
    return re.sub(r'[^a-z#+~%]', '', t)


def blur(k):
    """글자 인식이 자주 헷갈리는 모양(l/i, rn/m, vv/w)만 같게 본다."""
    return k.replace('rn', 'm').replace('vv', 'w').replace('i', 'l')


def letters_of(k):
    return re.sub('[^a-z]', '', k)


def to_slots(src, dst):
    """'Level 12'/'레벨 12' -> '레벨 {1}'"""
    for i, n in enumerate(NUM.findall(re.sub(r'\{\d+\}', ' ', src)), 1):
        dst = re.sub(r'(?<![\d{.,])' + re.escape(n) + r'(?![\d}])', '{%d}' % i, dst, count=1)
    return dst


def slot_name(src):
    c = [0]
    def f(_):
        c[0] += 1
        return '{%d}' % c[0]
    return NUM.sub(f, src) if '{' not in src else src


def fill(src, dst):
    nums = NUM.findall(src)
    return re.sub(r'\{(\d+)\}', lambda m: nums[int(m[1]) - 1] if 0 < int(m[1]) <= len(nums) else '', dst)


def worth(t, score=1.0):
    letters = len(re.findall('[A-Za-z]', t))
    if letters < 2 or HANGUL.search(t) or '_' in t or '@' in t or re.search(r'https?:|www\.|\.gg/|\.com', t):
        return False
    if letters < len(t.replace(' ', '')) * 0.5 and letters < 4:
        return False
    if score < (0.88 if letters <= 3 else 0.7):
        return False
    if ' ' not in t.strip() and re.search(r'\d', t):        # x1.5, 245s, player99
        return False
    if re.fullmatch('[a-z][A-Za-z]*', t.strip()):            # 소문자로 시작하는 한 낱말은 대개 플레이어 이름
        return False
    if letters <= 3 and ' ' not in t.strip():              # Tom, Rot처럼 잘려 읽힌 토막. 단어장에 있으면 has()가 살린다
        return False
    if letters_of(key(t)) in KEEP:
        return False
    return bool(re.search('[aeiouyAEIOUY]', t)) or letters <= 4


class Translator:
    def __init__(self, base_file, data_dir, on_update):
        self.dir, self.on_update = data_dir, on_update
        os.makedirs(data_dir, exist_ok=True)
        self.lock = threading.RLock()
        self.base = {}
        for line in open(base_file, encoding='utf-8'):
            if '=' in line:
                a, b = line.rstrip('\n').split('=', 1)
                self.base[blur(key(a))] = b
        self.mine = self._load('my_words.json', [])       # [{en, ko, word}]
        self.shared = self._good(self._load('shared.json', []))      # 주인이 나눠 준 단어
        self.on_share = None
        self.cache = self._load('cache.json', {})
        self._index()
        self.pending, self.queue, self.retry_at = set(), [], 0
        self.fail, self.online, self.dirty, self.mine_dirty = 0, True, False, False
        self.pool = ThreadPoolExecutor(2)
        self.http = requests.Session()
        self.wake = threading.Event()
        threading.Thread(target=self._loop, daemon=True).start()

    # ---- 파일
    def _load(self, name, default):
        for n in (name, name + '.bak'):
            try:
                with open(os.path.join(self.dir, n), encoding='utf-8') as f:
                    d = json.load(f)
                if isinstance(d, type(default)):
                    return d
            except (OSError, ValueError):
                pass
        return default

    def _save(self, name, data):
        p = os.path.join(self.dir, name)
        for n in range(4):                       # 백신 등이 파일을 잠깐 잡고 있어도 멈추지 않는다
            try:
                with open(p + '.tmp', 'w', encoding='utf-8') as f:
                    json.dump(data, f, ensure_ascii=False, indent=1)
                if os.path.exists(p):
                    shutil.copyfile(p, p + '.bak')
                os.replace(p + '.tmp', p)
                return True
            except OSError:
                time.sleep(0.05 * (n + 1))
        return False

    def flush(self):
        with self.lock:
            if self.dirty:
                self.dirty = not self._save('cache.json', self.cache)
            if self.mine_dirty:
                self.mine_dirty = not self._save('my_words.json', self.mine)

    # ---- 내 단어장
    def _index(self):
        self.exact = {blur(key(m['en'])): m for m in reversed(self.mine) if letters_of(key(m['en']))}
        self.theirs = {blur(key(m['en'])): m for m in reversed(self.shared)}
        extra = [m for k, m in self.theirs.items() if k not in self.exact]
        ws = sorted((m for m in self.mine + extra if m.get('word') and m['en'].strip()), key=lambda m: -len(m['en']))
        def rx(en):
            en = r'\s*'.join(map(re.escape, en.split()))
            return re.sub(r'\\\{\d+\\\}', lambda _: NUM.pattern, en)
        self.words = [m['ko'] for m in ws]
        self.word_rx = re.compile('(?<![A-Za-z])(?:' + '|'.join('(?P<w%d>%s)' % (i, rx(m['en'])) for i, m in enumerate(ws)) + ')(?![A-Za-z])', re.I) if ws else None

    @staticmethod
    def _good(d):
        return [{'en': m['en'], 'ko': m['ko'], 'word': m.get('word') is True} for m in d[:3000] if isinstance(m, dict) and isinstance(m.get('en'), str) and isinstance(m.get('ko'), str)
                and len(m['en']) <= 300 and len(m['ko']) <= 300 and letters_of(key(m['en']))] if isinstance(d, list) else []

    def set_shared(self, d):
        if not isinstance(d, list):
            return
        d = self._good(d)
        with self.lock:
            if d == self.shared:
                return
            self.shared = d
            self._index()
            self._save('shared.json', d)
        self.on_update()

    def _put_words(self, t):
        def f(m):
            ko = self.words[int(m.lastgroup[1:])]
            return '⟦' + (fill(m[0], ko) if ko else m[0]) + '⟧'
        return self.word_rx.sub(f, t) if self.word_rx else t

    def set_mine(self, en, ko, word=False, share=None):
        """ko가 빈칸이면 영어 그대로 둔다. share는 친구들한테도 보낼지 (None이면 전과 같게)."""
        en = clean(en)
        k = key(en)
        if not letters_of(k):
            return False
        ko = to_slots(en, ko.strip())
        with self.lock:
            new = {'en': slot_name(en), 'ko': ko, 'word': bool(word)}
            old = [i for i, m in enumerate(self.mine) if blur(key(m['en'])) == blur(k)]
            was = any(self.mine[i].get('share') for i in old)
            if was if share is None else share:
                new['share'] = True
            self.mine = [m for i, m in enumerate(self.mine) if i not in old]
            self.mine.insert(old[0] if old else 0, new)
            self._index()
            self.mine_dirty = not self._save('my_words.json', self.mine)
        if (was or new.get('share')) and self.on_share:
            self.on_share()
        self.on_update()
        return True

    def del_mine(self, en):
        k = blur(key(en))
        with self.lock:
            was = any(m.get('share') for m in self.mine if blur(key(m['en'])) == k)
            self.mine = [m for m in self.mine if blur(key(m['en'])) != k]
            self._index()
            self.mine_dirty = not self._save('my_words.json', self.mine)
        if was and self.on_share:
            self.on_share()
        self.on_update()

    def get_mine(self, en):
        return self.exact.get(blur(key(clean(en))))

    def has(self, en):
        k = blur(key(clean(en)))
        return k in self.exact or k in self.theirs or k in self.base

    # ---- 찾기
    def lookup(self, text, ask=True):
        """한국어 / '' (영어 그대로) / None (아직 모름)"""
        t = clean(text)
        k = blur(key(t))
        with self.lock:
            m = self.exact.get(k) or self.theirs.get(k)
            if m is not None:
                return fill(t, m['ko'])
            s = self._put_words(t)
            if s != t:
                if not re.search('[A-Za-z]{2}', re.sub('⟦.*?⟧', '', s)):
                    return re.sub('[⟦⟧]', '', s)
            elif k in self.base:
                return fill(t, self.base[k])
            for ck in (self._ck(s, True), self._ck(s, False)):
                if ck in self.cache:
                    return fill(s, self.cache[ck])
            if ask and s not in self.pending:
                self.pending.add(s)
                self.queue.append(s)
                self.wake.set()
        return None

    @staticmethod
    def _ck(s, slots):
        s = s.lower()
        return NUM.sub('#', s) if slots else '=' + s

    # ---- 구글 번역
    def _loop(self):
        last = time.time()
        while True:
            self.wake.wait(5)
            if time.time() - last > 20:
                last = time.time()
                self.flush()
            if time.time() < self.retry_at:
                time.sleep(0.3)
                continue
            with self.lock:
                part, self.queue = self.queue[-20:], self.queue[:-20]     # 방금 나온 글부터
                if not self.queue:
                    self.wake.clear()
            if part:
                self.pool.submit(self._ask, part)
                time.sleep(0.05)

    @staticmethod
    def _pretty(s):
        return s.capitalize() if s.isupper() and len(s) > 4 else s

    def _ask(self, part):
        try:
            q = [re.sub('⟦(.*?)⟧', r'<b translate="no">\1</b>', html.escape(self._pretty(s), quote=False)) for s in part]
            r = self.http.post('https://translate.googleapis.com/translate_a/t',
                               params={'client': 'gtx', 'sl': 'en', 'tl': 'ko', 'format': 'html'},
                               data=[('q', s) for s in q], timeout=8)
            r.raise_for_status()
            out = [x[0] if isinstance(x, list) else x for x in r.json()]
            out = [re.sub(r'\s+', ' ', html.unescape(re.sub('</?b[^>]*>', '', x))) for x in out]
            if len(out) != len(part):
                raise ValueError('count')
        except Exception:
            with self.lock:
                self.fail += 1
                self.online = False
                self.retry_at = time.time() + min(60, 3 * 2 ** min(self.fail, 5))
                self.queue = self.queue + part
                for s in self.queue[:-200]:
                    self.pending.discard(s)
                self.queue = self.queue[-200:]
                self.wake.set()
            self.on_update()
            return
        with self.lock:
            self.fail, self.online = 0, True
            for s, ko in zip(part, out):
                ko = ko.strip()
                if not HANGUL.search(ko):
                    ko = ''
                sl = to_slots(s, ko)
                n = len(NUM.findall(s))
                if all('{%d}' % (i + 1) in sl for i in range(n)):
                    self.cache[self._ck(s, True)] = sl
                else:
                    self.cache[self._ck(s, False)] = ko
                self.pending.discard(s)
            self.dirty = True
        self.on_update()
