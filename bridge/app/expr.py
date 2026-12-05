"""A small, safe expression language for custom strategy rules (no eval, no imports, no loops).

    crosses_above(ema(9), ema(21)) and rsi(14) < 70 and close > highest(high, 20)

Every expression is evaluated over a whole series of closed bars at once and gives one value per bar.
Series:    open high low close volume hour weekday (Europe/Stockholm, weekday 0 = Monday)
Functions: ema(n) / ema(src, n), sma, rsi, atr(n), highest(src, n), lowest(src, n), prev(src, k),
           change(src, k), crosses_above(a, b), crosses_below(a, b), bb_upper(src, n, k), bb_lower(src, n, k),
           macd(src, fast, slow), macd_signal(src, fast, slow, signal), abs(x), min(a, b), max(a, b)
Operators: + - * /  < > <= >= == !=  and or not  ( )
A bar where any input is missing (indicator warm-up) evaluates to "no".
"""
from __future__ import annotations

import math
import re
from datetime import datetime
from typing import Callable, Dict, List, Optional, Sequence, Tuple, Union

try:
    from zoneinfo import ZoneInfo
except ImportError:  # pragma: no cover
    from backports.zoneinfo import ZoneInfo  # type: ignore

MAX_LEN = 600
MAX_DEPTH = 40
MAX_N = 1000

Series = List[Optional[float]]


def _bar_seconds(bars) -> int:
    """Length of one bar in seconds (the most common gap between bar times; weekends and holidays are rarer)."""
    gaps = {}
    for a, b in zip(bars, bars[1:]):
        g = int(b["time"]) - int(a["time"])
        if g > 0:
            gaps[g] = gaps.get(g, 0) + 1
    return max(gaps, key=gaps.get) if gaps else 0


class ExprError(ValueError):
    pass


# ---- tokenizer & parser ---------------------------------------------------------
TOKEN = re.compile(r"\s*(?:(\d+(?:\.\d+)?)|([A-Za-z_][A-Za-z0-9_]*)|(<=|>=|==|!=|[-+*/<>(),]))")
SERIES = {"open", "high", "low", "close", "volume", "hour", "weekday"}
KEYWORDS = {"and", "or", "not"}

Node = Tuple  # ("num", v) | ("series", name) | ("call", name, [args]) | ("bin", op, a, b) | ("not", a) | ("neg", a)


def _tokens(src: str) -> List[Tuple[str, str, int]]:
    out, i = [], 0
    while i < len(src):
        if src[i:].strip() == "":
            break
        m = TOKEN.match(src, i)
        if not m:
            raise ExprError(f"Okänt tecken vid position {i + 1}: '{src[i:].strip()[:10]}'")
        num, name, op = m.groups()
        pos = m.start() + (len(m.group(0)) - len(m.group(0).lstrip()))
        out.append(("num", num, pos) if num else ("name", name.lower(), pos) if name else ("op", op, pos))
        i = m.end()
    return out


class _Parser:
    def __init__(self, src: str):
        self.t = _tokens(src)
        self.i = 0
        self.depth = 0

    def peek(self, kind=None, val=None):
        if self.i >= len(self.t):
            return None
        k, v, _ = self.t[self.i]
        if (kind and k != kind) or (val and v != val):
            return None
        return self.t[self.i]

    def take(self, kind=None, val=None):
        tok = self.peek(kind, val)
        if not tok:
            where = f"vid position {self.t[self.i][2] + 1}" if self.i < len(self.t) else "i slutet"
            raise ExprError(f"Förväntade {val or kind} {where}.")
        self.i += 1
        return tok

    def parse(self) -> Node:
        if not self.t:
            raise ExprError("Tomt uttryck.")
        node = self.or_()
        if self.i < len(self.t):
            raise ExprError(f"Oväntat '{self.t[self.i][1]}' vid position {self.t[self.i][2] + 1}.")
        return node

    def _deeper(self):
        self.depth += 1
        if self.depth > MAX_DEPTH:
            raise ExprError("Uttrycket är för djupt nästlat.")

    def or_(self):
        n = self.and_()
        while self.peek("name", "or"):
            self.i += 1
            n = ("bin", "or", n, self.and_())
        return n

    def and_(self):
        n = self.not_()
        while self.peek("name", "and"):
            self.i += 1
            n = ("bin", "and", n, self.not_())
        return n

    def not_(self):
        if self.peek("name", "not"):
            self.i += 1
            self._deeper()
            try:
                return ("not", self.not_())
            finally:
                self.depth -= 1
        return self.cmp()

    def cmp(self):
        n = self.sum()
        tok = self.peek("op")
        if tok and tok[1] in ("<", ">", "<=", ">=", "==", "!="):
            self.i += 1
            n = ("bin", tok[1], n, self.sum())
        return n

    def sum(self):
        n = self.prod()
        while (tok := self.peek("op")) and tok[1] in "+-" and len(tok[1]) == 1:
            self.i += 1
            n = ("bin", tok[1], n, self.prod())
        return n

    def prod(self):
        n = self.unary()
        while (tok := self.peek("op")) and tok[1] in "*/" and len(tok[1]) == 1:
            self.i += 1
            n = ("bin", tok[1], n, self.unary())
        return n

    def unary(self):
        if self.peek("op", "-"):
            self.i += 1
            self._deeper()
            try:
                return ("neg", self.unary())
            finally:
                self.depth -= 1
        return self.atom()

    def atom(self):
        """Depth counts how far brackets/calls are nested right now (not how many terms the expression has)."""
        self._deeper()
        try:
            return self._atom()
        finally:
            self.depth -= 1

    def _atom(self):
        if self.peek("op", "("):
            self.i += 1
            n = self.or_()
            self.take("op", ")")
            return n
        if (tok := self.peek("num")):
            self.i += 1
            return ("num", float(tok[1]))
        tok = self.take("name")
        name = tok[1]
        if name in KEYWORDS:
            raise ExprError(f"'{name}' kan inte stå här (position {tok[2] + 1}).")
        if self.peek("op", "("):
            self.i += 1
            args = []
            if not self.peek("op", ")"):
                args.append(self.or_())
                while self.peek("op", ","):
                    self.i += 1
                    args.append(self.or_())
            self.take("op", ")")
            if name not in FUNCS:
                raise ExprError(f"Okänd funktion '{name}'. Finns: {', '.join(sorted(FUNCS))}.")
            return ("call", name, args)
        if name not in SERIES:
            raise ExprError(f"Okänt namn '{name}'. Serier: {', '.join(sorted(SERIES))}.")
        return ("series", name)


# ---- series helpers -------------------------------------------------------------
def _const(v: float, n: int) -> Series:
    return [v] * n


def _ema(xs: Series, n: int) -> Series:
    out: Series = [None] * len(xs)
    k, e, seen, acc = 2 / (n + 1), None, 0, 0.0
    for i, x in enumerate(xs):
        if x is None:
            continue
        if e is None:
            seen += 1
            acc += x
            if seen == n:
                e = acc / n
                out[i] = e
        else:
            e = x * k + e * (1 - k)
            out[i] = e
    return out


def _sma(xs: Series, n: int) -> Series:
    out: Series = [None] * len(xs)
    for i in range(n - 1, len(xs)):
        w = xs[i - n + 1:i + 1]
        if None not in w:
            out[i] = sum(w) / n  # type: ignore[arg-type]
    return out


def _rsi(xs: Series, n: int) -> Series:
    out: Series = [None] * len(xs)
    ag = al = None
    for i in range(1, len(xs)):
        if xs[i] is None or xs[i - 1] is None:
            continue
        d = xs[i] - xs[i - 1]  # type: ignore[operator]
        g, l = max(d, 0.0), max(-d, 0.0)
        if ag is None:
            if i >= n:
                w = [xs[j] - xs[j - 1] for j in range(i - n + 1, i + 1) if xs[j] is not None and xs[j - 1] is not None]  # type: ignore[operator]
                if len(w) == n:
                    ag, al = sum(max(x, 0) for x in w) / n, sum(max(-x, 0) for x in w) / n
        else:
            ag, al = (ag * (n - 1) + g) / n, (al * (n - 1) + l) / n  # type: ignore[operator]
        if ag is not None:
            out[i] = 100.0 if al == 0 else 100 - 100 / (1 + ag / al)
    return out


def _window(xs: Series, n: int, f) -> Series:
    out: Series = [None] * len(xs)
    for i in range(n - 1, len(xs)):
        w = xs[i - n + 1:i + 1]
        if None not in w:
            out[i] = f(w)
    return out


def _shift(xs: Series, k: int) -> Series:
    return [None] * k + xs[:len(xs) - k] if k > 0 else list(xs)


def _int_arg(node: Node, what: str, lo: int = 1) -> int:
    if node[0] != "num" or not float(node[1]).is_integer():
        raise ExprError(f"{what} måste vara ett heltal.")
    v = int(node[1])
    if not lo <= v <= MAX_N:
        raise ExprError(f"{what} måste vara {lo}–{MAX_N}.")
    return v


def _num_arg(node: Node, what: str) -> float:
    if node[0] != "num":
        raise ExprError(f"{what} måste vara ett tal.")
    return float(node[1])


# name -> (min args, max args); evaluation in _call
FUNCS: Dict[str, Tuple[int, int]] = {
    "ema": (1, 2), "sma": (1, 2), "rsi": (1, 2), "atr": (1, 1), "highest": (1, 2), "lowest": (1, 2),
    "prev": (1, 2), "change": (1, 2), "crosses_above": (2, 2), "crosses_below": (2, 2), "bb_upper": (1, 3),
    "bb_lower": (1, 3), "macd": (0, 3), "macd_signal": (0, 4), "abs": (1, 1), "min": (2, 2), "max": (2, 2),
    # market structure (smart money concepts)
    "swing_high": (0, 1), "swing_low": (0, 1), "structure": (0, 1), "htf_structure": (1, 2),
    "fvg_up": (0, 0), "fvg_down": (0, 0), "session_high": (2, 2), "session_low": (2, 2),
}


class Compiled:
    """A parsed rule. `lookback` = bars needed before it can be true; `evaluate(bars)` = one bool per bar."""

    def __init__(self, src: str, tz: str = "Europe/Stockholm"):
        src = (src or "").strip()
        if len(src) > MAX_LEN:
            raise ExprError(f"Regeln är för lång (max {MAX_LEN} tecken).")
        self.src = src
        self.tz = tz
        self.node = _Parser(src).parse()
        self.lookback = self._check(self.node)

    # validate arities/args statically and compute the longest window
    def _check(self, n: Node) -> int:
        kind = n[0]
        if kind in ("num", "series"):
            return 1
        if kind in ("not", "neg"):
            return self._check(n[1])
        if kind == "bin":
            return max(self._check(n[2]), self._check(n[3]))
        name, args = n[1], n[2]
        lo, hi = FUNCS[name]
        if not lo <= len(args) <= hi:
            raise ExprError(f"{name}() tar {lo}–{hi} argument." if lo != hi else f"{name}() tar {lo} argument.")
        inner = max([self._check(a) for a in args if a[0] != "num"] + [1])
        nums = [a for a in args if a[0] == "num"]
        if name in ("ema", "sma", "rsi", "highest", "lowest"):
            period = _int_arg(args[-1], f"Perioden i {name}()")
            return inner + period * (3 if name in ("ema", "rsi") else 1)
        if name == "atr":
            return _int_arg(args[0], "Perioden i atr()") * 3
        if name in ("prev", "change"):
            k = _int_arg(args[1], f"Antal staplar i {name}()") if len(args) == 2 else 1
            return inner + k
        if name in ("bb_upper", "bb_lower"):
            return inner + (_int_arg(nums[0], f"Perioden i {name}()") if len(args) >= 2 and args[1][0] == "num" else 20)
        if name in ("macd", "macd_signal"):
            return 26 * 3 + 9
        if name in ("swing_high", "swing_low", "structure"):
            k = _int_arg(args[0], f"Antal staplar i {name}()") if args else 2
            return (2 * k + 1) * 6
        if name == "htf_structure":
            m = _int_arg(args[0], "Minuter i htf_structure()")
            k = _int_arg(args[1], "Antal staplar i htf_structure()") if len(args) > 1 else 2
            return min(MAX_N, (2 * k + 1) * 6 * max(1, m // 5))  # assumes ≥ M5 bars; capped
        if name in ("session_high", "session_low"):
            for a in args:
                v = _num_arg(a, f"Klockslaget i {name}()")
                if not 0 <= v <= 24:
                    raise ExprError(f"Klockslagen i {name}() måste vara 0–24.")
            return 300
        if name in ("fvg_up", "fvg_down"):
            return 3
        return inner

    # ---- evaluation ----------------------------------------------------------
    def evaluate(self, bars: Sequence[Dict]) -> List[bool]:
        self._bars = bars
        self._cache: Dict[str, Series] = {}
        n = len(bars)
        vals = self._eval(self.node)
        return [bool(v) and v is not None and not (isinstance(v, float) and math.isnan(v)) for v in vals][:n]

    def values(self, bars: Sequence[Dict]) -> Series:
        self._bars = bars
        self._cache = {}
        return self._eval(self.node)

    def _series(self, name: str) -> Series:
        if name not in self._cache:
            if name in ("hour", "weekday"):
                # the time the bar *closed*, i.e. when the agent decides and the session filter is checked -
                # the bar's open time was one bar earlier than the filter (an H1 rule "hour >= 9" fired at 10:00)
                z = ZoneInfo(self.tz)
                step = _bar_seconds(self._bars)
                ds = [datetime.fromtimestamp(b["time"] + step, z) for b in self._bars]
                self._cache[name] = [float(d.hour + d.minute / 60) if name == "hour" else float(d.weekday()) for d in ds]
            else:
                self._cache[name] = [float(b[name]) for b in self._bars]
        return self._cache[name]

    def _eval(self, n: Node) -> Series:
        size = len(self._bars)
        kind = n[0]
        if kind == "num":
            return _const(float(n[1]), size)
        if kind == "series":
            return self._series(n[1])
        if kind == "neg":
            return [None if v is None else -v for v in self._eval(n[1])]
        if kind == "not":
            return [None if v is None else float(not v) for v in self._eval(n[1])]
        if kind == "bin":
            op, a, b = n[1], self._eval(n[2]), self._eval(n[3])
            return [_bin(op, x, y) for x, y in zip(a, b)]
        return self._call(n[1], n[2])

    def _src_and_n(self, args, default_src="close"):
        if len(args) == 1:
            return self._series(default_src), _int_arg(args[0], "Perioden")
        return self._eval(args[0]), _int_arg(args[1], "Perioden")

    def _call(self, name: str, args: List[Node]) -> Series:
        if name == "ema":
            return _ema(*self._src_and_n(args))
        if name == "sma":
            return _sma(*self._src_and_n(args))
        if name == "rsi":
            return _rsi(*self._src_and_n(args))
        if name in ("highest", "lowest"):
            src, k = self._src_and_n(args, "high" if name == "highest" else "low")
            return _window(src, k, max if name == "highest" else min)
        if name == "atr":
            k = _int_arg(args[0], "Perioden")
            h, l, c = self._series("high"), self._series("low"), self._series("close")
            tr: Series = [h[0] - l[0]] + [max(h[i] - l[i], abs(h[i] - c[i - 1]), abs(l[i] - c[i - 1])) for i in range(1, len(c))]  # type: ignore[operator]
            out: Series = [None] * len(c)
            if len(c) > k:
                a = sum(tr[1:k + 1]) / k  # type: ignore[arg-type]
                out[k] = a
                for i in range(k + 1, len(c)):
                    a = (a * (k - 1) + tr[i]) / k  # type: ignore[operator]
                    out[i] = a
            return out
        if name in ("prev", "change"):
            src = self._eval(args[0])
            k = _int_arg(args[1], "Antal staplar") if len(args) == 2 else 1
            p = _shift(src, k)
            return p if name == "prev" else [None if x is None or y is None else x - y for x, y in zip(src, p)]
        if name in ("crosses_above", "crosses_below"):
            a, b = self._eval(args[0]), self._eval(args[1])
            out = [None] * len(a)
            for i in range(1, len(a)):
                if None in (a[i], b[i], a[i - 1], b[i - 1]):
                    continue
                up = a[i - 1] <= b[i - 1] and a[i] > b[i]  # type: ignore[operator]
                dn = a[i - 1] >= b[i - 1] and a[i] < b[i]  # type: ignore[operator]
                out[i] = float(up if name == "crosses_above" else dn)
            return out
        if name in ("bb_upper", "bb_lower"):
            src = self._eval(args[0]) if args and args[0][0] != "num" else self._series("close")
            rest = args[1:] if args and args[0][0] != "num" else args
            k = _int_arg(rest[0], "Perioden") if rest else 20
            mult = _num_arg(rest[1], "Antal standardavvikelser") if len(rest) > 1 else 2.0
            mid = _sma(src, k)
            sd = _window(src, k, lambda w: math.sqrt(sum((x - sum(w) / k) ** 2 for x in w) / k))
            sign = 1 if name == "bb_upper" else -1
            return [None if m is None or s is None else m + sign * mult * s for m, s in zip(mid, sd)]
        if name in ("macd", "macd_signal"):
            src = self._eval(args[0]) if args and args[0][0] != "num" else self._series("close")
            nums = [_int_arg(a, "Perioden") for a in args if a[0] == "num"]
            fast, slow = (nums + [12, 26])[:2] if len(nums) < 2 else nums[:2]
            line = [None if f is None or s is None else f - s for f, s in zip(_ema(src, fast), _ema(src, slow))]
            if name == "macd":
                return line
            sig = nums[2] if len(nums) > 2 else 9
            return _ema(line, sig)
        if name in ("swing_high", "swing_low"):
            k = _int_arg(args[0], "Antal staplar") if args else 2
            hs, ls = _swings(self._series("high"), self._series("low"), k)
            return hs if name == "swing_high" else ls
        if name == "structure":
            k = _int_arg(args[0], "Antal staplar") if args else 2
            return _structure(self._series("high"), self._series("low"), k)
        if name == "htf_structure":
            m = _int_arg(args[0], "Minuter")
            k = _int_arg(args[1], "Antal staplar") if len(args) > 1 else 2
            return _htf_structure(self._bars, m * 60, k)
        if name in ("fvg_up", "fvg_down"):
            h, l = self._series("high"), self._series("low")
            out = [None, None] + [0.0] * max(0, len(h) - 2)
            for i in range(2, len(h)):
                out[i] = float(l[i] > h[i - 2]) if name == "fvg_up" else float(h[i] < l[i - 2])  # type: ignore[operator]
            return out[:len(h)]
        if name in ("session_high", "session_low"):
            return _session(self._bars, self.tz, _num_arg(args[0], ""), _num_arg(args[1], ""), name == "session_high")
        if name == "abs":
            return [None if v is None else abs(v) for v in self._eval(args[0])]
        if name in ("min", "max"):
            f = min if name == "min" else max
            return [None if x is None or y is None else f(x, y) for x, y in zip(self._eval(args[0]), self._eval(args[1]))]
        raise ExprError(f"Okänd funktion '{name}'.")  # pragma: no cover


def _bin(op: str, x: Optional[float], y: Optional[float]) -> Optional[float]:
    if op == "and":
        return None if x is None or y is None else float(bool(x) and bool(y))
    if op == "or":
        if x is None and y is None:
            return None
        return float(bool(x) or bool(y))
    if x is None or y is None:
        return None
    if op == "+":
        return x + y
    if op == "-":
        return x - y
    if op == "*":
        return x * y
    if op == "/":
        return None if y == 0 else x / y
    return float({"<": x < y, ">": x > y, "<=": x <= y, ">=": x >= y, "==": x == y, "!=": x != y}[op])


def _is_swing(xs: Series, j: int, k: int, sign: int) -> bool:
    """xs[j] beats the k bars after it and is at least as extreme as the k bars before (equal highs/lows - common
    on round prices - still give one swing)."""
    v = xs[j] * sign  # type: ignore[operator]
    return all(v >= xs[x] * sign for x in range(j - k, j)) and all(v > xs[x] * sign for x in range(j + 1, j + k + 1))  # type: ignore[operator]


def _swings(h: Series, l: Series, k: int) -> Tuple[Series, Series]:
    """Latest *confirmed* fractal swing high/low at each bar: a bar whose high (low) beats the k bars on each side,
    known k bars after it formed (no look-ahead)."""
    n = len(h)
    hs: Series = [None] * n
    ls: Series = [None] * n
    last_h = last_l = None
    for i in range(n):
        j = i - k  # the candidate that just got its k right-hand bars
        if j >= k:
            if _is_swing(h, j, k, 1):  # type: ignore[operator]
                last_h = h[j]
            if _is_swing(l, j, k, -1):  # type: ignore[operator]
                last_l = l[j]
        hs[i], ls[i] = last_h, last_l
    return hs, ls


def _structure(h: Series, l: Series, k: int) -> Series:
    """+1 = higher highs and higher lows (up), -1 = lower highs and lower lows (down), 0 = mixed; from the last two
    confirmed swing highs and lows."""
    n = len(h)
    out: Series = [None] * n
    highs: List[float] = []
    lows: List[float] = []
    for i in range(n):
        j = i - k
        if j >= k:
            if _is_swing(h, j, k, 1):  # type: ignore[operator]
                highs.append(h[j])  # type: ignore[arg-type]
            if _is_swing(l, j, k, -1):  # type: ignore[operator]
                lows.append(l[j])  # type: ignore[arg-type]
        if len(highs) >= 2 and len(lows) >= 2:
            up = highs[-1] > highs[-2] and lows[-1] > lows[-2]
            dn = highs[-1] < highs[-2] and lows[-1] < lows[-2]
            out[i] = 1.0 if up else -1.0 if dn else 0.0
    return out


def _htf_structure(bars: Sequence[Dict], sec: int, k: int) -> Series:
    """structure() on a higher timeframe (e.g. 60 = H1 on M5 bars), using only HTF bars that have closed."""
    groups: List[List[float]] = []  # [start, high, low]
    idx: List[int] = []  # per LTF bar: index of the HTF bar it belongs to
    for b in bars:
        start = int(b["time"]) // sec * sec
        if groups and groups[-1][0] == start:
            g = groups[-1]
            g[1], g[2] = max(g[1], b["high"]), min(g[2], b["low"])
        else:
            groups.append([start, b["high"], b["low"]])
        idx.append(len(groups) - 1)
    st = _structure([g[1] for g in groups], [g[2] for g in groups], k)
    step = _bar_seconds(bars)
    out: Series = []
    for b, gi in zip(bars, idx):
        closed = gi if int(b["time"]) + step >= groups[gi][0] + sec else gi - 1  # this LTF bar closes the HTF bar?
        out.append(st[closed] if closed >= 0 else None)
    return out


def _session(bars: Sequence[Dict], tz: str, a: float, b: float, high: bool) -> Series:
    """Today's high/low of the bars inside [a, b) Swedish time - known from the bar that closes the window on."""
    z = ZoneInfo(tz)
    step = _bar_seconds(bars)
    out: Series = []
    day, val, done = None, None, False
    for bar in bars:
        d = datetime.fromtimestamp(int(bar["time"]), z)
        if d.date() != day:
            day, val, done = d.date(), None, False
        h = d.hour + d.minute / 60
        if a <= h < b:
            v = bar["high"] if high else bar["low"]
            val = v if val is None else (max(val, v) if high else min(val, v))
        end = datetime.fromtimestamp(int(bar["time"]) + step, z)
        if val is not None and (end.hour + end.minute / 60 >= b or end.date() != day):
            done = True
        out.append(val if done else None)
    return out


HELP = """Exempel:  crosses_above(ema(9), ema(21)) and rsi(14) < 70 and close > highest(high, 20)

Regeln räknas på varje stängd stapel och är sann eller falsk.
Serier:     open high low close volume
            hour (svensk tid när stapeln stängde = när agenten beslutar, t.ex. 9.5 = 09:30), weekday (0 = måndag … 6 = söndag)
Funktioner: ema(n) eller ema(serie, n), sma(...), rsi(...)     – glidande medel och RSI (standard: close)
            atr(n)                                              – Average True Range
            highest(serie, n), lowest(serie, n)                 – högsta/lägsta senaste n staplarna
            prev(serie, k), change(serie, k)                    – värdet / förändringen k staplar bakåt
            crosses_above(a, b), crosses_below(a, b)            – a korsar b på den här stapeln
            bb_upper(serie, n, k), bb_lower(serie, n, k)        – Bollinger-band
            macd(serie, snabb, långsam), macd_signal(serie, snabb, långsam, signal)
            abs(x), min(a, b), max(a, b)
Struktur:   swing_high(k), swing_low(k)                         – senaste bekräftade swing (fraktal, k staplar på var sida, standard 2)
            structure(k)                                        – 1 = högre toppar och bottnar, -1 = lägre, 0 = blandat
            htf_structure(minuter, k)                           – samma på högre tidsram, t.ex. htf_structure(60) = H1
            fvg_up(), fvg_down()                                – en fair value gap (lucka) bildades på stapeln
            session_high(från, till), session_low(från, till)   – dagens högsta/lägsta mellan klockslagen (svensk tid),
                                                                  t.ex. session_high(2, 9) = Asia-rangens topp
Operatorer: + - * /   < > <= >= == !=   and or not   ( )
En stapel där något värde saknas (indikatorn har inte hunnit starta) räknas som falsk."""
