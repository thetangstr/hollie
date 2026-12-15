"""Keep a reserve of the owner's Gemini allowance, read from `agy -p /usage`."""
import re
import time

ROW = re.compile(r'^(?P<group>[^\t]+)\t(?P<limit>[^\t]+)\t(?P<pct>\d+(?:\.\d+)?)%')


def parse_usage(text):
    out = {}
    for line in text.splitlines():
        m = ROW.match(line.strip('\r'))
        if m:
            out[f"{m['group'].strip()}/{m['limit'].strip()}"] = float(m['pct'])
    return out


class UsageGate:
    def __init__(self, run, reserve, max_age_s, clock=time.monotonic):
        self.run, self.reserve, self.max_age_s, self.clock = run, reserve, max_age_s, clock
        self.values = {}
        self.read_at = None

    def mark_stale(self):
        self.read_at = None

    def _refresh(self):
        if self.read_at is not None and self.clock() - self.read_at < self.max_age_s:
            return
        self.read_at = self.clock()
        try:
            values = parse_usage(self.run())
        except Exception:
            return  # keep the last reading; no credits exist, so failing open cannot cost money
        if values:
            self.values = values

    def gemini_min(self, pool='Gemini Models'):
        left = [v for k, v in self.values.items() if k.startswith(pool + '/')]
        return min(left) if left else None

    def allows(self, pool='Gemini Models'):
        self._refresh()
        lowest = self.gemini_min(pool)
        return lowest is None or lowest > self.reserve
