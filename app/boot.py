"""번역기를 켜고 새 버전으로 바꾼다. 새 버전이 켜지다 죽으면 앞 버전으로 되돌린다.
이 파일과 run.pyw는 자동으로 바뀌지 않는다. 고치면 새 설치 파일을 나눠 줘야 한다."""
import ctypes, hashlib, json, os, re, shutil, ssl, subprocess, sys, threading, time, traceback, urllib.request

D = os.path.dirname(os.path.abspath(__file__))
UP, OLD = os.path.join(D, 'update'), os.path.join(D, 'update', 'old')
READY, TRIAL, BAD = (os.path.join(UP, n) for n in ('ready.json', 'trial.json', 'bad.json'))
SAFE = re.compile(r'(?:fonts/)?[A-Za-z0-9_-]+(?:\.[A-Za-z0-9_-]+)+')
FIXED = {'boot.py', 'run.pyw', 'repo.json', 'version.json', 'need.txt'}
LIMIT, busy = 20 << 20, threading.Lock()
k32 = ctypes.WinDLL('kernel32', use_last_error=True)
k32.CreateMutexW.restype = k32.CreateEventW.restype = ctypes.c_void_p
k32.WaitForSingleObject.argtypes = [ctypes.c_void_p, ctypes.c_uint32]
k32.SetEvent.argtypes = [ctypes.c_void_p]


def load(p, default=None):
    try:
        with open(p, encoding='utf-8') as f:
            return json.load(f)
    except (OSError, ValueError):
        return default


def save(p, data):
    os.makedirs(os.path.dirname(p), exist_ok=True)
    with open(p + '.tmp', 'w', encoding='utf-8') as f:
        json.dump(data, f)
        f.flush()
        os.fsync(f.fileno())
    os.replace(p + '.tmp', p)


def sha(p):
    try:
        with open(p, 'rb') as f:
            return hashlib.sha256(f.read()).hexdigest()
    except OSError:
        return None


def remove(p):
    try:
        os.remove(p)
    except OSError:
        pass


def version():
    v = load(os.path.join(D, 'version.json'), {})
    return v.get('version', 0) if isinstance(v, dict) else 0


def parts_id():
    """설치할 때 적어 둔 것. 부품, 모델, 이 파일까지 포함한다."""
    try:
        with open(os.path.join(D, 'need.txt'), encoding='ascii') as f:
            return f.read().strip()
    except (OSError, ValueError):
        return ''


def context():
    try:
        import certifi                                     # 윈도우에 인증서가 덜 깔린 컴퓨터에서도 되게
        return ssl.create_default_context(cafile=certifi.where())
    except Exception:
        return ssl.create_default_context()


def get(path, limit=LIMIT):
    r = urllib.request.Request(load(os.path.join(D, 'repo.json'), {})['raw'] + path, headers={'Cache-Control': 'no-cache', 'User-Agent': 'RobloxTranslator'})
    with urllib.request.urlopen(r, timeout=6, context=context()) as f:
        b = f.read(limit + 1)
    if len(b) > limit:
        raise ValueError('size')
    return b


def valid(m):
    return (isinstance(m, dict) and type(m.get('version')) is int and isinstance(m.get('parts'), str) and isinstance(m.get('files'), dict)
            and 0 < len(m['files']) < 100 and all(SAFE.fullmatch(n) and n not in FIXED and re.fullmatch('[0-9a-f]{64}', str(h)) for n, h in m['files'].items()))


def stage():
    """새 버전을 받아 둔다. '' 새것 없음 / 'ready' 다시 켜면 바뀜 / 'setup' 설치 파일이 새로 필요함"""
    with busy:
        m = json.loads(get('/main/version.json', 1 << 20))
        if not valid(m) or m['version'] <= version() or m['version'] in load(BAD, []):
            return ''
        if m['parts'] != parts_id():
            return 'setup'
        if load(READY) == m:
            return 'ready'
        remove(READY)
        new = os.path.join(UP, 'new')
        for n, h in m['files'].items():
            p = os.path.join(new, n)
            if sha(os.path.join(D, n)) == h or sha(p) == h:
                continue
            b = get('/v%d/app/%s' % (m['version'], n))
            if hashlib.sha256(b).hexdigest() != h:
                raise ValueError('hash ' + n)
            os.makedirs(os.path.dirname(p), exist_ok=True)
            with open(p, 'wb') as f:
                f.write(b)
        save(READY, m)
        return 'ready'


def swap(src, dst, copy=False):
    """백신 등이 파일을 잠깐 잡고 있으면 조금 기다렸다가 다시 한다."""
    os.makedirs(os.path.dirname(dst), exist_ok=True)
    for i in range(12):
        try:
            if copy:
                shutil.copy2(src, dst + '.tmp')
                os.replace(dst + '.tmp', dst)
            else:
                os.replace(src, dst)
            return
        except OSError:
            if i == 11:
                raise
            time.sleep(0.25)


def apply():
    """받아 둔 것을 확인하고 한꺼번에 바꾼다. 도중에 막히거나 꺼지면 앞 버전으로 돌려놓고 다음에 다시 한다."""
    m, new = load(READY), os.path.join(UP, 'new')
    if not m or load(TRIAL):                               # 아직 잘 켜진 적이 없는 버전 위에 또 덮지 않는다
        return False
    if not valid(m) or m['version'] <= version() or m['version'] in load(BAD, []) or m['parts'] != parts_id():
        remove(READY)
        return False
    todo = [n for n, h in m['files'].items() if sha(os.path.join(D, n)) != h]
    if any(sha(os.path.join(new, n)) != m['files'][n] for n in todo):
        remove(READY)
        return False
    shutil.rmtree(OLD, ignore_errors=True)
    for n in todo + ['version.json']:
        if os.path.exists(os.path.join(D, n)):
            swap(os.path.join(D, n), os.path.join(OLD, n), True)
    t = {'state': 'copying', 'version': m['version'], 'files': todo, 'tries': 1}
    save(TRIAL, t)
    try:
        for n in todo:
            swap(os.path.join(new, n), os.path.join(D, n), True)
        save(os.path.join(D, 'version.json'), m)
    except OSError:
        note()
        back(t)
        return False
    t['state'] = 'trying'
    save(TRIAL, t)
    remove(READY)
    shutil.rmtree(new, ignore_errors=True)
    return True


def back(t):
    for n in t['files'] + ['version.json']:
        if os.path.exists(os.path.join(OLD, n)):
            swap(os.path.join(OLD, n), os.path.join(D, n), True)
    remove(TRIAL)


def recover():
    """새 버전이 못 쓰는 것이 분명할 때: 앞 버전으로 되돌리고 그 버전은 다시 받지 않는다."""
    t = load(TRIAL)
    if not t:
        return False
    if t['state'] == 'trying':
        save(BAD, (load(BAD, []) + [t['version']])[-20:])
        remove(READY)
    back(t)
    return True


def last_time():
    """지난번 일을 정리한다. 바꾸다 꺼졌으면 되돌리고, 세 번 켜도 준비가 안 끝났으면 못 쓰는 버전으로 본다."""
    t = load(TRIAL)
    if not t:
        return
    if t['state'] == 'copying' or t['tries'] >= 3:
        recover()
    else:
        t['tries'] += 1
        save(TRIAL, t)


def ok():
    """잘 켜졌다"""
    remove(TRIAL)


def restart():
    subprocess.Popen([os.path.join(os.path.dirname(sys.executable), 'pythonw.exe'), os.path.join(D, 'run.pyw'), '--after', str(os.getpid())], cwd=D)


def first():
    """번역기는 하나만 켠다. 이미 켜져 있거나 켜지는 중이면 그 창을 띄운다."""
    main.lock = k32.CreateMutexW(None, True, 'RobloxTranslatorLoader')
    if ctypes.get_last_error() != 183:
        return True
    if '--after' in sys.argv:                              # 새 버전으로 다시 켜는 중: 앞의 것이 꺼질 때까지 기다린다
        return k32.WaitForSingleObject(main.lock, 20000) in (0, 0x80)
    k32.SetEvent(k32.CreateEventW(None, False, False, 'RobloxScreenTranslatorShow'))
    return False


def main():
    if not first():
        return
    try:
        last_time()
        if not load(READY):                                # 받아 둔 것이 있으면 인터넷을 기다리지 않는다
            t = threading.Thread(target=quiet_stage, daemon=True)
            t.start()
            t.join(4)
        if busy.acquire(blocking=False):                   # 아직 받는 중이면 다음에 켤 때 바꾼다
            try:
                apply()
            finally:
                busy.release()
    except Exception:
        note()
    try:
        import app
        app.main()
    except Exception:
        note()
        if recover():
            return restart()
        ctypes.windll.user32.MessageBoxW(None, '번역기를 켜지 못했어요.\n설치를 한 번 더 해 보세요.', '로블록스 번역기', 0x10)


def quiet_stage():
    try:
        stage()
    except Exception:
        pass


def note():
    try:
        os.makedirs(os.path.join(D, 'data'), exist_ok=True)
        with open(os.path.join(D, 'data', 'error.txt'), 'w', encoding='utf-8') as f:
            traceback.print_exc(file=f)
    except OSError:
        pass
