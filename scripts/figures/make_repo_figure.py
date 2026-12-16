#!/usr/bin/env python3
"""The README figure: how PBI-Scope works.

Regenerate both files from the repository root:

    python3 scripts/figures/make_repo_figure.py
    python3 -c "import cairosvg; cairosvg.svg2png(
        url='docs/img/pbi-scope-how-it-works.svg',
        write_to='docs/img/pbi-scope-how-it-works.png', output_width=2000)"

The SVG is the source; the PNG is what the README embeds, because GitHub will
not render an SVG from a raw.githubusercontent.com URL.

**Why this is 1000 px wide.** GitHub scales a README image down to the width
of the readme column, roughly 900 px. An earlier 1760 px version therefore
rendered at about half size and its 12 px labels landed at 6 px on screen:
unreadable without clicking. At 1000 px the browser barely scales it and
13.5 px body text still reads at about 12 px. Width is the scarce axis;
height is free. Widening this figure makes its type smaller, not larger.

Within that width the phage and the host sit **side by side**, because they
are the two halves of the pair and the figure is about the pairing. Private
data runs full width beneath them, in three columns. Everything is wrapped to
the column it lives in: at 13.5 px, a half-width card holds about 55
characters per line and a third-width column about 40. Re-wrap when editing.

There is no title. Wherever this figure is embedded the page has already said
the project's name, and a 30 px repeat of it spends the scarce axis on
nothing; a small section label does the same job as the two inside the figure.

The three resolution shares (0.6 / 77.0 / 22.4%) are measured on the December
2026 build and published, with their counts, in
docs/database/host-resolution.md ("Which route carries the work"), so the
figure is quoting the documentation rather than getting ahead of it. Recompute
both together after a rebuild.
"""
from pathlib import Path
from figkit import Fig, INK, MUTED, RULE, BAND, ACCENT, WARM, FOOTPRINT

W = 1000
M = 40
GAP = 20
FULL = W - 2 * M                    # full-width card
HALF = (FULL - GAP) / 2             # the phage and the host, side by side
PAD = 20
LEFT, RIGHT = M, M + HALF + GAP

ANNOTATION = [
    "taxonomy", "lifestyle", "completeness (CheckV)", "cluster / subcluster",
    "length and GC", "protein products", "tRNA and tmRNA",
    "transcription terminators", "anti-CRISPR proteins", "CRISPR arrays",
    "virulence factors", "resistance genes", "transmembrane proteins",
]

f = Fig(W, 1458, "How PBI-Scope works")


def card_head(x, y, head, sub, big, colour=ACCENT, big_colour=INK):
    """Tab, title, source line and headline number."""
    f.tab(x + PAD, y + 18, 42, colour)
    f.text(x + PAD, y + 50, head, 22, 700)
    f.text(x + PAD, y + 72, sub, 14.5, 400, MUTED)
    f.text(x + PAD, y + 102, big, 19, 600, big_colour)


def band(x, w, y, h, lines, warm=False):
    """The 'these are the sequences, not just metadata' strip."""
    f.box(x + PAD, y, w - 2 * PAD, h, "#fbf7f4" if warm else BAND,
          "#e0cfc3" if warm else RULE, rx=6)
    yy = y + 23
    for text, size, weight, fill in lines:
        f.text(x + PAD + 14, yy, text, size, weight, fill)
        yy += 22


# ── Header ───────────────────────────────────────────────────────────────
f.text(M, 46, "HOW IT WORKS", 12.5, 700, ACCENT, spacing="1.4")
f.text(M, 76, "PhageScope describes the phage and names a host. PBI-Scope turns that name "
       "into a genome,", 15.5, 400)
f.text(M, 99, "records how the name was obtained, and lets you add the strains you tested "
       "yourself.", 15.5, 400)
f.rule(M, 118, W - M)
f.text(M, 148, "WHAT IS PAIRED", 12.5, 700, ACCENT, spacing="1.4")

TOP, CH = 162, 490

# ── The phage ────────────────────────────────────────────────────────────
f.box(LEFT, TOP, HALF, CH)
card_head(LEFT, TOP, "The phage", "PhageScope, 26 public source databases",
          "1,350,640 records")
band(LEFT, HALF, TOP + 118, 82, [
    ("1,327,915 genome sequences", 14.5, 600, INK),
    ("70,523,353 protein sequences", 14.5, 600, INK),
    ("the sequences themselves, indexed for random access", 13, 400, MUTED),
])
f.text(LEFT + PAD, TOP + 226, "and everything PhageScope annotates:", 14, 400, MUTED)
colw = (HALF - 2 * PAD) / 2
for i, item in enumerate(ANNOTATION):
    ix = LEFT + PAD + (i % 2) * colw
    iy = TOP + 252 + (i // 2) * 23
    f.add(f'<circle cx="{ix + 3}" cy="{iy - 4}" r="2.6" fill="{ACCENT}"/>')
    f.text(ix + 13, iy, item, 13, 400)
f.text(LEFT + PAD, TOP + 420, "five fields on every record, eight tables of features,",
       13.5, 400, MUTED)
f.text(LEFT + PAD, TOP + 440, "all keyed on (Phage_ID, Source_DB)", 13.5, 400, MUTED)

# ── The host ─────────────────────────────────────────────────────────────
f.box(RIGHT, TOP, HALF, CH)
card_head(RIGHT, TOP, "The host", "NCBI RefSeq, fetched and stored by PBI-Scope",
          "5,527 reference genomes")
band(RIGHT, HALF, TOP + 118, 60, [
    ("35.7 GiB of host genome sequence", 14.5, 600, INK),
    ("downloaded whole, indexed, served beside the phage", 13, 400, MUTED),
])
f.text(RIGHT + PAD, TOP + 204, "From a name in a text field to a genome on disk", 15, 600)
f.text(RIGHT + PAD, TOP + 226, "Upstream gives a host name, usually predicted.", 13.5, 400, MUTED)
f.text(RIGHT + PAD, TOP + 246, "Three routes resolve it:", 13.5, 400, MUTED)
routes = [
    ("an accession already in the host field", "0.6%"),
    ("species name → NCBI taxon → assembly", "77.0%"),
    ("a looser token match, confidence 0.30", "22.4%"),
]
yy = TOP + 274
for label, share in routes:
    f.add(f'<circle cx="{RIGHT + PAD + 3}" cy="{yy - 4}" r="2.6" fill="{ACCENT}"/>')
    f.text(RIGHT + PAD + 13, yy, label, 14, 400)
    f.text(RIGHT + HALF - PAD, yy, share, 14, 600, ACCENT, anchor="end")
    yy += 24
f.text(RIGHT + PAD, TOP + 350, "then ranked: a reference genome before a representative",
       13.5, 400, MUTED)
f.text(RIGHT + PAD, TOP + 370, "one, a complete genome before a contig.", 13.5, 400, MUTED)
f.box(RIGHT + PAD, TOP + 388, HALF - 2 * PAD, 76, "#fbf7f4", "#e0cfc3", rx=6)
f.text(RIGHT + PAD + 14, TOP + 411, "One genome per species is the public ceiling.", 14, 600)
f.text(RIGHT + PAD + 14, TOP + 432, "7.7% never resolve: 4,824 distinct names, plus 42",
       13.5, 400, MUTED)
f.text(RIGHT + PAD + 14, TOP + 452, "naming an archaeon or a virus.", 13.5, 400, MUTED)

# ── Your own data ────────────────────────────────────────────────────────
TOP, CH = TOP + CH + GAP, 296
f.box(M, TOP, FULL, CH)
card_head(M, TOP, "Your own data", "mounted locally; it never leaves the machine",
          "This is where the resolution sharpens", WARM, WARM)
band(M, FULL, TOP + 118, 60, [
    ("your genome sequences, your labels", 14.5, 600, INK),
    ("read from the private directory, never merged", 13, 400, MUTED),
], warm=True)
priv = [
    ("Your assemblies, your strains.",
     ["The host is the isolate you actually", "tested, not a species reference",
      "chosen for you."]),
    ("Your own interaction labels.",
     ["Free text, so an assay that came back", "negative is recorded as one: real",
      "negatives, not sampled."]),
    ("Measured on ingestion.",
     ["Length, GC and contig count, by the", "same convention as the public",
      "records, so the two are comparable."]),
]
pcol = (FULL - 2 * PAD) / 3
for i, (head, body) in enumerate(priv):
    px = M + PAD + i * pcol
    f.text(px, TOP + 208, head, 14.5, 600)
    for n, line in enumerate(body):
        f.text(px, TOP + 232 + n * 20, line, 13.5, 400, MUTED)

# ── The pairing ──────────────────────────────────────────────────────────
PAIR = TOP + CH + 46
f.down_arrow(W / 2, TOP + CH + 10, PAIR - 6)
f.box(M, PAIR, FULL, 96, BAND, ACCENT, sw=1.6)
f.text(M + PAD, PAIR + 34, "A host name becomes a host genome.", 20, 700)
f.text(M + PAD, PAIR + 60, "1,252,353 phage–host links · 92% of host names resolved",
       14, 400, MUTED)
f.text(M + PAD, PAIR + 80, "every link keeps how the host was assigned: predicted 64%, "
       "given by the source 36%", 14, 400, MUTED)

# ── What you get ─────────────────────────────────────────────────────────
B = PAIR + 96 + 46
f.text(M, B - 14, "WHAT YOU GET", 12.5, 700, ACCENT, spacing="1.4")
f.box(M, B, FULL, 262)

f.text(M + PAD, B + 40, "A pair you can read in one call", 19, 700)
f.box(M + PAD, B + 56, 420, 34, "#f3f6f9", RULE, rx=6)
f.text(M + PAD + 14, B + 78, "(phage genome, host genome, label)", 14, 400, INK, mono=True)
access = [
    ("SQL", "any DuckDB client", "0.7 GiB of memory to query"),
    ("pbi, in Python", "indexed access, batched streaming",
     "145 records/s · 51 training samples/s"),
    ("REST API", "the shared surface, several users", "holds no index per client"),
]
yy = B + 126
for head, sub, num in access:
    f.text(M + PAD, yy, head, 14, 600)
    f.text(M + PAD + 140, yy, sub, 13.5, 400, MUTED)
    f.text(M + PAD + 140, yy + 19, num, 13.5, 600, ACCENT)
    yy += 46

fx = M + 520
bw = W - M - PAD - fx
f.text(fx, B + 40, "What it costs to keep: 278 GiB", 19, 700)
f.text(fx, B + 62, "metadata in a database, sequences left in", 13.5, 400, MUTED)
f.text(fx, B + 81, "flat files and read by offset: nothing is", 13.5, 400, MUTED)
f.text(fx, B + 100, "ever loaded whole.", 13.5, 400, MUTED)
f.footprint_bar(fx, B + 114, bw, h=24)
ly = B + 162
for label, value, fill in FOOTPRINT:
    f.add(f'<rect x="{fx}" y="{ly - 11}" width="12" height="12" fill="{fill}"/>')
    f.text(fx + 20, ly, label, 13.5, 400)
    f.text(fx + bw, ly, f"{value:g} GiB", 13.5, 600, anchor="end")
    ly += 21

f.save(Path(__file__).resolve().parents[2] / "docs/img/pbi-scope-how-it-works.svg")
