"""Shared SVG primitives for the two PBI-Scope figures.

Two figures are generated from one vocabulary so they cannot drift apart: the
article version is the repository version with the detail removed, not a
separate drawing. Both obey the same rules — no vendor logos, a measured
number in every panel, one hue varying in lightness so the figure survives
greyscale, and identity carried by position and label rather than by colour.
"""

INK = "#13202e"
MUTED = "#4a5a6a"
RULE = "#c9d4de"
BAND = "#eef3f7"
ACCENT = "#0f6d8c"
WARM = "#8a4b2a"          # the private lane: the one thing that is not public

SANS = "'Inter','Helvetica Neue',Helvetica,Arial,sans-serif"
MONO = "'IBM Plex Mono','DejaVu Sans Mono',monospace"

FOOTPRINT = [
    ("BLAST databases", 132.2, "#9fb5c4"),
    ("sequences + lookups", 73.4, "#7a97ab"),
    ("host genomes", 35.7, "#577c94"),
    ("annotations", 20.7, "#35617d"),
    ("metadata database", 16.0, "#13455f"),
]


class Fig:
    def __init__(self, w, h, label):
        self.w, self.h = w, h
        self.out = []
        self.add(f'<svg xmlns="http://www.w3.org/2000/svg" width="{w}" height="{h}" '
                 f'viewBox="0 0 {w} {h}" role="img" aria-label="{label}">')
        self.add('<defs>' + ''.join(
            f'<marker id="tip-{n}" viewBox="0 0 10 10" refX="8" refY="5" '
            f'markerWidth="7" markerHeight="7" orient="auto-start-reverse">'
            f'<path d="M 0 1 L 9 5 L 0 9 z" fill="{c}"/></marker>'
            for n, c in (("cool", ACCENT), ("warm", WARM))) + '</defs>')
        self.add(f'<rect width="{w}" height="{h}" fill="#ffffff"/>')

    def add(self, s):
        self.out.append(s)

    @staticmethod
    def _esc(s):
        return s.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")

    def text(self, x, y, s, size=14, weight=400, fill=INK, anchor="start",
             mono=False, spacing=None):
        ls = f' letter-spacing="{spacing}"' if spacing else ""
        self.add(f'<text x="{x}" y="{y}" font-family="{MONO if mono else SANS}" '
                 f'font-size="{size}" font-weight="{weight}" fill="{fill}" '
                 f'text-anchor="{anchor}"{ls}>{self._esc(s)}</text>')

    def box(self, x, y, w, h, fill="#ffffff", stroke=RULE, rx=10, sw=1.2):
        self.add(f'<rect x="{x}" y="{y}" width="{w}" height="{h}" rx="{rx}" '
                 f'fill="{fill}" stroke="{stroke}" stroke-width="{sw}"/>')

    def tab(self, x, y, w, colour=ACCENT, h=4):
        self.add(f'<rect x="{x}" y="{y}" width="{w}" height="{h}" rx="2" fill="{colour}"/>')

    def rule(self, x1, y, x2, colour=RULE):
        self.add(f'<line x1="{x1}" y1="{y}" x2="{x2}" y2="{y}" stroke="{colour}" '
                 f'stroke-width="1"/>')

    def down_arrow(self, x, y1, y2, colour=ACCENT, sw=2.4):
        name = "warm" if colour == WARM else "cool"
        self.add(f'<line x1="{x}" y1="{y1}" x2="{x}" y2="{y2 - 9}" stroke="{colour}" '
                 f'stroke-width="{sw}" marker-end="url(#tip-{name})"/>')

    def footprint_bar(self, x, y, w, h=26):
        total = sum(v for _, v, _ in FOOTPRINT)
        cx = x
        for _, value, fill in FOOTPRINT:
            seg = w * value / total
            self.add(f'<rect x="{cx:.1f}" y="{y}" width="{max(seg - 2, 1):.1f}" '
                     f'height="{h}" fill="{fill}"/>')
            cx += seg

    def save(self, path):
        self.add('</svg>')
        path.write_text("\n".join(self.out), encoding="utf-8")
        print("wrote", path, path.stat().st_size, "bytes")
