#!/usr/bin/env python3
"""End-to-end check of a running REST API against whatever build it serves.

CI starts the real API image (``Dockerfile.api``) on the CI database and runs
this; it works the same against a full build. Standard library only, so it runs
on a bare runner. Identifiers are discovered from the API itself, so nothing is
tied to one dataset.

Usage:
    python scripts/ci_api_smoke.py [--url http://localhost:8000] [--wait 300]
                                   [--expect-version 0.8.0] [--expect-commit SHA]

The API key, if the service requires one, is read from ``PBI_API_KEY``.
Prints one PASS/FAIL line per check; exits non-zero if any check failed.
"""

from __future__ import annotations

import argparse
import json
import os
import sys
import time
import urllib.error
import urllib.parse
import urllib.request

FAILURES: list[str] = []


class Response:
    def __init__(self, status: int, body: bytes, headers):
        self.status = status
        self.body = body
        self.headers = headers

    @property
    def text(self) -> str:
        return self.body.decode("utf-8", "replace")

    def json(self):
        return json.loads(self.body)


def request(base, path, *, params=None, body=None, key=None, timeout=600) -> Response:
    url = base + path
    if params:
        url += "?" + urllib.parse.urlencode(params, doseq=True)
    data = json.dumps(body).encode() if body is not None else None
    req = urllib.request.Request(url, data=data, method="POST" if data is not None else "GET")
    if data is not None:
        req.add_header("Content-Type", "application/json")
    if key:
        req.add_header("X-API-Key", key)
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return Response(r.status, r.read(), r.headers)
    except urllib.error.HTTPError as e:
        return Response(e.code, e.read(), e.headers)


def check(name: str, ok: bool, detail: str = "") -> bool:
    print(f"{'PASS' if ok else 'FAIL'}  {name:52s} {detail}", flush=True)
    if not ok:
        FAILURES.append(name)
    return ok


def wait_for(base: str, seconds: int, key, predicate, what: str) -> dict:
    deadline = time.time() + seconds
    last = None
    while time.time() < deadline:
        try:
            r = request(base, "/health", key=key, timeout=10)
            if r.status == 200:
                last = r.json()
                if predicate(last):
                    return last
        except (urllib.error.URLError, OSError, ValueError):
            pass
        time.sleep(3)
    print(f"FAIL  {what} within {seconds}s; last /health: {last}")
    sys.exit(1)


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--url", default="http://localhost:8000")
    ap.add_argument("--wait", type=int, default=300, help="seconds to wait for the API and its indexes")
    ap.add_argument("--expect-version")
    ap.add_argument("--expect-commit")
    args = ap.parse_args(argv)
    base, key = args.url.rstrip("/"), os.environ.get("PBI_API_KEY") or None

    def get(path, **params):
        return request(base, path, params=params, key=key)

    def post(path, body):
        return request(base, path, body=body, key=key)

    health = wait_for(base, args.wait, key, lambda h: h.get("database_connected"), "API did not connect to its database")
    check("health: database connected", True, str(health))

    # -- identity and auth ------------------------------------------------
    root = get("/").json()
    if args.expect_version:
        check("version on /", root.get("version") == args.expect_version, str(root.get("version")))
        check("version in OpenAPI", get("/openapi.json").json()["info"]["version"] == args.expect_version)
    if key:
        check("no key -> 401", request(base, "/tables").status == 401)

    # -- metadata --------------------------------------------------------
    r = get("/phage-metadata", limit=5)
    check("phage-metadata limit=5", r.status == 200 and 0 < r.json()["rows"] <= 5, str(r.status))
    page = lambda off: [d["Phage_ID"] for d in get(  # noqa: E731
        "/phage-metadata", where=f"1=1 ORDER BY Phage_ID, Source_DB LIMIT 3 OFFSET {off}").json()["data"]]
    p0, p1 = page(0), page(3)
    check("LIMIT/OFFSET in where pages", len(p0) == 3 and len(p1) == 3 and not set(p0) & set(p1), f"{p0} / {p1}")
    check("where injection -> 400", get("/phage-metadata", where="1=1; DROP TABLE fact_phages").status == 400)
    check("host-metadata", get("/host-metadata", limit=2).status == 200)
    check("protein-metadata", get("/protein-metadata", limit=2).status == 200)

    r = get("/phage-host-metadata", limit=200)
    evidence = {d.get("Host_Evidence") for d in r.json()["data"]} if r.status == 200 else set()
    check("phage-host-metadata carries Host_Evidence", r.status == 200 and bool(evidence - {None}), str(evidence))
    for value in sorted(evidence - {None}):
        rows = get("/phage-host-metadata", host_evidence=value, limit=50).json()["data"]
        check(f"host_evidence={value}", rows and {d["Host_Evidence"] for d in rows} == {value})
    check("host_evidence=experimental -> 400", get("/phage-host-metadata", host_evidence="experimental").status == 400)

    # -- sequences (wait for the phage index first) -----------------------
    wait_for(base, args.wait, key, lambda h: h.get("indexes_loaded", {}).get("phage", h.get("sequences_ready")),
             "phage index did not load")
    public = get("/phage-metadata", where="source_type = 'public' ORDER BY Phage_ID", limit=1).json()["data"]
    if check("a public phage exists", bool(public)):
        pid = public[0]["Phage_ID"]
        r = get(f"/phage/{pid}/sequence")
        check("phage sequence", r.status == 200 and r.json()["length"] > 0, f"{pid} {r.status}")
        r = post("/phages/fasta", {"phage_ids": [pid]})
        check("POST /phages/fasta", r.status == 200 and r.text.startswith(f">{pid}"), r.text[:40])
        check("phage genome list", get(f"/phage/{pid}/genome", mode="list").status == 200)
        check("genome bad order -> 400", get(f"/phage/{pid}/genome", order="bogus").status == 400)
        r = get(f"/phage/{pid}/gff3")
        check("gff3", r.status in (200, 404) and (r.status == 404 or r.text.startswith("##gff-version 3")), str(r.status))
    check("unknown phage sequence -> 404", get("/phage/NOT_A_PHAGE/sequence").status == 404)
    check("unknown phage genome -> 404", get("/phage/NOT_A_PHAGE/genome").status == 404)

    r = get("/phage-host-pairs", where="1=1 ORDER BY pha.Phage_ID", limit=3, host_contig_mode="first")
    body = r.json() if r.status == 200 else {}
    check("phage-host-pairs", r.status == 200 and body.get("requested", -1) >= body.get("rows", 0) > 0,
          f"{r.status} rows={body.get('rows')} requested={body.get('requested')} skipped={body.get('skipped')}")
    if body.get("data"):
        check("pairs carry sequences", bool(body["data"][0].get("Phage_Sequence")) and bool(body["data"][0].get("Host_Sequence")))
    check("pairs bad contig mode -> 400", get("/phage-host-pairs", limit=1, host_contig_mode="list").status == 400)

    hosts = get("/host-metadata", limit=1).json().get("data", [])
    if hosts:
        hid = hosts[0]["Host_ID"]
        check("host genome-stats", get(f"/host/{hid}/genome-stats").status == 200, hid)
        check("host genome first contig", get(f"/host/{hid}/genome", mode="first").status == 200, hid)
    check("unknown host genome -> 404", get("/host/NOT_A_HOST/genome").status == 404)

    # -- proteins and stats ----------------------------------------------
    # The protein index is not preloaded (0.8.1), so `sequences_ready` does not
    # cover it and waiting on that field returns at once. The first request that
    # needs the index starts the load and is refused with 503 + Retry-After
    # until it is open, so the refusal is expected and the wait belongs here.
    proteins = {"query": "SELECT Protein_ID FROM dim_proteins ORDER BY Protein_ID", "limit": 2}
    r = post("/proteins", proteins)
    if r.status == 503:
        check("POST /proteins asks for the protein index", True, "503 while it opens")
        wait_for(base, args.wait, key,
                 # An API older than 0.8.1 preloads the index and reports no
                 # `protein_index`, so fall back to its readiness flag.
                 lambda h: (h["protein_index"] == "open" if "protein_index" in h
                            else bool(h.get("sequences_ready"))),
                 "protein index did not open after a request asked for it")
        r = post("/proteins", proteins)
    check("POST /proteins", r.status == 200 and r.json()["count"] >= 1, str(r.status))
    check("GET /stats", get("/stats").status == 200)

    # -- interactions, conditions, measurements, compounds (0.10.0) -------
    # These answer 400 on a database built before 0.10.0, which is a correct
    # answer rather than a failure, so each check accepts either 200 or 400 and
    # the detail says which. What is *not* acceptable is a 500, or a 200 whose
    # body is missing the keys a client reads.
    for path in ("/interactions", "/interaction-conditions",
                 "/interaction-measurements", "/interaction-attributes", "/compounds"):
        r = get(path, limit=5)
        ok = r.status in (200, 400)
        if r.status == 200:
            body = r.json()
            ok = body.get("success") is True and "rows" in body and "data" in body
            detail = f"200, {body.get('rows')} rows"
        elif r.status == 400:
            # Only the pre-0.10.0 refusal is expected here; any other 400 is a
            # defect in the endpoint, not in the build.
            ok = "0.10.0" in r.text
            detail = "400, build predates 0.10.0" if ok else f"400, unexpected: {r.text[:80]}"
        else:
            detail = f"{r.status}: {r.text[:80]}"
        check(f"GET {path}", ok, detail)

    # key_type is the one closed vocabulary, so an unknown value must be
    # refused; an open-vocabulary filter must not be.
    r = get("/compounds", key_type="smiles")
    check("GET /compounds?key_type=smiles -> 400", r.status == 400, str(r.status))
    r = get("/interaction-measurements", metric="a_metric_nobody_defined")
    check("an unknown metric is not an error", r.status in (200, 400),
          f"{r.status} (metric is an open vocabulary)")

    # -- SQL -------------------------------------------------------------
    check("POST /query select", post("/query", {"query": "SELECT COUNT(*) AS n FROM fact_phages"}).status == 200)
    check("POST /query write -> 400", post("/query", {"query": "DELETE FROM fact_phages"}).status == 400)
    r = post("/query", {"query": "SELECT pbi_version, git_commit FROM database_build_provenance"})
    if check("database_build_provenance readable", r.status == 200, r.text[:120]):
        stamp = r.json()["data"][0]
        if args.expect_version:
            check("build stamped with this version", stamp["pbi_version"] == args.expect_version, str(stamp))
        if args.expect_commit:
            check("build stamped with this commit", stamp["git_commit"] == args.expect_commit, str(stamp))

    print(f"\n{len(FAILURES)} failure(s){': ' + ', '.join(FAILURES) if FAILURES else ''}")
    return 1 if FAILURES else 0


if __name__ == "__main__":
    sys.exit(main())
