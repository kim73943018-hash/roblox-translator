"""인터넷 담당: 친구들 쪽은 공유 단어와 새 버전을 받고, 주인 쪽은 고른 단어를 올린다."""
import base64, json, os, subprocess, threading, time
import requests

EVERY = 3600


class Online(threading.Thread):
    def __init__(self, tr, data, res, boot, emit):
        super().__init__(daemon=True)
        self.tr, self.boot, self.emit = tr, boot, emit
        self.repo = self.load(os.path.join(res, 'repo.json'))
        self.owner = self.load(os.path.join(data, 'owner.json'))
        self.new, self.sent, self.due, self.hide = '', '', None, None
        self.flag = os.path.join(data, 'share_pending')    # 고쳤는데 아직 못 보냈다는 표시
        self.wake = threading.Event()

    @staticmethod
    def load(p):
        try:
            with open(p, encoding='utf-8') as f:
                d = json.load(f)
            return d if isinstance(d, dict) else None
        except (OSError, ValueError):
            return None

    def run(self):
        if self.owner and os.path.exists(self.flag):
            self.due = time.time() + 5                     # 지난번에 못 보낸 것을 보낸다
        check = 0
        while True:
            if self.due and time.time() >= self.due:
                self.due = None
                self.send()
            if time.time() >= check and self.repo and not self.owner:
                check = time.time() + EVERY
                self.receive()
            if self.hide and time.time() >= self.hide:
                self.sent, self.hide = '', None
                self.emit()
            self.wake.wait(1 if self.due or self.hide else 30)
            self.wake.clear()

    # ---- 친구들 쪽
    def receive(self):
        try:
            r = requests.get(self.repo['raw'] + '/main/words.json', timeout=8, headers={'Cache-Control': 'no-cache'})
            r.raise_for_status()
            if len(r.content) < 2 << 20:
                self.tr.set_shared(r.json())
        except Exception:
            pass
        if self.boot:
            try:
                new = self.boot.stage()
            except Exception:
                return
            if new != self.new:
                self.new = new
                self.emit()

    # ---- 주인 쪽
    def later(self):
        try:
            with open(self.flag, 'w'):
                pass
        except OSError:
            pass
        self.due = time.time() + 4                         # 연달아 고치면 한 번에 보낸다
        self.sent, self.hide = '친구들한테 보내는 중', None
        self.emit()
        self.wake.set()

    def gh(self, *args, data=None):
        o = self.owner
        env = {**os.environ, 'GH_CONFIG_DIR': o['config'], 'GH_PROMPT_DISABLED': '1', 'GH_NO_UPDATE_NOTIFIER': '1'}
        r = subprocess.run([o['gh'], 'api', *args], input=data, capture_output=True, env=env, creationflags=0x08000000, timeout=40)
        if r.returncode:
            raise OSError(r.stderr.decode('utf-8', 'replace')[:300])
        return json.loads(r.stdout or b'{}')

    def send(self):
        try:
            with self.tr.lock:
                words = [{'en': m['en'], 'ko': m['ko'], 'word': bool(m.get('word'))} for m in self.tr.mine if m.get('share')]
                lost = not self.tr.mine and os.path.exists(os.path.join(self.tr.dir, 'my_words.json')) and os.path.getsize(os.path.join(self.tr.dir, 'my_words.json')) > 8
            if lost:                                       # 내 단어장을 못 읽었을 때 친구들 단어까지 지우지 않는다
                raise OSError('my_words')
            text = json.dumps(words, ensure_ascii=False, indent=1)
            path = 'repos/%s/contents/words.json' % self.owner['repo']
            cur = self.gh(path)
            if base64.b64decode(cur['content']).decode('utf-8') != text:
                me = {'name': self.owner['name'], 'email': self.owner['email']}
                self.gh('-X', 'PUT', path, '--input', '-', data=json.dumps({'message': 'words', 'content': base64.b64encode(text.encode()).decode(),
                                                                          'sha': cur['sha'], 'branch': 'main', 'committer': me, 'author': me}).encode())
            if not self.due and os.path.exists(self.flag):  # 보내는 사이에 또 고쳤으면 표시를 남겨 둔다
                os.remove(self.flag)
            self.sent, self.hide = '친구들한테 보냄', time.time() + 6
        except Exception:
            self.sent = '친구들한테 못 보냄'
            self.due = self.due or time.time() + 60        # 조금 뒤에 다시 보낸다
        self.emit()
