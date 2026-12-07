"""Learn a handwriting from inked OneNote pages and lay out text with it.

The user writes TEMPLATE_LINES with the pen on a OneNote page in their normal hand,
joined-up writing included, or transcribes notes they already have. `learn_notes` cuts
each line into letters, syllables and words; `layout` composes new text from those
pieces as pen strokes.
"""

from __future__ import annotations

import json
import math
import random
import re
from pathlib import Path
from statistics import median

# Short sentences, one per written line, with every letter, capital, umlaut, digit and
# the usual punctuation, in words people write often.
TEMPLATE_LINES = [
    "Victor jagt zwölf Boxkämpfer",
    "quer über den großen Sylter Deich.",
    "Am Abend kocht Clara Nudeln für Paul.",
    "Die Quelle liegt hinter Oberhausen, Jena und Ulm.",
    "Ärger, Öl und Übung gehören zum Xylophon-Kurs.",
    "Wir treffen Gina, Kai, Lena, Mia und Ralf um 18:30.",
    "Yvonne zählt 0 1 2 3 4 5 6 7 8 9 Euro (Preis?).",
    "„Zeit ist knapp!“, sagt Herr Schmidt; er hat recht.",
    "Ich weiß nicht, ob es Freitag in Trier regnet.",
    "Sie sehen eine schöne, ruhige Wiese im Herbst.",
]


def template_texts(n_lines: int) -> dict[int, str] | None:
    """Transcript of a template page with n_lines written lines (the block once or more)."""
    if not n_lines or n_lines % len(TEMPLATE_LINES):
        return None
    return {n: TEMPLATE_LINES[(n - 1) % len(TEMPLATE_LINES)] for n in range(1, n_lines + 1)}


# Typographic variants mapped onto characters the template has.
_NORMALIZE = str.maketrans(
    {"–": "-", "—": "-", "‒": "-", "…": "...", "\t": " ", "•": "·", "⇒": "→"}
)

Point = tuple[float, float]
Stroke = list[Point]

_PATH_RE = re.compile(r'<path d="(M[^"]*)"[^>]*?stroke="([^"]*)"[^>]*?stroke-width="([^"]*)"')


def parse_ink(html: str) -> list[dict]:
    """Return the ink strokes of a converted page as dicts {points, color, width}.

    one2html writes each stroke as an absolute `M x y` followed by relative `l` moves,
    in page pixels. Paths using other commands are shapes, not ink, and are skipped.
    """
    strokes = []
    for d, color, width in _PATH_RE.findall(html):
        if set(re.findall(r"[A-Za-z]", d)) - {"M", "l"}:
            continue
        nums = [float(n) for n in re.findall(r"-?\d+(?:\.\d+)?(?:e-?\d+)?", d)]
        if len(nums) < 2 or len(nums) % 2:
            continue
        x, y = nums[0], nums[1]
        pts = [(x, y)]
        for i in range(2, len(nums), 2):
            x += nums[i]
            y += nums[i + 1]
            pts.append((x, y))
        strokes.append({"points": pts, "color": color, "width": float(width)})
    return strokes


def _bbox(strokes: list[Stroke]) -> tuple[float, float, float, float]:
    xs = [p[0] for s in strokes for p in s]
    ys = [p[1] for s in strokes for p in s]
    return min(xs), min(ys), max(xs), max(ys)


def _merge_spans(items: list, lo, hi, tol: float) -> list[list]:
    """Group items whose [lo, hi] spans overlap or lie within tol of each other."""
    groups: list[list] = []
    end = None
    for it in sorted(items, key=lo):
        if groups and lo(it) <= end + tol:
            groups[-1].append(it)
            end = max(end, hi(it))
        else:
            groups.append([it])
            end = hi(it)
    return groups


def _thin(points: Stroke, min_step: float) -> Stroke:
    """Drop points closer than min_step to the last kept one; keep both ends."""
    out = [points[0]]
    for p in points[1:-1]:
        if abs(p[0] - out[-1][0]) + abs(p[1] - out[-1][1]) >= min_step:
            out.append(p)
    if len(points) > 1:
        out.append(points[-1])
    return [(round(x, 3), round(y, 3)) for x, y in out]


def _quote_glyphs(glyphs: dict) -> dict:
    """Build „ “ ' from the comma: German low and high quotes, apostrophe."""
    if "," not in glyphs:
        return {}
    out: dict[str, list[dict]] = {}
    for g in glyphs[","]:
        w = g["w"]
        flipped = [[(w - x, -y - 1.6) for x, y in s] for s in g["strokes"]]
        raised = [[(x, y - 1.6) for x, y in s] for s in g["strokes"]]

        def pair(strokes: list, w: float = w) -> dict:
            shift = w + 0.15
            copy = [[(x + shift, y) for x, y in s] for s in strokes]
            return {"w": w + shift, "strokes": strokes + copy}

        out.setdefault("„", []).append(pair(g["strokes"]))
        out.setdefault("“", []).append(pair(flipped))
        out.setdefault("'", []).append({"w": w, "strokes": raised})
    out['"'] = out["“"]
    out["”"] = out["“"]
    out["‘"] = out["’"] = out["'"]
    return out


def _umlaut_glyphs(glyphs: dict) -> dict:
    """Build a missing ö, Ä, ... from its base letter and the dots of another umlaut."""
    donors = [(u.isupper(), g) for u in "äöüÄÖÜ" for g in glyphs.get(u, [])
              if len(g["strokes"]) > g.get("nmain", len(g["strokes"]))]
    out: dict[str, list[dict]] = {}
    if not donors:
        return out

    def middle(g: dict) -> float:
        xs = [x for st in g["strokes"][: g.get("nmain", len(g["strokes"]))] for x, _ in st]
        return (min(xs) + max(xs)) / 2

    for umlaut, base in zip("äöüÄÖÜ", "aouAOU", strict=True):
        if umlaut in glyphs or base not in glyphs:
            continue
        for k, g in enumerate(glyphs[base]):
            upper, donor = donors[k % len(donors)]
            dx = middle(g) - middle(donor)
            dy = 0.8 * (upper - base.isupper())  # capitals carry their dots higher
            dots = [[(x + dx, y + dy) for x, y in st] for st in donor["strokes"][donor["nmain"]:]]
            out.setdefault(umlaut, []).append({**g, "strokes": g["strokes"] + dots})
    return out


CAPITALS = "ABCDEFGHIJKLMNOPQRSTUVWXYZÄÖÜ"


def _descender(g: dict) -> Stroke:
    """The tail of a g: from where its last main stroke starts the long way down to the end
    (a loop back up included)."""
    st = g["strokes"][g.get("nmain", len(g["strokes"])) - 1]
    top = max(range(len(st)), key=lambda i: st[i][1])  # lowest point
    while top > 0 and st[top - 1][1] <= st[top][1] + 0.02:
        top -= 1
    return [tuple(p) for p in st[top:]]


def _tailed_glyphs(glyphs: dict) -> dict:
    """Build a missing j from an i and y from a u, each with the tail of a g."""
    out: dict[str, list[dict]] = {}
    tails = [_descender(g) for g in glyphs.get("g", []) if g.get("nmain", 1)]
    for new, base in (("j", "i"), ("y", "u")):
        if new in glyphs or base not in glyphs or not tails:
            continue
        for k, g in enumerate(glyphs[base]):
            n = g.get("nmain", len(g["strokes"]))
            mains = [list(st) for st in g["strokes"][:n]]
            tail = tails[k % len(tails)]
            (ex, ey), (tx, ty) = mains[-1][-1], tail[0]
            mains[-1] += [(x - tx + ex, y - ty + ey) for x, y in tail[1:]]
            xs = [x for st in mains for x, _ in st]
            out.setdefault(new, []).append({
                **g, "strokes": mains + g["strokes"][n:], "nmain": n,
                "w": round(max(xs) - min(0.0, min(xs)), 3), "jr": False,
            })
    return out


def _bracket_glyphs(glyphs: dict) -> dict:
    """Build [ and ] as straight strokes as tall as the learned (."""
    if "(" not in glyphs or "[" in glyphs:
        return {}
    out: dict[str, list[dict]] = {}
    for g in glyphs["("]:
        ys = [y for st in g["strokes"] for _, y in st]
        top, bottom = min(ys), max(ys)
        out.setdefault("[", []).append(
            {"w": 0.4, "strokes": [[(0.4, top), (0.05, top), (0.0, bottom), (0.35, bottom)]]})
        out.setdefault("]", []).append(
            {"w": 0.4, "strokes": [[(0.0, top), (0.35, top), (0.4, bottom), (0.05, bottom)]]})
    return out


def _extra_glyphs(glyphs: dict) -> dict:
    """Glyphs built from learned ones: capitals never seen (written small), umlauts, j and
    y, square brackets, quotes."""
    small = {c: glyphs[c.lower()] for c in CAPITALS if c not in glyphs and c.lower() in glyphs}
    full = {**glyphs, **small}
    built = {**_tailed_glyphs(full), **_bracket_glyphs(full)}
    full = {**full, **built}
    return {**small, **built, **_umlaut_glyphs(full), **_quote_glyphs(full)}


def written_small(lib: dict) -> list[str]:
    """Capitals the library writes as small letters, because it never saw them."""
    return [c for c in CAPITALS if c not in lib["glyphs"] and c.lower() in lib["glyphs"]]


def missing_chars(text: str, lib: dict) -> list[str]:
    """Characters in text the library cannot write (whitespace is always fine)."""
    have = {k for k in lib["glyphs"] if len(k) == 1} | set(_extra_glyphs(lib["glyphs"]))
    return sorted({c for c in text.translate(_NORMALIZE) if not c.isspace() and c not in have})


def _pick(variants: list[dict], join_left: bool, join_right: bool, rnd: random.Random) -> dict:
    """Prefer a variant cut from the same place in a word (start, middle, end)."""
    def fits(g: dict, left: bool, right: bool | None) -> bool:
        return g.get("jl", False) == left and (right is None or g.get("jr", False) == right)

    pool = [g for g in variants if fits(g, join_left, join_right)]
    pool = pool or [g for g in variants if fits(g, join_left, None)] or variants
    return rnd.choice(pool[:4])  # variants come best fit first


def _cover(word: str, glyphs: dict) -> list[str]:
    """Split a word into the fewest learned pieces: whole syllables or words beat letters."""
    best: list[list[str] | None] = [[]] + [None] * len(word)
    for i in range(len(word)):
        if best[i] is None:
            continue
        for j in range(i + 1, min(len(word), i + 14) + 1):
            if word[i:j] in glyphs and (best[j] is None or len(best[i]) + 1 < len(best[j])):
                best[j] = best[i] + [word[i:j]]
    if best[-1] is None:
        raise ValueError(f"Cannot write {word!r} with the learned handwriting.")
    return best[-1]


def _place_word(word: str, glyphs: dict, h: float, gap: float, rnd: random.Random):
    """Strokes of one word from x=0 on baseline y=0, and its width.

    Letters cut from joined-up writing carry their joins: the next letter starts where
    the last one ended and both become one pen stroke, as in the original.
    """
    out: list[Stroke] = []
    late: list[Stroke] = []  # i-dots, t-bars, umlauts: written after the word
    right = 0.0
    prev: dict | None = None
    exit_idx = -1
    pieces = _cover(word, glyphs)
    for k, ch in enumerate(pieces):
        g = _pick(glyphs[ch], k > 0, k < len(pieces) - 1, rnd)
        s = h * rnd.gauss(1, 0.03)
        pts = [[(px * s, py * s) for px, py in st] for st in g["strokes"]]
        nmain = g.get("nmain", len(pts))
        join = prev is not None and prev.get("jr", False) and g.get("jl", False) and out
        dx = out[exit_idx][-1][0] - pts[0][0][0] if join else (right + gap * h if k else 0.0)
        moved = [[(px + dx, py) for px, py in st] for st in pts]
        mains, dots = moved[:nmain], moved[nmain:]
        if join:
            out[exit_idx] = out[exit_idx] + mains[0][1:]
            mains = mains[1:]
        out += mains
        if mains:
            exit_idx = len(out) - 1
        late += dots
        right = max([right] + [x for st in moved for x, _ in st])
        prev = g
    return out + late, right


def layout(
    text: str,
    lib: dict,
    x_height: float | None = None,
    max_width: float = 620,
    line_height: float = 3.6,
    letter_gap: float = 0.15,
    word_gap: float = 1.1,
    seed: int | None = None,
) -> list[Stroke]:
    """Lay out text as pen strokes in px, origin top-left of the first line.

    Sizes other than max_width are in x-heights. Each character picks a random variant
    and gets a little scale jitter, each word a little baseline jitter, so repeated
    letters do not look stamped.
    """
    missing = missing_chars(text, lib)
    if missing:
        raise ValueError("No glyph for: " + " ".join(missing))
    glyphs = {**lib["glyphs"], **_extra_glyphs(lib["glyphs"])}
    h = x_height or lib["x_height"]
    rnd = random.Random(seed)
    strokes: list[Stroke] = []
    base = 1.8 * h
    for paragraph in text.translate(_NORMALIZE).split("\n"):
        x = 0.0
        for word in paragraph.split(" "):
            placed, width = _place_word(word, glyphs, h, letter_gap, rnd)
            if x > 0 and x + width > max_width:
                x = 0.0
                base += line_height * h
            dy = base + rnd.gauss(0, 0.04) * h
            strokes += [[(px + x, py + dy) for px, py in st] for st in placed]
            x += width + word_gap * h
        base += line_height * h
    return strokes


def to_svg(strokes: list[Stroke], color: str = "rgb(0, 0, 0)", width: float = 2.0) -> str:
    """Render strokes as a standalone SVG, for a preview before writing."""
    x0, y0, x1, y1 = _bbox(strokes) if strokes else (0, 0, 1, 1)
    pad = 10
    paths = "".join(
        f'<polyline fill="none" stroke="{color}" stroke-width="{width}" '
        f'stroke-linecap="round" stroke-linejoin="round" points="'
        + " ".join(f"{x:.1f},{y:.1f}" for x, y in s)
        + '"/>'
        for s in strokes
    )
    return (
        f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="{x0 - pad} {y0 - pad} '
        f'{x1 - x0 + 2 * pad} {y1 - y0 + 2 * pad}" style="background:#fff">{paths}</svg>'
    )


# ---- Learning from ordinary notes plus a transcript ---------------------------------

# Typical letter widths in x-heights, a starting point that learning refines.
_WIDTH = {
    **dict.fromkeys(".·", 0.12),
    **dict.fromkeys(",:;!'|", 0.2),
    **dict.fromkeys("ilIJ", 0.3),
    **dict.fromkeys("jtfr()-", 0.55),
    **dict.fromkeys("ces", 0.75),
    **dict.fromkeys("mw", 1.5),
    **dict.fromkeys("MW", 1.8),
}
# Letters often written with more than one pen stroke.
_MULTI = set("kxtfEFHKTXYAßäöüÄÖÜ!?:;=+→")


def _width_prior(ch: str, learned: dict[str, float] | None = None) -> float:
    if learned and ch in learned:
        return learned[ch]
    if ch in _WIDTH:
        return _WIDTH[ch]
    return 1.3 if ch.isupper() else 0.9


def split_lines(strokes: list[dict]) -> list[list[list[dict]]]:
    """Group page ink into text lines, and each line into clusters of touching strokes.

    Strokes keep their order of writing in key "i". Very long strokes (arrows across the
    page, crossings-out) and highlighter are dropped.
    """
    ink = [dict(s, i=n) for n, s in enumerate(strokes) if s["width"] < 8 and len(s["points"]) > 1]
    if not ink:
        return []
    sizes = [_bbox([s["points"]])[3] - _bbox([s["points"]])[1] for s in ink]
    h0 = median(sizes) or 1.0
    keep = []
    for st in ink:
        x0, y0, x1, y1 = _bbox([st["points"]])
        if max(x1 - x0, y1 - y0) <= 12 * h0:
            st["yc"] = median(p[1] for p in st["points"])
            keep.append(st)
    keep.sort(key=lambda st: st["yc"])
    lines: list[list[dict]] = [[keep[0]]]
    for st in keep[1:]:
        if st["yc"] - lines[-1][-1]["yc"] > 0.9 * h0:
            lines.append([st])
        else:
            lines[-1].append(st)
    # A tall capital alone ends up as its own "line": give it to the line it overlaps.
    n = 0
    while n < len(lines):
        if len(lines[n]) <= 2 and len(lines) > 1:
            top, bottom = _bbox([st["points"] for st in lines[n]])[1::2]
            near = [
                m for m in (n - 1, n + 1)
                if 0 <= m < len(lines)
                and _bbox([st["points"] for st in lines[m]])[1] < bottom
                and _bbox([st["points"] for st in lines[m]])[3] > top
            ]
            if near:
                m = min(near, key=lambda m: abs(median(st["yc"] for st in lines[m])
                                              - median(st["yc"] for st in lines[n])))
                lines[m] = lines[m] + lines[n]
                del lines[n]
                continue
        n += 1
    out = []
    for line in lines:
        clusters = _merge_spans(
            line, lambda st: _bbox([st["points"]])[0], lambda st: _bbox([st["points"]])[2],
            0.3 * h0,
        )
        out.append([sorted(c, key=lambda st: st["i"]) for c in clusters])
    return out


def _extrema(pts: Stroke, win: float) -> tuple[list[int], list[int]]:
    """Interior points lowest (bottoms) or highest (tops) within win px of arc length."""
    arc = [0.0]
    for a, b in zip(pts, pts[1:], strict=False):
        arc.append(arc[-1] + math.dist(a, b))
    bottoms, tops = [], []
    lo = hi = 0
    for i in range(len(pts)):
        while arc[i] - arc[lo] > win:
            lo += 1
        hi = max(hi, i)
        while hi + 1 < len(pts) and arc[hi + 1] - arc[i] <= win:
            hi += 1
        if arc[i] < win or arc[-1] - arc[i] < win:
            continue
        ys = [p[1] for p in pts[lo:hi + 1]]
        if pts[i][1] == max(ys) and pts[i - 1][1] < pts[i][1]:
            bottoms.append(i)
        if pts[i][1] == min(ys) and pts[i - 1][1] > pts[i][1]:
            tops.append(i)
    return bottoms, tops


def _metrics(line: list[list[dict]]):
    """Baseline (as a function of x) and x-height of a line, from its turning points."""
    pts = [st["points"] for c in line for st in c]
    span = _bbox(pts)[3] - _bbox(pts)[1]
    bots, tops = [], []
    # thinning first: a thin pen at small zoom records jitter that looks like turns
    pts = [_thin(p, 0.03 * span) for p in pts]
    for p in pts:
        b, t = _extrema(p, 0.22 * span)
        bots += [p[i] for i in b]
        tops += [p[i] for i in t]
    if len(bots) < 3 or len(tops) < 3:
        return None
    base0 = median(y for _, y in bots)
    top_ys = sorted(y for _, y in tops)
    xh = base0 - top_ys[int(0.65 * (len(top_ys) - 1))]
    if xh <= 0:
        return None
    near = [(x, y) for x, y in bots if abs(y - base0) < 0.4 * xh] or bots
    mx = sum(x for x, _ in near) / len(near)
    my = sum(y for _, y in near) / len(near)
    var = sum((x - mx) ** 2 for x, _ in near)
    slope = sum((x - mx) * (y - my) for x, y in near) / var if var else 0.0
    slope = max(-0.15, min(0.15, slope))
    return (lambda x: my + slope * (x - mx)), xh


class _Cluster:
    """The pen strokes of one cluster, cut into letters by dynamic programming."""

    def __init__(self, strokes: list[dict], base, xh: float, widths: dict | None = None) -> None:
        self.xh, self.base, self.widths = xh, base, widths
        self.mains: list[Stroke] = []
        self.dots: list[Stroke] = []
        covered = -math.inf
        for st in strokes:
            x0, y0, x1, y1 = _bbox([st["points"]])
            small = max(x1 - x0, y1 - y0) < 0.8 * xh
            bar = y1 - y0 < 0.35 * xh and x1 - x0 < 1.6 * xh  # a t-bar or umlaut line
            if self.mains and (small or bar) and (x0 + x1) / 2 < covered:
                self.dots.append(st["points"])
            else:
                self.mains.append(st["points"])
                covered = max(covered, x1)
        self.pos = [(k, i) for k, p in enumerate(self.mains) for i in range(len(p))]
        cuts = {(0, False, False), (len(self.pos), False, False)}
        start = 0
        for k, p in enumerate(self.mains):
            if k:
                cuts.add((start, False, True))  # pen lift
            for i in _extrema(p, 0.15 * xh)[0]:
                if abs(p[i][1] - base(p[i][0])) < 0.35 * xh:
                    cuts.add((start + i, True, False))  # valley on the baseline
            start += len(p)
        self.cuts = sorted(cuts)
        self.cache: dict[str, tuple[float, list[int]]] = {}
        self.spans: dict[tuple[int, int], tuple[float, int] | None] = {}

    def piece(self, a: int, b: int) -> list[Stroke]:
        """Main ink between cut a and cut b, split where the pen was lifted."""
        pa, _, _ = self.cuts[a]
        pb, shared, _ = self.cuts[b]
        out: list[Stroke] = []
        last = -1
        for k, i in self.pos[pa:pb + 1 if shared else pb]:
            if k != last:
                out.append([])
                last = k
            out[-1].append(self.mains[k][i])
        return out

    def span(self, a: int, b: int) -> tuple[float, int] | None:
        """Width in x-heights and pen lifts of the ink between cuts a and b."""
        if (a, b) not in self.spans:
            xs = [x for p in self.piece(a, b) for x, _ in p]
            lifts = sum(1 for c in self.cuts[a + 1:b] if c[2])
            self.spans[a, b] = (max((max(xs) - min(xs)) / self.xh, 0.1), lifts) if xs else None
        return self.spans[a, b]

    def letter_cost(self, ch: str, a: int, b: int) -> float:
        sp = self.span(a, b)
        if sp is None:
            return math.inf
        if ch == "#":  # stands for ink to skip, such as a drawn arrow
            return 0.5
        w, lifts = sp
        stretch = math.log(w / max(_width_prior(ch, self.widths), 0.1)) / 0.55
        return stretch**2 + lifts * (0.3 if ch in _MULTI else 1.5)

    def split(self, text: str) -> tuple[float, list[int]]:
        """Cheapest cuts giving one piece per character: (cost, cut indices)."""
        if text in self.cache:
            return self.cache[text]
        m, n = len(self.cuts), len(text)
        best = [[math.inf] * m for _ in range(n + 1)]
        back = [[0] * m for _ in range(n + 1)]
        best[0][0] = 0.0
        for k in range(1, n + 1):
            for j in range(1, m):
                for i in range(j):
                    if best[k - 1][i] == math.inf:
                        continue
                    c = best[k - 1][i] + self.letter_cost(text[k - 1], i, j)
                    if c < best[k][j]:
                        best[k][j], back[k][j] = c, i
        path, j = [m - 1], m - 1
        for k in range(n, 0, -1):
            j = back[k][j]
            path.append(j)
        self.cache[text] = (best[n][m - 1], path[::-1])
        return self.cache[text]


def _assign(line: list[list[dict]], text: str, base, xh: float, widths: dict | None = None):
    """Spread a line's transcript over its clusters; returns (cost, [(cluster, chars)])."""
    clusters = [_Cluster(c, base, xh, widths) for c in line]
    chars = [c for c in text if c != " "]
    space_after = set()  # indices into chars that a space follows
    count = 0
    for c in text:
        if c == " ":
            space_after.add(count - 1)
        else:
            count += 1
    edges = [_bbox([st["points"] for st in c]) for c in line]
    gaps = [(edges[k + 1][0] - edges[k][2]) / xh for k in range(len(line) - 1)]
    big, n = math.inf, len(chars)
    cost = [[big] * (n + 1) for _ in range(len(line) + 1)]
    back = [[0] * (n + 1) for _ in range(len(line) + 1)]
    cost[0][0] = 0.0
    for c in range(1, len(line) + 1):
        for b in range(c, n + 1):
            for a in range(max(c - 1, b - 14), b):
                if cost[c - 1][a] == big:
                    continue
                inner = sum(1 for i in range(a, b - 1) if i in space_after)
                split_cost = clusters[c - 1].split("".join(chars[a:b]))[0]
                edge = 0.0
                if c < len(line):
                    if (b - 1) in space_after and gaps[c - 1] < 0.3:
                        edge = 2.0
                    if (b - 1) not in space_after and gaps[c - 1] > 1.0:
                        edge = 2.0
                total = cost[c - 1][a] + split_cost + 4.0 * inner + edge
                if total < cost[c][b]:
                    cost[c][b], back[c][b] = total, a
    if cost[len(line)][n] == big:
        return big, []
    parts, b = [], n
    for c in range(len(line), 0, -1):
        a = back[c][b]
        breaks = {i - a for i in range(a, b - 1) if i in space_after}  # spaces inside
        parts.append((clusters[c - 1], "".join(chars[a:b]), breaks))
        b = a
    return cost[len(line)][n] / max(n, 1), parts[::-1]


_SHORT = set("acemnorsuvwxzäöü")
_TALL = set("bdfhklt0123456789ß") | {chr(c) for c in range(ord("A"), ord("Z") + 1)} | set("ÄÖÜ")
_DESCENDING = set("gjpqy")


def _plausible(text: str, mains: list[Stroke], base_y: float, xh: float) -> bool:
    """Reject cuts whose height cannot be this text (an 'e' reaching up like an 'l')."""
    ys = [(y - base_y) / xh for p in mains for _, y in p]
    top, bottom = -min(ys), max(ys)
    if top > 4.0 or bottom > 2.5:  # taller than any letter of a hand: mis-measured line
        return False
    chars = set(text)
    if chars <= _SHORT and not 0.55 <= top <= 1.45:
        return False
    if chars & _TALL and top < 1.2:
        return False
    if chars & _DESCENDING and bottom < 0.35:
        return False
    # f, ß and capitals may loop below the line in this kind of hand
    loose = chars & _DESCENDING or chars & set("fß,;()/") or any(c.isupper() for c in chars)
    return bool(loose) or bottom <= 0.5


_DOTTED = set("ijtäöüÄÖÜ!?:;")
_MAX_UNIT = 14  # longest run of letters kept as one piece


def _shape(g: dict, chars: int = 1) -> list[float]:
    """Coarse picture of a glyph's main ink: a blurred 12 x 18 grid over 2 x 3 x-heights
    per character."""
    grid = [0.0] * (12 * 18)
    span = 2.0 * chars
    for st in g["strokes"][: g.get("nmain", len(g["strokes"]))]:
        for x, y in st:
            cx, cy = int(x / span * 12), int((y + 2) / 3 * 18)
            for dx in (-1, 0, 1):
                for dy in (-1, 0, 1):
                    if 0 <= cx + dx < 12 and 0 <= cy + dy < 18:
                        grid[(cy + dy) * 12 + cx + dx] = 1.0
    return grid


def _typical(variants: list[dict], chars: int = 1, keep: int = 8) -> list[dict]:
    """Keep the variants that look most like the rest, most typical first.

    Most cuts of a letter are right, so a cut that misses half the letter stands out
    against the others.
    """
    if len(variants) < 4:
        return sorted(variants, key=lambda g: g.get("cost", 0))
    shapes = [_shape(g, chars) for g in variants]

    def dist(a: list[float], b: list[float]) -> float:
        return sum(abs(p - q) for p, q in zip(a, b, strict=True))

    medoid = min(shapes, key=lambda a: sum(dist(a, b) for b in shapes))
    ranked = sorted(zip(variants, shapes, strict=True), key=lambda vs: dist(vs[1], medoid))
    return [g for g, _ in ranked[: min(keep, max(3, math.ceil(0.6 * len(ranked))))]]


def _glyph(text: str, mains: list[Stroke], dots: list[Stroke], base, xh: float, **extra):
    """Normalise ink to x-heights, left edge at 0 and baseline at 0; None if implausible."""
    if len(dots) < sum(text.count(c) for c in "ijäöüÄÖÜ"):
        return None  # its i-dots or umlaut dots went to a neighbour
    left = min(x for p in mains for x, _ in p)
    allx = [x for p in mains + dots for x, _ in p]
    y0 = base((min(allx) + max(allx)) / 2)
    if not _plausible(text, mains, y0, xh):
        return None
    norm = [
        [(round(x, 3), round(y, 3)) for x, y in _thin([((x - left) / xh, (y - y0) / xh)
                                                       for x, y in p], 0.02)]
        for p in mains + dots
    ]
    return {"w": round((max(allx) - left) / xh, 3), "strokes": norm, "nmain": len(mains), **extra}


def _top(g: dict) -> float:
    return -min(y for st in g["strokes"][: g.get("nmain", len(g["strokes"]))] for _, y in st)


def _match_height(g: dict, key: str, main: dict[str, list[dict]]) -> dict:
    """Scale a letter from other notes to the height such letters have in the main hand.

    Notes written zoomed out often have tiny small letters next to tall capitals, so the
    same letter measured in x-heights is taller there than in one's usual hand.
    """
    if len(key) != 1 or key in _SHORT or not key.isalnum():
        return g
    same = [_top(v) for k, vs in main.items() if len(k) == 1 and k.isalnum()
            and (k.isupper() or k.isdigit()) == (key.isupper() or key.isdigit())
            and k not in _SHORT for v in vs]
    if len(same) < 3:
        return g
    f = min(2.0, max(0.5, median(same) / max(_top(g), 0.1)))
    return {**g, "w": round(g["w"] * f, 3),
            "strokes": [[(round(x * f, 3), round(y * f, 3)) for x, y in st] for st in g["strokes"]]}


def learn_notes(
    pages: list[tuple[list[list[list[dict]]], dict[int, str]]],
    max_cost: float = 2.0,
    debug: list | None = None,
) -> tuple[dict, list[str]]:
    """Learn glyphs from ordinary handwritten notes.

    pages holds (lines from split_lines, {line number from 1: transcript}). Each line is
    cut into letters at the valleys where joined-up letters meet, so a letter keeps its
    joins and layout() can write joined-up text again. A first pass learns how wide each
    letter is in this hand, a second pass cuts again with those widths. Pieces whose cut
    fits badly (mean cost per letter above max_cost) are left out; a line that does not
    match its transcript at all is reported.
    """
    work = []
    problems: list[str] = []
    for page_no, (lines, texts) in enumerate(pages, 1):
        measured, unmeasured = [], []
        for line_no, text in sorted(texts.items()):
            where = f"page {page_no} line {line_no}"
            if not 1 <= line_no <= len(lines):
                problems.append(f"{where}: no such line")
                continue
            m = _metrics(lines[line_no - 1])
            entry = (page_no, line_no, where, lines[line_no - 1], text)
            (measured.append((*entry, *m)) if m else unmeasured.append(entry))
        # Lines of digits, capitals or one short word have no x-height of their own:
        # take the page's, and the line's stroke bottoms as the baseline. A measure far
        # off the page's (a line of loops and dashes) is replaced the same way.
        page_xh = median(w[-1] for w in measured) if measured else None
        measured = [
            w if 0.6 * page_xh <= w[-1] <= 1.6 * page_xh else (*w[:-1], page_xh)
            for w in measured
        ]
        for entry in unmeasured:
            bottoms = [max(y for _, y in st["points"]) for c in entry[3] for st in c]
            if page_xh is None or len(bottoms) < 2:
                problems.append(f"{entry[2]}: too little ink to measure")
                continue
            base_y = median(bottoms)
            measured.append((*entry, lambda x, base_y=base_y: base_y, page_xh))
        work += measured

    widths: dict[str, float] = {}
    for _pass in range(2):
        found: dict[str, list[float]] = {}
        results = []
        for page_no, line_no, where, line, text, base, xh in work:
            cost, parts = _assign(line, text, base, xh, widths)
            results.append((page_no, line_no, where, line, base, xh, cost, parts))
            for cluster, chars, _ in parts:
                c, path = cluster.split(chars)
                if c / len(chars) > 1.0:
                    continue
                for ch, a, b in zip(chars, path, path[1:], strict=False):
                    if ch == "#":
                        continue
                    xs = [x for p in cluster.piece(a, b) for x, _ in p]
                    found.setdefault(ch, []).append((max(xs) - min(xs)) / xh)
        widths = {ch: median(v) for ch, v in found.items() if len(v) >= 2}

    def pen(line: list[list[dict]]) -> float:
        return round(median(st["width"] for c in line for st in c) * 2) / 2

    # The hand at normal zoom: the thickest pen used on a fair share of the lines. Notes
    # written zoomed out come out smaller and thinner, and less exact once scaled up.
    fits = [r for r in results if r[6] <= 2 * max_cost]
    if not fits:
        raise ValueError("Nothing learned: no line fits its transcript. " + " ".join(problems))
    pens = [pen(r[3]) for r in fits]
    usual = max(p for p in set(pens) if pens.count(p) >= max(1, 0.2 * len(pens)))
    # Tiers: the usual hand, other notes, looser fits; a key takes the best tier it has.
    tiers: list[dict[str, list[dict]]] = [{}, {}, {}]
    mine: list[tuple[float, str]] = []
    for page_no, line_no, where, line, base, xh, cost, parts in results:
        if cost > 2 * max_cost:
            problems.append(f"{where}: does not fit the transcript (cost {cost:.1f})")
            continue
        main = pen(line) == usual
        if main:
            colors = [st["color"] for c in line for st in c]
            mine.append((xh, max(set(colors), key=colors.count)))
        for cluster, chars, breaks in parts:
            c, path = cluster.split(chars)
            alone = len(chars) == 1  # a letter written on its own needs no cut
            strict = alone or c / len(chars) <= max_cost / 2
            if c / len(chars) > max_cost and not alone:
                continue
            letters = [
                [ch, cluster.piece(a, b), [], cluster.cuts[a][1], cluster.cuts[b][1],
                 0.0 if alone else cluster.letter_cost(ch, a, b)]
                for ch, a, b in zip(chars, path, path[1:], strict=False)
            ]
            for dot in cluster.dots:
                cx = (_bbox([dot])[0] + _bbox([dot])[2]) / 2

                def reach(L: list, cx: float = cx, xh: float = xh) -> float:
                    gap = min(abs(cx - x) for p in L[1] for x, _ in p)
                    return gap - (0.4 * xh if L[0] in _DOTTED else 0)

                min(letters, key=reach)[2].append(dot)
            good = []
            for ch, mains, dots, jl, jr, cost in letters:
                g = None
                if ch != "#" and cost <= max_cost:
                    g = _glyph(ch, mains, dots, base, xh, jl=jl, jr=jr, cost=round(cost, 2))
                good.append(g is not None and strict)
                if g is None:
                    continue
                if debug is not None:
                    debug.append((page_no, line_no, ch, mains + dots))
                tiers[0 if strict and main else 1 if strict else 2].setdefault(ch, []).append(g)
            # Runs of letters as written together (syllables, whole words) keep the
            # joins of the original, which pasting single letters cannot.
            n = len(chars)
            for i in range(n):
                for j in range(i + 2, min(n, i + _MAX_UNIT) + 1):
                    whole = i == 0 and j == n
                    if not strict or any(k in breaks for k in range(i, j - 1)):
                        break
                    if not whole and not all(good[i:j]):
                        break
                    if "#" in chars[i:j]:
                        break
                    unit = _glyph(
                        chars[i:j], cluster.piece(path[i], path[j]),
                        [d for L in letters[i:j] for d in L[2]], base, xh,
                        jl=cluster.cuts[path[i]][1], jr=cluster.cuts[path[j]][1],
                        cost=round(c / n, 2),
                    )
                    if unit:
                        tiers[0 if main else 1].setdefault(chars[i:j], []).append(unit)
    glyphs: dict[str, list[dict]] = {}
    for n, tier in enumerate(tiers):
        for key, variants in tier.items():
            if key not in glyphs:
                glyphs[key] = variants if n == 0 else [_match_height(g, key, tiers[0])
                                                        for g in variants]
    for ch, variants in glyphs.items():
        glyphs[ch] = _typical(variants, len(ch))
    if not glyphs:
        raise ValueError("Nothing learned: " + " ".join(problems))
    cols = [col for _, col in mine]
    lib = {
        "version": 2,
        "x_height": round(median(xh for xh, _ in mine), 2),
        "color": max(set(cols), key=cols.count),
        "width": usual,
        "glyphs": glyphs,
    }
    return lib, problems


def parse_transcript(text: str) -> list[tuple[str, dict[int, str], str | None]]:
    """Read a transcript file: '# page: <title or html>' headers, then 'L<n>: text'.

    An optional '# color: 0, 140, 58' under a page header keeps only ink of that colour
    (to leave out a teacher's corrections). In a transcript, # stands for ink that is not
    text (a drawn arrow, a crossing-out).
    """
    pages: list[tuple[str, dict[int, str], str | None]] = []
    for raw in text.splitlines():
        line = raw.strip()
        if line.lower().startswith("# page:"):
            pages.append((line.split(":", 1)[1].strip(), {}, None))
        elif line.lower().startswith("# color:") and pages:
            pages[-1] = (*pages[-1][:2], line.split(":", 1)[1].strip())
        elif re.match(r"^L\d+:", line) and pages:
            num, words = line[1:].split(":", 1)
            if words.strip():
                pages[-1][1][int(num)] = words.strip()
    return pages


def notes_lines(html: str, color: str | None = None) -> list[list[list[dict]]]:
    """The handwritten lines of a synced page, optionally only ink whose colour contains color."""
    return split_lines([st for st in parse_ink(html) if not color or color in st["color"]])


def lines_sheet(lines: list[list[list[dict]]]) -> str:
    """HTML sheet of a page's lines with numbered clusters, to write a transcript from."""
    rows = []
    for n, line in enumerate(lines, 1):
        x0, y0, x1, y1 = _bbox([st["points"] for c in line for st in c])
        parts = []
        for k, c in enumerate(line, 1):
            bx0, _, bx1, _ = _bbox([st["points"] for st in c])
            parts.append(
                f'<rect x="{bx0 - 2:.1f}" y="{y0 - 14:.1f}" width="{bx1 - bx0 + 4:.1f}" '
                f'height="{y1 - y0 + 16:.1f}" fill="none" stroke="#f90" stroke-width="0.6"/>'
                f'<text x="{bx0:.1f}" y="{y0 - 5:.1f}" font-size="9" fill="#d00">{k}</text>'
            )
            parts += [
                '<polyline fill="none" stroke="#063" stroke-width="1.6" points="'
                + " ".join(f"{x:.1f},{y:.1f}" for x, y in st["points"]) + '"/>'
                for st in c
            ]
        w, h = x1 - x0 + 60, y1 - y0 + 30
        rows.append(
            f'<div style="display:flex;align-items:center;border-bottom:1px solid #ddd">'
            f'<b style="width:44px;font:12px sans-serif">L{n}</b>'
            f'<svg width="{w * 1.6:.0f}" height="{h * 1.6:.0f}" '
            f'viewBox="{x0 - 10:.1f} {y0 - 20:.1f} {w:.1f} {h:.1f}">{"".join(parts)}</svg></div>'
        )
    return '<html><body style="margin:0;background:#fff">' + "".join(rows) + "</body></html>"


def default_library_path(out_dir: Path) -> Path:
    """The learned handwriting lives next to the notebooks."""
    return out_dir.parent / "handwriting.json"


def save_library(lib: dict, path: Path) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(lib, ensure_ascii=False), encoding="utf-8")


def load_library(path: Path) -> dict:
    return json.loads(path.read_text(encoding="utf-8"))


def find_page(out_dir: Path, title: str) -> list[Path]:
    """HTML files of synced pages whose title equals title (case-insensitive)."""
    hits = []
    for manifest in sorted(out_dir.glob("*/manifest.json")):
        data = json.loads(manifest.read_text(encoding="utf-8"))
        for sec in data.get("sections", []):
            for page in sec.get("pages", []):
                if page.get("title", "").strip().casefold() == title.strip().casefold():
                    hits.append(manifest.parent / page["html"])
    return hits
