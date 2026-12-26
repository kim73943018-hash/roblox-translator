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


VOCAB = {}                                               # 영어 낱말 -> 흔한 순서
TERMS = set()                                            # 게임 용어에 나오는 낱말
SHAPES = [('l', 'i'), ('i', 'l'), ('t', 'l'), ('l', 't'), ('c', 'e'), ('e', 'c'), ('o', 'a'), ('a', 'o'), ('o', 'e'), ('u', 'a'), ('h', 'b'), ('g', 'y'), ('y', 'g'), ('q', 'g'), ('v', 'y'), ('n', 'm'), ('m', 'n'), ('f', 't')]


def known(w):
    w = w.lower().strip("'")
    if w in VOCAB or w in TERMS or w in KEEP:
        return True
    return any(w.endswith(e) and (w[:-len(e)] in VOCAB or w[:-len(e)] in TERMS) for e in ("'s", 's', 'er', 'ed', 'ing', 'ly', "'t", "'re", "'ll", "'ve", "'d"))


SMALL = {'a', 'i', 'of', 'to', 'in', 'is', 'it', 'on', 'no', 'up', 'go', 'be', 'by', 'or', 'as', 'at', 'if', 'so', 'we', 'my', 'me', 'he', 'do', 'an', 'us', 'x', 's', 'lv'}


def worth(t, score=1.0):
    """번역할 만한 글인가. 이름, 타이머, 잘못 읽은 토막은 뺀다."""
    letters = len(re.findall('[A-Za-z]', t))
    if letters < 2 or HANGUL.search(t) or '_' in t or '@' in t or re.search(r'https?:|www\.|\.gg/|\.com', t):
        return False
    if letters < len(t.replace(' ', '')) * 0.4:
        return False
    if score < (0.88 if letters <= 3 else 0.7):
        return False
    ws = re.findall(r"(?<![A-Za-z0-9])[A-Za-z][A-Za-z']*(?![A-Za-z0-9])", t)
    good = [w for w in ws if len(w) > 2 and known(w)]
    if not good:
        return False
    if len(ws) < 3 and re.search(r'[A-Za-z]{3,}\d|\d[A-Za-z]{3,}', t):      # James Korea1
        return False
    if len(ws) == 1:
        w = ws[0]
        # 소문자로 시작하는 한 낱말은 대개 플레이어 이름이거나 잘린 토막이다
        return len(w) > 3 and letters_of(key(t)) not in KEEP and (w[0].isupper() or bool(re.search(r'[\d+%!?.:]', t)))
    return sum(len(w) for w in ws if known(w) and (len(w) > 2 or w.lower() in SMALL)) >= 0.5 * sum(map(len, ws))


def near(w, words):
    """한 글자만 다른 낱말"""
    out, n = [], len(w)
    for t in words:
        m = min(n, len(t))
        if abs(len(t) - n) > 1 or t == w:
            continue
        i = 0
        while i < m and w[i] == t[i]:
            i += 1
        j = 0
        while j < m - i and w[-1 - j] == t[-1 - j]:
            j += 1
        if max(n, len(t)) - i - j <= 1:
            out.append(t)
    return out


def mend_word(w, sentence, pair=False):
    """잘못 읽은 낱말 고치기: Secrei -> Secret, healthand -> health and"""
    s = w.lower()
    if len(s) < 4 or known(s):
        return w
    def as_was(t):
        return t.upper() if w.isupper() else t.capitalize() if w[0].isupper() else t
    if len(s) > 4:
        t = near(s, TERMS)
        if len(t) == 1 and (len(s) > 5 or sentence or pair):
            return as_was(t[0])
    if not sentence:
        return w
    if len(s) > 6:
        rank = lambda p: VOCAB.get(p, 9e9) if len(p) > 3 else VOCAB.get(p, 9e9) * 100
        best = min(((rank(s[:i]) + rank(s[i:]), i) for i in range(2, len(s) - 1) if rank(s[:i]) < 6000 and rank(s[i:]) < 6000), default=None)
        if best:
            return as_was(s[:best[1]]) + ' ' + s[best[1]:]
    same = [s[:i] + b + s[i + 1:] for i, c in enumerate(s) for a, b in SHAPES if a == c]
    same = [t for t in same if VOCAB.get(t, 9e9) < 20000]
    if not same and len(s) > 4:
        az = 'abcdefghijklmnopqrstuvwxyz'
        same = [t for i in range(len(s) + 1) for t in ([s[:i] + s[i + 1:]] + [s[:i] + c + s[i + 1:] for c in az] + [s[:i] + c + s[i:] for c in az]) if VOCAB.get(t, 9e9) < 9000]
    return as_was(min(same, key=VOCAB.get)) if same else w


# ---- 게임 말투로 다듬기: (영어에 이 말이 있으면, [(이 번역을, 이렇게)])
RULES = [(re.compile(a, re.I), b) for a, b in [
    (r'\bhealth\b|\bhp\b', [('건강', '체력')]),
    (r'\bunits?\b', [('단위', '유닛'), ('부대', '유닛')]),
    (r'\bdamage\b', [('손상', '피해'), ('데미지', '피해'), ('대미지', '피해')]),
    (r'\bcrates?\b', [('크레이트', '상자'), ('나무 상자', '상자')]),
    (r'\bstacks?\b', [('스택', '중첩')]),
    (r'\bcool ?downs?\b', [('재사용 대기시간', '쿨타임'), ('재사용 대기 시간', '쿨타임'), ('쿨다운', '쿨타임'), ('대기시간', '쿨타임')]),
    (r'\bshields?\b', [('쉴드', '보호막'), ('실드', '보호막')]),
    (r'\bspawn', [('산란', '스폰')]),
    (r'\bboss(es)?\b', [('상사', '보스'), ('사장', '보스')]),
    (r'\bmobs?\b', [('폭도', '몬스터'), ('몹', '몬스터')]),
    (r'\bluck\b', [('운', '행운')]),
    (r'\btrad(e|es|ing)\b', [('무역', '거래')]),
    (r'\bchests?\b', [('가슴', '상자'), ('흉부', '상자'), ('체스트', '상자')]),
    (r'\bpets?\b', [('애완동물', '펫'), ('반려동물', '펫')]),
    (r'\bskins?\b', [('피부', '스킨')]),
    (r'\bclaim', [('청구하세요', '받으세요'), ('청구', '받기'), ('주장', '받기')]),
    (r'\bkills?\b', [('살인', '처치'), ('사살', '처치')]),
    (r'\bmain base\b', [('메인 베이스', '본진'), ('메인 기지', '본진'), ('메인베이스', '본진'), ('주 기지', '본진'), ('기본 기지', '본진')]),
    (r'\bgold\b', [('금화', '골드')]),
    (r'\bcrit', [('크리티컬', '치명타'), ('크리트', '치명타')]),
    (r'\bpotions?\b', [('포션', '물약')]),
    (r'\bdice\b', [('다이스', '주사위')]),
    (r'\brolls?\b', [('롤', '뽑기')]),
    (r'\bbees?\b', [('꿀벌', '벌')]),
    (r'\bhive\b', [('하이브', '벌집')]),
    (r'\bnoobs?\b', [('멍청한 놈', '초보'), ('멍청이', '초보')]),
    (r'\binventory\b', [('목록', '인벤토리'), ('재고', '인벤토리')]),
    (r'\blvl|\blevels?\b', [('수준', '레벨')]),
    (r'\bcopies\b', [('사본', '같은 카드')]),
    (r'never wears? off', [('절대 닳지 않습니다', '사라지지 않습니다'), ('절대 닳지 않아', '사라지지 않습니다'), ('절대 닳지 않음', '사라지지 않음')]),
]]
JOSA = {'은': '은는', '는': '은는', '이': '이가', '가': '이가', '을': '을를', '를': '을를', '과': '과와', '와': '과와', '으로': ('으로', '로'), '로': ('으로', '로')}


def with_josa(word, j):
    if j not in JOSA:
        return word + j
    last = (ord(word[-1]) - 0xAC00) % 28 if '가' <= word[-1] <= '힣' else 0
    a, b = JOSA[j]
    return word + (a if last and not (a == '으로' and last == 8) else b)


def polish(en, ko):
    ko = ko.replace(chr(0x200b), '')                     # 보이지 않는 칸
    ko = re.sub(r'(?<![가-힣])(당신의|귀하의|여러분의) ', '내 ' if re.search(r'\byour?\b', en, re.I) else '', ko)
    ko = re.sub(r'(?<![가-힣])(당신은|귀하는|여러분은|당신이|귀하가) ', '', ko)
    for rx, pairs in RULES:
        if rx.search(en):
            for a, b in pairs:
                if a in ko:
                    ko = re.sub('(?<![가-힣])' + a + r'(으로|로|은|는|이|가|을|를|과|와)?(?![가-힣])', lambda m: with_josa(b, m[1] or ''), ko)
                    if len(a) > 1:
                        ko = re.sub('(?<![가-힣])' + a + '(?=[가-힣])', b, ko)
    ko = re.sub(r'x(\{\d+\}|\d[\d.]*)(?= ?(?:피해|체력|이동|공격|속도|행운|경험치))', r'\1배', ko)
    return re.sub(r' +', ' ', ko).strip()


class Translator:
    def __init__(self, base_file, data_dir, on_update):
        self.dir, self.on_update = data_dir, on_update
        os.makedirs(data_dir, exist_ok=True)
        self.lock = threading.RLock()
        self.base, self.nouns, self.made, self.used = {}, {}, {}, 0.0
        with open(base_file, encoding='utf-8') as f:
            for line in f:
                if '=' in line:
                    a, b = line.rstrip('\n').split('=', 1)
                    if a[0] == '*':                      # 별표는 다른 낱말과 이어 붙여도 되는 이름씨
                        a = a[1:]
                        self.nouns[a.lower()] = b
                        self.base.setdefault(blur(key(a)), b)
                    else:
                        self.base[blur(key(a))] = b
                    TERMS.update(re.findall('[a-z]{3,}', a.lower()))
        self.like = {}                                   # 한 글자 빠지거나 틀려도 찾게: rave Digger -> Grave Digger
        with open(base_file, encoding='utf-8') as f:
            for a in (x.lstrip('*').split('=', 1)[0] for x in f if '=' in x):
                k = blur(key(a))
                if len(k) > 7 and '#' not in k:
                    for i in range(len(k)):
                        self.like.setdefault(k[:i] + k[i + 1:], a)
        with open(os.path.join(os.path.dirname(base_file), 'words.txt'), encoding='utf-8') as f:
            f.readline()
            VOCAB.update((w, i) for i, w in enumerate(f.read().split()))
        self.mine = self._load('my_words.json', [])       # [{en, ko, word}]
        self.shared = self._good(self._load('shared.json', []))      # 주인이 나눠 준 단어
        self.on_share = None
        self.cache = self._load('cache2.json', {})
        self._index()
        self.pending, self.queue, self.retry_at = set(), [], 0
        self.fail, self.online, self.dirty, self.mine_dirty = 0, True, False, False
        self.pool, self.asked = ThreadPoolExecutor(4), 0.0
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
                self.dirty = not self._save('cache2.json', self.cache)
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
    def mend(self, text):
        """글자 인식이 틀린 낱말을 고친다."""
        k = text
        if k in self.made:
            return self.made[k]
        ws = re.findall("[A-Za-z']+", text)
        n = sum(map(known, ws))
        t = text
        bk = blur(key(text))
        a = None
        if len(bk) > 6 and '#' not in bk and not self.has(text):
            a = self.like.get(bk) or next((self.like[c] for c in (bk[:i] + bk[i + 1:] for i in range(len(bk))) if c in self.like), None)
            cut = a and text[0].islower() and a[0].isupper() and a[1:].lower() == text.lower()          # 앞 글자가 잘림: rave Digger
            was = re.findall("[A-Za-z']+", a or '')
            if a and not cut and not (len(was) == len(ws) and all(p.lower() == q.lower() or not known(p) for p, q in zip(ws, was))):
                a = None                                 # 제대로 된 다른 말이다: Boss Night는 Boss Fight가 아니다
        if a:
            t = a
        elif len(ws) != n and len(text) > 3 and not self.has(text):
            sentence = len(ws) >= 4 and n >= 0.6 * len(ws)
            t = re.sub("(?<![A-Za-z0-9_])[A-Za-z][A-Za-z']*(?![A-Za-z0-9_])", lambda m: mend_word(m[0], sentence, n > 0), text)
        if len(self.made) > 5000:
            self.made.clear()
        self.made[k] = t
        return t

    def part(self, t):
        """이미 아는 말, 또는 아는 이름씨끼리 이어진 말. 모르면 None"""
        t = t.strip()
        k = blur(key(t))
        m = self.exact.get(k) or self.theirs.get(k)
        if m is not None:
            return fill(t, m['ko']) or t
        if k in self.base:
            return fill(t, self.base[k])
        ws = t.lower().split()
        if 2 <= len(ws) <= 4 and all(w in self.nouns for w in ws):
            return ' '.join(self.nouns[w] for w in ws)
        return None

    SHAPE = [(re.compile(a, re.I), b) for a, b in [
        (r'^x?(\d[\d,.]*) left[!.]?$', '{0}개 남음'), (r'^(.+?) x?(\d[\d,.]*) left$', '{T0} {1}개 남음'),
        (r'^([+-] ?\d[\d,.]*%?) (.+)$', '{T1} {0}'), (r'^(\d[\d,.]*%) (.+)$', '{T1} {0}'), (r'^x(\d[\d,.]*) ((?:.+ )?(?:luck|damage|speed|xp|exp|health|power|strength|income|range|hatch\w*|drops?|boost|multiplier))$', '{T1} {0}배'), (r'^([1-9](?:\.\d+)?|10)x ((?:.+ )?(?:luck|damage|speed|xp|exp|health|power|strength|income|range|hatch\w*|drops?|boost|multiplier|coins?|cash|money|gold|gems?|honey|pollen|tokens?|wins|rewards?))$', '{T1} {0}배'), (r'^x(\d[\d,.]*) (.+)$', '{T1} x{0}'), (r'^(\d[\d,.]*)x (.+)$', '{T1} x{0}'),
        (r'^(.+?) ?\(?x(\d[\d,.]*)\)?$', '{T0} x{1}'), (r'^you need (\d+) more (.+?) (?:copies|copy)$', '{T1} {0}장 더 필요'), (r'^you need (\d[\d,.]*) more (.+)$', '{T1} {0}개 더 필요'),
        (r'^requires (?:level|lvl\.?) (\d+)$', '레벨 {0} 필요'), (r'^(?:level|lvl\.?|lv\.?) (\d+) (.+)$', '레벨 {0} {T1}'), (r'^cooldown: (\d[\d.]*)s$', '쿨타임: {0}초'),
        (r'^(.+?): ?([+-]?[$]?\d[\d,./]*[%a-z]?)$', '{T0}: {1}'), (r'^(.+?): (.+)$', '{T0}: {T1}'), (r'^\((.+)\)$', '({T0})'), (r'^(\d+)\. (.+)$', '{0}. {T1}'),
        (r'^(.+?) (\d+/\d+)$', '{T0} {1}'), (r'^buy (?!all)(.+)$', '{T0} 구매'), (r'^(.+?) \((\d+)\)$', '{T0} ({1})'), (r'^\[(.+?)\] ?(.+)$', '[{T0}] {T1}'),
    ]]

    def shape(self, t):
        """'Potion Crate x12 left'처럼 정해진 꼴은 번역기에 묻지 않고 바로 만든다."""
        for rx, form in self.SHAPE:
            m = rx.match(t)
            if m:
                v = {}
                for i, g in enumerate(m.groups()):
                    if '{T%d}' % i in form:
                        ko = self.part(g)
                        if ko is None:
                            break
                        v['T%d' % i] = ko
                    v[str(i)] = g
                else:
                    return re.sub(r'\{(\w+)\}', lambda q: v[q[1]], form)
        return None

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
            if s == t:
                ko = self.part(t) or self.shape(t)
                if ko:
                    return ko
                m = re.match(r'^((?:\[[^\]]{1,16}\] ?)?([A-Za-z0-9]{3,20}): ?)(.{4,})$', t)      # 채팅: 이름은 그대로 두고 말만 번역한다
                if m and not known(m[2]) and worth(m[3]):
                    ko = self.lookup(m[3], ask)
                    return m[1] + ko if ko else ko
            for ck in (self._ck(s, True), self._ck(s, False)):
                if ck in self.cache:
                    p = self.made.get(('ko', ck))
                    if p is None:
                        p = self.made['ko', ck] = polish(s, self.cache[ck])
                    return fill(s, p)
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
                part, self.queue = self.queue[-6:], self.queue[:-6]       # 방금 나온 글부터 조금씩 나눠 동시에 묻는다. 긴 글 때문에 짧은 글이 늦지 않게
                if not self.queue:
                    self.wake.clear()
            if part:
                self.asked = time.time()
                self.pool.submit(self._ask, part)
                time.sleep(0.01)
            elif time.time() - self.used > 100 and time.time() - self.asked < 600:
                self.warm()

    @staticmethod
    def _pretty(s):
        return s.capitalize() if s.isupper() and len(s) > 4 else s

    def warm(self):
        """구글과의 연결을 미리 열어 둔다. 처음 번역이 1초 늦게 뜨지 않게."""
        self.pool.submit(self._post, ['Play'])

    def _post(self, q, form='text'):
        self.used = time.time()
        r = self.http.post('https://translate.googleapis.com/translate_a/t', params={'client': 'gtx', 'sl': 'en', 'tl': 'ko', 'format': form},
                           data=[('q', s) for s in q], timeout=(4, 8))
        r.raise_for_status()
        out = [x[0] if isinstance(x, list) else x for x in r.json()]
        if len(out) != len(q):
            raise ValueError('count')
        return out

    MENU = 'Roblox game menu:\nInventory\nUpgrade\n%s\nQuests\nSettings'

    def _ask(self, part):
        try:
            plain = [s for s in part if '⟦' not in s]
            # 짧은 말은 게임 메뉴 속의 말이라고 알려 줘야 뜻이 맞는다 (Sticker: 상표 -> 스티커)
            short = {s for s in plain if len(s.split()) <= 2}
            got = dict(zip(plain, self._post([self.MENU % self._pretty(s) if s in short else self._pretty(s) for s in plain]))) if plain else {}
            for s in short:
                a = got[s].split('\n')
                got[s] = a[3] if len(a) == 6 else ''
            miss = [s for s in short if not got[s]]
            if miss:
                got.update(zip(miss, self._post([self._pretty(s) for s in miss])))
            rich = [s for s in part if '⟦' in s]
            if rich:
                res = self._post([re.sub('⟦(.*?)⟧', r'<b translate="no">\1</b>', html.escape(self._pretty(s), quote=False)) for s in rich], 'html')
                got.update(zip(rich, [html.unescape(re.sub('</?b[^>]*>', '', x)) for x in res]))
            out = [re.sub(r'\s+', ' ', got[s]) for s in part]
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
