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
    # NEOCP view: candidates listed at the start of each site's night
    # (Sun < -12 deg around the local midnight on that UT date), what the
    # site observed, and how those candidates turned out. Same renderer.
    ./venv/bin/python scripts/site_night_table.py neocp \\
        --night I52:2026-12-11 --night H21:2026-12-11 --out neocp.csv
    python3 scripts/site_night_table.py render neocp.csv neocp.png

Definitions:
    * NEO: published obs_sbn row whose object (resolved through
      numbered_/current_identifications) has an mpc_orbits q <= 1.30 AU.
      NEOCP candidates are excluded; open candidates on the NEOCP for the
      same site and UT date are counted separately (neocp_* columns).
    * V = reported mag + band correction (BAND_TO_V from
      lib/observation_history.py; ADES band names such as Rc / Vj are first
      mapped to their MPC one-letter codes). Rows with no band get no V.
      Each NEO's observations are averaged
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
          "sum_b_excl_max", "sum_ib", "neocp_cands", "neocp_obs", "bands"]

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
    """MPC packed permanent number (NEOfixer indexes numbered objects so).
    Numbered periodic comets ('2P') pack as '0002P'."""
    s = str(n).strip()
    if s[-1:] in ("P", "D") and s[:-1].isdigit():
        return f"{int(s[:-1]):04d}{s[-1]}"
    n = int(s)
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
    from lib.mpc_convert import MPC_BAND_TO_ADES

    # ADES band names (Rc, Vj, Sr, ...) -> the MPC one-letter codes that
    # BAND_TO_V is keyed on. Two ADES names have two MPC sources; take the
    # common one (Sg = g, not u; CV = C, not L).
    ades_to_mpc = {a: m for m, a in MPC_BAND_TO_ADES.items() if a}
    ades_to_mpc.update({"Sg": "g", "CV": "C"})
    to_v = {**{a: BAND_TO_V[m] for a, m in ades_to_mpc.items()
               if m in BAND_TO_V}, **BAND_TO_V}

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
                unknown = set(obs.band.dropna()) - set(to_v)
                if unknown:
                    sys.exit(f"{spec}: no V correction for band(s) {unknown}")
                obs["v"] = obs.mag + obs.band.map(to_v)
                per_v = obs.groupby("prim").v.mean().dropna()
                row["bands"] = " ".join(
                    f"{b}:{n}" for b, n in obs.band.value_counts().items())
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
    if rows and "on_neocp" in rows[0]:
        return render_neocp(args, rows)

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

    bands = set()
    for r in rows:
        bands |= {b.split(":")[0] for b in (r.get("bands") or "").split()}
    if bands == {"G"}:
        vnote = "V = reported G + 0.28 (MPC band correction)"
    else:
        vnote = ("V = reported mag + MPC band correction (bands: "
                 + ", ".join(sorted(bands)) + ")")
    notes = [
        vnote + "; per-NEO mean "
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
                     + ("290's NEOfixer accuracy setting not yet confirmed."
                        if any(r["stn"] == "290" for r in rows) else ""))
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
        notes.append("NEOfixer benefit not available for all tracklets "
                     "(matched/total): " + ", ".join(unmatched) + ".")
    if args.note:
        notes.append(args.note)
    # Anchor the footnote just under the table's drawn extent.
    fig.canvas.draw()
    bb = tb.get_window_extent(fig.canvas.get_renderer()).transformed(
        fig.transFigure.inverted())
    import textwrap
    lines = [ln for n in notes for ln in textwrap.wrap(n, 190)]
    fig.text(0.5, bb.y0 - 0.03, "\n".join(lines), ha="center", va="top",
             fontsize=7.2, color="#555")
    fig.savefig(args.png, bbox_inches="tight", facecolor="white")
    print(args.png)


# ---------------------------------------------------------------------------
# NEOCP table: candidates on the NEOCP at the start of a site's night
# ---------------------------------------------------------------------------
NEOCP_FIELDS = ["stn", "night", "dark_start", "dark_end", "on_neocp",
                "observed", "posted_during_obs", "first_fu", "med_delay_h",
                "to_neo", "to_not_neo", "to_no_orbit", "to_lost", "to_bogus",
                "to_open", "neo_frac", "med_v", "max_v", "mean_digest2"]

# Candidate posting/removal intervals; the events log starts 2026-10-13.
EVENTS_SQL = """
SELECT desig,
       min(created_at) FILTER (WHERE event_type = 'ADDOBJ') AS added,
       max(created_at) FILTER (WHERE event_type = 'REMOBJ') AS removed
FROM neocp_events
WHERE created_at >= %(t0)s::timestamp - interval '45 days'
  AND created_at <  %(t1)s
GROUP BY desig
"""

CAND_OBS_SQL = """
SELECT desig, obs80 FROM neocp_obs WHERE desig = ANY(%(d)s)
UNION
SELECT desig, obs80 FROM neocp_obs_archive WHERE desig = ANY(%(d)s)
"""

OUTCOME_SQL = """
WITH pd AS (
  SELECT DISTINCT ON (desig) desig, status, iau_desig, digest2
  FROM neocp_prev_des WHERE desig = ANY(%(d)s)
  ORDER BY desig, created_at DESC),
el AS (
  SELECT DISTINCT ON (desig) desig, digest2
  FROM neocp_els WHERE desig = ANY(%(d)s)
  ORDER BY desig, updated_at DESC)
SELECT x.desig, pd.status, pd.iau_desig,
       COALESCE(pd.digest2, el.digest2)::float8 AS digest2,
       mo.q::float8 AS q
FROM unnest(%(d)s::text[]) AS x(desig)
LEFT JOIN pd ON pd.desig = x.desig
LEFT JOIN el ON el.desig = x.desig
LEFT JOIN current_identifications ci
       ON ci.unpacked_secondary_provisional_designation = pd.iau_desig
LEFT JOIN mpc_orbits mo ON mo.unpacked_primary_provisional_designation =
       COALESCE(ci.unpacked_primary_provisional_designation, pd.iau_desig)
"""

BOGUS = {"dne", "ns", "na"}     # does not exist / not seen / not available


def _obs80_time(line):
    """UTC datetime from obs80 columns 16-32 ('2026 12 11.123456')."""
    import datetime as dt
    s = line[15:32]
    y, m, d = int(s[0:4]), int(s[5:7]), float(s[8:].strip())
    return dt.datetime(y, m, 1) + dt.timedelta(days=d - 1)


def dark_window(lon_east, lat, night):
    """(start, end) UTC of sun altitude < -12 deg around the local solar
    midnight that falls on UT date `night`."""
    import numpy as np
    import pandas as pd
    sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
    from lib.solar import sun_altitude
    lon = lon_east - 360 if lon_east > 180 else lon_east
    midnight = pd.Timestamp(night) + pd.Timedelta(hours=-lon / 15)
    if midnight.date() != pd.Timestamp(night).date():
        midnight += pd.Timedelta(days=1 if midnight < pd.Timestamp(night)
                                 else -1)
    t = pd.DatetimeIndex(midnight + pd.to_timedelta(np.arange(-720, 721),
                                                    unit="min"))
    dark = sun_altitude(t, np.full(len(t), lon_east), np.full(len(t), lat)) < -12
    if not dark[720]:
        return None, None
    i = 720
    while i > 0 and dark[i - 1]:
        i -= 1
    j = 720
    while j < len(t) - 1 and dark[j + 1]:
        j += 1
    return (t[i].floor("min").to_pydatetime(),
            t[j].floor("min").to_pydatetime())


def compute_neocp(args):
    sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
    import numpy as np
    import pandas as pd
    from lib.db import connect
    from lib.observation_history import BAND_TO_V
    from lib.solar import _observer_latitude

    rows = []
    with connect() as conn, conn.cursor() as cur:
        for spec in args.night:
            stn, night = spec.split(":")
            cur.execute("SELECT longitude::float8, rhocosphi::float8, "
                        "rhosinphi::float8 FROM obscodes WHERE obscode = %s",
                        (stn,))
            lon, rc, rs = cur.fetchone()
            t0, t1 = dark_window(lon, float(_observer_latitude(rc, rs)), night)
            row = dict(stn=stn, night=night, dark_start=t0, dark_end=t1)
            if t0 is None:
                rows.append(row)
                continue

            cur.execute(EVENTS_SQL, {"t0": t0, "t1": t1})
            ev = pd.DataFrame(cur.fetchall(), columns=["desig", "added",
                                                       "removed"])
            ev = ev[ev.added.notna()]
            listed = ev[(ev.added <= t0)
                        & (ev.removed.isna() | (ev.removed > t0))]
            posted = ev[(ev.added > t0) & (ev.added <= t1)]
            cands = sorted(set(listed.desig) | set(posted.desig))

            cur.execute(CAND_OBS_SQL, {"d": cands})
            ob = pd.DataFrame(cur.fetchall(), columns=["desig", "obs80"])
            ob["stn"] = ob.obs80.str[77:80]
            ob["t"] = ob.obs80.map(_obs80_time)
            ob = ob.merge(ev[["desig", "added"]], on="desig")
            # Follow-up = observations taken after the candidate was posted.
            fu = ob[ob.t >= ob.added]
            mine = fu[(fu.stn == stn) & (fu.t >= t0) & (fu.t <= t1)]
            obs_listed = sorted(set(mine.desig) & set(listed.desig))
            obs_posted = sorted(set(mine.desig) & set(posted.desig))

            first_fu, delays = 0, []
            for d in obs_listed:
                f = fu[fu.desig == d]
                mine_first = f[f.stn == stn].t.min()
                if mine_first <= f.t.min():
                    first_fu += 1
                delays.append((mine_first - f.added.iloc[0])
                              .total_seconds() / 3600)

            cur.execute(OUTCOME_SQL, {"d": obs_listed or ["-"]})
            oc = pd.DataFrame(cur.fetchall(),
                              columns=["desig", "status", "iau", "digest2",
                                       "q"]).set_index("desig")
            # A candidate merged into another inherits that one's outcome.
            # (pandas turns missing text into NaN, which is truthy: test
            # with isinstance, not truthiness.)
            merged = {d: s for d, s in oc.status.items()
                      if isinstance(s, str) and s
                      and s not in BOGUS and s != "lost"}
            if merged:
                cur.execute(OUTCOME_SQL, {"d": sorted(set(merged.values()))})
                tgt = pd.DataFrame(cur.fetchall(),
                                   columns=["desig", "status", "iau",
                                            "digest2", "q"]).set_index("desig")
                for d, s in merged.items():
                    if s in tgt.index:
                        for col in ("status", "iau", "q"):
                            oc.at[d, col] = tgt.at[s, col]

            def outcome(r):
                if isinstance(r.iau, str) and r.iau:
                    if pd.isna(r.q):
                        return "no_orbit"
                    return "neo" if r.q <= 1.30 else "not_neo"
                if r.status == "lost":
                    return "lost"
                if r.status in BOGUS:
                    return "bogus"
                return "open"
            out = (oc.apply(outcome, axis=1).value_counts()
                   if len(obs_listed) else pd.Series(dtype=int))
            n_neo, n_not = int(out.get("neo", 0)), int(out.get("not_neo", 0))

            m = mine[mine.desig.isin(obs_listed)]
            mag = pd.to_numeric(m.obs80.str[65:70].str.strip(),
                                errors="coerce")
            v = mag + m.obs80.str[70].map(BAND_TO_V)
            per_v = v.groupby(m.desig).mean().dropna()

            row.update(
                on_neocp=len(listed), observed=len(obs_listed),
                posted_during_obs=len(obs_posted), first_fu=first_fu,
                med_delay_h=float(np.median(delays)) if delays else None,
                to_neo=n_neo, to_not_neo=n_not,
                to_no_orbit=int(out.get("no_orbit", 0)),
                to_lost=int(out.get("lost", 0)),
                to_bogus=int(out.get("bogus", 0)),
                to_open=int(out.get("open", 0)),
                neo_frac=(n_neo / (n_neo + n_not)) if n_neo + n_not else None,
                med_v=float(per_v.median()) if len(per_v) else None,
                max_v=float(per_v.max()) if len(per_v) else None,
                mean_digest2=(float(oc.digest2.mean())
                              if oc.digest2.notna().any() else None))
            rows.append(row)
            print({k: (round(x, 2) if isinstance(x, float) else x)
                   for k, x in row.items()})

    with open(args.out, "w", newline="") as f:
        w = csv.DictWriter(f, fieldnames=NEOCP_FIELDS)
        w.writeheader()
        w.writerows(rows)


CSS_SITES = {"703", "G96", "E12", "I52", "V06", "G84", "290", "693"}


def render_neocp(args, rows):
    import matplotlib
    matplotlib.use("Agg")
    import matplotlib.pyplot as plt
    import textwrap

    def num(x, fmt=".0f"):
        return "—" if x in ("", None) else format(float(x), fmt)

    def i(x):
        return int(x or 0)

    cells, gray = [], []
    for r in rows:
        dark = (f"{r['dark_start'][11:16]}–{r['dark_end'][11:16]}"
                if r["dark_start"] else "—")
        on = i(r.get("on_neocp"))
        obs = f"{r['observed']} ({100 * i(r['observed']) / on:.0f}%)" if on else "—"
        frac = num(r["neo_frac"], ".0%") if r["neo_frac"] else "—"
        cells.append([r["stn"], r["night"], dark, r.get("on_neocp") or "—",
                      obs, str(i(r.get("first_fu"))),
                      num(r["med_delay_h"], ".1f"), str(i(r.get("to_neo"))),
                      str(i(r.get("to_not_neo"))), frac,
                      num(r["med_v"], ".2f"), num(r.get("max_v"), ".2f"),
                      str(i(r.get("posted_during_obs")))])
        # CSS rows with no NEOCP work at all are grayed out.
        gray.append(r["stn"] in CSS_SITES and i(r.get("observed")) == 0
                    and i(r.get("posted_during_obs")) == 0)
    hdr = ["Site", "Night\n(UT date)", "Dark\n(UTC)", "On NEOCP\nat start",
           "Observed\n(%)", "First\nfollow-up", "Median\ndelay (h)",
           "→ NEO", "→ not\nNEO", "NEO\nfraction", "Median\nV", "Max V\n(faintest)",
           "+ posted\nin night"]
    fig, ax = plt.subplots(figsize=(13.5, 1.3 + 0.4 * len(rows)), dpi=200)
    ax.axis("off")
    tb = ax.table(cellText=cells, colLabels=hdr, loc="center",
                  cellLoc="center",
                  colWidths=[.05, .1, .11, .075, .08, .075, .075, .055,
                             .055, .065, .06, .075, .07])
    tb.auto_set_font_size(False)
    tb.set_fontsize(10)
    tb.scale(1, 1.8)
    for (r, c), cell in tb.get_celld().items():
        cell.set_edgecolor("#c8c8c8")
        if r == 0:
            cell.set_facecolor("#5a3d4e" if 7 <= c <= 9 else "#2f3e4e")
            cell.get_text().set_fontsize(9)
            cell.get_text().set_color("white")
            cell.get_text().set_fontweight("bold")
            cell.set_height(cell.get_height() * 1.6)
        elif gray[r - 1]:
            cell.set_facecolor("#ececec")
            cell.get_text().set_color("#a0a0a0")
    ax.set_title(args.title, fontsize=13, fontweight="bold", pad=4)

    # Horizontal rule between nights.
    fig.canvas.draw()
    ncol = len(hdr)
    for k in range(1, len(rows)):
        if rows[k]["night"] != rows[k - 1]["night"]:
            c0, c1 = tb[(k + 1, 0)], tb[(k + 1, ncol - 1)]
            y = c0.get_y() + c0.get_height()
            ax.plot([c0.get_x(), c1.get_x() + c1.get_width()], [y, y],
                    color="#2f3e4e", lw=2.2, transform=ax.transAxes,
                    clip_on=False, zorder=5)

    notes = [
        "Night = the site's dark time (Sun below −12°) around the local "
        "solar midnight that falls on the UT date. On NEOCP at start = "
        "candidates listed at the start of dark time (neocp_events "
        "ADDOBJ/REMOBJ). Observed = of those, how many the site observed "
        "during the night; first follow-up = the site observed it before "
        "any other site after posting; delay = posting to the site's first "
        "observation.",
        "Outcomes (purple) are for the observed candidates, from "
        "neocp_prev_des; a candidate merged into another takes that one's "
        "outcome. NEO = designated with an mpc_orbits q ≤ 1.30 AU. NEO "
        "fraction = NEO / (NEO + not NEO); the rest are lost, bogus or still "
        "open. V = the site's own NEOCP mags + MPC band correction, averaged "
        "per candidate. + posted in night = candidates posted during the "
        "night that the site also observed (not in the other columns). "
        "Gray rows: CSS telescopes with no NEOCP observations that night.",
    ]
    if args.note:
        notes.append(args.note)
    bb = tb.get_window_extent(fig.canvas.get_renderer()).transformed(
        fig.transFigure.inverted())
    lines = [ln for n in notes for ln in textwrap.wrap(n, 200)]
    fig.text(0.5, bb.y0 - 0.03, "\n".join(lines), ha="center", va="top",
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
    n = sub.add_parser("neocp", help="NEOCP candidates on the list at the "
                       "start of each site-night, and their outcomes")
    n.add_argument("--night", action="append", required=True,
                   metavar="STN:YYYY-MM-DD", help="repeat; table row order")
    n.add_argument("--out", required=True)
    r = sub.add_parser("render", help="render either CSV as a PNG table")
    r.add_argument("csv")
    r.add_argument("png")
    r.add_argument("--title",
                   default="NEOs observed per UT night: code 290 vs. V06 "
                           "and I52")
    r.add_argument("--shade-from", type=int, default=0,
                   help="shade table rows from this 1-based row on")
    r.add_argument("--note", help="extra footnote line")
    a = ap.parse_args()
    {"compute": compute, "neocp": compute_neocp, "render": render}[a.cmd](a)


if __name__ == "__main__":
    main()
