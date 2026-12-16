#!/usr/bin/env python3
"""The README figure: how PBI-Scope works.

Regenerate both files from the repository root:

    python3 scripts/figures/make_repo_figure.py
    python3 -c "import cairosvg; cairosvg.svg2png(
        url='docs/img/pbi-scope-how-it-works.svg',
        write_to='docs/img/pbi-scope-how-it-works.png', output_width=2640)"

The SVG is the source; the PNG is what the README embeds, because GitHub will
not render an SVG from a raw.githubusercontent.com URL.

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

W, H = 1760, 1066
M = 48
f = Fig(W, H, "How PBI-Scope works")

ANNOTATION = [
    "taxonomy", "lifestyle", "completeness (CheckV)",
    "cluster / subcluster", "length and GC", "protein products",
    "tRNA and tmRNA", "transcription terminators", "anti-CRISPR proteins",
    "CRISPR arrays", "virulence factors", "resistance genes",
    "transmembrane proteins",
]

# ── Header ───────────────────────────────────────────────────────────────
f.text(M, 52, "PBI-Scope", 30, 700)
f.text(M, 80, "Every phage genome, paired with the genome of the bacterium it infects.",
       17, 500)
f.text(M, 106, "PhageScope describes the phage and names a host. PBI-Scope turns that "
       "name into a genome, records how the name was obtained,", 14, 400, MUTED)
f.text(M, 126, "and lets you add the strains you tested yourself.", 14, 400, MUTED)
f.rule(M, 146, W - M)

TOP, CH = 180, 432
widths = [580, 616, 420]
xs, cx = [], M
for w in widths:
    xs.append(cx)
    cx += w + 24
f.text(M, TOP - 14, "WHAT IS PAIRED", 12, 700, ACCENT, spacing="1.4")

# ── Card 1: the phage ────────────────────────────────────────────────────
x, w = xs[0], widths[0]
f.box(x, TOP, w, CH)
f.tab(x + 22, TOP + 20, 46, ACCENT)
f.text(x + 22, TOP + 52, "The phage", 19, 700)
f.text(x + 22, TOP + 74, "PhageScope, 26 public source databases", 13.5, 400, MUTED)
f.text(x + 22, TOP + 104, "1,350,640 records", 16, 600)
f.box(x + 22, TOP + 120, w - 44, 60, BAND, RULE, rx=6)
f.text(x + 36, TOP + 143, "1,327,915 genome sequences", 13.5, 600)
f.text(x + 36, TOP + 165, "70,523,353 protein sequences", 13.5, 600)
f.text(x + 300, TOP + 143, "not metadata alone: the sequences", 12.5, 400, MUTED)
f.text(x + 300, TOP + 165, "themselves, indexed for random access", 12.5, 400, MUTED)

f.text(x + 22, TOP + 208, "and everything PhageScope annotates:", 13, 400, MUTED)
cols, colw = 3, (w - 44) / 3
for i, item in enumerate(ANNOTATION):
    ix = x + 22 + (i % cols) * colw
    iy = TOP + 236 + (i // cols) * 25
    f.add(f'<circle cx="{ix + 3}" cy="{iy - 4}" r="2.6" fill="{ACCENT}"/>')
    f.text(ix + 13, iy, item, 12.5, 400)
f.text(x + 22, TOP + 386, "five fields on every record, eight tables of features —",
       12.5, 400, MUTED)
f.text(x + 22, TOP + 406, "all keyed on (Phage_ID, Source_DB)", 12.5, 400, MUTED)

# ── Card 2: the host, opened up ──────────────────────────────────────────
x, w = xs[1], widths[1]
f.box(x, TOP, w, CH)
f.tab(x + 22, TOP + 20, 46, ACCENT)
f.text(x + 22, TOP + 52, "The host", 19, 700)
f.text(x + 22, TOP + 74, "NCBI RefSeq, fetched and stored by PBI-Scope", 13.5, 400, MUTED)
f.text(x + 22, TOP + 104, "5,527 reference genomes", 16, 600)
f.box(x + 22, TOP + 120, w - 44, 60, BAND, RULE, rx=6)
f.text(x + 36, TOP + 143, "35.7 GiB of host genome sequence", 13.5, 600)
f.text(x + 36, TOP + 165, "downloaded whole, indexed, served beside the phage",
       12.5, 400, MUTED)

f.text(x + 22, TOP + 208, "From a name in a text field to a genome on disk", 13.5, 600)
f.text(x + 22, TOP + 228, "Upstream gives a host name, usually predicted. Three routes "
       "resolve it:", 12.5, 400, MUTED)
routes = [
    ("an accession already in the host field", "0.6%"),
    ("species name → NCBI taxon → assembly", "77.0%"),
    ("a looser token match, confidence 0.30", "22.4%"),
]
yy = TOP + 254
for label, share in routes:
    f.add(f'<circle cx="{x + 25}" cy="{yy - 4}" r="2.6" fill="{ACCENT}"/>')
    f.text(x + 35, yy, label, 12.5, 400)
    f.text(x + w - 22, yy, share, 12.5, 600, ACCENT, anchor="end")
    yy += 22
f.text(x + 22, yy + 8, "then ranked — a reference genome before a representative one,",
       12.5, 400, MUTED)
f.text(x + 22, yy + 26, "a complete genome before a contig.", 12.5, 400, MUTED)

f.box(x + 22, TOP + 364, w - 44, 54, "#fbf7f4", "#e0cfc3", rx=6)
f.text(x + 34, TOP + 386, "One genome per species is the public ceiling.", 12.5, 600)
f.text(x + 34, TOP + 405, "7.7% never resolve: 4,824 distinct names, plus 42 naming "
       "an archaeon or a virus.", 12, 400, MUTED)

# ── Card 3: private data ─────────────────────────────────────────────────
x, w = xs[2], widths[2]
f.box(x, TOP, w, CH)
f.tab(x + 22, TOP + 20, 46, WARM)
f.text(x + 22, TOP + 52, "Your own data", 19, 700)
f.text(x + 22, TOP + 74, "mounted locally; it never leaves the machine", 13.5, 400, MUTED)
f.text(x + 22, TOP + 104, "This is where the resolution sharpens", 15, 600, WARM)
f.box(x + 22, TOP + 120, w - 44, 60, "#fbf7f4", "#e0cfc3", rx=6)
f.text(x + 36, TOP + 143, "your genome sequences, your labels", 13.5, 600)
f.text(x + 36, TOP + 165, "read from the private directory, never merged", 12.5, 400, MUTED)

priv = [
    ("Your assemblies, your strains.",
     ["The host is the isolate you actually tested,",
      "not a species reference chosen for you."]),
    ("Your own interaction labels.",
     ["Free text, so an assay that came back negative",
      "is recorded as one — real negatives, not sampled."]),
    ("Measured on ingestion.",
     ["Length, GC and contig count, by the same",
      "convention as the public records."]),
]
yy = TOP + 212
for head, body in priv:
    f.text(x + 22, yy, head, 13, 600)
    yy += 19
    for line in body:
        f.text(x + 22, yy, line, 12.5, 400, MUTED)
        yy += 18
    yy += 10

# ── The pairing ──────────────────────────────────────────────────────────
PAIR = TOP + CH + 46
for i, x in enumerate(xs):
    f.down_arrow(x + widths[i] / 2, TOP + CH + 8, PAIR - 6,
                 WARM if i == 2 else ACCENT)
f.box(M, PAIR, W - 2 * M, 76, BAND, ACCENT, sw=1.6)
f.text(M + 24, PAIR + 32, "A host name becomes a host genome.", 17, 700)
f.text(M + 24, PAIR + 56, "1,252,353 phage–host links · 92% of host names resolved · "
       "every link keeps how the host was assigned: predicted 64%, given by the "
       "source 36%", 13.5, 400, MUTED)

# ── What you get ─────────────────────────────────────────────────────────
B = PAIR + 112
f.text(M, B - 14, "WHAT YOU GET", 12, 700, ACCENT, spacing="1.4")
f.box(M, B, W - 2 * M, 252)
f.text(M + 24, B + 40, "A pair you can read in one call", 18, 700)
f.box(M + 24, B + 56, 560, 34, "#f3f6f9", RULE, rx=6)
f.text(M + 38, B + 78, "(phage genome, host genome, interaction label)", 13.5, 400,
       INK, mono=True)
access = [
    ("SQL", "any DuckDB client, no PBI-Scope install", "0.7 GiB of memory to query"),
    ("pbi, in Python", "indexed access and batched streaming",
     "145 records/s · 51 training samples/s"),
    ("REST API", "the shared surface, several users at once",
     "answers in seconds, holds no index per client"),
]
yy = B + 122
for head, sub, num in access:
    f.text(M + 24, yy, head, 13.5, 600)
    f.text(M + 160, yy, sub, 12.5, 400, MUTED)
    f.text(M + 160, yy + 18, num, 12.5, 600, ACCENT)
    yy += 46

fx = M + 700
f.text(fx, B + 40, "What it costs to keep: 278 GiB", 18, 700)
f.text(fx, B + 62, "metadata in a database, sequences left in flat files and read by "
       "offset — nothing is ever loaded whole.", 13, 400, MUTED)
bw = W - M - 24 - fx
f.footprint_bar(fx, B + 78, bw)
ly = B + 126
for i, (label, value, fill) in enumerate(FOOTPRINT):
    col, row = i % 2, i // 2
    lx = fx + col * (bw / 2)
    f.add(f'<rect x="{lx}" y="{ly + row * 20 - 10}" width="11" height="11" fill="{fill}"/>')
    f.text(lx + 18, ly + row * 20, label, 12.5, 400)
    f.text(lx + bw / 2 - 24, ly + row * 20, f"{value:g} GiB", 12.5, 600, anchor="end")

f.save(Path(__file__).resolve().parents[2] / "docs/img/pbi-scope-how-it-works.svg")
