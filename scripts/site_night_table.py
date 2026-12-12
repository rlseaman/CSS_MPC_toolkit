#!/usr/bin/env python3
"""
site_night_table.py — per-site, per-UT-night NEO table: counts, V depth, and
NEOfixer benefit. Written for code 290 (Mt. Graham VATT) commissioning in
Dec 2026; see docs/2026-12-10_code290_commissioning.md.

Two steps, so the rendering step needs no project venv:

    # 1. Query mpc_sbn + NEOfixer, write a CSV (project venv)
    ./venv/bin/python scripts/site_night_table.py compute \\
        --night 290:2026-12-12 --night V06:2026-12-12 --night I52:2026-12-12 \\
        --out nights.csv
    # 2. Render the CSV as a PNG table (any Python with matplotlib)
    python3 scripts/site_night_table.py render nights.csv table.png \\
        --shade-from 4

Definitions:
    * NEO: published obs_sbn row whose object (resolved through
      numbered_/current_identifications) has an mpc_orbits q <= 1.30 AU.
      NEOCP candidates are excluded; open candidates on the NEOCP for the
      same site and UT date are counted separately (neocp_* columns).
    * V = reported mag + band correction (BAND_TO_V from
      lib/observation_history.py). Each NEO's observations are averaged
      first; median / 90th percentile / max are taken across NEOs.
    * Benefit: NEOfixer's per-tracklet sky-plane uncertainty ratio
      (pre/post). It is not in the documented API; it comes from the public
      JSON behind each object page's Benefit Plot,
      neofixer.arizona.edu/neofixer/objects/<packed>/<packed>.{disc,followup,
      precov}.json, plus <packed>.importance.json for the importance weight.
      One point per tracklet is matched on site + UT date. NEOfixer rewrites
      these files as data arrive, so values are a snapshot. Requests are
      paced at 2/s.
    * sum_b_excl_max: summed benefit without the night's top tracklet, since
      one object can dominate. sum_ib (importance x benefit) keeps it.
"""
import argparse
import csv
import json
import math
import os
import sys
import time
import urllib.request

FIELDS = ["stn", "night", "neos", "obs", "med_v", "p90_v", "max_v",
          "nf_matched", "med_b", "max_b", "max_b_obj", "sum_b",
          "sum_b_excl_max", "sum_ib", "neocp_cands", "neocp_obs"]

NEO_SQL = """
WITH o AS MATERIALIZED (
  SELECT obstime, trkid, permid, provid, mag::float8 AS mag, band
  FROM obs_sbn
  WHERE stn = %(stn)s AND obstime >= %(d)s::date AND obstime < %(d)s::date + 1
),
r AS (
  SELECT o.*, COALESCE(ni.unpacked_primary_provisional_designation,
                       ci.unpacked_primary_provisional_designation,
                       o.provid) AS prim
  FROM o
  LEFT JOIN numbered_identifications ni ON ni.permid = o.permid
  LEFT JOIN current_identifications ci
         ON o.permid IS NULL
        AND ci.unpacked_secondary_provisional_designation = o.provid
)
SELECT r.prim, r.trkid, r.mag, r.band,
       mo.packed_primary_provisional_designation AS packed,
       ni.permid AS num
FROM r
JOIN mpc_orbits mo ON mo.unpacked_primary_provisional_designation = r.prim
LEFT JOIN numbered_identifications ni
       ON ni.unpacked_primary_provisional_designation = r.prim
WHERE mo.q <= 1.30
"""

NEOCP_SQL = """
SELECT count(*) AS nobs, count(DISTINCT desig) AS ncand
FROM neocp_obs
WHERE substr(obs80, 78, 3) = %(stn)s
  AND substr(obs80, 16, 10) = replace(%(d)s, '-', ' ')
"""

NF_BASE = "https://neofixer.arizona.edu/neofixer/objects"
_B62 = "0123456789ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz"


def packed_number(n):
    """MPC packed permanent number (NEOfixer indexes numbered objects so)."""
    n = int(n)
    if n < 100000:
        return f"{n:05d}"
    if n < 620000:
        q, r = divmod(n, 10000)
        return _B62[q] + f"{r:04d}"
    m, s = n - 620000, ""
    for _ in range(4):
        m, d = divmod(m, 62)
        s = _B62[d] + s
    return "~" + s


_last = [0.0]


def _get_json(url):
    wait = 0.5 - (time.monotonic() - _last[0])
    if wait > 0:
        time.sleep(wait)
    _last[0] = time.monotonic()
    try:
        with urllib.request.urlopen(url, timeout=30) as f:
            return json.load(f)
    except Exception:
        return None


_nf_cache = {}


def nf_object(keys):
    """(benefit points or None, importance) for the first key NEOfixer has."""
    for key in keys:
        if key not in _nf_cache:
            pts, found = [], False
            for kind in ("disc", "followup", "precov"):
                j = _get_json(f"{NF_BASE}/{key}/{key}.{kind}.json")
                if j is not None:
                    found = True
                    pts.extend(j.get("dataPoints", []))
            imp = None
            if found:
                j = _get_json(f"{NF_BASE}/{key}/{key}.importance.json")
                imp = (j or {}).get("importance")
            _nf_cache[key] = (pts if found else None, imp)
        if _nf_cache[key][0] is not None:
            return _nf_cache[key]
    return None, None


def _pct(vals, p):
    """Linear-interpolated percentile (matches numpy/pandas default)."""
    v = sorted(vals)
    if not v:
        return None
    k = (len(v) - 1) * p
    lo = math.floor(k)
    hi = min(lo + 1, len(v) - 1)
    return v[lo] + (v[hi] - v[lo]) * (k - lo)


def compute(args):
    sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
    import pandas as pd
    from lib.db import connect
    from lib.observation_history import BAND_TO_V

    rows = []
    with connect() as conn:
        for spec in args.night:
            stn, d = spec.split(":")
            with conn.cursor() as cur:
                cur.execute(NEO_SQL, {"stn": stn, "d": d})
                cols = [c.name for c in cur.description]
                obs = pd.DataFrame(cur.fetchall(), columns=cols)
                cur.execute(NEOCP_SQL, {"stn": stn, "d": d})
                neocp_obs, neocp_cands = cur.fetchone()
            row = dict(stn=stn, night=d, neos=0, obs=len(obs), nf_matched="0/0",
                       neocp_cands=neocp_cands, neocp_obs=neocp_obs)
            if len(obs):
                unknown = set(obs.band.dropna()) - set(BAND_TO_V)
                if unknown:
                    sys.exit(f"{spec}: no V correction for band(s) {unknown}")
                obs["v"] = obs.mag + obs.band.map(BAND_TO_V)
                per_v = obs.groupby("prim").v.mean().dropna()
                row.update(neos=obs.prim.nunique(), med_v=_pct(per_v, .5),
                           p90_v=_pct(per_v, .9), max_v=per_v.max())
                bens, n_trk, n_hit = [], 0, 0
                for prim, g in obs.groupby("prim"):
                    keys = ([packed_number(g.num.iloc[0])]
                            if pd.notna(g.num.iloc[0]) else [])
                    keys.append(g.packed.iloc[0])
                    pts, imp = nf_object(keys)
                    mine = [p for p in (pts or []) if p.get("site") == stn
                            and str(p.get("Timestamp", ""))[:10] == d]
                    n_trk += g.trkid.nunique()
                    n_hit += min(len(mine), g.trkid.nunique())
                    if mine:
                        b = sum(p.get("Benefit") or 0 for p in mine)
                        bens.append((b, b * (imp or 0), prim))
                    print(f"{stn} {d} {prim:<12} {keys} "
                          f"{'missing' if pts is None else len(mine)}",
                          file=sys.stderr)
                row["nf_matched"] = f"{n_hit}/{n_trk}"
                if bens:
                    b = [x[0] for x in bens]
                    top = max(bens)
                    row.update(med_b=_pct(b, .5), max_b=top[0],
                               max_b_obj=top[2], sum_b=sum(b),
                               sum_b_excl_max=sum(b) - top[0],
                               sum_ib=sum(x[1] for x in bens))
            rows.append(row)

    with open(args.out, "w", newline="") as f:
        w = csv.DictWriter(f, fieldnames=FIELDS)
        w.writeheader()
        w.writerows(rows)
    for r in rows:
        print({k: (round(v, 2) if isinstance(v, float) else v)
               for k, v in r.items()})


def render(args):
    import matplotlib
    matplotlib.use("Agg")
    import matplotlib.pyplot as plt

    rows = list(csv.DictReader(open(args.csv)))

    def num(x, fmt):
        if x in ("", None):
            return "—"
        x = float(x)
        return f"{int(x + 0.5):,}" if fmt == "int" else format(x, fmt)

    cells = []
    for r in rows:
        cells.append([r["stn"], r["night"], r["neos"], r["obs"],
                      num(r["med_v"], ".2f"), num(r["p90_v"], ".2f"),
                      num(r["max_v"], ".2f"), num(r["med_b"], ",.1f"),
                      num(r["max_b"], "int"), num(r["sum_b_excl_max"], "int"),
                      num(r["sum_ib"], "int")])
    hdr = ["Site", "UT date", "NEOs", "NEO\nobs", "Median\nV", "90th pct\nV",
           "Max V\n(faintest)", "Median\nbenefit", "Max\nbenefit",
           "Sum benefit\n(excl. max)", "Importance\n× benefit (Σ)"]
    height = 1.3 + 0.4 * len(rows)
    fig, ax = plt.subplots(figsize=(11.5, height), dpi=200)
    ax.axis("off")
    tb = ax.table(cellText=cells, colLabels=hdr, loc="center",
                  cellLoc="center",
                  colWidths=[.06, .1, .06, .06, .075, .08, .09, .08, .08,
                             .11, .125])
    tb.auto_set_font_size(False)
    tb.set_fontsize(10.5)
    tb.scale(1, 1.8)
    for (r, c), cell in tb.get_celld().items():
        cell.set_edgecolor("#c8c8c8")
        if r == 0:
            cell.set_facecolor("#2f3e4e" if c < 7 else "#3d5a45")
            cell.get_text().set_color("white")
            cell.get_text().set_fontweight("bold")
            cell.set_height(cell.get_height() * 1.5)
        elif args.shade_from and r >= args.shade_from:
            cell.set_facecolor("#f1f3f5")
    ax.set_title(args.title, fontsize=13, fontweight="bold", pad=4)

    notes = [
        "V = reported G + 0.28 (MPC band correction); per-NEO mean "
        "magnitude, percentiles across NEOs. NEO = MPC orbit q ≤ 1.30 AU; "
        "published obs only.",
        "Benefit = NEOfixer per-tracklet sky-plane uncertainty ratio "
        "(pre/post), from object-page Benefit Plot data; importance = "
        "NEOfixer planetary-defense weight. Sum benefit excludes each "
        "night's top tracklet (shown as Max).",
    ]
    tops = [f"{r['stn']} {r['night'][5:]}: {r['max_b_obj']}" for r in rows
            if r["max_b_obj"] and r["max_b"] and float(r["max_b"]) > 5000]
    if tops:
        notes.append("Dominant tracklets: " + "; ".join(tops) + ". "
                     "290's NEOfixer accuracy setting not yet confirmed.")
    pending = [f"{r['stn']} {r['night'][5:]} {r['neocp_cands']} "
               f"({r['neocp_obs']} obs)" for r in rows
               if int(r["neocp_cands"] or 0) > 0]
    if pending:
        notes.append("Still on the NEOCP, not counted: " + ", ".join(pending)
                     + ".")
    unmatched = [f"{r['stn']} {r['night'][5:]} {r['nf_matched']}"
                 for r in rows if r["nf_matched"].split("/")[0]
                 != r["nf_matched"].split("/")[1]]
    if unmatched:
        notes.append("NEOfixer benefit not yet available for all tracklets "
                     "(matched/total): " + ", ".join(unmatched) + ".")
    if args.note:
        notes.append(args.note)
    # Anchor the footnote just under the table's drawn extent.
    fig.canvas.draw()
    bb = tb.get_window_extent(fig.canvas.get_renderer()).transformed(
        fig.transFigure.inverted())
    fig.text(0.5, bb.y0 - 0.03, "\n".join(notes), ha="center", va="top",
             fontsize=7.2, color="#555")
    fig.savefig(args.png, bbox_inches="tight", facecolor="white")
    print(args.png)


def main():
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[1])
    sub = ap.add_subparsers(dest="cmd", required=True)
    c = sub.add_parser("compute", help="query mpc_sbn + NEOfixer, write CSV")
    c.add_argument("--night", action="append", required=True,
                   metavar="STN:YYYY-MM-DD", help="repeat; table row order")
    c.add_argument("--out", required=True)
    r = sub.add_parser("render", help="render the CSV as a PNG table")
    r.add_argument("csv")
    r.add_argument("png")
    r.add_argument("--title",
                   default="NEOs observed per UT night: code 290 vs. V06 "
                           "and I52")
    r.add_argument("--shade-from", type=int, default=0,
                   help="shade table rows from this 1-based row on")
    r.add_argument("--note", help="extra footnote line")
    a = ap.parse_args()
    compute(a) if a.cmd == "compute" else render(a)


if __name__ == "__main__":
    main()
