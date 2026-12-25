"""DCTP v1.4 samples. Device time is for measurements, never command deadlines."""
from __future__ import annotations

import math

MASK = 0xFFFFFFFF
HALF = 1 << 31
LINE_FIELDS = ("line_error", "line_bits", "left_cps", "right_cps",
               "left_pwm", "right_pwm", "left_count", "right_count")


def expand_line1(values: object) -> dict | None:
    """Decode a fixed, self-identifying compact STM32 line-car sample."""
    if not isinstance(values, list) or len(values) != len(LINE_FIELDS):
        return None
    if not all(type(v) in (int, float) and -1e38 <= v <= 1e38 and math.isfinite(v) for v in values):
        return None
    bits = values[1]
    if type(bits) is not int or not 0 <= bits <= 255:
        return None
    data = dict(zip(LINE_FIELDS, values))
    data.update({f"line_{i}": (bits >> i) & 1 for i in range(8)})
    return data


def _uint32(value: object) -> int | None:
    return value if type(value) is int and 0 <= value <= MASK else None


class TelemetryClock:
    """Align unsigned millisecond ticks with the host monotonic time base."""

    def __init__(self):
        self._n: int | None = None
        self._ts: int | None = None
        self._sample = 0.0
        self._arrival = 0.0
        self.source = "PC"
        self.clear_counts()

    def clear_counts(self):
        self.numbered = self.lost = self.duplicates = self.late = 0
        self._n = None

    @property
    def loss_ratio(self) -> float:
        return self.lost / max(1, self.numbered + self.lost)

    def observe(self, stamp: object, sequence: object, now: float) -> float | None:
        ts, n = _uint32(stamp), _uint32(sequence)
        elapsed = None if ts is None or self._ts is None else (ts - self._ts) & MASK
        # A reboot can reset both counters. A small reversal alone is a late frame.
        reboot = (elapsed is not None and elapsed >= HALF and ts is not None and ts < 10000
                  and n is not None and n < 16 and self._n is not None
                  and (n == 0 or self._n - n > 16))
        if n is not None:
            if self._n is not None and not reboot:
                step = (n - self._n) & MASK
                if step == 0:
                    self.duplicates += 1
                    return None
                if step >= HALF:
                    self.late += 1
                    return None
                self.lost += step - 1
            self.numbered += 1
        self._n = n
        # Missing metadata or a large, implausible jump starts a fresh alignment.
        if elapsed is not None and elapsed < HALF and elapsed / 1000 <= now - self._arrival + 60:
            self._sample += elapsed / 1000
        else:
            self._sample = max(now, self._sample)
        self._ts = ts
        self._arrival = now
        self.source = "MCU" if ts is not None else "PC"
        return self._sample
