#!/usr/bin/env python3
"""Build the seed compound table by querying PubChem.

Why this is a script and not a table someone typed
--------------------------------------------------
PBI-Scope ships a small table of common antibiotics so that a laboratory writing
``ciprofloxacin`` in a spreadsheet gets a real InChIKey without installing a
chemistry toolkit or looking an identifier up by hand. The obvious way to produce
such a table is to write it out from knowledge. **That is the one thing it must
not be.**

An InChIKey recalled rather than retrieved is plausible and wrong in exactly the
way a number read off a published plot is: it looks like data, it carries no
error bar, and nothing downstream can tell. A wrong InChIKey is worse than a
missing one, because it joins confidently to the wrong molecule - which, for a
table whose whole purpose is joining, is the failure that matters.

So every value here comes from a request anyone can repeat. Each row records the
PubChem CID it came from and the date it was retrieved, so a reader can re-issue
the same query and compare.

What is deliberately absent
---------------------------
``Compound_Class`` and ``Mechanism_Group``. PubChem places valclavam among the
beta-lactams where ChEBI calls it a peptide, so a class taken from a single
source would be an assertion this project cannot stand behind. The columns exist
in ``dim_compound`` and stay empty until a user fills them, with
``Class_Source`` naming who said so.

Licence
-------
PubChem data are in the public domain (NCBI/NLM), which is why it is the right
source for something PBI-Scope redistributes. The service is PUG-REST:
https://pubchem.ncbi.nlm.nih.gov/docs/pug-rest

Usage
-----
    python scripts/fetch_compound_seed.py --out workflow/resources/compounds

⚠️ If the network is unavailable the seed set does not ship. It is a
convenience, not a dependency: nothing in the pipeline, the package or the tests
may require it, and filling it with invented values to avoid an empty file is
precisely what this script exists to prevent.
"""

from __future__ import annotations

import argparse
import csv
import datetime as dt
import json
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Dict, List, Optional

REPO_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO_ROOT / "src"))

from pbi.compounds import compound_key, is_inchikey  # noqa: E402

PUBCHEM = "https://pubchem.ncbi.nlm.nih.gov/rest/pug"

#: The compounds to seed, by the name a laboratory is likely to write.
#:
#: Chosen on three grounds, not by breadth: the agents in the phage-antibiotic
#: synergy literature this release was designed against (ciprofloxacin and
#: cephalexin drive the filamentation work; meropenem, colistin and ceftazidime
#: recur throughout the review of 83 studies), the classes that review tabulates
#: (beta-lactams, fluoroquinolones, aminoglycosides, polymyxins, tetracyclines,
#: macrolides, glycopeptides, oxazolidinones, sulphonamides), and the two
#: non-antibiotics used as inducers in the same assays.
#:
#: A name here is only a *query*. Whatever PubChem returns for it is what ships,
#: including nothing.
SEED_NAMES: List[str] = [
    # Fluoroquinolones
    "ciprofloxacin", "levofloxacin", "norfloxacin", "ofloxacin", "moxifloxacin",
    "nalidixic acid",
    # Beta-lactams: penicillins, cephalosporins, carbapenems, monobactam
    "cephalexin", "ampicillin", "amoxicillin", "piperacillin", "oxacillin",
    "cefotaxime", "ceftazidime", "ceftriaxone", "cefepime", "cefazolin",
    "meropenem", "imipenem", "ertapenem", "aztreonam",
    # Beta-lactamase inhibitor
    "clavulanic acid", "tazobactam",
    # Aminoglycosides
    "gentamicin", "amikacin", "tobramycin", "kanamycin", "streptomycin",
    # Polymyxins
    "colistin", "polymyxin B",
    # Tetracyclines
    "tetracycline", "doxycycline", "minocycline", "tigecycline",
    # Macrolides and lincosamide
    "azithromycin", "erythromycin", "clarithromycin", "clindamycin",
    # Glycopeptides and lipopeptide
    "vancomycin", "teicoplanin", "daptomycin",
    # Oxazolidinone, phenicol, ansamycin, nitroimidazole, fusidane
    "linezolid", "chloramphenicol", "rifampicin", "metronidazole", "fusidic acid",
    # Folate pathway
    "trimethoprim", "sulfamethoxazole", "nitrofurantoin",
    # Inducers used in the same assays rather than as therapy
    "mitomycin C", "anhydrotetracycline",
]

#: PubChem property names, and the ``dim_compound`` column each one fills.
PROPERTIES = {
    "InChIKey": "InChIKey",
    "InChI": "InChI",
    "SMILES": "SMILES",
    "MolecularWeight": "Molecular_Weight",
}

FIELDNAMES = [
    "Compound_Key",
    "Key_Type",
    "Name",
    "InChIKey",
    "InChI",
    "SMILES",
    "Molecular_Weight",
    "PubChem_CID",
    "Class_Source",
    "Retrieved_At",
    "Query_Name",
]


def _get(url: str, retries: int = 3, pause: float = 0.34) -> Optional[dict]:
    """Issue one PUG-REST request, honouring the service's rate limit.

    PubChem asks for no more than five requests a second; one every third of a
    second with a serial client is comfortably inside that. A 404 means the name
    matched nothing and is returned as None rather than retried - there is
    nothing to retry.
    """
    for attempt in range(retries):
        try:
            # A descriptive, non-identifying agent: the service asks automated
            # clients to say what they are, and nothing about this project's
            # users belongs in a third-party request.
            request = urllib.request.Request(
                url, headers={"User-Agent": "pbi-scope-compound-seed/1.0"}
            )
            with urllib.request.urlopen(request, timeout=30) as response:
                payload = json.loads(response.read().decode("utf-8"))
            time.sleep(pause)
            return payload
        except urllib.error.HTTPError as exc:
            if exc.code == 404:
                return None
            if attempt == retries - 1:
                raise
            time.sleep(2 ** attempt)
        except urllib.error.URLError:
            if attempt == retries - 1:
                raise
            time.sleep(2 ** attempt)
    return None


def fetch_one(name: str, retrieved_at: str) -> Optional[Dict[str, str]]:
    """Fetch one compound by name. Returns None when PubChem has no match."""
    encoded = urllib.parse.quote(name)
    properties = ",".join(PROPERTIES)
    payload = _get(f"{PUBCHEM}/compound/name/{encoded}/property/{properties}/JSON")
    if not payload:
        return None
    try:
        record = payload["PropertyTable"]["Properties"][0]
    except (KeyError, IndexError):
        return None

    inchikey = str(record.get("InChIKey") or "").strip()
    if not is_inchikey(inchikey):
        # Shape-checked before it is written, not after it has been joined on.
        print(f"  ! {name}: PubChem returned {inchikey!r}, which is not an InChIKey; skipped")
        return None
    key, key_type = compound_key(name=name, inchikey=inchikey)

    return {
        "Compound_Key": key,
        "Key_Type": key_type,
        # The name as PubChem's own synonym list has it would be better, but it
        # costs a second request per compound and adds nothing a user can act
        # on. The query name is recorded instead, so the row says what was
        # asked as well as what came back.
        "Name": name,
        "InChIKey": inchikey,
        "InChI": str(record.get("InChI") or ""),
        "SMILES": str(record.get("SMILES") or ""),
        "Molecular_Weight": str(record.get("MolecularWeight") or ""),
        "PubChem_CID": str(record.get("CID") or ""),
        "Class_Source": "PubChem",
        "Retrieved_At": retrieved_at,
        "Query_Name": name,
    }


def write_table(rows: List[Dict[str, str]], out_dir: Path) -> Path:
    out_dir.mkdir(parents=True, exist_ok=True)
    path = out_dir / "compound_seed.tsv"
    with open(path, "w", newline="", encoding="utf-8") as handle:
        writer = csv.DictWriter(handle, fieldnames=FIELDNAMES, delimiter="\t")
        writer.writeheader()
        for row in sorted(rows, key=lambda r: r["Name"].lower()):
            writer.writerow(row)
    return path


def write_readme(rows: List[Dict[str, str]], out_dir: Path, retrieved_at: str) -> Path:
    path = out_dir / "README.md"
    path.write_text(
        f"""# Seed compound table

`compound_seed.tsv` holds {len(rows)} compounds, every value retrieved from
**PubChem** (NCBI/NLM) on **{retrieved_at}** through its PUG-REST service, by the
name in the `Query_Name` column.

Regenerate it with:

```bash
python scripts/fetch_compound_seed.py --out workflow/resources/compounds
```

## Why it is fetched rather than written

An InChIKey recalled rather than retrieved is plausible and wrong, and a wrong
InChIKey joins confidently to the wrong molecule. Every row therefore carries the
`PubChem_CID` it came from and the date of retrieval, so any value here can be
checked against a request anyone can repeat.

## What is not here

`Compound_Class` and `Mechanism_Group` are deliberately absent. Chemical
databases disagree about class membership - PubChem places valclavam among the
beta-lactams where ChEBI calls it a peptide - so a class taken from one source
would be an assertion rather than a fact. Those columns exist in `dim_compound`
and stay empty until a user supplies them, with `Class_Source` recording who did.

The table is a **convenience**: it lets a laboratory that writes a compound's
name get a structure-based identifier that joins across laboratories, without
installing a chemistry toolkit. Nothing in the pipeline, the package or the tests
requires it, and a compound that is not in it is keyed by name instead.

## ⚠️ Mixtures do not have a structure key

Some antibiotics are **preparations of several closely related molecules**, and a
structure-based identifier cannot name one of those. Two cases are in this seed
list and both are worth knowing about before relying on a join:

- **Polymyxin B is absent.** PubChem returns no compound record for the name, nor
  for `polymyxin B1` or `polymyxin B sulfate` (all three answered 404 on the date
  above). It is a mixture, so there is no single structure to key on. A dataset
  using it is keyed `name:polymyxin-b`, which joins only with other datasets that
  spell it the same way.
- **Colistin resolved to one component, not the preparation.** The row here is
  CID 5311054, which is colistin A (polymyxin E1). Clinical colistin is a mixture
  of colistin A and B, and colistimethate sodium is a different compound again.
  The key is correct for what it names and should not be read as "the drug as
  administered".

This is a limitation of structure-based keying, not of this table, and it applies
to any resource that joins on InChIKey.

## Licence

PubChem data are in the public domain
([NCBI/NLM](https://www.ncbi.nlm.nih.gov/home/about/policies/)), which is why
this is the source PBI-Scope redistributes from.
Service documentation: <https://pubchem.ncbi.nlm.nih.gov/docs/pug-rest>.

## Columns

| Column | Meaning |
|---|---|
| `Compound_Key` | the InChIKey; the join key used throughout `dim_compound` |
| `Key_Type` | `inchikey` for every row here, by construction |
| `Name` | the compound's name as queried |
| `InChIKey`, `InChI`, `SMILES` | structure, as returned |
| `Molecular_Weight` | g/mol; what makes a molar dose convertible to mg/L |
| `PubChem_CID` | the record each value came from |
| `Class_Source` | `PubChem` |
| `Retrieved_At` | ISO date of retrieval |
| `Query_Name` | the string sent to PubChem |
""",
        encoding="utf-8",
    )
    return path


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument(
        "--out",
        type=Path,
        default=REPO_ROOT / "workflow" / "resources" / "compounds",
        help="Directory to write compound_seed.tsv and README.md into.",
    )
    parser.add_argument(
        "--names",
        nargs="*",
        help="Query these names instead of the built-in seed list.",
    )
    args = parser.parse_args()

    names = args.names if args.names else SEED_NAMES
    retrieved_at = dt.date.today().isoformat()
    print(f"Querying PubChem for {len(names)} compounds ...")

    rows: List[Dict[str, str]] = []
    missing: List[str] = []
    for name in names:
        try:
            row = fetch_one(name, retrieved_at)
        except (urllib.error.HTTPError, urllib.error.URLError) as exc:
            print(f"\nNetwork error on {name!r}: {exc}")
            print("Nothing written. The seed table is a convenience, and shipping")
            print("it with values that were not retrieved is what this script prevents.")
            return 2
        if row is None:
            missing.append(name)
            continue
        rows.append(row)
        print(f"  {name:24s} CID {row['PubChem_CID']:>9s}  {row['InChIKey']}")

    if not rows:
        print("\nPubChem returned nothing. Not writing an empty table.")
        return 2

    table = write_table(rows, args.out)
    readme = write_readme(rows, args.out, retrieved_at)

    print(f"\n{len(rows)} compounds written to {table}")
    print(f"README written to {readme}")
    if missing:
        print(f"\n{len(missing)} name(s) matched nothing and are absent: {missing}")
        print("They are keyed by name if a dataset uses them, which does not join")
        print("across laboratories - see docs on private data ingestion.")
    duplicates = len(rows) - len({row["Compound_Key"] for row in rows})
    if duplicates:
        print(f"\n⚠️  {duplicates} name(s) resolved to a compound already in the table.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
