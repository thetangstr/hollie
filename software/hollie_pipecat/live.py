"""Live mode: "let's talk" starts a back-and-forth without the wake word, until "bye" or a minute of quiet. In live
mode, talking over Hollie interrupts her and becomes the next turn (outside it, only "stop" and the wake word do, so
the TV over her voice is ignored). Speech in live mode keeps follow-up authority: it was not addressed by name."""
from collections import deque
import re
import time

START = re.compile(r"^\W*(?:(?:hey\W+)?(?:hollie|holly)\W+)?(?:(?:ok(?:ay)?|so)\W+)?"
                   r"(?:let'?s\s+(?:talk|chat)|(?:can|could)\s+we\s+(?:talk|chat|have\s+a\s+conversation)"
                   r"|(?:talk|chat)\s+with\s+me|conversation\s+mode)(?:\s+(?:for\s+a\s+(?:bit|while)|now))?\W*$"
                   r"|^\W*(?:我们|咱们|你)?(?:来|陪我)?(?:聊聊天?|聊一聊|聊会儿天?|聊天)吧?\W*$|^\W*(?:打开|开启)?聊天模式\W*$", re.I)
END = re.compile(r"^\W*(?:(?:ok(?:ay)?|alright|all\s+right)\W+)?(?:bye(?:[- ]bye)?|goodbye|that'?s\s+all|"
                 r"we'?re\s+done|i'?m\s+done|end\s+(?:the\s+)?conversation)"
                 r"(?:\W+(?:hollie|holly|for\s+now|thanks?|thank\s+you))*\W*$"
                 r"|^\W*(?:好了?\W*)?(?:再见|拜拜|不聊了|就这样吧|结束聊天)\W*$", re.I)
STARTED = {'en': "Sure, let's talk. Say bye when you're done.", 'zh': '好呀，我们聊吧。说再见就结束。'}
WAKE_ONLY = {'en': "I only listen after you say Hey Hollie, so just start each question with that.",
             'zh': '我只在你叫我 Hey Hollie 之后才听，每次先叫我一声就好。'}  # follow-up listening is off
ENDED = {'en': 'Okay, talk to you later.', 'zh': '好的，下次再聊。'}
_WORD = re.compile(r"[a-z0-9']+|[一-鿿]+", re.I)
_FILLER = {'hmm', 'hm', 'um', 'uh', 'okay', 'ok', 'yeah', 'yes', 'no', 'mm', 'oh', 'ah', '嗯', '啊', '哦', '对'}


def is_start(text):
    return bool(START.search(text or ''))


def is_end(text):
    return bool(END.search(text or ''))


def lang(text):
    return 'zh' if re.search(r'[一-鿿]', text or '') else 'en'


def barge_in(text, said, min_units=2):
    """Speech over her that should interrupt: at least two words (or two Chinese characters) that aren't just a
    filler, and not mostly her own words coming back through the echo canceller. After she has stopped, one word
    ("why?") is enough: min_units=1."""
    words = _units(text)
    if not words or sum(len(w) if _cjk(w) else 1 for w in words) < min_units or all(w in _FILLER for w in words):
        return False
    hers = {u for line in said for u in _units(line, pairs=True)}
    mine = _units(text, pairs=True)
    return sum(u in hers for u in mine) / len(mine) < 0.6


def _cjk(word):
    return '\u4e00' <= word[0] <= '\u9fff'


def _units(text, pairs=False):
    """English words; Chinese runs whole, or as character pairs for the echo comparison (single shared characters
    are too common to tell her words from a reply)."""
    out = []
    for w in _WORD.findall((text or '').lower()):
        if pairs and _cjk(w) and len(w) > 1:
            out += [w[i:i + 2] for i in range(len(w) - 1)]
        else:
            out.append(w)
    return out


class LiveMode:
    def __init__(self, idle_s=60.0, max_s=600.0, clock=time.monotonic):
        self.idle_s, self.max_s, self.clock = idle_s, max_s, clock  # max_s: a TV she keeps answering can't hold it
        self.on, self.last, self.began = False, 0.0, 0.0
        self.said = deque(maxlen=4)  # her latest sentences, to tell her echo from someone talking over her

    def start(self):
        self.on = True
        self.last = self.began = self.clock()

    def end(self):
        self.on = False

    def touch(self):
        if self.active:
            self.last = self.clock()

    @property
    def active(self):
        now = self.clock()
        if self.on and (now - self.last >= self.idle_s or now - self.began >= self.max_s):
            self.on = False
        return self.on
