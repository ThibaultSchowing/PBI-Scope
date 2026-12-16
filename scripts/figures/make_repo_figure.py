#!/usr/bin/env python3
"""The README figure: how PBI-Scope works.

Regenerate both files from the repository root:

    python3 scripts/figures/make_repo_figure.py
    python3 -c "import cairosvg; cairosvg.svg2png(
        url='docs/img/pbi-scope-how-it-works.svg',
        write_to='docs/img/pbi-scope-how-it-works.png', output_width=2000)"

The SVG is the source; the PNG is what the README embeds, because GitHub will
not render an SVG from a raw.githubusercontent.com URL.

**Why this is tall and narrow.** GitHub scales a README image down to the
width of the readme column, roughly 900 px. A 1760 px wide design therefore
renders at about half size and its 12 px labels land at 6 px on screen, which
is what the first version of this figure did: unreadable without clicking.
The canvas is now 1000 px wide, so the browser barely scales it at all and
14.5 px body text still reads at 13 px. Width is the scarce axis and height is
free, so the three panels are **stacked** rather than placed side by side.
Keep it that way: widening this figure makes its type smaller, not larger.

The same four stages and the same subject as the article version, with the
detail a reader can zoom into: PhageScope's annotation shown item by item,
the host resolution path opened up into its three routes with the share each
one carries, and what the retained build costs.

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
CW = W - 2 * M          # card width
PAD = 22                # card padding
TW = CW - 2 * PAD       # text width inside a card

ANNOTATION = [
    "taxonomy", "lifestyle", "completeness (CheckV)", "cluster / subcluster",
    "length and GC", "protein products", "tRNA and tmRNA",
    "transcription terminators", "anti-CRISPR proteins", "CRISPR arrays",
    "virulence factors", "resistance genes", "transmembrane proteins",
]

f = Fig(W, 1884, "How PBI-Scope works")

# ── Header ───────────────────────────────────────────────────────────────
# No "PBI-Scope" title here: wherever this figure is embedded, the page has
# already said the name, and repeating it at 30 px wastes the one axis that is
# scarce. A small section label does the same job as the two inside the figure.
f.text(M, 46, "HOW IT WORKS", 12.5, 700, ACCENT, spacing="1.4")
f.text(M, 76, "PhageScope describes the phage and names a host. PBI-Scope turns that name "
       "into a genome,", 15.5, 400)
f.text(M, 99, "records how the name was obtained, and lets you add the strains you tested "
       "yourself.", 15.5, 400)
f.rule(M, 118, W - M)
f.text(M, 148, "WHAT IS PAIRED", 12.5, 700, ACCENT, spacing="1.4")


def card_head(y, head, sub, big, colour=ACCENT, big_colour=INK):
    """Tab, title, source line and headline number. Returns the next baseline."""
    f.tab(M + PAD, y + 18, 42, colour)
    f.text(M + PAD, y + 50, head, 22, 700)
    f.text(M + PAD, y + 72, sub, 14.5, 400, MUTED)
    f.text(M + PAD, y + 102, big, 19, 600, big_colour)
    return y + 118


def sequence_band(y, bold, muted, warm=False):
    """The 'these are the sequences, not just metadata' strip."""
    f.box(M + PAD, y, TW, 58, "#fbf7f4" if warm else BAND,
          "#e0cfc3" if warm else RULE, rx=6)
    f.text(M + PAD + 14, y + 23, bold, 14.5, 600)
    f.text(M + PAD + 14, y + 45, muted, 13.5, 400, MUTED)


# ── The phage ────────────────────────────────────────────────────────────
TOP, CH = 162, 366
f.box(M, TOP, CW, CH)
y = card_head(TOP, "The phage", "PhageScope, 26 public source databases",
              "1,350,640 records")
f.box(M + PAD, y, TW, 58, BAND, RULE, rx=6)
f.text(M + PAD + 14, y + 23, "1,327,915 genome sequences", 14.5, 600)
f.text(M + PAD + 14, y + 45, "70,523,353 protein sequences", 14.5, 600)
f.text(M + PAD + 300, y + 23, "not metadata alone: the sequences themselves,", 13.5, 400, MUTED)
f.text(M + PAD + 300, y + 45, "indexed for random access", 13.5, 400, MUTED)

f.text(M + PAD, TOP + 202, "and everything PhageScope annotates:", 14, 400, MUTED)
cols, colw = 4, TW / 4
for i, item in enumerate(ANNOTATION):
    ix = M + PAD + (i % cols) * colw
    iy = TOP + 230 + (i // cols) * 24
    f.add(f'<circle cx="{ix + 3}" cy="{iy - 4}" r="2.6" fill="{ACCENT}"/>')
    f.text(ix + 13, iy, item, 13, 400)
f.text(M + PAD, TOP + 328, "five fields on every record, eight tables of features,", 13.5, 400, MUTED)
f.text(M + PAD, TOP + 348, "all keyed on (Phage_ID, Source_DB)", 13.5, 400, MUTED)

# ── The host ─────────────────────────────────────────────────────────────
TOP, CH = TOP + CH + 20, 436
f.box(M, TOP, CW, CH)
y = card_head(TOP, "The host", "NCBI RefSeq, fetched and stored by PBI-Scope",
              "5,527 reference genomes")
sequence_band(y, "35.7 GiB of host genome sequence",
              "downloaded whole, indexed, served beside the phage")

f.text(M + PAD, TOP + 200, "From a name in a text field to a genome on disk", 15, 600)
f.text(M + PAD, TOP + 222, "Upstream gives a host name, usually predicted. Three routes "
       "resolve it:", 13.5, 400, MUTED)
routes = [
    ("an accession already in the host field", "0.6%"),
    ("species name → NCBI taxon → assembly", "77.0%"),
    ("a looser token match, confidence 0.30", "22.4%"),
]
yy = TOP + 250
for label, share in routes:
    f.add(f'<circle cx="{M + PAD + 3}" cy="{yy - 4}" r="2.6" fill="{ACCENT}"/>')
    f.text(M + PAD + 13, yy, label, 14, 400)
    f.text(M + CW - PAD, yy, share, 14, 600, ACCENT, anchor="end")
    yy += 24
f.text(M + PAD, TOP + 326, "then ranked: a reference genome before a representative one,",
       13.5, 400, MUTED)
f.text(M + PAD, TOP + 346, "a complete genome before a contig.", 13.5, 400, MUTED)
f.box(M + PAD, TOP + 362, TW, 56, "#fbf7f4", "#e0cfc3", rx=6)
f.text(M + PAD + 14, TOP + 385, "One genome per species is the public ceiling.", 14, 600)
f.text(M + PAD + 14, TOP + 406, "7.7% never resolve: 4,824 distinct names, plus 42 naming an "
       "archaeon or a virus.", 13.5, 400, MUTED)

# ── Your own data ────────────────────────────────────────────────────────
TOP, CH = TOP + CH + 20, 400
f.box(M, TOP, CW, CH)
y = card_head(TOP, "Your own data", "mounted locally; it never leaves the machine",
              "This is where the resolution sharpens", WARM, WARM)
sequence_band(y, "your genome sequences, your labels",
              "read from the private directory, never merged", warm=True)

priv = [
    ("Your assemblies, your strains.",
     ["The host is the isolate you actually tested,",
      "not a species reference chosen for you."]),
    ("Your own interaction labels.",
     ["Free text, so an assay that came back negative is",
      "recorded as one: real negatives, not sampled."]),
    ("Measured on ingestion.",
     ["Length, GC and contig count, by the same convention",
      "as the public records, so the two are comparable."]),
]
yy = TOP + 200
for head, body in priv:
    f.text(M + PAD, yy, head, 14.5, 600)
    yy += 21
    for line in body:
        f.text(M + PAD, yy, line, 13.5, 400, MUTED)
        yy += 20
    yy += 10

# ── The pairing ──────────────────────────────────────────────────────────
PAIR = TOP + CH + 46
f.down_arrow(W / 2, TOP + CH + 10, PAIR - 6)
f.box(M, PAIR, CW, 96, BAND, ACCENT, sw=1.6)
f.text(M + PAD, PAIR + 34, "A host name becomes a host genome.", 20, 700)
f.text(M + PAD, PAIR + 60, "1,252,353 phage–host links · 92% of host names resolved",
       14, 400, MUTED)
f.text(M + PAD, PAIR + 80, "every link keeps how the host was assigned: predicted 64%, "
       "given by the source 36%", 14, 400, MUTED)

# ── What you get ─────────────────────────────────────────────────────────
B = PAIR + 96 + 46
f.text(M, B - 14, "WHAT YOU GET", 12.5, 700, ACCENT, spacing="1.4")
f.box(M, B, CW, 262)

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
