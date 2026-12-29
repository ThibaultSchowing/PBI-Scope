# Seed compound table

`compound_seed.tsv` holds 49 compounds, every value retrieved from
**PubChem** (NCBI/NLM) on **2026-12-29** through its PUG-REST service, by the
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
