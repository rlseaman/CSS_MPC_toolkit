#!/usr/bin/env python3
"""
site_oc_horizons.py — O-C residuals of one site's astrometry against JPL Horizons.

For every tracklet a site reported in a UTC window, asks Horizons for the
astrometric (ICRF) position at each exact observation time, as seen from that
site, and prints per-tracklet mean O-C, the scatter within the tracklet, and
JPL's own 3-sigma ephemeris uncertainty. Written for commissioning code 290
(Mt. Graham VATT) in Dec 2026; see docs/2026-12-10_code290_commissioning.md.

Usage:
    setenv PGHOST <host>            # or export PGHOST=<host> (bash)
    ./venv/bin/python scripts/site_oc_horizons.py --stn 290 \\
        --start '2026-12-11 00:00' --end '2026-12-11 12:00'
    ./venv/bin/python scripts/site_oc_horizons.py --stn 290 \\
        --start '2026-12-11 00:00' --end '2026-12-11 12:00' --csv per_obs.csv

Interpreting the output:
    * Horizons orbits absorb new astrometry quickly (within a day for recent
      NEOs). Once JPL has refit with the site's data, residuals sit near zero
      by construction and stop being an independent test. Run this the same
      night for short-arc objects; numbered objects with tiny JPL 3-sigma are
      the durable test of absolute accuracy.
    * dRA includes the cos(Dec) factor. All angles in arcsec.
    * within3s is True when |mean O-C| <= JPL 3-sigma in both coordinates.
    * Objects Horizons does not know yet (very new designations) are reported
      as skipped.

Notes:
    * Read-only against obs_sbn via lib.db.connect (claude_ro), filtered on the
      indexed stn + obstime columns.
    * One Horizons request per tracklet, paced at <= 2 req/s to match the
      dashboard's lib/horizons.py throttle.
"""
import argparse
import math
import os
import sys
import time

import numpy as np
import pandas as pd
import requests

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from lib.db import connect  # noqa: E402

HORIZONS_URL = "https://ssd.jpl.nasa.gov/api/horizons.api"
PACE_S = 0.6

OBS_SQL = """
SELECT permid, provid, trkid, obstime,
       ra::float8 AS ra, dec::float8 AS dec, mag::float8 AS mag,
       rmsra::float8 AS rmsra, rmsdec::float8 AS rmsdec,
       logsnr::float8 AS logsnr, rmsmag::float8 AS rmsmag
FROM obs_sbn
WHERE stn = %s AND obstime >= %s AND obstime < %s
ORDER BY trkid, obstime
"""


def _label(permid, provid):
    p = f"({permid})" if permid else ""
    return " ".join(x for x in (p, provid or "") if x)


def _horizons_tracklet(stn, permid, provid, times):
    """Return list of (ra, dec, V, s3ra, s3dec) per time, or None if unknown."""
    cmd = f"'{permid};'" if permid else f"'DES={provid};'"
    tlist = " ".join(f"'{t.strftime('%Y-%m-%d %H:%M:%S.%f')[:-3]}'" for t in times)
    params = dict(format="text", COMMAND=cmd, OBJ_DATA="NO", MAKE_EPHEM="YES",
                  EPHEM_TYPE="OBSERVER", CENTER=f"'{stn}@399'", TLIST=tlist,
                  TIME_TYPE="UT", QUANTITIES="'1,9,36'", ANG_FORMAT="DEG",
                  EXTRA_PREC="YES", CSV_FORMAT="YES")
    txt = requests.get(HORIZONS_URL, params=params, timeout=60).text
    if "$$SOE" not in txt:
        return None
    out = []
    for line in txt.split("$$SOE")[1].split("$$EOE")[0].strip().splitlines():
        # Date, solar-presence, lunar-presence, RA, Dec, APmag, S-brt, RA_3sig, DEC_3sig
        f = [x.strip() for x in line.split(",")[3:] if x.strip() != ""]
        num = lambda s: np.nan if s == "n.a." else float(s)  # noqa: E731
        out.append((num(f[0]), num(f[1]), num(f[2]), num(f[-2]), num(f[-1])))
    return out


def main():
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--stn", required=True, help="MPC observatory code, e.g. 290")
    ap.add_argument("--start", required=True, help="UTC start, e.g. '2026-12-11 00:00'")
    ap.add_argument("--end", required=True, help="UTC end (exclusive)")
    ap.add_argument("--csv", help="also write per-observation residuals here")
    args = ap.parse_args()

    with connect() as conn:
        cur = conn.cursor()
        cur.execute(OBS_SQL, (args.stn, args.start, args.end))
        df = pd.DataFrame(cur.fetchall(), columns=[d[0] for d in cur.description])
    if df.empty:
        print(f"No observations from {args.stn} in [{args.start}, {args.end}).")
        return

    rows, skipped = [], []
    for trkid, g in df.groupby("trkid", sort=False):
        permid = None if pd.isna(g.permid.iloc[0]) else g.permid.iloc[0]
        provid = None if pd.isna(g.provid.iloc[0]) else g.provid.iloc[0]
        label = _label(permid, provid)
        eph = _horizons_tracklet(args.stn, permid, provid, list(g.obstime))
        time.sleep(PACE_S)
        if eph is None:
            skipped.append(label)
            continue
        for (_, o), (ra_c, dec_c, v, s3ra, s3dec) in zip(g.iterrows(), eph):
            rows.append(dict(
                obj=label, trkid=trkid, obstime=o.obstime,
                dRA=(o.ra - ra_c) * math.cos(math.radians(dec_c)) * 3600,
                dDec=(o.dec - dec_c) * 3600, s3ra=s3ra, s3dec=s3dec,
                rmsra=o.rmsra, rmsdec=o.rmsdec, G=o.mag, V_jpl=v,
                logsnr=o.logsnr, rmsmag=o.rmsmag))

    if not rows:
        print("Horizons knew none of the objects; skipped:", ", ".join(skipped))
        return
    r = pd.DataFrame(rows)
    if args.csv:
        r.to_csv(args.csv, index=False)

    s = r.groupby(["trkid", "obj"], sort=False).agg(
        n=("obstime", "size"), t0=("obstime", "min"),
        dRA=("dRA", "mean"), dDec=("dDec", "mean"),
        sRA=("dRA", "std"), sDec=("dDec", "std"),
        s3RA=("s3ra", "mean"), s3Dec=("s3dec", "mean"),
        rmsRA=("rmsra", "mean"), rmsDec=("rmsdec", "mean"),
        G=("G", "mean"), V_jpl=("V_jpl", "mean"),
        blank=("G", lambda x: int(x.isna().sum())),
        logSNR=("logsnr", "mean"), rmsMag=("rmsmag", "mean"),
    ).reset_index().sort_values("t0")
    s["G-V"] = s.G - s.V_jpl
    s["within3s"] = (s.dRA.abs() <= s.s3RA) & (s.dDec.abs() <= s.s3Dec)
    s["t0"] = s.t0.dt.strftime("%m-%d %H:%M")

    pd.set_option("display.width", 250)
    pd.set_option("display.max_rows", 500)
    print(s.drop(columns=["trkid", "V_jpl"]).round(2).to_string(index=False))
    print(f"\n{len(s)} tracklets; median scatter RA/Dec "
          f"{s.sRA.median():.3f} / {s.sDec.median():.3f} arcsec; "
          f"{int(s.within3s.sum())} within JPL 3-sigma.")
    if skipped:
        print("Not in Horizons (skipped):", ", ".join(skipped))


if __name__ == "__main__":
    main()
