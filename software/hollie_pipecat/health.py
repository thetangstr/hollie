"""Whether Hollie's two brains work: the main one (the model on the MacBook) and the backup (Gemini through agy).

2026-12-14: agy was signed out on the Mini and nothing said so, so the backup silently did not exist. A 30 s probe
of the main brain and an hourly test question to both feed this; the dashboard shows it, the fallback reads it, and
she says it once per outage after her next reply. Probes return '' when fine, else an error kind ('down', 'auth'...).
"""
import threading

NOTICE = {
    'studio': {'en': "Heads up: my main brain is offline, so I'm using my backup and can't control the house right "
                     "now.",
               'zh': '提醒一下：我的主脑离线了，现在用备用的，暂时不能控制家里的设备。'},
    'cloud': {'en': "Heads up: my backup brain isn't working, so if my main brain goes offline I won't be able to "
                    "answer.",
              'zh': '提醒一下：我的备用大脑不能用了，如果主脑离线我就答不了了。'},
    'both': {'en': "Heads up: both my brains are offline right now, so I can't answer questions. Timers and stop "
                   "still work.",
             'zh': '提醒一下：我的两个大脑现在都离线了，暂时回答不了问题。计时器和"停"还能用。'},
}


class BrainHealth:
    def __init__(self, probe_studio, probe_cloud, *, check_studio=None, fail_after=2):
        # probe_studio: is the MacBook reachable (every 30 s); check_studio: does it answer a question (hourly)
        self.probe_studio, self.probe_cloud, self.fail_after = probe_studio, probe_cloud, fail_after
        self.check_studio = check_studio or probe_studio
        self.studio_up = self.cloud_up = True
        self.studio_error = self.cloud_error = ''
        self._fails = 0  # main brain failures in a row: one slow answer while it is busy is not an outage
        self._probe_error = self._answer_error = ''  # reachable, and answers: a probe can't clear a bad answer
        self._told = set()  # brains whose outage has been announced
        self._lock = threading.Lock()

    @staticmethod
    def _run(probe):
        try:
            return probe() or ''
        except Exception as exc:
            return type(exc).__name__

    def probe(self):
        self._studio(self._run(self.probe_studio))

    def _studio(self, error, answer=False):
        with self._lock:
            if answer:  # the proxy can connect while the model behind it is gone: only an answer clears this
                self._answer_error = error
            else:
                self._fails = self._fails + 1 if error else 0
                if not error or self._fails >= self.fail_after:
                    self._probe_error = error
            down = self._probe_error or self._answer_error
            if down:
                self.studio_up, self.studio_error = False, down
            else:
                self.studio_up, self.studio_error = True, ''
                self._told.discard('studio')

    def check(self):
        error = self._run(self.check_studio)
        if error:  # one slow answer while it is busy is not an outage: ask once more
            error = self._run(self.check_studio)
        self._studio(error, answer=True)
        self._cloud(self._run(self.probe_cloud))  # rare, so one failure is enough

    def saw_cloud_ok(self):
        """A real cloud answer came back: the backup works, whatever the last check said."""
        self._cloud('')

    def _cloud(self, error):
        with self._lock:
            self.cloud_up, self.cloud_error = not error, error
            if not error:
                self._told.discard('cloud')

    def take_notice(self, lang):
        with self._lock:
            new = [k for k, up in (('studio', self.studio_up), ('cloud', self.cloud_up))
                   if not up and k not in self._told]
            self._told.update(new)
            both = not self.studio_up and not self.cloud_up
        if not new:
            return None
        return NOTICE['both'][lang] if both else ' '.join(NOTICE[k][lang] for k in new)

    def state(self):
        with self._lock:
            return {'studio': 'up' if self.studio_up else 'down', 'studio_error': self.studio_error,
                    'cloud': 'up' if self.cloud_up else 'down', 'cloud_error': self.cloud_error}


class NoticeTurns:
    """When the notice may be said: after the whole answer to a woken question (not after the bridge line while the
    cloud is still answering, a timer alarm, an apology, or speech heard without the wake word)."""

    def __init__(self):
        self.pending = False

    def turn_started(self, woken):
        self.pending = woken

    def reply_done(self, idle):
        if not (self.pending and idle):
            return False
        self.pending = False
        return True
