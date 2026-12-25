"""
NEO Discovery Statistics — Interactive Dash Explorer

Stacked bar chart of NEO discoveries by year and survey, with drill-down
by size class, survey grouping, and cumulative views.  Data sourced from
the MPC/SBN PostgreSQL database (mpc_orbits + obs_sbn).

Usage:
    source venv/bin/activate.csh
    python app/discovery_stats.py

Then open http://127.0.0.1:8050/ in a browser.
"""

import datetime as _dt
import hashlib
import os
import re
import secrets
import sys
import threading
import time

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

# Must be set before lib imports so their module-level cache ages see it
if "--serve-only" in sys.argv:
    os.environ["CSS_SERVE_ONLY"] = "1"

import numpy as np
import pandas as pd
import plotly.graph_objects as go
import plotly.io as pio
import dash
from dash import (ALL, Dash, Input, Output, State, ctx, dash_table, dcc,
                  html, no_update)
from dash.dcc import send_data_frame
from dash.exceptions import PreventUpdate
from flask import g as _flask_g, request as _flask_request
from plotly.subplots import make_subplots

from lib.db import connect, timed_query
from lib.mpec_parser import (fetch_recent_mpecs, fetch_mpec_detail,
                              mpec_id_to_url, lookup_mpecs_by_designation)
from mpc_designation import pack as pack_designation, unpack as unpack_designation
from lib.nea_catalog import load_nea_h_lookup
from lib.pha_catalog import load_pha_set
from lib.sbdb_moid import load_sbdb_moid_lookup
from lib.solar import (sun_altitude, classify_twilight,
                       _observer_latitude, TWILIGHT_ORDER)
from lib.identifications import resolve_designation
from lib.orbit_classes import (EXTENDED_ORBIT_TYPES, NEO_Q_MAX,
                               NEO_SQL_PREDICATE)
from lib.station_report import (fetch_station_report,
                                split_neo_non_neo as _split_station_neo,
                                summarize as _summarize_station)
from lib.api_clients import (
    fetch_sbdb, fetch_sentry, fetch_neofixer_orbit, fetch_neocc_risk,
    fetch_neofixer_ephem, fetch_neofixer_ades, resolve_mps_url,
    _load_mps_bundles,
)
try:
    from lib.api_clients import check_service_health
except ImportError:
    def check_service_health():
        return {"NEOfixer": False, "MPC": True, "JPL": False,
                "Sentry": False, "NEOCC": False}

# ---------------------------------------------------------------------------
# Data constants
# ---------------------------------------------------------------------------

# Cache file includes a hash of the SQL so it auto-invalidates on query changes
_APP_DIR = os.path.dirname(os.path.abspath(__file__))

# Station code -> readable name (top discovery sites only)
STATION_NAMES = {
    "703": "Catalina",
    "G96": "Mt. Lemmon",
    "E12": "Siding Spring",
    "I52": "Mt. Lemmon-Steward",
    "V06": "CSS-Kuiper",
    "G84": "Mt. Lemmon SkyCenter",
    "693": "Catalina Station",
    "V00": "Kitt Peak-Bok",
    "X05": "Rubin",
    "F51": "Pan-STARRS 1",
    "F52": "Pan-STARRS 2",
    "T05": "ATLAS-HKO",
    "T08": "ATLAS-MLO",
    "T03": "ATLAS-Sutherland",
    "M22": "ATLAS-El Sauce",
    "W68": "ATLAS-Río Hurtado",
    "R17": "ATLAS-TDO",
    "704": "LINEAR",
    "699": "LONEOS",
    "691": "Spacewatch",
    "291": "Spacewatch II",
    "644": "NEAT-Palomar",
    "608": "NEAT-Haleakala",
    "I41": "ZTF",
    "C51": "WISE/NEOWISE",
    "W84": "DECam",
    "U68": "SynTrack",
    "U74": "SynTrack 2",
    "675": "Palomar Mountain",
    "K88": "GINOP-KHK",
    "W94": "MAPS",
    "L51": "MARGO",
    "W16": "Pleasant Groves",
    "O18": "WFST",
    "N94": "Altay",
    "L87": "Moonbase South",
}

# Station code -> project (for grouped view)
# Core groupings match CNEOS site_all.json definitions.
# Extended with Palomar Mountain, Independent Surveys (dynamic in
# yearly_breakdown.py, static here), Historical, Other Surveys,
# and Other Follow-up.
STATION_TO_PROJECT = {
    "704": "LINEAR", "G45": "LINEAR", "P07": "LINEAR",
    "566": "NEAT", "608": "NEAT", "644": "NEAT",
    "691": "Spacewatch", "291": "Spacewatch",
    "699": "LONEOS",
    "703": "Catalina Survey", "E12": "Catalina Survey",
    "G96": "Catalina Survey",
    "I52": "Catalina Follow-up", "V06": "Catalina Follow-up",
    "G84": "Catalina Follow-up",
    "693": "Catalina Survey",
    "V00": "Bok NEO Survey",
    "F51": "Pan-STARRS", "F52": "Pan-STARRS",
    "C51": "NEOWISE",
    "T05": "ATLAS", "T07": "ATLAS", "T08": "ATLAS",
    "T03": "ATLAS", "M22": "ATLAS", "W68": "ATLAS", "R17": "ATLAS",
    "X05": "Rubin/LSST",
    "I41": "Other-US", "U68": "Other-US", "U74": "Other-US",
    "W84": "Other-US",
    # Palomar Mountain — single station, historical significance
    "675": "Palomar Mountain",
    # Independent Surveys — active NEO discoverers not affiliated
    # with a major survey project (>10 NEOs in recent years)
    "K88": "Independent Surveys", "W94": "Independent Surveys",
    "L51": "Independent Surveys", "W16": "Independent Surveys",
    "O18": "Independent Surveys", "N94": "Independent Surveys",
    "L87": "Independent Surveys",
    # Historical — stations whose last NEO discovery was 1999 or earlier
    "010": "Historical", "024": "Historical", "026": "Historical",
    "029": "Historical", "045": "Historical", "046": "Historical",
    "071": "Historical", "074": "Historical", "078": "Historical",
    "104": "Historical", "120": "Historical", "327": "Historical",
    "372": "Historical", "385": "Historical", "391": "Historical",
    "399": "Historical", "400": "Historical", "402": "Historical",
    "411": "Historical", "500": "Historical", "511": "Historical",
    "548": "Historical", "561": "Historical", "595": "Historical",
    "662": "Historical", "688": "Historical", "690": "Historical",
    "734": "Historical", "760": "Historical", "805": "Historical",
    "808": "Historical", "883": "Historical", "888": "Historical",
    "896": "Historical", "910": "Historical",
    # Other Surveys — stations with NEO discoveries from the MPC
    # YearlyBreakdown page, not in a named project above
    "012": "Other Surveys", "033": "Other Surveys",
    "049": "Other Surveys", "069": "Other Surveys",
    "095": "Other Surveys", "106": "Other Surveys",
    "113": "Other Surveys", "114": "Other Surveys",
    "118": "Other Surveys", "119": "Other Surveys",
    "152": "Other Surveys", "185": "Other Surveys",
    "198": "Other Surveys", "221": "Other Surveys",
    "240": "Other Surveys", "246": "Other Surveys",
    "247": "Other Surveys", "290": "Other Surveys",
    "300": "Other Surveys", "304": "Other Surveys",
    "309": "Other Surveys", "333": "Other Surveys",
    "381": "Other Surveys", "408": "Other Surveys",
    "413": "Other Surveys", "428": "Other Surveys",
    "446": "Other Surveys", "461": "Other Surveys",
    "493": "Other Surveys", "557": "Other Surveys",
    "568": "Other Surveys", "599": "Other Surveys",
    "620": "Other Surveys", "621": "Other Surveys",
    "661": "Other Surveys", "673": "Other Surveys",
    "678": "Other Surveys", "683": "Other Surveys",
    "695": "Other Surveys", "705": "Other Surveys",
    "807": "Other Surveys", "809": "Other Surveys",
    "823": "Other Surveys", "858": "Other Surveys",
    "926": "Other Surveys", "941": "Other Surveys",
    "950": "Other Surveys",
    "A44": "Other Surveys", "A50": "Other Surveys",
    "A77": "Other Surveys", "B01": "Other Surveys",
    "B74": "Other Surveys",
    "C41": "Other Surveys", "C55": "Other Surveys",
    "C57": "Other Surveys", "C85": "Other Surveys",
    "C94": "Other Surveys", "C95": "Other Surveys",
    "D00": "Other Surveys", "D29": "Other Surveys",
    "D35": "Other Surveys",
    "F84": "Other Surveys",
    "G03": "Other Surveys", "G32": "Other Surveys",
    "G37": "Other Surveys", "G78": "Other Surveys",
    "G89": "Other Surveys", "G92": "Other Surveys",
    "H15": "Other Surveys", "H21": "Other Surveys",
    "H27": "Other Surveys", "H36": "Other Surveys",
    "H55": "Other Surveys",
    "I08": "Other Surveys", "I16": "Other Surveys",
    "I93": "Other Surveys",
    "J04": "Other Surveys", "J13": "Other Surveys",
    "J43": "Other Surveys", "J75": "Other Surveys",
    "K19": "Other Surveys", "K95": "Other Surveys",
    "L96": "Other Surveys",
    "M11": "Other Surveys", "M57": "Other Surveys",
    "N56": "Other Surveys", "N86": "Other Surveys",
    "N87": "Other Surveys", "N89": "Other Surveys",
    "O75": "Other Surveys",
    "Q57": "Other Surveys", "Q60": "Other Surveys",
    "Q62": "Other Surveys", "Q66": "Other Surveys",
    "T09": "Other Surveys", "T14": "Other Surveys",
    "U63": "Other Surveys",
    "V03": "Other Surveys", "V11": "Other Surveys",
    "W57": "Other Surveys", "W76": "Other Surveys",
    "W86": "Other Surveys", "W93": "Other Surveys",
    "W95": "Other Surveys",
    "X07": "Other Surveys", "X19": "Other Surveys",
    "X74": "Other Surveys",
    "Y00": "Other Surveys", "Y01": "Other Surveys",
    "Y05": "Other Surveys", "Y66": "Other Surveys",
    "Y89": "Other Surveys",
    "Z84": "Other Surveys",
}
# Any station not in STATION_TO_PROJECT falls into "Other Follow-up"

# Reverse mapping: project -> list of station codes
PROJECT_STATIONS = {}
for _stn, _proj in STATION_TO_PROJECT.items():
    PROJECT_STATIONS.setdefault(_proj, []).append(_stn)

# Station-level color: inherit from parent project
STATION_COLORS = {stn: None for stn in STATION_TO_PROJECT}  # placeholder
# (filled after PROJECT_COLORS is defined below)

# Stacking order matches CNEOS (bottom to top in the bar chart).
# Plotly stacks traces in list order, so first entry = bottom of stack.
PROJECT_ORDER = [
    "LINEAR",
    "NEAT",
    "Spacewatch",
    "LONEOS",
    "Catalina Survey",
    "Catalina Follow-up",
    "Pan-STARRS",
    "NEOWISE",
    "ATLAS",
    "Bok NEO Survey",
    "Rubin/LSST",
    "Other-US",
    "Palomar Mountain",
    "Independent Surveys",
    "Historical",
    "Other Surveys",
    "Other Follow-up",
]

# Colors match CNEOS site_all.json exactly for core groups.
# Extended groups use distinguishable muted tones.
PROJECT_COLORS = {
    "LINEAR": "#4363d8",
    "NEAT": "#f58231",
    "Spacewatch": "#e6194B",
    "LONEOS": "#ffe119",
    "Catalina Survey": "#3cb44b",
    "Catalina Follow-up": "#aaffc3",
    "Pan-STARRS": "#f032e6",
    "NEOWISE": "#469990",
    "ATLAS": "#42d4f4",
    "Bok NEO Survey": "#80ce8a",   # lighter Catalina Survey green
    "Rubin/LSST": "#800000",
    "Other-US": "#9A6324",
    "Palomar Mountain": "#e6beff",
    "Independent Surveys": "#fabebe",
    "Historical": "#c0c0c0",
    "Other Surveys": "#d4bc9a",
    "Other Follow-up": "#b0b0b0",
}

# Discoveries by Year tab only: the Bok NEO Survey (a CSS-operated
# survey, drawn everywhere in a lighter shade of the Catalina Survey
# green) is stacked directly above the Catalina Survey bin.  Other tabs
# still use PROJECT_ORDER.
DISCOVERY_PROJECT_ORDER = [p for p in PROJECT_ORDER if p != "Bok NEO Survey"]
DISCOVERY_PROJECT_ORDER.insert(
    DISCOVERY_PROJECT_ORDER.index("Catalina Survey") + 1, "Bok NEO Survey")

# Fill station-level colors from their parent project
for _stn, _proj in STATION_TO_PROJECT.items():
    STATION_COLORS[_stn] = PROJECT_COLORS.get(_proj, "#a9a9a9")
STATION_COLORS["Other Follow-up"] = PROJECT_COLORS["Other Follow-up"]

# Ordered station list for dropdown (excluding grouped categories)
_SURVEY_STATIONS = []
for _proj in ["LINEAR", "NEAT", "Spacewatch", "LONEOS",
              "Catalina Survey", "Pan-STARRS", "NEOWISE",
              "ATLAS", "Bok NEO Survey", "Rubin/LSST", "Other-US",
              "Palomar Mountain", "Independent Surveys"]:
    for _stn in sorted(PROJECT_STATIONS.get(_proj, [])):
        _SURVEY_STATIONS.append(_stn)

# H magnitude size classes (standard p_v = 0.14 boundaries)
H_BINS = [
    ("H < 17.75 (~1 km+)", None, 17.75),
    ("17.75 \u2264 H < 22 (~140 m\u20131 km)", 17.75, 22),
    ("22 \u2264 H < 24.25 (~50\u2013140 m)", 22, 24.25),
    ("24.25 \u2264 H < 27.75 (~10\u201350 m)", 24.25, 27.75),
    ("H \u2265 27.75 (< 10 m)", 27.75, None),
]

# Colors for size-class stacking (viridis palette, matching size histogram)
SIZE_COLORS = ["#440154", "#31688e", "#35b779", "#90d743", "#fde725"]

# ---------------------------------------------------------------------------
# Ecliptic and galactic plane coordinates for sky map overlays
# ---------------------------------------------------------------------------

# Ecliptic plane: parametric (RA, Dec) from ecliptic longitude 0→360°
_ECL_LON = np.linspace(0, 360, 361)
_OBLIQUITY = 23.44  # degrees
_ECL_RA_360 = np.degrees(np.arctan2(
    np.sin(np.radians(_ECL_LON)) * np.cos(np.radians(_OBLIQUITY)),
    np.cos(np.radians(_ECL_LON)),
)) % 360
_ECL_DEC = np.degrees(np.arcsin(
    np.sin(np.radians(_ECL_LON)) * np.sin(np.radians(_OBLIQUITY))
))

# Galactic plane (b=0): standard J2000 rotation matrix (Hipparcos/IAU).
# Columns are galactic x̂, ŷ, ẑ (=NGP) basis vectors in equatorial coords.
# Verified: GC at (266.4°, -28.9°), NGP at (192.86°, 27.13°).
_R_GAL_TO_EQ = np.array([
    [-0.05487554,  0.49410943, -0.86766615],
    [-0.87343711, -0.44482963, -0.19807637],
    [-0.48383502,  0.74698224,  0.45598378],
])
_GAL_L_RAD = np.radians(np.linspace(0, 360, 361))
_gal_xyz = np.vstack([np.cos(_GAL_L_RAD), np.sin(_GAL_L_RAD),
                       np.zeros_like(_GAL_L_RAD)])
_eq_xyz = _R_GAL_TO_EQ @ _gal_xyz
_GAL_DEC = np.degrees(np.arcsin(np.clip(_eq_xyz[2], -1, 1)))
_GAL_RA_360 = np.degrees(np.arctan2(_eq_xyz[1], _eq_xyz[0])) % 360

# Convert RA from [0,360) to centered (-180,180] for sky map display
# Convention: 180° (East) on left, 0° center, -180° (West) on right


def _ra_to_centered(ra):
    """Map RA from [0, 360) to (-180, 180]: values > 180 become negative."""
    return np.where(ra > 180, ra - 360, ra)


def _split_at_wraparound(ra, dec, threshold=90):
    """Insert NaN where RA jumps by more than threshold degrees."""
    out_ra, out_dec = [ra[0]], [dec[0]]
    for i in range(1, len(ra)):
        if abs(ra[i] - ra[i - 1]) > threshold:
            out_ra.append(np.nan)
            out_dec.append(np.nan)
        out_ra.append(ra[i])
        out_dec.append(dec[i])
    return np.array(out_ra), np.array(out_dec)


ECL_RA, ECL_DEC = _split_at_wraparound(
    _ra_to_centered(_ECL_RA_360), _ECL_DEC)
GAL_RA, GAL_DEC = _split_at_wraparound(
    _ra_to_centered(_GAL_RA_360), _GAL_DEC)

# ---------------------------------------------------------------------------
# NEOMOD3 population model (Nesvorny et al. 2024, Icarus 411, Table 3)
# Half-magnitude bins: (H1, H2, dN, N_cumulative, N_min, N_max)
# dN = estimated NEOs in bin; N = cumulative N(H < H2)
# N_min/N_max = 1-sigma bounds on cumulative
# ---------------------------------------------------------------------------

NEOMOD3_BINS = [
    # H1      H2     dN       N(H2)    N_min    N_max
    (15.25, 15.75,    61,      130,      124,      137),
    (15.75, 16.25,   104,      234,      219,      250),
    (16.25, 16.75,   156,      390,      365,      416),
    (16.75, 17.25,   218,      608,      579,      639),
    (17.25, 17.75,   328,      936,      898,      977),
    (17.75, 18.25,   513,     1450,     1400,     1510),
    (18.25, 18.75,   790,     2240,     2170,     2320),
    (18.75, 19.25,  1170,     3410,     3310,     3500),
    (19.25, 19.75,  1640,     5050,     4920,     5170),
    (19.75, 20.25,  2160,     7210,     7030,     7370),
    (20.25, 20.75,  2720,     9920,     9700,    10100),
    (20.75, 21.25,  3500,    13400,    13100,    13700),
    (21.25, 21.75,  4710,    18100,    17800,    18500),
    (21.75, 22.25,  6730,    24900,    24400,    25400),
    (22.25, 22.75, 10400,    35300,    34500,    36000),
    (22.75, 23.25, 17300,    52500,    51400,    53600),
    (23.25, 23.75, 31100,    83600,    81800,    85300),
    (23.75, 24.25, 60800,   144000,   142000,   147000),
    (24.25, 24.75,121000,   266000,   260000,   272000),
    (24.75, 25.25,229000,   494000,   482000,   506000),
    (25.25, 25.75,411000,   905000,   882000,   928000),
    (25.75, 26.25,728000,  1630000,  1590000,  1680000),
    (26.25, 26.75,1290000, 2920000,  2840000,  3000000),
    (26.75, 27.25,2250000, 5170000,  5000000,  5340000),
    (27.25, 27.75,3950000, 9120000,  8750000,  9490000),
]

NEOMOD3_DF = pd.DataFrame(
    NEOMOD3_BINS,
    columns=["h1", "h2", "dn_model", "n_cumul", "n_min", "n_max"],
)
NEOMOD3_DF["h_center"] = (NEOMOD3_DF["h1"] + NEOMOD3_DF["h2"]) / 2
NEOMOD3_DF["bin_label"] = NEOMOD3_DF.apply(
    lambda r: f"{r['h1']:.2f}\u2013{r['h2']:.2f}", axis=1
)

# Half-magnitude bin edges for digitizing discovered NEO H values
H_BIN_EDGES = np.arange(15.25, 28.25, 0.5)
H_BIN_CENTERS = (H_BIN_EDGES[:-1] + H_BIN_EDGES[1:]) / 2

# ---------------------------------------------------------------------------
# Size reference lines: H magnitude for selected diameter thresholds
# Standard uses fixed p_v = 0.14 (Harris & Chodas 2021).
# NEOMOD3 uses size-dependent debiased albedos (Nesvorny et al. 2024,
#   arXiv:2404.18805): p_v,ref ~ 0.15 for H<18, ~0.16 for 18<H<22,
#   ~0.18 for H>22.
# ---------------------------------------------------------------------------
SIZE_REFS = {
    "standard": [
        (16.25, "2 km"),
        (17.75, "1 km"),
        (19.25, "500 m"),
        (20.75, "250 m"),
        (22.0,  "140 m"),
        (22.75, "100 m"),
        (24.25, "50 m"),
        (26.25, "20 m"),
        (27.75, "10 m"),
    ],
    "neomod3": [
        (16.2, "2 km"),
        (17.7, "1 km"),
        (19.1, "500 m"),
        (20.6, "250 m"),
        (21.9, "140 m"),
        (22.5, "100 m"),
        (24.0, "50 m"),
        (26.0, "20 m"),
        (27.5, "10 m"),
    ],
}
# Index of the 140m entry in SIZE_REFS lists (for completeness annotation)
_140M_IDX = 4

# ---------------------------------------------------------------------------
# Operations-status badges (About tab). healthchecks.io renders one SVG
# per dead-man's-switch check: up (green) / late (grey) / down (red).
# Badge URLs are public by design (badge key != ping key) and carry no
# write capability. Empty list -> the card is not rendered.
# See scripts/heartbeat.sh and docs/disaster_recovery.md "Heartbeats".
# ---------------------------------------------------------------------------
STATUS_BADGES = [
    # (label, what it means, badge SVG URL)
    ("Nightly refresh",
     "06:00 MST matview + cache rebuild, then Dash restart",
     "https://healthchecks.io/b/2/0db99bcf-8584-41fc-b9f5-7d5cdd5c3591.svg"),
    ("Database backup",
     "07:30 MST pg_dump of the locally-authored schemas",
     "https://healthchecks.io/b/2/eeb45268-0121-4fa9-90ab-79654197fa57.svg"),
    ("Public site",
     "hotwireduniverse.org answered 200 after the refresh",
     "https://healthchecks.io/b/2/1ec01f13-f73f-44b3-ac66-489958d5ccd9.svg"),
]

# ---------------------------------------------------------------------------
# Theme helpers
# ---------------------------------------------------------------------------

THEMES = {
    "dark": dict(
        template="plotly_dark",
        paper="#1e1e1e",
        plot="#1e1e1e",
        page="#1e1e1e",
        text="#e0e0e0",
        subtext="#888888",
        control_text="#cccccc",
        input_text="#dddddd",
        mark_color="#aaaaaa",
        table_header="#333333",
        table_cell="#1e1e1e",
        table_font="#dddddd",
        model_outline="white",
        hr_color="#444444",
        row_hover="#2a2a2a",
    ),
    "light": dict(
        template="plotly_white",
        paper="white",
        plot="white",
        page="#f5f5f5",
        text="#222222",
        subtext="#555555",
        control_text="#333333",
        input_text="#222222",
        mark_color="#555555",
        table_header="#e0e0e0",
        table_cell="#ffffff",
        table_font="#222222",
        model_outline="#333333",
        hr_color="#cccccc",
        row_hover="#eaeaea",
    ),
}


def _status_badge_card():
    """About-tab card showing the healthchecks.io badges, or None."""
    if not STATUS_BADGES:
        return None
    rows = []
    for label, meaning, url in STATUS_BADGES:
        rows.append(html.Div([
            html.Img(src=url, alt=f"{label} status",
                     style={"height": "20px", "verticalAlign": "middle",
                            "marginRight": "10px"}),
            html.Strong(label + ": "),
            html.Span(meaning, className="subtext"),
        ], style={"fontSize": "15px", "lineHeight": "1.8",
                  "display": "flex", "alignItems": "center",
                  "gap": "4px"}))
    return html.Div(
        style={
            "border": "1px solid var(--hr-color, #ccc)",
            "borderRadius": "8px",
            "padding": "14px 16px",
            "backgroundColor": "var(--paper-bg, white)",
        },
        children=[
            html.Div(html.Span("Operations status",
                               style={"fontWeight": "600",
                                      "fontSize": "16px"}),
                     style={"marginBottom": "12px"}),
            *rows,
            html.Div(
                "Live badges from healthchecks.io. Each nightly job pings "
                "its check on success; a missed morning or an explicit "
                "failure turns the badge red and emails the maintainer. "
                "\u201cLate\u201d means the ping is inside its 2-hour "
                "grace window.",
                className="subtext",
                style={"fontSize": "13px", "lineHeight": "1.5",
                       "marginTop": "10px"}),
        ],
    )


def theme(name):
    return THEMES.get(name, THEMES["light"])


# Customize Plotly templates: dark-mode hover labels and spike lines
pio.templates["plotly_dark"].layout.update(
    hoverlabel=dict(bgcolor="#2a2a2a", font_color="#e0e0e0",
                    bordercolor="#555555"),
    xaxis_spikecolor="#888888",
    yaxis_spikecolor="#888888",
)
pio.templates["plotly_white"].layout.update(
    hoverlabel=dict(bgcolor="white", font_color="#222222",
                    bordercolor="#cccccc"),
    xaxis_spikecolor="#999999",
    yaxis_spikecolor="#999999",
)


# Plotly modebar config — enable PNG download with 2x resolution
GRAPH_CONFIG = {
    "toImageButtonOptions": {
        "format": "png",
        "scale": 2,
    },
    "displaylogo": False,
}

# ---------------------------------------------------------------------------
# Data loading
# ---------------------------------------------------------------------------

LOAD_SQL = f"""
WITH neo_list AS (
    SELECT
        mo.packed_primary_provisional_designation AS packed_desig,
        mo.unpacked_primary_provisional_designation AS unpacked_desig,
        ni.permid IS NOT NULL AS is_numbered,
        ni.permid AS asteroid_number,
        CASE WHEN ni.permid IS NULL
             THEN mo.unpacked_primary_provisional_designation
        END AS provisional_desig,
        ni.unpacked_primary_provisional_designation AS num_provid,
        mo.h,
        mo.orbit_type_int,
        mo.q, mo.e, mo.i
    FROM mpc_orbits mo
    LEFT JOIN numbered_identifications ni
        ON ni.packed_primary_provisional_designation
         = mo.packed_primary_provisional_designation
    WHERE {NEO_SQL_PREDICATE}
),
discovery_obs_all AS (
    SELECT neo.unpacked_desig, obs.stn, obs.obsid, obs.trkid, obs.obstime
    FROM neo_list neo
    INNER JOIN obs_sbn_neo obs ON obs.permid = neo.asteroid_number
    WHERE neo.is_numbered AND obs.disc = '*'
    UNION ALL
    SELECT neo.unpacked_desig, obs.stn, obs.obsid, obs.trkid, obs.obstime
    FROM neo_list neo
    INNER JOIN obs_sbn_neo obs ON obs.provid = neo.provisional_desig
    WHERE NOT neo.is_numbered AND obs.disc = '*'
    UNION ALL
    SELECT neo.unpacked_desig, obs.stn, obs.obsid, obs.trkid, obs.obstime
    FROM neo_list neo
    INNER JOIN obs_sbn_neo obs ON obs.provid = neo.num_provid
    WHERE neo.num_provid IS NOT NULL AND obs.disc = '*'
),
discovery_info AS (
    SELECT DISTINCT ON (unpacked_desig)
        unpacked_desig, stn, obsid, NULLIF(trkid, '') AS trkid, obstime
    FROM discovery_obs_all
    ORDER BY unpacked_desig, obstime
),
tracklet_obs_all AS (
    SELECT di.unpacked_desig, obs.obstime, obs.ra, obs.dec, obs.mag, obs.band
    FROM discovery_info di
    INNER JOIN obs_sbn_neo obs ON obs.trkid = di.trkid
    WHERE di.trkid IS NOT NULL
      AND ABS(EXTRACT(EPOCH FROM (obs.obstime - di.obstime))) / 3600.0 <= 12.0
    UNION ALL
    SELECT di.unpacked_desig, obs.obstime, obs.ra, obs.dec, obs.mag, obs.band
    FROM discovery_info di
    INNER JOIN obs_sbn_neo obs ON obs.obsid = di.obsid
    WHERE di.trkid IS NULL
),
discovery_tracklet_stats AS (
    SELECT
        unpacked_desig,
        AVG(ra) AS avg_ra_deg,
        AVG(dec) AS avg_dec_deg,
        PERCENTILE_CONT(0.5) WITHIN GROUP (ORDER BY
            mag + CASE band
                WHEN 'V' THEN 0.0
                WHEN 'v' THEN 0.0
                WHEN 'B' THEN -0.8
                WHEN 'U' THEN -1.3
                WHEN 'R' THEN 0.4
                WHEN 'I' THEN 0.8
                WHEN 'g' THEN -0.35
                WHEN 'r' THEN 0.14
                WHEN 'i' THEN 0.32
                WHEN 'z' THEN 0.26
                WHEN 'y' THEN 0.32
                WHEN 'u' THEN 2.5
                WHEN 'w' THEN -0.13
                WHEN 'c' THEN -0.05
                WHEN 'o' THEN 0.33
                WHEN 'G' THEN 0.28
                WHEN 'J' THEN 1.2
                WHEN 'H' THEN 1.4
                WHEN 'K' THEN 1.7
                WHEN 'C' THEN 0.4
                WHEN 'W' THEN 0.4
                WHEN 'L' THEN 0.2
                WHEN 'Y' THEN 0.7
                WHEN '' THEN -0.8
                ELSE 0.0
            END
        ) FILTER (WHERE mag IS NOT NULL) AS median_v_mag,
        COUNT(*) AS nobs,
        EXTRACT(EPOCH FROM (MAX(obstime) - MIN(obstime))) / 86400.0
            AS span_days,
        (array_agg(ra  ORDER BY obstime ASC))[1]  AS first_ra,
        (array_agg(dec ORDER BY obstime ASC))[1]  AS first_dec,
        (array_agg(ra  ORDER BY obstime DESC))[1] AS last_ra,
        (array_agg(dec ORDER BY obstime DESC))[1] AS last_dec
    FROM tracklet_obs_all
    GROUP BY unpacked_desig
)
SELECT
    di.unpacked_desig AS designation,
    EXTRACT(YEAR FROM di.obstime)::int AS disc_year,
    EXTRACT(MONTH FROM di.obstime)::int AS disc_month,
    di.obstime::date AS disc_date,
    di.obstime AS disc_obstime,
    di.stn AS station_code,
    neo.h,
    neo.orbit_type_int,
    neo.q, neo.e, neo.i,
    oc.longitude::double precision AS stn_longitude,
    oc.rhocosphi::double precision AS stn_rhocosphi,
    oc.rhosinphi::double precision AS stn_rhosinphi,
    oc.observations_type AS stn_type,
    dts.avg_ra_deg,
    dts.avg_dec_deg,
    dts.median_v_mag,
    dts.nobs AS tracklet_nobs,
    CASE WHEN dts.span_days > 0 THEN
        2.0 * DEGREES(ASIN(SQRT(
            SIN(RADIANS(dts.last_dec - dts.first_dec) / 2.0) ^ 2
            + COS(RADIANS(dts.first_dec)) * COS(RADIANS(dts.last_dec))
              * SIN(RADIANS(dts.last_ra - dts.first_ra) / 2.0) ^ 2
        ))) / dts.span_days
    END AS rate_deg_per_day,
    CASE WHEN dts.span_days > 0 THEN
        (360.0 + DEGREES(ATAN2(
            SIN(RADIANS(dts.last_ra - dts.first_ra))
                * COS(RADIANS(dts.last_dec)),
            COS(RADIANS(dts.first_dec)) * SIN(RADIANS(dts.last_dec))
            - SIN(RADIANS(dts.first_dec)) * COS(RADIANS(dts.last_dec))
              * COS(RADIANS(dts.last_ra - dts.first_ra))
        )))::numeric % 360.0
    END AS position_angle_deg
FROM discovery_info di
JOIN neo_list neo ON neo.unpacked_desig = di.unpacked_desig
LEFT JOIN discovery_tracklet_stats dts
    ON dts.unpacked_desig = di.unpacked_desig
LEFT JOIN obscodes oc ON oc.obscode = di.stn
ORDER BY di.obstime
"""


# Pre-aggregation windows (days). The union of the Follow-up
# Comparison tab's window selector (1, 7, 29, 100, 200) and Multi-
# survey Comparison's apparition-window selector (50, 100, 150, 200).
# Each entry generates four FILTER aggregation columns (n_trk_post_W,
# n_trk_any_W, n_obs_post_W, n_obs_any_W); 4 × 7 = 28 new columns.
# Adding a window value here invalidates the cache hash and triggers
# a one-off rebuild on next refresh.
_FUC_WINDOWS = (1, 7, 29, 50, 100, 150, 200)


def _appar_filter_columns():
    out = []
    for w in _FUC_WINDOWS:
        out.append(
            f"COUNT(DISTINCT trkid) FILTER "
            f"(WHERE dfd BETWEEN 0 AND {w})   AS n_trk_post_{w}")
        out.append(
            f"COUNT(DISTINCT trkid) FILTER "
            f"(WHERE ABS(dfd) <= {w})         AS n_trk_any_{w}")
        out.append(
            f"COUNT(*)              FILTER "
            f"(WHERE dfd BETWEEN 0 AND {w})   AS n_obs_post_{w}")
        out.append(
            f"COUNT(*)              FILTER "
            f"(WHERE ABS(dfd) <= {w})         AS n_obs_any_{w}")
    return ",\n           ".join(out)


APPARITION_SQL = f"""
WITH neo_list AS MATERIALIZED (
    SELECT
        mo.unpacked_primary_provisional_designation AS unpacked_desig,
        ni.permid IS NOT NULL AS is_numbered,
        ni.permid AS asteroid_number,
        CASE WHEN ni.permid IS NULL
             THEN mo.unpacked_primary_provisional_designation
        END AS provisional_desig,
        ni.unpacked_primary_provisional_designation AS num_provid
    FROM mpc_orbits mo
    LEFT JOIN numbered_identifications ni
        ON ni.packed_primary_provisional_designation
         = mo.packed_primary_provisional_designation
    WHERE {NEO_SQL_PREDICATE}
),
discovery_obs_all AS (
    SELECT neo.unpacked_desig, obs.stn, obs.obstime
    FROM neo_list neo
    INNER JOIN obs_sbn_neo obs ON obs.permid = neo.asteroid_number
    WHERE neo.is_numbered AND obs.disc = '*'
    UNION ALL
    SELECT neo.unpacked_desig, obs.stn, obs.obstime
    FROM neo_list neo
    INNER JOIN obs_sbn_neo obs ON obs.provid = neo.provisional_desig
    WHERE NOT neo.is_numbered AND obs.disc = '*'
    UNION ALL
    SELECT neo.unpacked_desig, obs.stn, obs.obstime
    FROM neo_list neo
    INNER JOIN obs_sbn_neo obs ON obs.provid = neo.num_provid
    WHERE neo.num_provid IS NOT NULL AND obs.disc = '*'
),
discovery_info AS (
    SELECT DISTINCT ON (unpacked_desig)
        unpacked_desig, stn, obstime
    FROM discovery_obs_all
    ORDER BY unpacked_desig, obstime
),
neo_discovery AS MATERIALIZED (
    SELECT
        di.unpacked_desig AS designation,
        di.obstime AS disc_obstime,
        neo.asteroid_number,
        COALESCE(neo.provisional_desig, neo.num_provid) AS provid_key
    FROM discovery_info di
    JOIN neo_list neo ON neo.unpacked_desig = di.unpacked_desig
)
SELECT nd.designation, nd.disc_obstime, o.*
FROM neo_discovery nd
CROSS JOIN LATERAL (
    SELECT stn AS station_code,
           MIN(obstime) AS first_obs,
           MIN(CASE WHEN obstime >= nd.disc_obstime
                    THEN obstime END) AS first_post_disc,
           {_appar_filter_columns()}
    FROM (
        SELECT stn, obstime, trkid,
               EXTRACT(EPOCH FROM (obstime - nd.disc_obstime))
                 / 86400.0 AS dfd
        FROM obs_sbn_neo
        WHERE (permid = nd.asteroid_number OR provid = nd.provid_key)
          AND obstime BETWEEN nd.disc_obstime - INTERVAL '200 days'
                        AND nd.disc_obstime + INTERVAL '200 days'
    ) src
    GROUP BY stn
) o
"""

# ---------------------------------------------------------------------------
# Lifetime follow-up cache (Phase 2B). Same shape as APPARITION_SQL but
# without the ±200 d cap, so it captures multi-apparition recovery work
# in addition to discovery-apparition observations. One row per
# (NEO × station × all-time) with first/last obstime + tracklet/obs
# totals. Joined against apparition_cache at consumer time to derive
# "recovery only" = total − within-apparition.
# ---------------------------------------------------------------------------

LIFETIME_FOLLOWUP_SQL = f"""
WITH neo_list AS MATERIALIZED (
    SELECT
        mo.unpacked_primary_provisional_designation AS unpacked_desig,
        ni.permid IS NOT NULL AS is_numbered,
        ni.permid AS asteroid_number,
        CASE WHEN ni.permid IS NULL
             THEN mo.unpacked_primary_provisional_designation
        END AS provisional_desig,
        ni.unpacked_primary_provisional_designation AS num_provid
    FROM mpc_orbits mo
    LEFT JOIN numbered_identifications ni
        ON ni.packed_primary_provisional_designation
         = mo.packed_primary_provisional_designation
    WHERE {NEO_SQL_PREDICATE}
),
discovery_obs_all AS (
    SELECT neo.unpacked_desig, obs.stn, obs.obstime
    FROM neo_list neo
    INNER JOIN obs_sbn_neo obs ON obs.permid = neo.asteroid_number
    WHERE neo.is_numbered AND obs.disc = '*'
    UNION ALL
    SELECT neo.unpacked_desig, obs.stn, obs.obstime
    FROM neo_list neo
    INNER JOIN obs_sbn_neo obs ON obs.provid = neo.provisional_desig
    WHERE NOT neo.is_numbered AND obs.disc = '*'
    UNION ALL
    SELECT neo.unpacked_desig, obs.stn, obs.obstime
    FROM neo_list neo
    INNER JOIN obs_sbn_neo obs ON obs.provid = neo.num_provid
    WHERE neo.num_provid IS NOT NULL AND obs.disc = '*'
),
discovery_info AS (
    SELECT DISTINCT ON (unpacked_desig)
        unpacked_desig, stn, obstime
    FROM discovery_obs_all
    ORDER BY unpacked_desig, obstime
),
neo_discovery AS MATERIALIZED (
    SELECT
        di.unpacked_desig AS designation,
        di.obstime AS disc_obstime,
        neo.asteroid_number,
        COALESCE(neo.provisional_desig, neo.num_provid) AS provid_key
    FROM discovery_info di
    JOIN neo_list neo ON neo.unpacked_desig = di.unpacked_desig
)
SELECT nd.designation, nd.disc_obstime, o.*
FROM neo_discovery nd
CROSS JOIN LATERAL (
    SELECT stn AS station_code,
           MIN(obstime) AS first_obs,
           MAX(obstime) AS last_obs,
           COUNT(*) AS n_obs_total,
           COUNT(DISTINCT trkid) AS n_tracklets_total
    FROM obs_sbn_neo
    WHERE permid = nd.asteroid_number OR provid = nd.provid_key
    GROUP BY stn
) o
"""

_df_lifetime = None


def _postprocess_lifetime(df_raw):
    df_raw = df_raw.copy()
    df_raw["disc_obstime"] = pd.to_datetime(df_raw["disc_obstime"])
    df_raw["first_obs"] = pd.to_datetime(df_raw["first_obs"])
    df_raw["last_obs"] = pd.to_datetime(df_raw["last_obs"])
    df_raw["days_to_last_obs"] = (
        (df_raw["last_obs"] - df_raw["disc_obstime"])
        .dt.total_seconds() / 86400)
    return df_raw


def load_lifetime_followup():
    """Load the all-time per-(NEO × station) cache. ~10 min on first
    run; subsequent loads ~few s from parquet."""
    global _df_lifetime
    if _df_lifetime is not None:
        return _df_lifetime
    raw, _ = _load_cached_query(
        LIFETIME_FOLLOWUP_SQL, "lifetime_cache", "lifetime follow-up")
    _df_lifetime = _postprocess_lifetime(raw)
    print(f"Loaded {len(_df_lifetime):,} lifetime (NEO × station) rows")
    return _df_lifetime


# ---------------------------------------------------------------------------
# Per-station mag stats (Phase 3A). V-corrected magnitude distribution
# per station from obs_sbn_neo. Uses the most recent 5 years of data
# if the station has ≥ 1000 NEO obs in that window; otherwise falls
# back to all-time. Three depth statistics:
#   limit_mean_plus_sigma  = mean + 1σ          (Gaussian-like)
#   limit_median_plus_mad  = median + 1.4826·MAD (robust)
#   pct95_v_mag            = 95th percentile     (raw)
# Spurious mag values clipped to [5, 30]; unknown bands dropped (the
# CASE returns NULL, then WHERE v_mag IS NOT NULL filters them out).
# Stations with < 50 valid obs are excluded — too noisy to publish.
# ---------------------------------------------------------------------------

SITE_MAG_STATS_SQL = """
WITH cleaned AS (
    SELECT stn, obstime,
           mag + CASE band
               WHEN 'V' THEN 0.0
               WHEN 'v' THEN 0.0
               WHEN 'B' THEN -0.8
               WHEN 'U' THEN -1.3
               WHEN 'R' THEN 0.4
               WHEN 'I' THEN 0.8
               WHEN 'g' THEN -0.35
               WHEN 'r' THEN 0.14
               WHEN 'i' THEN 0.32
               WHEN 'z' THEN 0.26
               WHEN 'y' THEN 0.32
               WHEN 'u' THEN 2.5
               WHEN 'w' THEN -0.13
               WHEN 'c' THEN -0.05
               WHEN 'o' THEN 0.33
               WHEN 'G' THEN 0.28
               WHEN 'J' THEN 1.2
               WHEN 'H' THEN 1.4
               WHEN 'K' THEN 1.7
               WHEN 'C' THEN 0.4
               WHEN 'W' THEN 0.4
               WHEN 'L' THEN 0.2
               WHEN 'Y' THEN 0.7
               WHEN '' THEN -0.8
               ELSE NULL
           END AS v_mag
    FROM obs_sbn_neo
    WHERE mag IS NOT NULL
      AND mag BETWEEN 5 AND 30
),
station_counts AS (
    SELECT stn,
           COUNT(*) FILTER (
               WHERE obstime >= NOW() - INTERVAL '5 years'
           ) AS n_5y,
           COUNT(*) AS n_all
    FROM cleaned
    WHERE v_mag IS NOT NULL
    GROUP BY stn
),
windowed AS (
    SELECT c.stn, c.v_mag, c.obstime,
           CASE WHEN sc.n_5y >= 1000 THEN '5y' ELSE 'all'
           END AS data_window,
           CASE WHEN sc.n_5y >= 1000 THEN sc.n_5y ELSE sc.n_all
           END AS n_used
    FROM cleaned c
    JOIN station_counts sc ON sc.stn = c.stn
    WHERE c.v_mag IS NOT NULL
      AND ((sc.n_5y >= 1000
            AND c.obstime >= NOW() - INTERVAL '5 years')
           OR sc.n_5y < 1000)
),
medians AS (
    SELECT stn,
           MAX(data_window) AS data_window,
           MAX(n_used) AS n_obs_used,
           MAX(obstime) AS last_obs_used,
           AVG(v_mag)::double precision AS mean_v_mag,
           STDDEV(v_mag)::double precision AS std_v_mag,
           PERCENTILE_CONT(0.5) WITHIN GROUP (ORDER BY v_mag)
               ::double precision AS median_v_mag,
           PERCENTILE_CONT(0.95) WITHIN GROUP (ORDER BY v_mag)
               ::double precision AS pct95_v_mag
    FROM windowed
    GROUP BY stn
    HAVING COUNT(*) >= 50
),
mad_compute AS (
    SELECT w.stn,
           PERCENTILE_CONT(0.5) WITHIN GROUP
               (ORDER BY ABS(w.v_mag - m.median_v_mag))
               ::double precision AS mad_v_mag
    FROM windowed w
    JOIN medians m ON m.stn = w.stn
    GROUP BY w.stn
)
SELECT m.stn AS station_code,
       m.data_window,
       m.n_obs_used,
       m.last_obs_used,
       m.mean_v_mag,
       m.std_v_mag,
       (m.mean_v_mag + m.std_v_mag)::double precision
           AS limit_mean_plus_sigma,
       m.median_v_mag,
       md.mad_v_mag,
       (m.median_v_mag + 1.4826 * md.mad_v_mag)::double precision
           AS limit_median_plus_mad,
       m.pct95_v_mag
FROM medians m
JOIN mad_compute md ON md.stn = m.stn
"""

_df_site_mag_stats = None


def load_site_mag_stats():
    """Load per-station V-mag depth stats. Small (~2K rows) — kept
    in memory for fast filter evaluation in the FUC callbacks."""
    global _df_site_mag_stats
    if _df_site_mag_stats is not None:
        return _df_site_mag_stats
    df_local, _ = _load_cached_query(
        SITE_MAG_STATS_SQL, "site_mag_stats", "site mag stats")
    df_local["last_obs_used"] = pd.to_datetime(df_local["last_obs_used"])
    _df_site_mag_stats = df_local
    print(f"Loaded {len(df_local):,} site mag-stat rows")
    return _df_site_mag_stats


# ---------------------------------------------------------------------------
# Boxscore: object catalog from mpc_orbits (all objects, ~1.5M rows)
# ---------------------------------------------------------------------------
BOXSCORE_SQL = """
SELECT
    mo.unpacked_primary_provisional_designation AS provid,
    mo.packed_primary_provisional_designation AS packed_provid,
    ni.permid AS permid,
    mpn.name AS iau_name,
    mo.orbit_type_int,
    mo.q::double precision,
    mo.e::double precision,
    mo.i::double precision,
    CASE WHEN mo.e < 1 THEN (mo.q / (1 - mo.e))::double precision END AS a,
    mo.h::double precision,
    mo.earth_moid::double precision,
    mo.epoch_mjd::double precision,
    mo.arc_length_total::integer,
    mo.nobs_total::integer,
    mo.u_param::integer AS u_param,
    mo.nopp::integer AS nopp
FROM mpc_orbits mo
LEFT JOIN numbered_identifications ni
    ON ni.packed_primary_provisional_designation
     = mo.packed_primary_provisional_designation
LEFT JOIN minor_planet_names mpn
    ON mpn.mp_number = ni.permid
"""

CACHE_MAX_AGE_SEC = 86400  # 1 day

# Parse flags once at import time (prevent reloader from re-querying)
_REFRESH_ONLY = "--refresh-only" in sys.argv
if _REFRESH_ONLY:
    sys.argv.remove("--refresh-only")
_FORCE_REFRESH = _REFRESH_ONLY or "--refresh" in sys.argv
if "--refresh" in sys.argv:
    sys.argv.remove("--refresh")
_HOST = "127.0.0.1"
if "--host" in sys.argv:
    idx = sys.argv.index("--host")
    _HOST = sys.argv[idx + 1]
    del sys.argv[idx:idx + 2]
_SERVE_ONLY = "--serve-only" in sys.argv
if _SERVE_ONLY:
    sys.argv.remove("--serve-only")
_DEBUG = "--debug" in sys.argv
if _DEBUG:
    sys.argv.remove("--debug")
_PORT = 8050
if "--port" in sys.argv:
    idx = sys.argv.index("--port")
    _PORT = int(sys.argv[idx + 1])
    del sys.argv[idx:idx + 2]
# --rnd enables R&D-only surfaces (the consensus tab, etc.) without
# affecting the prod instance running on the same code base.
_RND = "--rnd" in sys.argv
if _RND:
    sys.argv.remove("--rnd")
# --dev-tabs gates in-flight tabs that aren't ready for prod (Station
# Report Phase-1 stub, etc.). Distinct from --rnd because prod now
# runs with --rnd to expose NEO Consensus; we need a separate switch
# for tabs that should still be hidden in prod.
_DEV_TABS = "--dev-tabs" in sys.argv
if _DEV_TABS:
    sys.argv.remove("--dev-tabs")
# --waitress runs the WSGI app under waitress instead of Flask's
# built-in development server. Used for production deployment under
# launchd; dev runs without the flag.
_WAITRESS = "--waitress" in sys.argv
if _WAITRESS:
    sys.argv.remove("--waitress")
# Number of waitress threads (no effect without --waitress).
_WAITRESS_THREADS = 4
if "--waitress-threads" in sys.argv:
    idx = sys.argv.index("--waitress-threads")
    _WAITRESS_THREADS = int(sys.argv[idx + 1])
    del sys.argv[idx:idx + 2]
_MAINTENANCE_MSG = None
if "--maintenance" in sys.argv:
    idx = sys.argv.index("--maintenance")
    if idx + 1 < len(sys.argv) and not sys.argv[idx + 1].startswith("--"):
        _MAINTENANCE_MSG = sys.argv[idx + 1]
        del sys.argv[idx:idx + 2]
    else:
        _MAINTENANCE_MSG = "System maintenance in progress. Some features may be temporarily unavailable."
        del sys.argv[idx:idx + 1]


def _cache_refresh_label():
    """Return 'Caches refreshed <UTC timestamp>' for the oldest cache
    parquet on disk, or an empty string if no caches exist.  Oldest is
    the right ceiling — the dashboard can be no fresher than its slowest
    cache.  Rsync -a preserves mtimes, so the Mini reports MBP query time.
    """
    import glob
    from datetime import datetime, timezone
    patterns = [
        os.path.join(_APP_DIR, ".neo_cache_*.parquet"),
        os.path.join(_APP_DIR, ".apparition_cache_*.parquet"),
        os.path.join(_APP_DIR, ".boxscore_cache_*.parquet"),
    ]
    mtimes = []
    for pat in patterns:
        for p in glob.glob(pat):
            try:
                mtimes.append(os.path.getmtime(p))
            except OSError:
                # Dangling symlink, vanished file, unreadable —
                # skip rather than abort startup. A half-populated
                # cache dir (dev worktree symlinks pointing at
                # files the orphan-sweep removed, fresh clone,
                # partial DR restore) is still usable; only the
                # subtext might miss a stamp.
                continue
    if not mtimes:
        return ""
    stamp = datetime.fromtimestamp(min(mtimes), tz=timezone.utc)
    return f"Caches refreshed {stamp.strftime('%Y-%m-%d %H:%M UTC')}"


def _load_cached_query(sql, prefix, label):
    """Load query result from cache file or database.

    Returns (DataFrame, meta_file_path).
    Uses Parquet format for compact storage and fast loads.
    Falls back to legacy CSV cache if Parquet not yet generated.
    """
    sql_hash = hashlib.md5(sql.encode()).hexdigest()[:8]
    cache_file = os.path.join(_APP_DIR, f".{prefix}_{sql_hash}.parquet")
    meta_file = os.path.join(
        _APP_DIR, f".{prefix}_{sql_hash}.meta")
    legacy_csv = os.path.join(_APP_DIR, f".{prefix}_{sql_hash}.csv")

    use_cache = False
    if _SERVE_ONLY:
        # --serve-only: always use existing cache, never query DB
        if os.path.exists(cache_file):
            use_cache = True
            age = time.time() - os.path.getmtime(cache_file)
            print(f"Loading cached {label} from {cache_file} "
                  f"(age: {age/3600:.1f} h, serve-only)")
        elif os.path.exists(legacy_csv):
            use_cache = True
            cache_file = legacy_csv
            age = time.time() - os.path.getmtime(legacy_csv)
            print(f"Loading legacy CSV cache for {label} "
                  f"(age: {age/3600:.1f} h, serve-only)")
        else:
            raise RuntimeError(
                f"--serve-only: no cache found for {label}. "
                "Run deploy_to_mini.sh to sync caches first.")
    elif not _FORCE_REFRESH and os.path.exists(cache_file):
        age = time.time() - os.path.getmtime(cache_file)
        if age < CACHE_MAX_AGE_SEC:
            use_cache = True
            print(f"Loading cached {label} from {cache_file} "
                  f"(age: {age/3600:.1f} h)")
        else:
            print(f"{label} cache is {age/3600:.1f} h old "
                  "\u2014 refreshing")
    elif not _FORCE_REFRESH and os.path.exists(legacy_csv):
        age = time.time() - os.path.getmtime(legacy_csv)
        if age < CACHE_MAX_AGE_SEC:
            use_cache = True
            cache_file = legacy_csv
            print(f"Loading legacy CSV cache for {label} "
                  f"(age: {age/3600:.1f} h)")
        else:
            print(f"{label} legacy cache is {age/3600:.1f} h old "
                  "\u2014 refreshing")
    elif _FORCE_REFRESH:
        print(f"--refresh: re-querying {label}")

    if use_cache:
        if cache_file.endswith(".parquet"):
            return pd.read_parquet(cache_file), meta_file
        return pd.read_csv(cache_file), meta_file

    print(f"Querying database for {label}...")
    from datetime import datetime, timezone
    query_time = datetime.now(timezone.utc)
    with connect() as conn:
        result = timed_query(conn, sql, label=label)
    result.to_parquet(cache_file, index=False)
    with open(meta_file, "w") as f:
        f.write(query_time.strftime("%Y-%m-%d %H:%M UTC"))
    print(f"Cached {len(result):,} rows to {cache_file}")
    return result, meta_file


def load_data():
    """Load NEO discovery data from DB or cache (refreshed daily)."""
    raw, meta_file = _load_cached_query(
        LOAD_SQL, "neo_cache", "NEO discoveries")

    # Sanitize H magnitude: sentinel values (0, -9.99) in mpc_orbits
    # represent missing data, not real measurements.  Treat as unknown.
    raw.loc[raw["h"] <= 0, "h"] = np.nan

    # Override H with NEA.txt values where available.
    # NEA.txt is the MPC's curated NEA catalog and is currently the most
    # reliable H source.  When MPC finishes mpc_orbits cleanup, this
    # override can be removed.
    #
    # Three cases for each object:
    #   - In NEA.txt with valid H  -> use NEA.txt H
    #   - In NEA.txt with H=99.99  -> set H to NaN (unreliable)
    #   - Not in NEA.txt at all    -> NaN for asteroids; keep mpc_orbits H
    #     only for comets and borderline objects (q > 1.30) that aren't
    #     expected to appear in the curated NEA catalog
    try:
        h_lookup = load_nea_h_lookup(_APP_DIR, force_refresh=_FORCE_REFRESH)
        raw["h_mpc"] = raw["h"]  # preserve original for reference
        raw["in_nea_catalog"] = raw["designation"].isin(h_lookup)

        def _resolve_h(row):
            desig = row["designation"]
            if desig in h_lookup:
                val = h_lookup[desig]
                if val is not None:
                    return val  # NEA.txt has a valid H
                return np.nan  # NEA.txt says H=99.99 (unreliable)
            # Not in NEA.txt — keep H only for comets and borderline
            q = row.get("q", 0)
            desig_str = str(desig)
            is_comet = desig_str.startswith(("C/", "P/", "D/"))
            is_borderline = q > NEO_Q_MAX
            if is_comet or is_borderline:
                return row["h_mpc"]
            return np.nan  # asteroid not in NEA catalog

        raw["h_nea"] = raw.apply(_resolve_h, axis=1)
        raw["h"] = raw["h_nea"]

        n_in_nea = raw["in_nea_catalog"].sum()
        n_changed = ((raw["h"] != raw["h_mpc"])
                     | (raw["h"].isna() != raw["h_mpc"].isna())).sum()
        n_nulled = (raw["h"].isna() & raw["h_mpc"].notna()).sum()
        print(f"NEA.txt H applied: {n_in_nea:,} in catalog, "
              f"{n_changed:,} values changed, "
              f"{n_nulled:,} set to unknown")
    except Exception as e:
        print(f"Warning: NEA.txt H override skipped: {e}")

    # Derived columns
    raw["station_name"] = (raw["station_code"].map(STATION_NAMES)
                           .fillna(raw["station_code"]))
    raw["project"] = (raw["station_code"].map(STATION_TO_PROJECT)
                      .fillna("Other Follow-up"))

    def h_bin(h):
        if pd.isna(h):
            return "Unknown H"
        for label, lo, hi in H_BINS:
            if (lo is None or h >= lo) and (hi is None or h < hi):
                return label
        return "Unknown H"

    raw["size_class"] = raw["h"].apply(h_bin)

    # Compute signed solar elongation at discovery
    if "disc_date" in raw.columns and "avg_ra_deg" in raw.columns:
        obs_dates = pd.to_datetime(raw["disc_date"])
        jd_offset = (obs_dates - pd.Timestamp("2000-01-01")).dt.days.values
        T = jd_offset / 36525.0
        L0 = (280.466 + 36000.77 * T) % 360
        M = (357.529 + 35999.05 * T) % 360
        C = 1.915 * np.sin(np.radians(M))
        sun_lon = (L0 + C) % 360
        obliquity = 23.439 - 0.013 * T
        sun_ra = np.degrees(np.arctan2(
            np.cos(np.radians(obliquity)) * np.sin(np.radians(sun_lon)),
            np.cos(np.radians(sun_lon)))) % 360
        sun_dec = np.degrees(np.arcsin(
            np.sin(np.radians(obliquity)) * np.sin(np.radians(sun_lon))))
        ra = raw["avg_ra_deg"].astype(float).values
        dec = raw["avg_dec_deg"].astype(float).values
        cos_elong = (np.sin(np.radians(dec)) * np.sin(np.radians(sun_dec))
                     + np.cos(np.radians(dec)) * np.cos(np.radians(sun_dec))
                       * np.cos(np.radians(ra - sun_ra)))
        elong = np.degrees(np.arccos(np.clip(cos_elong, -1, 1)))
        dra = (ra - sun_ra + 360) % 360
        sign = np.where(dra <= 180, 1, -1)
        raw["solar_elong_deg"] = np.where(
            raw["avg_ra_deg"].notna(), sign * elong, np.nan)

    # Compute solar altitude and twilight class at discovery
    if "disc_obstime" in raw.columns and "stn_longitude" in raw.columns:
        is_sat = (raw["stn_type"] == "satellite").values
        lon = raw["stn_longitude"].values.astype(float)
        lat = _observer_latitude(
            raw["stn_rhocosphi"].values.astype(float),
            raw["stn_rhosinphi"].values.astype(float))
        alt = sun_altitude(raw["disc_obstime"], lon, lat)
        raw["sun_alt_deg"] = np.where(is_sat, np.nan,
                                      np.round(alt, 2))
        raw["twilight_class"] = classify_twilight(alt, is_sat)

    # Pre-compute half-magnitude bin index
    raw["h_bin_idx"] = np.where(
        raw["h"].notna(),
        np.digitize(raw["h"], H_BIN_EDGES) - 1,
        -1,
    ).astype(int)

    # Read query timestamp
    if os.path.exists(meta_file):
        with open(meta_file) as f:
            timestamp = f.read().strip()
    else:
        timestamp = "unknown"

    return raw, timestamp


# ---------------------------------------------------------------------------
# Apparition data: lazy-loaded on first Tab 3 access
# ---------------------------------------------------------------------------

def _postprocess_apparition(df_raw):
    """Add derived columns to station-level apparition data from SQL."""
    df_raw = df_raw.copy()
    df_raw["disc_obstime"] = pd.to_datetime(df_raw["disc_obstime"])
    df_raw["first_obs"] = pd.to_datetime(df_raw["first_obs"])
    df_raw["first_post_disc"] = pd.to_datetime(df_raw["first_post_disc"])
    df_raw["project"] = (df_raw["station_code"].map(STATION_TO_PROJECT)
                         .fillna("Other Follow-up"))
    df_raw["days_from_disc"] = (
        (df_raw["first_obs"] - df_raw["disc_obstime"])
        .dt.total_seconds() / 86400
    )
    df_raw["post_disc_days"] = (
        (df_raw["first_post_disc"] - df_raw["disc_obstime"])
        .dt.total_seconds() / 86400
    )
    return df_raw


_df_apparition = None


def load_apparition_data():
    """Lazy-load apparition station data (cache or query)."""
    global _df_apparition
    if _df_apparition is not None:
        return _df_apparition

    sql_hash = hashlib.md5(APPARITION_SQL.encode()).hexdigest()[:8]
    cache_file = os.path.join(
        _APP_DIR, f".apparition_cache_{sql_hash}.parquet")
    meta_file = os.path.join(
        _APP_DIR, f".apparition_cache_{sql_hash}.meta")
    legacy_csv = os.path.join(
        _APP_DIR, f".apparition_cache_{sql_hash}.csv")

    use_cache = False
    if _SERVE_ONLY:
        # --serve-only: always use existing cache, never query DB
        if os.path.exists(cache_file):
            use_cache = True
            age = time.time() - os.path.getmtime(cache_file)
            print(f"Loading cached apparition data from "
                  f"{cache_file} (age: {age/3600:.1f} h, serve-only)")
        elif os.path.exists(legacy_csv):
            use_cache = True
            cache_file = legacy_csv
            age = time.time() - os.path.getmtime(legacy_csv)
            print(f"Loading legacy CSV apparition cache "
                  f"(age: {age/3600:.1f} h, serve-only)")
        else:
            raise RuntimeError(
                "--serve-only: no apparition cache found. "
                "Run deploy_to_mini.sh to sync caches first.")
    elif not _FORCE_REFRESH and os.path.exists(cache_file):
        age = time.time() - os.path.getmtime(cache_file)
        if age < CACHE_MAX_AGE_SEC:
            use_cache = True
            print(f"Loading cached apparition data from "
                  f"{cache_file} (age: {age/3600:.1f} h)")
        else:
            print(f"Apparition cache is {age/3600:.1f} h old "
                  "\u2014 refreshing")
    elif not _FORCE_REFRESH and os.path.exists(legacy_csv):
        age = time.time() - os.path.getmtime(legacy_csv)
        if age < CACHE_MAX_AGE_SEC:
            use_cache = True
            cache_file = legacy_csv
            print(f"Loading legacy CSV apparition cache "
                  f"(age: {age/3600:.1f} h)")
        else:
            print(f"Apparition legacy cache is {age/3600:.1f} h old "
                  "\u2014 refreshing")
    elif _FORCE_REFRESH:
        print("--refresh: re-querying apparition data")

    if use_cache:
        if cache_file.endswith(".parquet"):
            _df_apparition = pd.read_parquet(cache_file)
        else:
            _df_apparition = pd.read_csv(
                cache_file,
                parse_dates=["first_obs", "disc_obstime",
                             "first_post_disc"])
        print(f"Loaded {len(_df_apparition):,} cached station rows")
        return _df_apparition

    print("Querying database for apparition observations "
          "(this takes 3\u20138 min on first run)...")
    from datetime import datetime, timezone
    query_time = datetime.now(timezone.utc)
    with connect() as conn:
        raw = timed_query(conn, APPARITION_SQL,
                          label="apparition observations")
    print(f"Got {len(raw):,} station-level rows")

    _df_apparition = _postprocess_apparition(raw)
    _df_apparition.to_parquet(cache_file, index=False)
    with open(meta_file, "w") as f:
        f.write(query_time.strftime("%Y-%m-%d %H:%M UTC"))
    print(f"Cached {len(_df_apparition):,} rows to {cache_file}")

    return _df_apparition


# ---------------------------------------------------------------------------
# Consensus membership cache — small per-NEO booleans for the banner-
# level source selector.
# ---------------------------------------------------------------------------

CONSENSUS_MEMBERSHIP_SQL = """
SELECT primary_desig,
       packed_desig,
       permid,
       in_mpc, in_mpc_orbits, in_cneos,
       in_neocc, in_neofixer, in_lowell,
       (in_mpc AND in_mpc_orbits AND in_cneos
        AND in_neocc AND in_neofixer AND in_lowell) AS all_six_agree
  FROM css_neo_consensus.v_membership_wide
"""


def load_consensus_membership():
    """Load per-NEO source-membership booleans from
    css_neo_consensus.v_membership_wide. Returns a small DataFrame
    (~42K rows × 10 cols, ~400 KB parquet) keyed on primary_desig
    (which matches df.designation and df_apparition.designation).

    Cached as `.consensus_membership_<hash>.parquet` with the same
    1-day TTL pattern as the other caches. Returns an empty
    DataFrame on failure so the rest of the app still loads (the
    banner filter just falls back to "all NEOs"."""
    try:
        result, _ = _load_cached_query(
            CONSENSUS_MEMBERSHIP_SQL,
            "consensus_membership",
            "consensus membership")
        return result
    except Exception as e:
        print(f"Warning: consensus membership load failed: {e}")
        return pd.DataFrame(columns=[
            "primary_desig", "packed_desig", "permid",
            "in_mpc", "in_mpc_orbits", "in_cneos",
            "in_neocc", "in_neofixer", "in_lowell",
            "all_six_agree",
        ])


def _attach_source_membership(df_in, membership):
    """Left-join the 6 in_X booleans + all_six_agree onto a NEO
    DataFrame keyed on `designation`. Missing rows (NEOs that no
    source claims) get False on every flag, treated as "not in any
    catalog"."""
    if df_in is None or df_in.empty or membership is None or membership.empty:
        return df_in
    cols = ["primary_desig", "in_mpc", "in_mpc_orbits", "in_cneos",
            "in_neocc", "in_neofixer", "in_lowell", "all_six_agree"]
    m = membership[cols].rename(columns={"primary_desig": "designation"})
    out = df_in.merge(m, on="designation", how="left")
    bool_cols = ["in_mpc", "in_mpc_orbits", "in_cneos",
                 "in_neocc", "in_neofixer", "in_lowell",
                 "all_six_agree"]
    for c in bool_cols:
        out[c] = out[c].fillna(False).astype(bool)
    return out


_NEO_SOURCE_FILTER_OPTIONS = [
    {"label": "All-six consensus",                 "value": "all_six"},
    {"label": "MPC NEA.txt",                       "value": "mpc"},
    {"label": "mpc_orbits q ≤ 1.3",                "value": "mpc_orbits"},
    {"label": "JPL CNEOS",                         "value": "cneos"},
    {"label": "ESA NEOCC",                         "value": "neocc"},
    {"label": "CSS NEOfixer",                      "value": "neofixer"},
    {"label": "Lowell astorb",                     "value": "lowell"},
    {"label": "Disagreements only (NOT all six)",  "value": "disagreements"},
    {"label": "All known NEOs (any source)",       "value": "any"},
]
_NEO_SOURCE_FILTER_VALID = {opt["value"] for opt in _NEO_SOURCE_FILTER_OPTIONS}


def _apply_source_filter(df_in, source):
    """Slice a NEO DataFrame by the banner source filter. Whitelist-
    validated; falls through to the unfiltered df for unknown values
    so a stray callback value can't crash a tab."""
    if df_in is None or df_in.empty:
        return df_in
    if source not in _NEO_SOURCE_FILTER_VALID or source == "any":
        return df_in
    if source == "all_six":
        if "all_six_agree" not in df_in.columns:
            return df_in
        return df_in[df_in["all_six_agree"]]
    if source == "disagreements":
        if "all_six_agree" not in df_in.columns:
            return df_in
        return df_in[~df_in["all_six_agree"]]
    col = f"in_{source}"
    if col not in df_in.columns:
        return df_in
    return df_in[df_in[col]]


# ---------------------------------------------------------------------------
# MPC obscodes loader — small reference catalog (~2,700 sites) used by
# the Follow-up Comparison tab world map.
# ---------------------------------------------------------------------------

OBSCODES_SQL = """
SELECT obscode, longitude, rhocosphi, rhosinphi,
       name, observations_type
FROM   obscodes
WHERE  longitude IS NOT NULL
  AND  rhocosphi IS NOT NULL
  AND  rhosinphi IS NOT NULL
"""

_df_obscodes = None


def load_obscodes():
    """Load MPC observatory catalog. Adds latitude (deg, geocentric) and
    longitude_180 (deg, -180..180) columns derived from the parallax
    constants. Cached as parquet with the same 1-day TTL."""
    global _df_obscodes
    if _df_obscodes is not None:
        return _df_obscodes
    df, _ = _load_cached_query(OBSCODES_SQL, "obscodes_cache", "MPC obscodes")
    df = df.copy()
    rho_cos = pd.to_numeric(df["rhocosphi"], errors="coerce")
    rho_sin = pd.to_numeric(df["rhosinphi"], errors="coerce")
    df["latitude"] = np.degrees(np.arctan2(rho_sin, rho_cos))
    lon = pd.to_numeric(df["longitude"], errors="coerce")
    df["longitude_180"] = ((lon + 180.0) % 360.0) - 180.0
    _df_obscodes = df
    print(f"Loaded {len(df):,} MPC obscodes")
    return _df_obscodes


# ---------------------------------------------------------------------------
# obs_summary_all: per-object obs aggregates over the full obs_sbn (1.6M rows)
# ---------------------------------------------------------------------------
# Sibling to css_neo_consensus.obs_summary which is NEO-only; this one
# covers the full mpc_orbits catalog.  Built by sql/obs_summary_all.sql
# and refreshed nightly by scripts/refresh_matview_gizmo.sh stage 3b.
# Joined into the boxscore cache below so the Observation history tab
# shows authoritative first_obs / last_obs / arc / disc_by columns
# instead of the patchy values in mpc_orbits.

OBS_SUMMARY_ALL_SQL = """
SELECT primary_desig, first_obs, last_obs, arc_days, nobs, disc_by
FROM   public.obs_summary_all
"""

_df_obs_summary_all = None


def load_obs_summary_all():
    """Load per-object obs aggregates from the obs_summary_all matview.

    Returns a DataFrame keyed on primary_desig (numbered objects by
    permid, unnumbered by provid).  ~1.6M rows.  Daily refresh via the
    same parquet-cache pattern as the other catalogs.
    """
    global _df_obs_summary_all
    if _df_obs_summary_all is not None:
        return _df_obs_summary_all
    df, _ = _load_cached_query(
        OBS_SUMMARY_ALL_SQL, "obs_summary_all_cache", "obs aggregates")
    df["primary_desig"] = df["primary_desig"].astype(str)
    # arc_days comes back as a Decimal (NUMERIC) from EXTRACT EPOCH —
    # coerce to float so downstream code can do arithmetic.
    df["arc_days"] = pd.to_numeric(df["arc_days"], errors="coerce")
    _df_obs_summary_all = df
    print(f"Loaded {len(df):,} obs aggregates from obs_summary_all")
    return _df_obs_summary_all


# ---------------------------------------------------------------------------
# Boxscore: object catalog loader
# ---------------------------------------------------------------------------

_df_boxscore = None


def load_boxscore_data():
    """Load object catalog from mpc_orbits with extended classification.

    Returns a DataFrame with ~1.5M rows, one per object, including:
    - Orbital elements (q, e, i, a, h, earth_moid)
    - MPC orbit_type_int (recovered from elements where NULL)
    - Extended classification (ext_class, ext_name, coarse_class)
    - Flags: neo, pha, retrograde
    """
    global _df_boxscore
    if _df_boxscore is not None:
        return _df_boxscore

    from lib.orbit_classes import (
        classify_from_elements, classify_extended_df,
    )

    df, _meta = _load_cached_query(
        BOXSCORE_SQL, "boxscore_cache", "object catalog")
    print(f"Loaded {len(df):,} objects from mpc_orbits")

    # Recover missing orbit_type_int from elements (~35% are NULL)
    missing = df["orbit_type_int"].isna()
    if missing.any():
        df.loc[missing, "orbit_type_int"] = df.loc[missing].apply(
            lambda r: classify_from_elements(r["a"], r["e"], r["i"], r["q"]),
            axis=1,
        )
        recovered = missing.sum() - df["orbit_type_int"].isna().sum()
        print(f"Recovered orbit class for {recovered:,} of "
              f"{missing.sum():,} unclassified objects")

    # Fill missing earth_moid from JPL SBDB (~63% of NEOs lack it in MPC)
    moid_lookup = load_sbdb_moid_lookup(_APP_DIR, force_refresh=_FORCE_REFRESH)
    moid_missing = df["earth_moid"].isna() & df["provid"].isin(moid_lookup)
    if moid_missing.any():
        df.loc[moid_missing, "earth_moid"] = (
            df.loc[moid_missing, "provid"].map(moid_lookup))
        print(f"Filled earth_moid for {moid_missing.sum():,} objects "
              f"from SBDB")

    # Load authoritative PHA list from PHA.txt
    pha_set = load_pha_set(_APP_DIR, force_refresh=_FORCE_REFRESH)

    # Apply extended classification (MB subdivisions, Amor split, etc.)
    df = classify_extended_df(df, pha_set=pha_set)

    # Enrich with obs_sbn-derived aggregates (first_obs / last_obs /
    # arc_days / nobs / disc_by) from the obs_summary_all matview.
    # primary_desig in the matview is COALESCE(permid, provid).
    try:
        osa = load_obs_summary_all()
    except Exception as e:
        print(f"WARN: obs_summary_all load failed ({e}); "
              "first_obs / last_obs / disc_by columns will be blank")
        osa = None
    if osa is not None and len(osa):
        # Build the join key as `permid` if non-empty, else `provid`.
        # `astype(str)` on a column with NaN can yield either "nan" or
        # leave it as float NaN depending on dtype, so normalise via
        # fillna("") first.
        permid_str = df["permid"].fillna("").astype(str).str.strip()
        provid_str = df["provid"].fillna("").astype(str).str.strip()
        permid_str = permid_str.where(permid_str.ne("nan"), "")
        provid_str = provid_str.where(provid_str.ne("nan"), "")
        key = permid_str.where(permid_str.ne(""), provid_str)
        key = key.where(key.ne(""), None)
        df["primary_desig"] = key
        osa_idx = osa.set_index("primary_desig")
        df["first_obs"] = df["primary_desig"].map(osa_idx["first_obs"])
        df["last_obs"] = df["primary_desig"].map(osa_idx["last_obs"])
        df["arc_days_obs"] = df["primary_desig"].map(osa_idx["arc_days"])
        df["nobs_obs"] = df["primary_desig"].map(osa_idx["nobs"])
        df["disc_by"] = df["primary_desig"].map(osa_idx["disc_by"])
        joined = df["first_obs"].notna().sum()
        print(f"Joined obs aggregates for {joined:,} of {len(df):,} "
              "objects (boxscore × obs_summary_all)")

    _df_boxscore = df
    return _df_boxscore


# ---------------------------------------------------------------------------
# Multi-survey comparison helpers
# ---------------------------------------------------------------------------

def build_survey_sets(df_main, df_app, year_range, size_filter,
                      exclude_precovery, window_days=200,
                      group_col="project"):
    """Build per-group sets of NEO designations from apparition data.

    *group_col* controls grouping: ``"project"`` for survey projects,
    ``"station_code"`` for individual stations (with unmapped stations
    still grouped as ``"Other Follow-up"``).

    Returns (dict[group \u2192 set[designation]], set[designation] eligible).
    """
    y0, y1 = year_range
    eligible = df_main[
        (df_main["disc_year"] >= y0) & (df_main["disc_year"] <= y1)]
    if size_filter != "all":
        eligible = eligible[eligible["size_class"] == size_filter]
    desig_set = set(eligible["designation"])

    tkl = df_app[df_app["designation"].isin(desig_set)]

    # Apply apparition window filter
    if exclude_precovery:
        tkl = tkl[tkl["post_disc_days"].between(0, window_days)]
    else:
        # Include if first_obs within window OR first_post_disc within window
        tkl = tkl[
            (tkl["days_from_disc"].between(-window_days, window_days))
            | (tkl["post_disc_days"].between(0, window_days))
        ]

    # Group by station or project
    if group_col == "station_code":
        survey_sets = {}
        for stn, grp in tkl.groupby("station_code"):
            proj = STATION_TO_PROJECT.get(stn)
            if proj is None:
                key = "Other Follow-up"
                survey_sets.setdefault(key, set()).update(
                    grp["designation"])
            else:
                survey_sets[stn] = set(grp["designation"])
        return survey_sets, desig_set

    survey_sets = {}
    for proj, grp in tkl.groupby("project"):
        survey_sets[proj] = set(grp["designation"])
    return survey_sets, desig_set


def build_survey_metric_totals(df_main, df_app, year_range, size_filter,
                               exclude_precovery, window_days=200,
                               group_col="project", metric="tracklets"):
    """Per-survey totals from the APPARITION_SQL pre-aggregated columns
    (n_trk_post_W, n_trk_any_W, n_obs_post_W, n_obs_any_W).

    Mirrors build_survey_sets's filtering — same year range, size
    class, group_col semantics, "Other Follow-up" bucket — but
    returns dict[group → int total] rather than designation sets.
    Use this for the survey-reach bar chart when the user picks
    Tracklets or Observations as the metric.

    Returns {} if the requested column isn't in df_app (cache
    pre-Phase-2A); callers should treat that as "fall back to NEO
    counts derived from build_survey_sets"."""
    y0, y1 = year_range
    eligible = df_main[
        (df_main["disc_year"] >= y0) & (df_main["disc_year"] <= y1)]
    if size_filter != "all":
        eligible = eligible[eligible["size_class"] == size_filter]
    desig_set = set(eligible["designation"])

    tkl = df_app[df_app["designation"].isin(desig_set)]

    mode = "post" if exclude_precovery else "any"
    prefix = "n_trk" if metric == "tracklets" else "n_obs"
    col = f"{prefix}_{mode}_{int(window_days)}"
    if col not in tkl.columns:
        return {}

    if group_col == "station_code":
        totals = {}
        for stn, grp in tkl.groupby("station_code"):
            proj = STATION_TO_PROJECT.get(stn)
            if proj is None:
                totals["Other Follow-up"] = (
                    totals.get("Other Follow-up", 0)
                    + int(grp[col].sum()))
            else:
                totals[stn] = int(grp[col].sum())
        return totals

    return {proj: int(grp[col].sum())
            for proj, grp in tkl.groupby("project")}


# ---------------------------------------------------------------------------
# Follow-up timing helpers
# ---------------------------------------------------------------------------

def build_followup_data(df_main, df_app, year_range, size_filter):
    """Compute per-survey follow-up timing from apparition data.

    For each NEO, identifies when each *different* survey project first
    observed it after discovery.  The discovery survey's own stations are
    excluded so only cross-survey follow-up is counted.

    Returns (DataFrame, int total_neos).
    DataFrame columns: designation, project (follow-up), disc_project,
        disc_year, days_to_followup, fu_rank.
    fu_rank = 1 means this project was the first outside survey to observe.
    """
    y0, y1 = year_range
    eligible = df_main[
        (df_main["disc_year"] >= y0) & (df_main["disc_year"] <= y1)]
    if size_filter != "all":
        eligible = eligible[eligible["size_class"] == size_filter]

    if len(eligible) == 0:
        return pd.DataFrame(), 0

    disc_info = eligible.set_index("designation")[
        ["station_code", "project", "disc_year"]].rename(
        columns={"station_code": "disc_station",
                 "project": "disc_project"})

    app = df_app[
        df_app["designation"].isin(disc_info.index)
        & df_app["first_post_disc"].notna()
    ].copy()

    if len(app) == 0:
        return pd.DataFrame(), len(eligible)

    app = app.join(disc_info, on="designation")

    # Exclude same survey project as the discoverer
    app = app[app["project"] != app["disc_project"]]

    if len(app) == 0:
        return pd.DataFrame(), len(eligible)

    app["days_to_followup"] = (
        (app["first_post_disc"] - app["disc_obstime"])
        .dt.total_seconds() / 86400
    )

    # Aggregate to project level: fastest station per project per NEO
    app = (app.groupby(["designation", "project", "disc_project",
                        "disc_year"])
           ["days_to_followup"].min().reset_index())

    # Rank projects by follow-up speed within each NEO
    app = app.sort_values(["designation", "days_to_followup"])
    app["fu_rank"] = app.groupby("designation").cumcount() + 1

    return app, len(eligible)


def _make_response_curve(fu_data, total_neos, max_days, t, height):
    """CDF: fraction of NEOs with N+ follow-up surveys within X days."""
    fig = go.Figure()

    colors = ["#4363d8", "#f58231", "#3cb44b"]
    labels = ["1st follow-up survey", "2nd survey", "3rd survey"]

    for rank in [1, 2, 3]:
        days = (fu_data[fu_data["fu_rank"] == rank]["days_to_followup"]
                .sort_values().values)
        days = days[days <= max_days]
        if len(days) == 0:
            continue
        y = np.arange(1, len(days) + 1) / total_neos * 100
        fig.add_trace(go.Scatter(
            x=days, y=y, mode="lines",
            name=labels[rank - 1],
            line=dict(color=colors[rank - 1], width=2.5),
            hovertemplate=(
                f"{labels[rank - 1]}<br>"
                "Day %{x:.0f}: %{y:.1f}% of NEOs"
                "<extra></extra>"
            ),
        ))

    fig.update_layout(
        template=t["template"],
        paper_bgcolor=t["paper"], plot_bgcolor=t["plot"],
        height=height,
        title="Follow-up response curve",
        xaxis=dict(title="Days from discovery", range=[0, max_days]),
        yaxis=dict(title="% of NEOs observed", range=[0, 105]),
        legend=dict(yanchor="bottom", y=0.02, xanchor="right", x=0.98),
        margin=dict(l=60, r=20, t=60, b=60),
    )
    return fig


def _make_survey_response_box(fu_data, max_days, t, height):
    """Box plots of follow-up time by survey (horizontal)."""
    if len(fu_data) == 0:
        return _empty_figure("No follow-up data", t, height)

    proj_data = fu_data[fu_data["days_to_followup"] <= max_days]

    stats = (proj_data.groupby("project")["days_to_followup"]
             .agg(["median", "count"]).reset_index())
    stats = stats[stats["count"] >= 10].sort_values("median",
                                                     ascending=False)

    fig = go.Figure()
    for _, row in stats.iterrows():
        proj = row["project"]
        subset = proj_data[proj_data["project"] == proj]
        color = PROJECT_COLORS.get(proj, "#a9a9a9")
        fig.add_trace(go.Box(
            x=subset["days_to_followup"],
            name=proj,
            marker_color=color,
            line_color=color,
            boxmean=True,
            orientation="h",
        ))

    fig.update_layout(
        template=t["template"],
        paper_bgcolor=t["paper"], plot_bgcolor=t["plot"],
        height=height,
        title="Follow-up response time by survey",
        xaxis=dict(title="Days from discovery", range=[0, max_days]),
        showlegend=False,
        margin=dict(l=140, r=20, t=60, b=60),
    )
    return fig


def _make_followup_network(fu_data, t, height):
    """Heatmap: discovery survey -> first follow-up survey."""
    if len(fu_data) == 0:
        return _empty_figure("No follow-up data", t, height)

    first_fu = fu_data[fu_data["fu_rank"] == 1]

    pairs = (first_fu.groupby(["disc_project", "project"])
             .agg(count=("days_to_followup", "size"),
                  median_days=("days_to_followup", "median"))
             .reset_index())

    disc_surveys = (first_fu["disc_project"].value_counts()
                    .head(8).index.tolist())
    fu_surveys = (first_fu["project"].value_counts()
                  .head(8).index.tolist())

    if len(disc_surveys) < 2 or len(fu_surveys) < 2:
        return _empty_figure(
            "Not enough survey pairs for heatmap", t, height)

    n_d, n_f = len(disc_surveys), len(fu_surveys)
    matrix = np.zeros((n_d, n_f))
    text_matrix = [[""] * n_f for _ in range(n_d)]
    hover_matrix = [[""] * n_f for _ in range(n_d)]

    for _, row in pairs.iterrows():
        if (row["disc_project"] in disc_surveys
                and row["project"] in fu_surveys):
            i = disc_surveys.index(row["disc_project"])
            j = fu_surveys.index(row["project"])
            matrix[i][j] = row["count"]
            text_matrix[i][j] = f"{int(row['count']):,}"
            hover_matrix[i][j] = (
                f"{row['disc_project']} \u2192 {row['project']}<br>"
                f"{int(row['count']):,} NEOs<br>"
                f"Median: {row['median_days']:.0f} days"
            )

    fig = go.Figure(go.Heatmap(
        z=matrix, x=fu_surveys, y=disc_surveys,
        text=text_matrix,
        texttemplate="%{text}",
        textfont=dict(size=10),
        colorscale="Blues",
        showscale=True,
        colorbar=dict(title="NEOs"),
        hovertext=hover_matrix,
        hovertemplate="%{hovertext}<extra></extra>",
    ))
    fig.update_layout(
        template=t["template"],
        paper_bgcolor=t["paper"],
        height=height,
        title="First follow-up survey network",
        xaxis=dict(title="First follow-up by", side="bottom"),
        yaxis=dict(title="Discovered by", autorange="reversed"),
        margin=dict(l=140, r=20, t=60, b=80),
    )
    return fig


def _make_followup_trend(fu_data, t, height):
    """Median days to first follow-up by discovery year."""
    if len(fu_data) == 0:
        return _empty_figure("No follow-up data", t, height)

    first_fu = fu_data[fu_data["fu_rank"] == 1]

    by_year = first_fu.groupby("disc_year")["days_to_followup"].agg(
        ["median", "count"]).reset_index()
    q25 = first_fu.groupby("disc_year")["days_to_followup"].quantile(
        0.25).reset_index(name="q25")
    q75 = first_fu.groupby("disc_year")["days_to_followup"].quantile(
        0.75).reset_index(name="q75")
    by_year = by_year.merge(q25, on="disc_year").merge(q75, on="disc_year")
    by_year = by_year[by_year["count"] >= 5]

    if len(by_year) == 0:
        return _empty_figure("Not enough data for trend", t, height)

    fig = go.Figure()

    # IQR band
    fig.add_trace(go.Scatter(
        x=list(by_year["disc_year"]) + list(by_year["disc_year"])[::-1],
        y=list(by_year["q75"]) + list(by_year["q25"])[::-1],
        fill="toself",
        fillcolor="rgba(67, 99, 216, 0.15)",
        line=dict(width=0),
        name="25th\u201375th percentile",
        hoverinfo="skip",
    ))

    # Median line
    fig.add_trace(go.Scatter(
        x=by_year["disc_year"], y=by_year["median"],
        mode="lines+markers",
        name="Median days",
        line=dict(color="#4363d8", width=2.5),
        marker=dict(size=6),
        customdata=np.stack([
            by_year["q25"].values, by_year["q75"].values,
            by_year["count"].values,
        ], axis=-1),
        hovertemplate=(
            "Year %{x}<br>"
            "Median: %{y:.1f} days<br>"
            "IQR: %{customdata[0]:.0f}\u2013%{customdata[1]:.0f} days<br>"
            "N=%{customdata[2]:,.0f} NEOs"
            "<extra></extra>"
        ),
    ))

    fig.update_layout(
        template=t["template"],
        paper_bgcolor=t["paper"], plot_bgcolor=t["plot"],
        height=height,
        title="Median days to first follow-up by year",
        xaxis=dict(title="Discovery year", dtick=5),
        yaxis=dict(title="Days to first follow-up"),
        legend=dict(yanchor="top", y=0.98, xanchor="right", x=0.98),
        margin=dict(l=60, r=20, t=60, b=60),
    )
    return fig


def _hex_to_rgba(hex_color, alpha=0.25):
    """Convert hex color to rgba string."""
    h = hex_color.lstrip("#")
    r, g, b = int(h[0:2], 16), int(h[2:4], 16), int(h[4:6], 16)
    return f"rgba({r},{g},{b},{alpha})"


def _empty_figure(message, t, height):
    """Return a blank figure with a centered message."""
    fig = go.Figure()
    fig.update_layout(
        template=t["template"],
        paper_bgcolor=t["paper"], plot_bgcolor=t["paper"],
        height=height,
        xaxis=dict(visible=False),
        yaxis=dict(visible=False),
        annotations=[dict(
            text=message, x=0.5, y=0.5,
            xref="paper", yref="paper",
            showarrow=False,
            font=dict(size=16, color=t["subtext"]),
        )],
    )
    return fig


def _venn_label(count, eligible_total, label_mode):
    """Format a Venn region label based on the selected mode."""
    if label_mode == "pct":
        pct = count / eligible_total * 100 if eligible_total else 0
        return f"<b>{pct:.1f}%</b>"
    elif label_mode == "both":
        pct = count / eligible_total * 100 if eligible_total else 0
        return f"<b>{count:,}</b><br>({pct:.1f}%)"
    else:  # "counts"
        return f"<b>{count:,}</b>"


def _circle_trace(cx, cy, r, color, name):
    """Return a go.Scatter trace drawing a filled circle."""
    theta = np.linspace(0, 2 * np.pi, 80)
    return go.Scatter(
        x=cx + r * np.cos(theta),
        y=cy + r * np.sin(theta),
        mode="lines",
        fill="toself",
        fillcolor=_hex_to_rgba(color, 0.25),
        line=dict(color=color, width=2.5),
        name=name,
        showlegend=False,
        hoverinfo="skip",
    )


def _make_venn1(s, name, color, t, height, label_mode="counts",
                eligible_total=0, yr_tag=""):
    """Create a single-set diagram showing one circle with its count."""
    fig = go.Figure()
    cx, cy, r = 5.0, 3.5, 2.5
    fig.add_trace(_circle_trace(cx, cy, r, color, name))
    fig.add_annotation(
        x=cx, y=cy,
        text=_venn_label(len(s), eligible_total, label_mode),
        showarrow=False, font=dict(size=24, color=t["text"]))
    fig.add_annotation(
        x=cx, y=cy + r + 0.5,
        text=f"<b>{name}</b>",
        showarrow=False, font=dict(size=14, color=color))
    fig.update_layout(
        template=t["template"],
        paper_bgcolor=t["paper"], plot_bgcolor=t["paper"],
        height=height,
        title=f"NEOs detected during discovery apparition {yr_tag}",
        xaxis=dict(range=[0, 10], showgrid=False, zeroline=False,
                   showticklabels=False, visible=False),
        yaxis=dict(range=[-0.5, 7.5], showgrid=False, zeroline=False,
                   showticklabels=False, visible=False,
                   scaleanchor="x"),
        margin=dict(l=20, r=20, t=60, b=40),
    )
    return fig


def _make_venn2(sets, names, colors, t, height, label_mode="counts",
                eligible_total=0, yr_tag=""):
    """Create a 2-set Venn diagram using filled scatter circles."""
    A, B = sets
    a_only = len(A - B)
    b_only = len(B - A)
    both = len(A & B)

    fig = go.Figure()

    r = 2.3
    cx = [3.3, 6.7]
    cy = [3.5, 3.5]

    for i in range(2):
        fig.add_trace(_circle_trace(
            cx[i], cy[i], r, colors[i], names[i]))

    # Region labels — positions are geometric centroids of each region
    fsz = 18 if label_mode == "both" else 20
    fig.add_annotation(x=3.0, y=3.5,
                       text=_venn_label(a_only, eligible_total, label_mode),
                       showarrow=False,
                       font=dict(size=fsz, color=t["text"]))
    fig.add_annotation(x=5.0, y=3.5,
                       text=_venn_label(both, eligible_total, label_mode),
                       showarrow=False,
                       font=dict(size=fsz, color=t["text"]))
    fig.add_annotation(x=7.0, y=3.5,
                       text=_venn_label(b_only, eligible_total, label_mode),
                       showarrow=False,
                       font=dict(size=fsz, color=t["text"]))

    # Set labels above circles
    for i in range(2):
        fig.add_annotation(
            x=cx[i], y=cy[i] + r + 0.5,
            text=f"<b>{names[i]}</b><br>({len(sets[i]):,} total)",
            showarrow=False,
            font=dict(size=13, color=colors[i]))

    fig.add_annotation(
        x=5.0, y=0.3,
        text="Circle sizes not proportional \u2014 see counts",
        showarrow=False,
        font=dict(size=10, color=t["subtext"]))

    fig.update_layout(
        template=t["template"],
        paper_bgcolor=t["paper"], plot_bgcolor=t["paper"],
        height=height,
        title=f"NEOs co-detected during discovery apparition {yr_tag}",
        xaxis=dict(range=[-0.5, 10.5], showgrid=False,
                   zeroline=False, showticklabels=False,
                   visible=False),
        yaxis=dict(range=[-0.5, 7.5], showgrid=False,
                   zeroline=False, showticklabels=False,
                   visible=False, scaleanchor="x"),
        margin=dict(l=20, r=20, t=60, b=40),
    )
    return fig


def _make_venn3(sets, names, colors, t, height, label_mode="counts",
                eligible_total=0, yr_tag=""):
    """Create a 3-set Venn diagram using filled scatter circles."""
    A, B, C = sets
    abc = A & B & C
    ab_only = (A & B) - C
    ac_only = (A & C) - B
    bc_only = (B & C) - A
    a_only = A - B - C
    b_only = B - A - C
    c_only = C - A - B

    fig = go.Figure()

    r = 2.2
    cx = [3.5, 6.5, 5.0]
    cy = [4.8, 4.8, 2.2]

    for i in range(3):
        fig.add_trace(_circle_trace(
            cx[i], cy[i], r, colors[i], names[i]))

    # Region annotations — positions are geometric centroids of each region
    regions = [
        (2.9, 5.1, a_only),
        (7.1, 5.1, b_only),
        (5.0, 1.5, c_only),
        (5.0, 5.2, ab_only),
        (3.9, 3.3, ac_only),
        (6.1, 3.3, bc_only),
        (5.0, 3.9, abc),
    ]
    fsz = 14 if label_mode == "both" else 16
    for x, y, val in regions:
        fig.add_annotation(
            x=x, y=y,
            text=_venn_label(len(val), eligible_total, label_mode),
            showarrow=False, font=dict(size=fsz, color=t["text"]))

    # Set labels
    label_pos = [(3.5, 7.5), (6.5, 7.5), (5.0, -0.5)]
    for i in range(3):
        fig.add_annotation(
            x=label_pos[i][0], y=label_pos[i][1],
            text=f"<b>{names[i]}</b><br>({len(sets[i]):,} total)",
            showarrow=False,
            font=dict(size=12, color=colors[i]))

    fig.add_annotation(
        x=5.0, y=-1.0,
        text="Circle sizes not proportional \u2014 see counts",
        showarrow=False,
        font=dict(size=10, color=t["subtext"]))

    fig.update_layout(
        template=t["template"],
        paper_bgcolor=t["paper"], plot_bgcolor=t["paper"],
        height=height,
        title=f"NEOs co-detected during discovery apparition {yr_tag}",
        xaxis=dict(range=[-0.5, 10.5], showgrid=False,
                   zeroline=False, showticklabels=False,
                   visible=False),
        yaxis=dict(range=[-1.5, 8.5], showgrid=False,
                   zeroline=False, showticklabels=False,
                   visible=False, scaleanchor="x"),
        margin=dict(l=20, r=20, t=60, b=40),
    )
    return fig


_BOTTOM_SURVEYS = {"Other Follow-up", "Other Surveys", "Historical",
                    "Catalina Follow-up"}
# Fixed bottom order: grouped categories at bottom
_BOTTOM_ORDER = ["Other Follow-up", "Other Surveys", "Historical",
                 "Catalina Follow-up"]


def _make_survey_reach(survey_sets, t, height, yr_tag="",
                       color_map=None, totals=None, metric="neos"):
    """Horizontal bar chart of per-survey reach.
    metric="neos"         → bar = |survey_sets[name]|
    metric="tracklets"    → bar = totals[name] (sum of pre-agg col)
    metric="observations" → bar = totals[name]"""
    if color_map is None:
        color_map = PROJECT_COLORS

    def _value(name, desigs):
        if metric == "neos" or totals is None:
            return len(desigs)
        return int(totals.get(name, 0))

    metric_label = {"neos": "NEOs", "tracklets": "tracklets",
                    "observations": "observations"}.get(metric, "NEOs")
    metric_label_cap = (metric_label[:1].upper()
                        + metric_label[1:])

    # Pin follow-up/other to bottom (works in both project & station mode)
    _bottom_keys = _BOTTOM_SURVEYS | {
        stn for stn, proj in STATION_TO_PROJECT.items()
        if proj in _BOTTOM_SURVEYS}
    bottom = [(k, v) for k, v in survey_sets.items()
              if k in _bottom_keys]
    _bo = {p: i for i, p in enumerate(_BOTTOM_ORDER)}
    bottom.sort(key=lambda x: _bo.get(x[0], 999))
    rest = [(k, v) for k, v in survey_sets.items()
            if k not in _bottom_keys]
    rest.sort(key=lambda x: _value(x[0], x[1]))
    items = bottom + rest
    names = [k for k, v in items]
    counts = [_value(k, v) for k, v in items]
    bar_colors = [color_map.get(n, "#a9a9a9") for n in names]

    # Build station list for hover tooltip
    hover_texts = []
    for name, desigs in items:
        v = _value(name, desigs)
        stns = sorted(PROJECT_STATIONS.get(name, []))
        if stns and len(stns) > 15:
            hover_texts.append(
                f"{name}: {v:,} {metric_label}"
                f" ({len(stns)} stations)")
        elif stns:
            stn_str = ", ".join(stns)
            hover_texts.append(
                f"{name}: {v:,} {metric_label}"
                f"<br>Stations: {stn_str}")
        elif name in STATION_TO_PROJECT:
            # Individual station mode
            stn_name = STATION_NAMES.get(name, name)
            proj = STATION_TO_PROJECT[name]
            hover_texts.append(
                f"{name} ({stn_name}): {v:,} {metric_label}"
                f"<br>Project: {proj}")
        else:
            hover_texts.append(f"{name}: {v:,} {metric_label}")

    fig = go.Figure(go.Bar(
        y=names, x=counts, orientation="h",
        marker_color=bar_colors,
        hovertext=hover_texts,
        hovertemplate="%{hovertext}<extra></extra>",
        text=[f"{c:,}" for c in counts],
        textposition="outside",
    ))
    # Pad x-axis to prevent text clipping on the longest bar
    max_count = max(counts) if counts else 0
    fig.update_layout(
        template=t["template"],
        paper_bgcolor=t["paper"], plot_bgcolor=t["plot"],
        title=(f"Discovery apparition: {metric_label_cap} "
               f"per survey {yr_tag}"),
        xaxis_title=("Unique NEOs" if metric == "neos"
                     else metric_label_cap),
        xaxis_range=[0, max_count * 1.15],
        height=height,
        margin=dict(l=120, r=60),
    )
    return fig


def _make_pairwise_heatmap(survey_sets, t, height, yr_tag=""):
    """Asymmetric co-detection percentage matrix."""
    names = sorted(survey_sets.keys(),
                   key=lambda n: -len(survey_sets[n]))
    # Keep only surveys with meaningful detection counts
    names = [n for n in names if len(survey_sets[n]) >= 10]
    if len(names) < 2:
        return _empty_figure(
            "Not enough surveys for heatmap", t, height)

    n = len(names)
    matrix = np.zeros((n, n))
    text_matrix = [[""] * n for _ in range(n)]

    for i, ni in enumerate(names):
        si = survey_sets[ni]
        for j, nj in enumerate(names):
            sj = survey_sets[nj]
            overlap = len(si & sj)
            pct = overlap / len(si) * 100 if len(si) > 0 else 0
            matrix[i][j] = pct
            if i == j:
                text_matrix[i][j] = f"{len(si):,}"
            else:
                text_matrix[i][j] = f"{pct:.0f}%"

    fig = go.Figure(go.Heatmap(
        z=matrix, x=names, y=names,
        text=text_matrix,
        texttemplate="%{text}",
        textfont=dict(size=11),
        colorscale="Blues",
        zmin=0, zmax=100,
        showscale=False,
        hovertemplate=(
            "%{y} \u2192 %{x}: %{text}<extra></extra>"),
    ))
    fig.update_layout(
        template=t["template"],
        paper_bgcolor=t["paper"],
        title=f"Pairwise co-detection (% of row survey's NEOs) {yr_tag}",
        height=height,
        xaxis=dict(title="Also detected by", side="bottom"),
        yaxis=dict(title="Survey", autorange="reversed"),
        margin=dict(l=120, r=20, t=60, b=80),
    )
    return fig


def _make_comparison_summary(survey_sets, all_desigs, t, height,
                             yr_tag=""):
    """Summary statistics table for multi-survey comparison."""
    # Exclude follow-up/other from survey-level stats
    # (works for both project and station mode)
    _exclude = _BOTTOM_SURVEYS | {
        stn for stn, proj in STATION_TO_PROJECT.items()
        if proj in _BOTTOM_SURVEYS}
    survey_sets_filt = {k: v for k, v in survey_sets.items()
                        if k not in _exclude}
    desig_survey_count = {}
    for desig in all_desigs:
        desig_survey_count[desig] = sum(
            1 for s in survey_sets_filt.values() if desig in s)

    total = len(all_desigs)
    detected_any = sum(
        1 for n in desig_survey_count.values() if n > 0)
    by_1 = sum(1 for n in desig_survey_count.values() if n == 1)
    by_2 = sum(1 for n in desig_survey_count.values() if n == 2)
    by_3plus = sum(1 for n in desig_survey_count.values() if n >= 3)
    survey_counts = [n for n in desig_survey_count.values() if n > 0]
    mean_s = np.mean(survey_counts) if survey_counts else 0
    median_s = np.median(survey_counts) if survey_counts else 0

    def pct(n):
        return f" ({n / total * 100:.1f}%)" if total > 0 else ""

    labels = [
        "Total NEOs in selection",
        "Detected by any survey (apparition)",
        "Single survey only",
        "Exactly 2 surveys",
        "3 or more surveys",
        "Mean surveys per NEO",
        "Median surveys per NEO",
    ]
    values = [
        f"{total:,}",
        f"{detected_any:,}{pct(detected_any)}",
        f"{by_1:,}{pct(by_1)}",
        f"{by_2:,}{pct(by_2)}",
        f"{by_3plus:,}{pct(by_3plus)}",
        f"{mean_s:.2f}",
        f"{median_s:.1f}",
    ]

    fig = go.Figure(go.Table(
        header=dict(
            values=["Statistic", "Value"],
            fill_color=t["table_header"],
            font=dict(color=t["text"], size=13),
            align="left",
        ),
        cells=dict(
            values=[labels, values],
            fill_color=t["table_cell"],
            font=dict(color=t["table_font"], size=12),
            align="left",
        ),
    ))
    fig.update_layout(
        template=t["template"],
        paper_bgcolor=t["paper"],
        title=f"Discovery apparition: Detection Summary (surveys only) {yr_tag}",
        height=height,
        margin=dict(l=10, r=10, t=60, b=10),
    )
    return fig


def _make_annual_overlap(df_main, df_app, survey_select, year_range,
                         size_filter, exclude_precovery, label_mode,
                         t, height, window_days=200,
                         group_col="project", color_map=None,
                         visible_surveys=None):
    """Line chart of total NEOs detected per survey per discovery year.

    Each survey gets its own trace.  Surveys in *visible_surveys* are
    shown; others are hidden but toggleable via the Plotly legend.
    Y-axis shows counts or percentages depending on *label_mode*.
    """
    if color_map is None:
        color_map = PROJECT_COLORS
    y0, y1 = year_range
    surveys = survey_select or []
    if not surveys:
        return _empty_figure(
            "Select surveys for annual chart", t, height)

    # --- per-year survey sets -------------------------------------------
    eligible_main = df_main[
        (df_main["disc_year"] >= y0) & (df_main["disc_year"] <= y1)]
    if size_filter != "all":
        eligible_main = eligible_main[
            eligible_main["size_class"] == size_filter]

    years = sorted(eligible_main["disc_year"].unique())
    if not years:
        return _empty_figure("No data in selected range", t, height)

    show_pct = label_mode == "pct"

    # Pre-filter apparition data once with window
    app_filt = df_app[df_app["designation"].isin(
        set(eligible_main["designation"]))]
    if exclude_precovery:
        app_filt = app_filt[app_filt["post_disc_days"].between(
            0, window_days)]
    else:
        app_filt = app_filt[
            (app_filt["days_from_disc"].between(
                -window_days, window_days))
            | (app_filt["post_disc_days"].between(0, window_days))
        ]

    # Determine grouping column
    if group_col == "station_code":
        app_filt = app_filt.copy()
        app_filt["_grp"] = app_filt["station_code"].where(
            app_filt["station_code"].isin(STATION_TO_PROJECT),
            "Other Follow-up")
    else:
        app_filt = app_filt.copy()
        app_filt["_grp"] = app_filt["project"]

    # Build per-survey, per-year counts
    series = {sv: [] for sv in surveys}
    for yr in years:
        desigs_yr = set(eligible_main.loc[
            eligible_main["disc_year"] == yr, "designation"])
        elig = len(desigs_yr)
        app_yr = app_filt[app_filt["designation"].isin(desigs_yr)]
        for sv in surveys:
            n = app_yr.loc[
                app_yr["_grp"] == sv, "designation"].nunique()
            series[sv].append(
                n / elig * 100 if (show_pct and elig) else n)

    # --- build figure ---------------------------------------------------
    fig = go.Figure()
    if visible_surveys is None:
        visible_surveys = set(surveys)
    for sv in surveys:
        color = color_map.get(sv, "#a9a9a9")
        vis = True if sv in visible_surveys else "legendonly"
        # Show station name in legend for station-level charts
        if group_col == "station_code" and sv in STATION_NAMES:
            label = f"{sv} ({STATION_NAMES[sv]})"
        else:
            label = sv
        fig.add_trace(go.Scatter(
            x=years, y=series[sv],
            mode="lines+markers",
            name=label,
            visible=vis,
            line=dict(width=2.5, color=color),
            marker=dict(size=5, color=color),
            hovertemplate=(
                f"<b>{sv}</b><br>"
                + "Year %{x}<br>"
                + ("%{y:.1f}% of eligible<extra></extra>"
                   if show_pct else
                   "%{y:,} NEOs<extra></extra>")),
        ))

    yaxis_title = ("% of eligible NEOs" if show_pct
                   else "NEOs detected (apparition)")
    fig.update_layout(
        template=t["template"],
        paper_bgcolor=t["paper"], plot_bgcolor=t["plot"],
        title="Annual detections during discovery apparition",
        xaxis_title="Discovery year",
        yaxis_title=yaxis_title,
        height=height,
        legend=dict(
            orientation="h", yanchor="bottom", y=1.02,
            xanchor="left", x=0, font=dict(size=11)),
        margin=dict(l=60, r=20, t=80, b=50),
        hovermode="x unified",
    )
    return fig


# ---------------------------------------------------------------------------
# Discovery circumstances helpers
# ---------------------------------------------------------------------------

def _make_sky_map(dff, color_by, group_by, t, height):
    """RA/Dec scatter of discovery positions with ecliptic/galactic planes.

    Uses centered RA: 180° (E) on left, 0° center, -180° (W) on right.
    """
    fig = go.Figure()

    # Ecliptic plane
    fig.add_trace(go.Scatter(
        x=ECL_RA, y=ECL_DEC, mode="lines",
        line=dict(color="gold", width=1.5, dash="dash"),
        name="Ecliptic", hoverinfo="skip",
    ))
    # Galactic plane
    fig.add_trace(go.Scatter(
        x=GAL_RA, y=GAL_DEC, mode="lines",
        line=dict(color="gray", width=1.5, dash="dash"),
        name="Galactic plane", hoverinfo="skip",
    ))

    valid = dff[dff["avg_ra_deg"].notna() & dff["avg_dec_deg"].notna()].copy()
    if len(valid) == 0:
        fig.update_layout(
            template=t["template"],
            paper_bgcolor=t["paper"], plot_bgcolor=t["plot"],
            height=height,
            title="Discovery sky positions (no data)",
        )
        return fig

    # Convert RA to centered coordinates for plotting
    valid["ra_c"] = np.where(
        valid["avg_ra_deg"] > 180,
        valid["avg_ra_deg"] - 360,
        valid["avg_ra_deg"])

    if color_by == "year":
        fig.add_trace(go.Scattergl(
            x=valid["ra_c"], y=valid["avg_dec_deg"],
            mode="markers",
            marker=dict(size=3, opacity=0.3,
                        color=valid["disc_year"],
                        colorscale="Viridis", showscale=True,
                        colorbar=dict(title="Year")),
            name="NEOs",
            hovertemplate=(
                "RA %{customdata:.1f}\u00b0  Dec %{y:.1f}\u00b0<br>"
                "%{text}<extra></extra>"
            ),
            customdata=valid["avg_ra_deg"],
            text=valid["designation"],
        ))
    elif color_by == "size":
        for i, (label, _, _) in enumerate(H_BINS):
            subset = valid[valid["size_class"] == label]
            if len(subset) == 0:
                continue
            fig.add_trace(go.Scattergl(
                x=subset["ra_c"], y=subset["avg_dec_deg"],
                mode="markers",
                marker=dict(size=3, opacity=0.3,
                            color=SIZE_COLORS[i]),
                name=label,
                hovertemplate=(
                    "RA %{customdata:.1f}\u00b0  Dec %{y:.1f}\u00b0<br>"
                    "%{text}<extra></extra>"
                ),
                customdata=subset["avg_ra_deg"],
                text=subset["designation"],
            ))
    else:
        # Color by survey project
        col = "project" if group_by != "station" else "station_name"
        if col == "project":
            groups = [p for p in PROJECT_ORDER
                      if p in valid[col].unique()]
            cmap = PROJECT_COLORS
        else:
            groups = valid[col].value_counts().head(10).index.tolist()
            cmap = {}
        for gname in groups:
            subset = valid[valid[col] == gname]
            if len(subset) == 0:
                continue
            fig.add_trace(go.Scattergl(
                x=subset["ra_c"], y=subset["avg_dec_deg"],
                mode="markers",
                marker=dict(size=3, opacity=0.3,
                            color=cmap.get(gname)),
                name=gname,
                hovertemplate=(
                    "RA %{customdata:.1f}\u00b0  Dec %{y:.1f}\u00b0<br>"
                    "%{text}<extra></extra>"
                ),
                customdata=subset["avg_ra_deg"],
                text=subset["designation"],
            ))

    fig.update_layout(
        template=t["template"],
        paper_bgcolor=t["paper"], plot_bgcolor=t["plot"],
        height=height,
        title="Discovery sky positions",
        xaxis=dict(
            title="Right Ascension (\u00b0)",
            range=[180, -180], dtick=30,
        ),
        yaxis=dict(title="Dec (\u00b0)", range=[-90, 90], dtick=30),
        legend=dict(orientation="h", yanchor="bottom", y=1.02,
                    xanchor="right", x=1),
        margin=dict(l=60, r=20, t=60, b=60),
    )
    return fig


def _make_mag_distribution(dff, color_by, group_by, t, height):
    """Histogram of apparent V magnitude at discovery."""
    valid = dff[dff["median_v_mag"].notna()]
    if len(valid) == 0:
        return _empty_figure("No magnitude data", t, height)

    fig = go.Figure()

    if color_by == "size":
        for i, (label, _, _) in enumerate(H_BINS):
            subset = valid[valid["size_class"] == label]
            if len(subset) == 0:
                continue
            fig.add_trace(go.Histogram(
                x=subset["median_v_mag"], name=label,
                marker_color=SIZE_COLORS[i],
                xbins=dict(start=10, end=28, size=0.5),
                hovertemplate="V=%{x:.1f}: %{y}<extra></extra>",
            ))
    elif color_by == "survey":
        col = "project" if group_by != "station" else "station_name"
        if col == "project":
            groups = [p for p in PROJECT_ORDER
                      if p in valid[col].unique()]
            cmap = PROJECT_COLORS
        else:
            groups = valid[col].value_counts().head(10).index.tolist()
            cmap = {}
        for gname in groups:
            subset = valid[valid[col] == gname]
            if len(subset) == 0:
                continue
            fig.add_trace(go.Histogram(
                x=subset["median_v_mag"], name=gname,
                marker_color=cmap.get(gname),
                xbins=dict(start=10, end=28, size=0.5),
                hovertemplate="V=%{x:.1f}: %{y}<extra></extra>",
            ))
    else:
        fig.add_trace(go.Histogram(
            x=valid["median_v_mag"], name="NEOs",
            marker_color="#607D8B",
            xbins=dict(start=10, end=28, size=0.5),
            hovertemplate="V=%{x:.1f}: %{y}<extra></extra>",
        ))

    fig.update_layout(
        barmode="stack",
        template=t["template"],
        paper_bgcolor=t["paper"], plot_bgcolor=t["plot"],
        height=height,
        title="Apparent V magnitude at discovery",
        xaxis=dict(title="Apparent V magnitude"),
        yaxis=dict(title="Count"),
        legend=dict(orientation="h", yanchor="bottom", y=1.02,
                    xanchor="right", x=1),
        margin=dict(l=60, r=20, t=60, b=60),
    )
    return fig


def _make_rate_plot(dff, color_by, group_by, t, height):
    """Scatter of rate of motion vs absolute magnitude H."""
    valid = dff[dff["rate_deg_per_day"].notna()
                & dff["h"].notna()
                & (dff["h"] <= 35)]
    n_excluded = len(dff) - len(
        dff[dff["rate_deg_per_day"].notna()])
    # X-axis range: floor to nearest 5 on low end
    h_min = int(valid["h"].min() // 5) * 5 if len(valid) else 0
    h_max = 35

    if len(valid) == 0:
        return _empty_figure("No rate data", t, height)

    fig = go.Figure()

    if color_by == "year":
        fig.add_trace(go.Scattergl(
            x=valid["h"], y=valid["rate_deg_per_day"],
            mode="markers",
            marker=dict(size=3, opacity=0.3,
                        color=valid["disc_year"],
                        colorscale="Viridis", showscale=True,
                        colorbar=dict(title="Year")),
            name="NEOs",
            hovertemplate=(
                "H=%{x:.1f}  Rate=%{y:.2f} \u00b0/day<br>"
                "%{text}<extra></extra>"
            ),
            text=valid["designation"],
        ))
    elif color_by == "size":
        for i, (label, _, _) in enumerate(H_BINS):
            subset = valid[valid["size_class"] == label]
            if len(subset) == 0:
                continue
            fig.add_trace(go.Scattergl(
                x=subset["h"], y=subset["rate_deg_per_day"],
                mode="markers",
                marker=dict(size=3, opacity=0.3,
                            color=SIZE_COLORS[i]),
                name=label,
                hovertemplate=(
                    "H=%{x:.1f}  Rate=%{y:.2f} \u00b0/day<br>"
                    "%{text}<extra></extra>"
                ),
                text=subset["designation"],
            ))
    else:
        col = "project" if group_by != "station" else "station_name"
        if col == "project":
            groups = [p for p in PROJECT_ORDER
                      if p in valid[col].unique()]
            cmap = PROJECT_COLORS
        else:
            groups = valid[col].value_counts().head(10).index.tolist()
            cmap = {}
        for gname in groups:
            subset = valid[valid[col] == gname]
            if len(subset) == 0:
                continue
            fig.add_trace(go.Scattergl(
                x=subset["h"], y=subset["rate_deg_per_day"],
                mode="markers",
                marker=dict(size=3, opacity=0.3,
                            color=cmap.get(gname)),
                name=gname,
                hovertemplate=(
                    "H=%{x:.1f}  Rate=%{y:.2f} \u00b0/day<br>"
                    "%{text}<extra></extra>"
                ),
                text=subset["designation"],
            ))

    fig.update_layout(
        template=t["template"],
        paper_bgcolor=t["paper"], plot_bgcolor=t["plot"],
        height=height,
        title="Rate of motion vs. absolute magnitude",
        xaxis=dict(title="Absolute magnitude H",
                   range=[h_min, h_max]),
        yaxis=dict(title="Rate (\u00b0/day)", type="log"),
        legend=dict(orientation="h", yanchor="bottom", y=1.02,
                    xanchor="right", x=1),
        margin=dict(l=60, r=20, t=60, b=60),
    )
    if n_excluded > 0:
        fig.add_annotation(
            text=f"{n_excluded:,} single-obs tracklets excluded",
            xref="paper", yref="paper", x=0.98, y=0.02,
            showarrow=False,
            font=dict(size=10, color=t["subtext"]),
            xanchor="right",
        )
    return fig


# ---------------------------------------------------------------------------
# Sky-plane motion: units, profile axes, and the two figure builders
# ---------------------------------------------------------------------------
# rate_deg_per_day comes out of LOAD_SQL as a haversine first->last endpoint
# separation over the tracklet span (see discovery_tracklet_stats).  Every
# display unit below is a pure scale factor off that.
_RATE_UNITS = {
    "deg_day":  ("°/day",    1.0),
    "deg_hr":   ("°/hour",   1.0 / 24.0),
    "as_min":   ("″/min",    3600.0 / 1440.0),
    "as_hr":    ("″/hour",   3600.0 / 24.0),
}
_RATE_UNIT_DEFAULT = "deg_day"

# Profile x-axes.  Only quantities that actually vary with motion are
# offered -- e and i were measured at |rho| < 0.12 and are omitted as
# flat.  (col, label, bin edges)
_PROFILE_X = {
    "h": ("Absolute magnitude H", np.arange(13.0, 33.1, 1.0)),
    "median_v_mag": ("Apparent V at discovery", np.arange(14.0, 24.1, 0.5)),
    "solar_elong": ("Solar elongation (°, unsigned)",
                    np.arange(0.0, 180.1, 10.0)),
    "disc_year": ("Discovery year", None),          # built from the data
    "q": ("Perihelion q (AU)", np.arange(0.0, 1.31, 0.05)),
    "avg_dec_deg": ("Declination (°)", np.arange(-90.0, 90.1, 10.0)),
}
_PROFILE_MIN_N = 25      # drop bins thinner than this -- noisy medians


def _circ_site_options():
    """Discovery-site dropdown options, busiest site first.

    Built from the discovery table itself, so only codes that have
    actually made a discovery are offered.
    """
    if df is None or "station_code" not in df.columns:
        return []
    counts = df["station_code"].value_counts()
    opts = []
    for code, n in counts.items():
        if not code:
            continue
        name = STATION_NAMES.get(code)
        label = f"{code} \u2014 {name}" if name else str(code)
        opts.append({"label": f"{label}  ({n:,})", "value": code})
    return opts


def _rate_series(dff, units):
    """rate_deg_per_day rescaled to the requested display unit."""
    label, factor = _RATE_UNITS.get(units, _RATE_UNITS[_RATE_UNIT_DEFAULT])
    return dff["rate_deg_per_day"] * factor, label


def _make_rate_hist(dff, units, t, height):
    """Log-binned histogram of sky-plane motion at discovery.

    Log bins are not cosmetic: the sample spans roughly five decades, so
    linear bins put >99% of it in the first bucket.
    """
    r, unit_label = _rate_series(dff, units)
    r = r[r.notna() & (r > 0)]
    n_excluded = len(dff) - len(r)

    if len(r) < 2:
        return _empty_figure("No rate data", t, height)

    lr = np.log10(r.values)
    edges = np.linspace(lr.min(), lr.max(), 61)
    counts, _ = np.histogram(lr, bins=edges)
    centers = 0.5 * (edges[:-1] + edges[1:])

    q1, med, q3 = np.percentile(r.values, [25, 50, 75])

    fig = go.Figure(go.Bar(
        x=centers, y=counts,
        width=(edges[1] - edges[0]) * 0.92,
        marker_color="#4E79A7",
        customdata=np.column_stack([10 ** edges[:-1], 10 ** edges[1:]]),
        hovertemplate=("%{customdata[0]:.3g}–%{customdata[1]:.3g} "
                       + unit_label
                       + "<br>%{y:,} tracklets<extra></extra>"),
    ))

    ymax = counts.max() if len(counts) else 1
    for val, lab, dash, frac in ((q1, f"Q1 {q1:.2f}", "dot", 0.80),
                                 (med, f"median {med:.2f}", "solid", 0.94),
                                 (q3, f"Q3 {q3:.2f}", "dot", 0.87)):
        x = float(np.log10(val))
        fig.add_shape(type="line", x0=x, x1=x, y0=0, y1=ymax * frac,
                      line=dict(color="#C1440E", dash=dash,
                                width=1.8 if dash == "solid" else 1.2))
        fig.add_annotation(x=x, y=ymax * frac, text=lab, showarrow=False,
                           yanchor="bottom", xanchor="center",
                           font=dict(size=10, color="#C1440E"))

    decades = np.arange(np.floor(lr.min()), np.ceil(lr.max()) + 1)
    fig.update_layout(
        template=t["template"],
        paper_bgcolor=t["paper"], plot_bgcolor=t["plot"],
        height=height,
        title=f"Sky-plane motion at discovery ({unit_label})",
        xaxis=dict(title=f"Motion ({unit_label})",
                   tickmode="array", tickvals=decades,
                   ticktext=[("%g" % (10.0 ** d)) for d in decades],
                   range=[edges[0] - 0.05, edges[-1] + 0.05]),
        yaxis=dict(title="Discovery tracklets"),
        bargap=0, showlegend=False,
        margin=dict(l=60, r=20, t=60, b=60),
    )
    if n_excluded > 0:
        fig.add_annotation(
            text=f"{n_excluded:,} without a rate excluded",
            xref="paper", yref="paper", x=0.98, y=0.02,
            showarrow=False, xanchor="right",
            font=dict(size=10, color=t["subtext"]))
    return fig


def _make_rate_profile(dff, xkey, ymetric, units, t, height):
    """Binned profile of motion (or discovery count) against xkey.

    Median + interquartile ribbon rather than a 40k-point scatter: the
    relationships here are non-monotonic (motion vs. solar elongation
    rises to ~140 deg then falls back toward opposition), and a rank
    correlation reports that as flat.
    """
    label, edges = _PROFILE_X.get(xkey, _PROFILE_X["h"])
    work = dff.copy()

    if xkey == "solar_elong":
        if "solar_elong_deg" not in work.columns:
            return _empty_figure("No elongation data", t, height)
        work["solar_elong"] = work["solar_elong_deg"].abs()

    if xkey not in work.columns:
        return _empty_figure(f"No {label} data", t, height)

    if edges is None:                       # disc_year: one bin per year
        yrs = work["disc_year"].dropna()
        if yrs.empty:
            return _empty_figure("No data", t, height)
        edges = np.arange(int(yrs.min()), int(yrs.max()) + 2) - 0.5

    r, unit_label = _rate_series(work, units)
    work["_rate"] = r
    work = work[work[xkey].notna()]
    if ymetric == "rate":
        work = work[work["_rate"].notna()]
    if work.empty:
        return _empty_figure("No data in range", t, height)

    work["_bin"] = pd.cut(work[xkey], edges, include_lowest=True)
    grp = work.groupby("_bin", observed=True)

    if ymetric == "count":
        agg = grp.size().rename("n").reset_index()
        agg = agg[agg["n"] > 0]
        if agg.empty:
            return _empty_figure("No data in range", t, height)
        agg["_x"] = agg["_bin"].apply(lambda iv: (iv.left + iv.right) / 2.0)
        fig = go.Figure(go.Bar(
            x=agg["_x"], y=agg["n"],
            width=float(np.diff(edges).mean()) * 0.9,
            marker_color="#4E79A7",
            hovertemplate="%{x:.4g}<br>%{y:,} discoveries<extra></extra>",
        ))
        ytitle = "Discoveries"
        title = f"Discovery count vs. {label}"
    else:
        agg = grp["_rate"].agg(
            n="size", med="median",
            q1=lambda s: s.quantile(0.25),
            q3=lambda s: s.quantile(0.75)).reset_index()
        agg = agg[agg["n"] >= _PROFILE_MIN_N]
        if agg.empty:
            return _empty_figure(
                f"No bin reaches {_PROFILE_MIN_N} objects", t, height)
        agg["_x"] = agg["_bin"].apply(lambda iv: (iv.left + iv.right) / 2.0)
        fig = go.Figure()
        fig.add_trace(go.Scatter(
            x=list(agg["_x"]) + list(agg["_x"])[::-1],
            y=list(agg["q3"]) + list(agg["q1"])[::-1],
            fill="toself", fillcolor="rgba(78,121,167,0.20)",
            line=dict(width=0), hoverinfo="skip", showlegend=False))
        fig.add_trace(go.Scatter(
            x=agg["_x"], y=agg["med"], mode="lines+markers",
            line=dict(color="#4E79A7", width=2),
            marker=dict(size=8, color="#4E79A7"),
            customdata=np.column_stack([agg["n"], agg["q1"], agg["q3"]]),
            hovertemplate=("%{x:.4g}<br>median %{y:.3g} " + unit_label
                           + "<br>IQR %{customdata[1]:.3g}–"
                             "%{customdata[2]:.3g}"
                             "<br>n = %{customdata[0]:,}<extra></extra>"),
            showlegend=False))
        ytitle = f"Median motion ({unit_label})"
        title = f"Motion vs. {label}  (median, IQR band)"

    fig.update_layout(
        template=t["template"],
        paper_bgcolor=t["paper"], plot_bgcolor=t["plot"],
        height=height, title=title,
        xaxis=dict(title=label),
        yaxis=dict(title=ytitle),
        showlegend=False,
        margin=dict(l=60, r=20, t=60, b=60),
    )
    if xkey == "median_v_mag":
        fig.update_xaxes(autorange="reversed")
    return fig


def _make_pa_rose(dff, t, height):
    """Polar histogram of position angle of motion."""
    valid = dff[dff["position_angle_deg"].notna()]
    n_excluded = len(dff) - len(valid)

    if len(valid) == 0:
        return _empty_figure("No position angle data", t, height)

    bin_size = 15
    bins = np.arange(0, 360, bin_size)
    counts, _ = np.histogram(valid["position_angle_deg"], bins=np.append(bins, 360))

    fig = go.Figure(go.Barpolar(
        r=counts, theta=bins + bin_size / 2,
        width=bin_size,
        marker_color="#607D8B",
        marker_line_color=t["paper"],
        marker_line_width=0.5,
        hovertemplate="PA %{theta:.0f}\u00b0: %{r:,}<extra></extra>",
    ))

    fig.update_layout(
        template=t["template"],
        paper_bgcolor=t["paper"],
        height=height,
        title="Position angle of motion",
        polar=dict(
            angularaxis=dict(
                direction="clockwise", rotation=90,
                tickmode="array",
                tickvals=[0, 45, 90, 135, 180, 225, 270, 315],
                ticktext=["N", "NE", "E", "SE", "S", "SW", "W", "NW"],
            ),
            bgcolor=t["plot"],
        ),
        margin=dict(l=40, r=40, t=60, b=40),
    )
    if n_excluded > 0:
        fig.add_annotation(
            text=f"{n_excluded:,} single-obs excluded",
            xref="paper", yref="paper", x=0.98, y=0.02,
            showarrow=False,
            font=dict(size=10, color=t["subtext"]),
            xanchor="right",
        )
    return fig


def _make_elongation_hist(dff, color_by, group_by, t, height):
    """Solar elongation histogram with opposition (180\u00b0) centred."""
    valid = dff[dff["solar_elong_deg"].notna()]
    if len(valid) == 0:
        return _empty_figure("No elongation data", t, height)

    # Transform so opposition (±180°) maps to x=0 (centre) and
    # near-Sun (small elongation) maps to the edges (±180).
    # sign preserved: +evening(E), -morning(W).
    elong = valid["solar_elong_deg"].values
    sign = np.sign(elong)
    x_opp = sign * (180.0 - np.abs(elong))

    bin_size = 5
    fig = go.Figure()

    def _add_hist(x_data, **kwargs):
        fig.add_trace(go.Histogram(
            x=x_data,
            xbins=dict(start=-180, end=180, size=bin_size),
            **kwargs,
        ))

    if color_by == "size":
        for i, (label, _, _) in enumerate(H_BINS):
            mask = valid["size_class"].values == label
            if not mask.any():
                continue
            _add_hist(
                x_opp[mask], name=label,
                marker_color=SIZE_COLORS[i],
                hovertemplate="%{y}<extra></extra>",
            )
    elif color_by == "survey":
        col = "project" if group_by != "station" else "station_name"
        if col == "project":
            groups = [p for p in PROJECT_ORDER
                      if p in valid[col].unique()]
            cmap = PROJECT_COLORS
        else:
            groups = valid[col].value_counts().head(10).index.tolist()
            cmap = {}
        col_vals = valid[col].values
        for gname in groups:
            mask = col_vals == gname
            if not mask.any():
                continue
            _add_hist(
                x_opp[mask], name=gname,
                marker_color=cmap.get(gname),
                hovertemplate="%{y}<extra></extra>",
            )
    else:
        _add_hist(
            x_opp, name="NEOs",
            marker_color="#607D8B",
            hovertemplate="%{y}<extra></extra>",
        )

    # Custom tick labels: show actual solar elongation at each position
    # x_opp=0 → elong 180° (opposition), x_opp=±180 → elong 0° (Sun)
    tickvals = list(range(-180, 181, 30))
    ticktext = [f"{180 - abs(v)}\u00b0" for v in tickvals]

    fig.update_layout(
        barmode="stack",
        template=t["template"],
        paper_bgcolor=t["paper"], plot_bgcolor=t["plot"],
        height=height,
        title="Solar elongation at discovery",
        xaxis=dict(title="Solar Elongation",
                   range=[-180, 180],
                   tickmode="array",
                   tickvals=tickvals, ticktext=ticktext),
        yaxis=dict(title="Count"),
        legend=dict(orientation="h", yanchor="bottom", y=1.02,
                    xanchor="right", x=1),
        margin=dict(l=60, r=20, t=60, b=80),
    )
    # Axis annotations: Sun at edges, Opposition at centre
    fig.add_annotation(
        text="\u2190 Morning sky", xref="paper", yref="paper",
        x=0.22, y=-0.15, showarrow=False,
        font=dict(size=11, color=t["subtext"]), xanchor="center",
    )
    fig.add_annotation(
        text="Evening sky \u2192", xref="paper", yref="paper",
        x=0.78, y=-0.15, showarrow=False,
        font=dict(size=11, color=t["subtext"]), xanchor="center",
    )
    fig.add_annotation(
        text="\u2600", xref="paper", yref="paper",
        x=0.0, y=-0.15, showarrow=False,
        font=dict(size=12, color=t["subtext"]), xanchor="left",
    )
    fig.add_annotation(
        text="\u2600", xref="paper", yref="paper",
        x=1.0, y=-0.15, showarrow=False,
        font=dict(size=12, color=t["subtext"]), xanchor="right",
    )
    fig.add_annotation(
        text="Opposition", xref="paper", yref="paper",
        x=0.5, y=-0.15, showarrow=False,
        font=dict(size=11, color=t["subtext"]), xanchor="center",
    )
    return fig


# ---------------------------------------------------------------------------
# Dash app
# ---------------------------------------------------------------------------

app = Dash(__name__, suppress_callback_exceptions=True,
           title="Planetary Defense Dashboard (βeta)",
           meta_tags=[
               {"name": "viewport",
                "content": "width=device-width, initial-scale=1"},
               {"name": "description",
                "content": (
                    "Interactive views of NEO discovery statistics, "
                    "multi-survey reach, and a cross-source consensus "
                    "catalog, built on the MPC PostgreSQL replica at "
                    "the Catalina Sky Survey, University of Arizona.")},
               {"property": "og:type", "content": "website"},
               {"property": "og:site_name",
                "content": "Catalina Sky Survey"},
               {"property": "og:title",
                "content": "Planetary Defense Dashboard (βeta)"},
               {"property": "og:description",
                "content": (
                    "NEO discovery statistics, multi-survey reach, "
                    "and a cross-source consensus catalog from the "
                    "Catalina Sky Survey.")},
               {"property": "og:url",
                "content": "https://hotwireduniverse.org/"},
               {"property": "og:image",
                "content": ("https://hotwireduniverse.org/"
                            "assets/CSS_logo_transparent.png")},
               {"name": "twitter:card", "content": "summary"},
               {"name": "twitter:title",
                "content": "Planetary Defense Dashboard (βeta)"},
               {"name": "twitter:description",
                "content": (
                    "NEO discovery statistics from the Catalina "
                    "Sky Survey.")},
               {"name": "twitter:image",
                "content": ("https://hotwireduniverse.org/"
                            "assets/CSS_logo_transparent.png")},
           ])
server = app.server  # Flask WSGI server for gunicorn deployment


@server.after_request
def _add_cache_headers(response):
    """Prevent browser from caching CSS/JS assets during development."""
    if response.content_type and ("css" in response.content_type
                                  or "javascript" in response.content_type):
        response.headers["Cache-Control"] = "no-cache, no-store, must-revalidate"
        response.headers["Pragma"] = "no-cache"
    return response


# ---------------------------------------------------------------------------
# Inbound request log — usage tracking (2026-09-11)
# ---------------------------------------------------------------------------
# One ``REQ`` line per page load / Dash callback, printed to the dashboard
# log next to the ``APIREQ`` lines and rolled up daily by
# scripts/usage_summary.sh (refresh stage 6). Deliberately privacy-light:
#   * no raw IP — ``vid`` is a keyed hash of the Cloudflare-supplied client
#     IP with a salt generated at process start, so tokens are stable for
#     one day (the nightly restart rotates the salt) and unlinkable across
#     days;
#   * no user-agent string — only a coarse ``dev`` class (bot / mobile /
#     desktop);
#   * ``cc`` is Cloudflare's two-letter country code;
#   * for callbacks: the triggering component(s), the callback's output id,
#     and the active tab when the callback carries ``tabs.value``.
# Static asset fetches are skipped. See docs/dashboard_security.md →
# "Inbound request log".
_REQLOG_SALT = secrets.token_bytes(16)
_REQLOG_SKIP = ("/_dash-component-suites/", "/assets/", "/_favicon",
                "/_dash-layout", "/_dash-dependencies", "/_reload-hash",
                "/favicon.ico")
_REQLOG_BOT_RE = re.compile(
    r"bot|crawl|spider|slurp|fetch|scan|curl|wget|python-requests|httpx|"
    r"monitor|uptime|preview|facebookexternalhit|headless",
    re.IGNORECASE)
_REQLOG_MOBILE_RE = re.compile(r"Mobile|Android|iPhone|iPad", re.IGNORECASE)


def _reqlog_device(ua):
    if not ua:
        return "none"
    if _REQLOG_BOT_RE.search(ua):
        return "bot"
    if _REQLOG_MOBILE_RE.search(ua):
        return "mobile"
    return "desktop"


def _reqlog_tab(body):
    """Return the ``tabs.value`` carried in a Dash callback body, or ``-``."""
    def walk(items):
        for it in items or []:
            if isinstance(it, list):
                v = walk(it)
                if v:
                    return v
            elif isinstance(it, dict):
                if it.get("id") == "tabs" and it.get("property") == "value":
                    return it.get("value")
        return None
    return walk(body.get("inputs")) or walk(body.get("state")) or "-"


@server.before_request
def _reqlog_start():
    _flask_g._reqlog_t0 = time.monotonic()


@server.after_request
def _reqlog_line(response):
    try:
        path = _flask_request.path
        if path.startswith(_REQLOG_SKIP):
            return response
        t0 = getattr(_flask_g, "_reqlog_t0", None)
        ms = int((time.monotonic() - t0) * 1000) if t0 else -1
        hdr = _flask_request.headers
        ip = hdr.get("CF-Connecting-IP") or _flask_request.remote_addr or ""
        vid = (hashlib.blake2b(ip.encode(), key=_REQLOG_SALT,
                               digest_size=4).hexdigest() if ip else "-")
        cc = hdr.get("CF-IPCountry", "-")
        dev = _reqlog_device(hdr.get("User-Agent", ""))
        trig = out = tab = "-"
        if path == "/_dash-update-component" and _flask_request.method == "POST":
            body = _flask_request.get_json(silent=True) or {}
            changed = body.get("changedPropIds") or []
            trig = ",".join(str(c) for c in changed)[:160] or "init"
            out = str(body.get("output", "-"))[:160]
            tab = str(_reqlog_tab(body))
        ts = _dt.datetime.now(_dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
        print(f"REQ ts={ts} vid={vid} cc={cc} dev={dev} "
              f"{_flask_request.method} {path} {response.status_code} ms={ms} "
              f"tab={tab} trig={trig} out={out}", flush=True)
    except Exception as exc:  # never let logging break a response
        print(f"REQ log error: {exc!r}", flush=True)
    return response

# ---------------------------------------------------------------------------
# Data loading — background thread so the server starts immediately
# ---------------------------------------------------------------------------

# For --refresh-only, load synchronously (no server needed)
if _REFRESH_ONLY:
    df, query_timestamp = load_data()
    df_apparition = load_apparition_data()
    load_boxscore_data()
    load_consensus_membership()
    load_obscodes()
    load_lifetime_followup()
    load_site_mag_stats()
    print("Cache refresh complete.")
    sys.exit(0)

# For normal operation, load in background thread
df = None
df_apparition = None
df_lifetime = None
df_site_mag_stats = None
query_timestamp = "loading..."
year_min, year_max = 1898, 2026
_data_ready = threading.Event()
_data_error = None


def _load_all_data():
    """Load both datasets in a background thread, then attach per-NEO
    source-membership booleans so the banner-level source filter has
    something to slice on."""
    global df, df_apparition, df_lifetime, df_site_mag_stats
    global query_timestamp
    global year_min, year_max, _data_error
    try:
        df, query_timestamp = load_data()
        df_apparition = load_apparition_data()
        year_min = int(df["disc_year"].min())
        year_max = int(df["disc_year"].max())
        print(f"Data ready: {len(df):,} NEOs, "
              f"{len(df_apparition):,} apparition rows")
        membership = load_consensus_membership()
        if not membership.empty:
            df = _attach_source_membership(df, membership)
            df_apparition = _attach_source_membership(
                df_apparition, membership)
            n_any = int(df["in_mpc"].any() or df["all_six_agree"].any())
            print(f"Source membership attached: {len(membership):,} "
                  f"v_membership_wide rows; df all-six count = "
                  f"{int(df['all_six_agree'].sum()):,}")
        load_obscodes()
        df_lifetime = load_lifetime_followup()
        df_site_mag_stats = load_site_mag_stats()
    except Exception as e:
        _data_error = str(e)
        print(f"ERROR loading data: {e}")
    finally:
        _data_ready.set()


_loader_thread = threading.Thread(target=_load_all_data, daemon=True)
_loader_thread.start()
# Pre-load MPS archive bundle index so first timeline render isn't delayed
threading.Thread(target=_load_mps_bundles, daemon=True).start()

# Label style helper
LABEL_STYLE = {"fontFamily": "sans-serif", "fontSize": "13px"}
# RadioItems label style — "inherit" lets the page-container color propagate
RADIO_LABEL_STYLE = {"color": "inherit", "fontFamily": "sans-serif"}
RADIO_STYLE = {"fontFamily": "sans-serif"}
DOWNLOAD_BTN_STYLE = {
    "padding": "6px 14px",
    "fontSize": "12px",
    "fontFamily": "sans-serif",
    "cursor": "pointer",
    "whiteSpace": "nowrap",
}

# ---------------------------------------------------------------------------
# NEO Consensus tab (R&D-only via --rnd)
# ---------------------------------------------------------------------------
# Source identifiers correspond to css_neo_consensus.source_membership.source.
# Order is the column order of v_membership_wide's bool columns and what we
# show the user.
_CONSENSUS_SOURCES = (
    "mpc",
    "mpc_orbits",
    "cneos",
    "neocc",
    "neofixer",
    "lowell",
)
_CONSENSUS_SOURCE_LABELS = {
    "mpc":        "MPC (NEA.txt)",
    "mpc_orbits": "mpc_orbits q ≤ 1.3",
    "cneos":      "JPL CNEOS",
    "neocc":      "ESA NEOCC",
    "neofixer":   "CSS NEOfixer",
    "lowell":     "Lowell astorb",
}
_CONSENSUS_SOURCE_OPTIONS = [
    {"label": " " + _CONSENSUS_SOURCE_LABELS[s], "value": s}
    for s in _CONSENSUS_SOURCES
]
# Per-source color used by the disagreement breakdown bar. Picked to
# group by provider lineage: blues for MPC-family, warm colors for
# everything else.
_CONSENSUS_SOURCE_COLORS = {
    "mpc":        "#1f77b4",  # MPC blue
    "mpc_orbits": "#6baed6",  # paler blue (still MPC-family)
    "cneos":      "#ff7f0e",  # JPL orange
    "neocc":      "#2ca02c",  # ESA green
    "neofixer":   "#d62728",  # CSS red
    "lowell":     "#9467bd",  # Lowell purple
}
# Cap is high enough to fit the entire population (~42K) but bounded
# so a future bug couldn't ship a runaway result. Obs aggregates come
# from the css_neo_consensus.obs_summary matview (daily refresh), so
# the query is a plain join — sub-second regardless of cap.
_CONSENSUS_TABLE_LIMIT = 50000

# MPC orbit_type_int → short label, for the consensus tab's "class"
# column. Same encoding as memory/MEMORY.md "MPC orbit_type_int mapping".
_ORBIT_TYPE_LABELS = {
    0: "Atira", 1: "Aten", 2: "Apollo", 3: "Amor", 9: "InOth",
    10: "MarsX", 11: "MB", 12: "JT", 19: "MidOth", 20: "JC",
    21: "NepTr", 22: "Cent", 23: "TNO", 30: "Hyper", 31: "Para",
    99: "Oth",
}

# Static columns for the consensus DataTable. Defined once at module
# load so the table component can live in the layout permanently
# (instead of being re-created by every update_consensus call). The
# update callback then only updates `data` and `page_current` props,
# which is the recommended Dash pattern for tables whose schema is
# stable across queries.
_CONSENSUS_TABLE_COLUMNS = [
    {"name": "Designation",   "id": "primary_desig"},
    {"name": "Permid",        "id": "permid"},
    {"name": "Name",          "id": "iau_name"},
    # Per-row external link.  Target is chosen globally by the
    # "Open external in:" dropdown above the table, then rendered as
    # a markdown link that opens in a new tab (link_target=_blank on
    # the DataTable's markdown_options).
    {"name": "↗",             "id": "external_link",
                              "presentation": "markdown"},
    # Alias resolution against MPC's current_identifications: shows
    # whether the row's primary_desig is itself a secondary of some
    # other primary (9 such rows today), so the split-primary
    # consensus cases are visible without leaving the tab.
    {"name": "Alias?",        "id": "is_alias"},
    {"name": "True primary",  "id": "true_primary"},
    {"name": "MPC",           "id": "in_mpc"},
    {"name": "mpc_orbits",    "id": "in_mpc_orbits"},
    {"name": "CNEOS",         "id": "in_cneos"},
    {"name": "NEOCC",         "id": "in_neocc"},
    {"name": "NEOfixer",      "id": "in_neofixer"},
    {"name": "Lowell",        "id": "in_lowell"},
    {"name": "NF q",          "id": "nf_q"},
    {"name": "NF NEO%",       "id": "nf_neo_prob"},
    {"name": "NF U",          "id": "nf_u"},
    {"name": "class",         "id": "class"},
    {"name": "q (AU)",        "id": "q"},
    {"name": "e",             "id": "e"},
    {"name": "i (°)",         "id": "i"},
    {"name": "H",             "id": "h"},
    {"name": "U",             "id": "u_param"},
    {"name": "Nopp",          "id": "nopp"},
    {"name": "Disc by",       "id": "disc_by"},
    {"name": "first_obs",     "id": "first_obs"},
    {"name": "last_obs",      "id": "last_obs"},
    {"name": "arc (d)",       "id": "arc"},
    {"name": "n_obs",         "id": "nobs"},
]
_CONSENSUS_TABLE_BOOL_COLS = [
    "is_alias",
    "in_mpc", "in_mpc_orbits", "in_cneos",
    "in_neocc", "in_neofixer", "in_lowell",
]

# External-service link targets for the per-row "↗" column.  The
# dropdown above the table picks one of these globally; every row's
# "↗" cell then becomes a markdown link to the chosen service.  URL
# templates are copied from the existing MPEC-Browser link builder
# (lib/api_clients/MPEC tab) so the conventions stay in lockstep:
# SBDB / Sentry / MPC accept unpacked-or-numbered designation
# strings; NEOfixer wants the packed designation; NEOCC wants the
# unpacked form with spaces stripped.
_EXTERNAL_TARGETS = [
    ("sbdb",         "JPL SBDB"),
    ("sentry",       "JPL Sentry"),
    ("mpc_explorer", "MPC Explorer"),
    ("mpc_db",       "MPC DB (legacy)"),
    ("neofixer",     "NEOfixer"),
    ("neocc",        "ESA NEOCC"),
]
_EXTERNAL_TARGETS_VALID = {t for t, _ in _EXTERNAL_TARGETS}
_EXTERNAL_TARGETS_DEFAULT = "sbdb"


def _consensus_external_url(designation, packed_desig, permid, target):
    """Build the external-service URL for one row given the chosen
    target.  Returns None when the row is missing the field that
    target needs (e.g., NEOfixer with no packed_desig).

    NEOCC indexes numbered NEOs by integer permid (allneo.lst) and
    unnumbered ones by the no-space compact provisional, so the
    permid-when-present routing keeps numbered NEOs from landing on
    "object not found".  Other services accept either form
    transparently and just use the primary designation.
    """
    import urllib.parse as _up
    if not designation:
        return None
    desig_enc = _up.quote(str(designation), safe="")
    if target == "sbdb":
        return (f"https://ssd.jpl.nasa.gov/tools/sbdb_lookup.html"
                f"#/?sstr={desig_enc}")
    if target == "sentry":
        return (f"https://cneos.jpl.nasa.gov/sentry/details.html"
                f"#?des={desig_enc}")
    if target == "mpc_explorer":
        return (f"https://data.minorplanetcenter.net/explorer/"
                f"?tab=Designated&search={desig_enc}")
    if target == "mpc_db":
        return (f"https://www.minorplanetcenter.net/db_search/"
                f"show_object?utf8=✓&object_id={desig_enc}")
    if target == "neofixer":
        if not packed_desig:
            return None
        return (f"https://neofixer.arizona.edu/site/500/"
                f"{_up.quote(str(packed_desig), safe='')}")
    if target == "neocc":
        # Prefer permid for numbered NEOs (NEOCC's allneo.lst indexes
        # them by number).  Fall back to no-space compact provisional
        # for unnumbered.  Defensive check: pandas read_sql returns
        # NaN for SQL NULL on object columns, and bool(NaN) is True,
        # so a bare truthy test would route unnumbered NEOs through
        # "?des=nan".
        if (permid is not None
                and not (isinstance(permid, float) and permid != permid)
                and str(permid).strip() not in ("", "nan", "None")):
            key = str(permid).strip()
        else:
            key = str(designation).replace(" ", "")
        return (f"https://neo.ssa.esa.int/search-for-asteroids"
                f"?sum=1&des={_up.quote(key, safe='')}")
    return None

# UpSet plot color-overlay configuration.  The radio above plot #2 picks
# one of these; "pattern" keeps the existing 1-source-light → 6-source-dark
# consensus gradient (unchanged single bar per column).  The others stack
# each column by category so the same geometry shows the orthogonal
# explanatory dimension (who discovered / how big / when / arc / q).
#
# Bins and station list reflect the 2026-05-29 distribution drill: top-8
# stations carry ~86 % of disagreements, the remaining ~50 stations roll
# into "Other".  H thresholds 19.25 (≈ 500 m) and 24.25 (≈ 50 m) per the
# user's call.  Years bin pre-2010 / 2010s / 2020+ to avoid a tiny
# pre-2000 bucket.  q-proximity collapses the (0.05–0.10) thin bin into
# 0.01–0.10.
_UPSET_OVERLAY_OPTIONS = [
    {"label": "Pattern",             "value": "pattern"},
    {"label": "Discovery site",      "value": "disc_site"},
    {"label": "H mag (size)",        "value": "h_size"},
    {"label": "Discovery decade",    "value": "year_disc"},
    {"label": "Arc length",          "value": "arc_class"},
    {"label": "q distance from 1.3", "value": "q_proximity"},
]
_UPSET_OVERLAY_VALID = {o["value"] for o in _UPSET_OVERLAY_OPTIONS}

_UPSET_TOP_STATIONS = ["C51", "F51", "G45", "G96",
                       "F52", "704", "691", "V00"]

_UPSET_CATEGORY_ORDER = {
    "disc_site":   _UPSET_TOP_STATIONS + ["Other", "(unknown)"],
    "h_size":      ["≥ 500 m", "50–500 m", "< 50 m", "(unknown)"],
    "year_disc":   ["pre-2010", "2010s", "2020+", "(unknown)"],
    "arc_class":   ["single-night (<1 d)", "1–30 d",
                    "30 d – 1 yr", "≥ 1 yr", "(unknown)"],
    "q_proximity": ["within 0.01 of 1.3", "0.01–0.10",
                    ">0.10 from 1.3", "(unknown)"],
}

# One color per category per overlay.  Categorical overlays use distinct
# hues; size / time / arc / q use sequential ramps so the gradient is
# legible inside a stacked bar.  Unknown / missing always falls in
# neutral dark gray so the visual cue for "data not available" is
# consistent across overlays.
_UPSET_PALETTES = {
    "disc_site": {
        "C51":       "#7570b3",
        "F51":       "#1b9e77",
        "G45":       "#d95f02",
        "G96":       "#e7298a",
        "F52":       "#66a61e",
        "704":       "#e6ab02",
        "691":       "#a6761d",
        "V00":       "#1f78b4",
        "Other":     "#bdbdbd",
        "(unknown)": "#404040",
    },
    "h_size": {
        "≥ 500 m":   "#08306b",
        "50–500 m":  "#4292c6",
        "< 50 m":    "#c6dbef",
        "(unknown)": "#404040",
    },
    "year_disc": {
        "pre-2010":  "#5e3c99",
        "2010s":     "#b2abd2",
        "2020+":     "#fdb863",
        "(unknown)": "#404040",
    },
    "arc_class": {
        "single-night (<1 d)": "#a50026",
        "1–30 d":              "#f46d43",
        "30 d – 1 yr":         "#74add1",
        "≥ 1 yr":              "#313695",
        "(unknown)":           "#404040",
    },
    "q_proximity": {
        "within 0.01 of 1.3": "#d73027",
        "0.01–0.10":          "#fdae61",
        ">0.10 from 1.3":     "#4575b4",
        "(unknown)":          "#404040",
    },
}

# Static columns for the Observation history dev-tab DataTable.  Mirrors
# the consensus table layout minus the six catalog booleans and three NF
# columns (per the original Observability scoping), with `a` and Earth
# MOID added back since this surface is per-object rather than per-NEO.
# obs_summary-derived columns (first_obs/last_obs/disc_by) are deferred
# `first_obs`, `last_obs`, `arc_days_obs`, `nobs_obs`, `disc_by` come
# from the obs_summary_all matview (joined into boxscore_cache at
# load time).  `arc_days_obs` / `nobs_obs` supersede MPC's
# `arc_length_total` / `nobs_total`, which are NULL for ~50% of rows.
_OBS_HISTORY_TABLE_COLUMNS = [
    {"name": "Designation", "id": "provid"},
    {"name": "Permid",      "id": "permid"},
    {"name": "Name",        "id": "iau_name"},
    {"name": "Class",       "id": "ext_name"},
    {"name": "H",           "id": "h"},
    {"name": "q (AU)",      "id": "q"},
    {"name": "Q (AU)",      "id": "Q"},
    {"name": "e",           "id": "e"},
    {"name": "i (°)",       "id": "i"},
    {"name": "a (AU)",      "id": "a"},
    {"name": "first_obs",   "id": "first_obs"},
    {"name": "last_obs",    "id": "last_obs"},
    {"name": "arc (d)",     "id": "arc_days_obs"},
    {"name": "n_obs",       "id": "nobs_obs"},
    {"name": "disc by",     "id": "disc_by"},
    {"name": "U",           "id": "u_param"},
    {"name": "Nopp",        "id": "nopp"},
]

# Cap rows returned to the DataTable.  Designed for the non-MBA classes
# (~80K objects total) plus a single MBA fine-class selection truncated
# at the cap with an explanatory banner.
_OBS_HISTORY_ROW_CAP = 5000

# Three-way per-source filter: "include" → list must contain the source,
# "exclude" → list must not, "any" → don't constrain on this source.
# Single radio per source is mutually exclusive by construction, which
# avoids the prior bug where the user could put a source in BOTH the
# Include and Exclude columns simultaneously.
_CONSENSUS_RADIO_OPTIONS = [
    {"label": " Inc", "value": "include"},
    {"label": " Exc", "value": "exclude"},
    {"label": " Any", "value": "any"},
]
# Class radios use the same SQL semantics under the hood (include →
# class IN list; exclude → class NOT IN list) but with "Only" labelling
# and an auto-flip-to-Exc-on-the-others behavior driven by a clientside
# callback. Internal value strings stay as include/exclude/any so the
# server-side _consensus_query handling doesn't fork.
_CONSENSUS_CLASS_RADIO_OPTIONS = [
    {"label": " Only", "value": "include"},
    {"label": " Exc",  "value": "exclude"},
    {"label": " Any",  "value": "any"},
]


def _consensus_source_row(source_key, label):
    """One row of the per-source filter grid: a label and a three-way
    radio (Inc / Exc / Any). Default is 'any', which means the source
    does not constrain the result set. flexWrap=nowrap forces label +
    radio to stay on a single line."""
    return html.Div(
        style={"display": "flex", "alignItems": "center",
               "gap": "10px", "marginBottom": "3px",
               "flexWrap": "nowrap", "whiteSpace": "nowrap"},
        children=[
            html.Span(label,
                      style={**LABEL_STYLE, "minWidth": "140px",
                             "flexShrink": "0"}),
            dcc.RadioItems(
                id=f"consensus-radio-{source_key}",
                options=_CONSENSUS_RADIO_OPTIONS,
                value="any",
                inline=True,
                labelStyle={**RADIO_LABEL_STYLE,
                            "marginRight": "8px",
                            "fontSize": "12px"},
                inputStyle={"marginRight": "2px"},
            ),
        ],
    )


# Class radios. Classes are mutually exclusive (one orbit_type_int per
# row) so the SQL semantics differ from the source radios:
#   - Include = OR-among-includes (row's class IN {includes})
#   - Exclude = NOT-IN-excludes  (row's class NOT IN {excludes})
# Source radios stay AND-combined (each source is an independent flag).
# Numbered is a normal three-way (permid IS NOT NULL).
_CONSENSUS_CLASSES = (
    (0,  "Atira"),
    (1,  "Aten"),
    (2,  "Apollo"),
    (3,  "Amor"),
    (10, "MarsX"),
)
_CONSENSUS_CLASS_KEYS = tuple(str(c) for c, _ in _CONSENSUS_CLASSES)


def _consensus_class_row(class_int, label):
    """Three-way radio for one orbit class. Same shape as
    _consensus_source_row; uses the Only/Exc/Any label set so the
    auto-flip-on-Only clientside callback semantics read naturally."""
    return html.Div(
        style={"display": "flex", "alignItems": "center",
               "gap": "10px", "marginBottom": "3px",
               "flexWrap": "nowrap", "whiteSpace": "nowrap"},
        children=[
            html.Span(label,
                      style={**LABEL_STYLE, "minWidth": "85px",
                             "flexShrink": "0"}),
            dcc.RadioItems(
                id=f"consensus-class-{class_int}",
                options=_CONSENSUS_CLASS_RADIO_OPTIONS,
                value="any",
                inline=True,
                labelStyle={**RADIO_LABEL_STYLE,
                            "marginRight": "8px",
                            "fontSize": "12px"},
                inputStyle={"marginRight": "2px"},
            ),
        ],
    )


def _consensus_bool_row(radio_id, label):
    """Single boolean filter (Numbered, Named) — same shape as a
    source row but bound to a specific id."""
    return html.Div(
        style={"display": "flex", "alignItems": "center",
               "gap": "10px", "marginBottom": "3px",
               "flexWrap": "nowrap", "whiteSpace": "nowrap"},
        children=[
            html.Span(label,
                      style={**LABEL_STYLE, "minWidth": "85px",
                             "flexShrink": "0"}),
            dcc.RadioItems(
                id=radio_id,
                options=_CONSENSUS_RADIO_OPTIONS,
                value="any",
                inline=True,
                labelStyle={**RADIO_LABEL_STYLE,
                            "marginRight": "8px",
                            "fontSize": "12px"},
                inputStyle={"marginRight": "2px"},
            ),
        ],
    )


# Numeric range filters. (key, label, min, max, step) — min/max are the
# bounds of the input widget itself (not the SQL filter); empty inputs
# mean "no constraint". Step is purely UI, doesn't affect the value.
_CONSENSUS_NUM_RANGES = (
    ("q",       "q (AU)",  0.0,    1.5,   0.01),
    ("e",       "e",       0.0,    1.0,   0.01),
    ("i",       "i (°)",   0.0,    180.0, 0.1),
    ("h",       "H",       5.0,    35.0,  0.1),
    ("u_param", "U",       0,      9,     1),
    ("nopp",    "Nopp",    1,      999,   1),
)


def _consensus_num_range(key, label, lo, hi, step):
    """Inline label + min input + 'to' + max input. Stacks vertically
    when placed inside a flexDirection=column container."""
    inp_style = {
        "width": "65px",
        "fontSize": "12px",
        "padding": "3px 6px",
        "backgroundColor": "var(--paper-bg, white)",
        "color": "inherit",
        "border": "1px solid var(--hr-color, #ccc)",
        "borderRadius": "4px",
    }
    return html.Div(
        style={"display": "flex", "alignItems": "center",
               "gap": "5px", "marginBottom": "3px",
               "flexWrap": "nowrap", "whiteSpace": "nowrap"},
        children=[
            html.Span(label,
                      style={**LABEL_STYLE, "minWidth": "55px",
                             "flexShrink": "0"}),
            dcc.Input(id=f"consensus-{key}-min", type="number",
                      min=lo, max=hi, step=step, debounce=True,
                      placeholder="min", style=inp_style),
            html.Span("to", style={"fontSize": "11px",
                                    "color": "var(--subtext-color)"}),
            dcc.Input(id=f"consensus-{key}-max", type="number",
                      min=lo, max=hi, step=step, debounce=True,
                      placeholder="max", style=inp_style),
        ],
    )


# Date range filters (first_obs, last_obs). Use plain text inputs
# accepting YYYY-MM-DD; that's lighter than dcc.DatePickerSingle and
# typing a date is faster than the calendar widget for our users.
_CONSENSUS_DATE_RANGES = (
    ("first_obs", "first_obs"),
    ("last_obs",  "last_obs"),
)


def _consensus_snapshot_counts():
    """One-shot count of NEOs in any of the six sources vs all six.
    Runs at module load (each Dash restart, which is daily after the
    refresh). Returns (any_six, all_six) ints, or (None, None) on
    error so the UI can degrade gracefully."""
    try:
        sql = """
            SELECT
                count(*) AS any_six,
                count(*) FILTER (
                    WHERE in_mpc AND in_mpc_orbits AND in_cneos
                      AND in_neocc AND in_neofixer AND in_lowell
                ) AS all_six
              FROM css_neo_consensus.v_membership_wide
        """
        with connect() as conn:
            row = pd.read_sql(sql, conn).iloc[0]
        return int(row["any_six"]), int(row["all_six"])
    except Exception as e:
        print(f"[consensus] snapshot stats failed: {e}", flush=True)
        return None, None


_CONSENSUS_ANY_SIX, _CONSENSUS_ALL_SIX = (
    _consensus_snapshot_counts() if _RND else (None, None)
)


def _consensus_snapshot_text():
    """Inline summary line. The three numbers are clickable hooks
    that trigger preset filter states via a clientside callback:
      * any-six → clear all source filters, hide-all OFF
      * all-six → equivalent to clicking the All-six button
      * disagreements → equivalent to clicking Reset
    Falls back to a minimal message if the snapshot query failed
    at startup."""
    if _CONSENSUS_ANY_SIX is None:
        return "Snapshot stats unavailable."
    diff = _CONSENSUS_ANY_SIX - _CONSENSUS_ALL_SIX
    link_style = {
        "cursor": "pointer",
        "textDecoration": "underline",
        "color": "inherit",
    }
    return [
        html.Span("Snapshot: ", style={"fontWeight": "600"}),
        html.Span(f"{_CONSENSUS_ANY_SIX:,}",
                  id="consensus-snap-any",
                  n_clicks=0, style=link_style,
                  title="Show all NEOs in any of the six sources"),
        " NEOs in any of the six sources, ",
        html.Span(f"{_CONSENSUS_ALL_SIX:,}",
                  id="consensus-snap-all",
                  n_clicks=0, style=link_style,
                  title="Show only the all-six-agree set "
                        "(same as the All-six consensus button)"),
        " in all six (",
        html.Span(f"{diff:,} disagreements",
                  id="consensus-snap-dis",
                  n_clicks=0, style=link_style,
                  title="Show only the disagreements (same as Reset)"),
        ").",
    ]


def _consensus_date_range(key, label):
    inp_style = {
        "width": "100px",
        "fontSize": "12px",
        "padding": "3px 6px",
        "backgroundColor": "var(--paper-bg, white)",
        "color": "inherit",
        "border": "1px solid var(--hr-color, #ccc)",
        "borderRadius": "4px",
    }
    return html.Div(
        style={"display": "flex", "alignItems": "center",
               "gap": "5px", "marginBottom": "3px",
               "flexWrap": "nowrap", "whiteSpace": "nowrap"},
        children=[
            html.Span(label,
                      style={**LABEL_STYLE, "minWidth": "70px",
                             "flexShrink": "0"}),
            dcc.Input(id=f"consensus-{key}-min", type="text",
                      debounce=True, placeholder="YYYY-MM-DD",
                      style=inp_style),
            html.Span("to", style={"fontSize": "11px",
                                    "color": "var(--subtext-color)"}),
            dcc.Input(id=f"consensus-{key}-max", type="text",
                      debounce=True, placeholder="YYYY-MM-DD",
                      style=inp_style),
        ],
    )


# ---------------------------------------------------------------------------
# Observatory site buttons — sites known to work with NEOfixer ephemeris API
# ---------------------------------------------------------------------------

_OBS_SITES = ["I52", "J95", "T14", "H21", "474"]
_OBS_SITES_DEFAULT = "I52"


# ---------------------------------------------------------------------------
# Tools tab helpers
# ---------------------------------------------------------------------------

def _tool_input_style():
    """Shared input style for Tools tab calculator fields."""
    return {
        "backgroundColor": "var(--paper-bg, white)",
        "color": "inherit",
        "border": "1px solid var(--hr-color, #ccc)",
        "borderRadius": "4px",
        "padding": "6px 10px",
        "fontSize": "13px",
        "fontFamily": "sans-serif",
        "width": "220px",
    }


def _tool_card(title, description, controls, output_id, info=None):
    """Build a single calculator card for the Tools tab.

    Args:
        info: Optional tooltip text shown on hover over an (i) icon.
    """
    title_row = [html.Span(title, style={"fontWeight": "600",
                                          "fontSize": "14px"})]
    if info:
        title_row.append(html.Span(
            "i",
            title=info,
            style={"cursor": "help", "marginLeft": "6px",
                    "display": "inline-block", "width": "16px",
                    "height": "16px", "lineHeight": "16px",
                    "textAlign": "center", "borderRadius": "50%",
                    "border": "1px solid var(--hr-color, #999)",
                    "fontSize": "11px", "fontStyle": "italic",
                    "opacity": "0.5", "verticalAlign": "middle"},
        ))
    return html.Div(
        style={
            "border": "1px solid var(--hr-color, #ccc)",
            "borderRadius": "8px",
            "padding": "14px 16px",
            "backgroundColor": "var(--paper-bg, white)",
        },
        children=[
            html.Div(title_row, style={"marginBottom": "2px"}),
            html.Div(description, className="subtext",
                      style={"fontSize": "12px",
                             "marginBottom": "10px"}),
            *controls,
            html.Div(id=output_id,
                      style={"marginTop": "8px",
                             "fontSize": "13px",
                             "minHeight": "20px"}),
        ],
    )


app.layout = html.Div(
    id="page-container",
    style={
        "minHeight": "100vh", "padding": "20px",
        # Initial CSS variable values (dark theme defaults, overwritten
        # immediately by the theme callback on page load)
        "backgroundColor": "#1e1e1e", "color": "#e0e0e0",
        "--subtext-color": "#888888",
        "--hr-color": "#444444",
        "--paper-bg": "#1e1e1e",
        "--tab-border": "#444444",
        "--row-hover": "#2a2a2a",
    },
    children=[
        # ── Maintenance banner ────────────────────────────────────────
        html.Div(
            _MAINTENANCE_MSG,
            className="status-banner",
            style={
                "padding": "10px 20px",
                "marginBottom": "12px",
                "borderRadius": "6px",
                "fontFamily": "sans-serif",
                "fontSize": "14px",
                "fontWeight": "600",
                "backgroundColor": "#f57f17",
                "--banner-color": "#000",
                "textAlign": "center",
            },
        ) if _MAINTENANCE_MSG else html.Div(),
        # ── Refresh banner (shown when cron job is updating caches) ──
        html.Div(id="refresh-banner"),
        dcc.Interval(id="refresh-check", interval=30_000, n_intervals=0),
        # ── Loading banner (shown while data loads at startup) ────────
        html.Div(id="loading-banner"),
        dcc.Interval(id="loading-check", interval=2_000, n_intervals=0),
        # ── Download components (hidden, one per tab) ─────────────────
        dcc.Download(id="download-discovery"),
        dcc.Download(id="download-neomod"),
        dcc.Download(id="download-comparison"),
        dcc.Download(id="download-followup"),
        dcc.Download(id="download-circumstances"),
        dcc.Download(id="download-boxscore"),
        # ── Banner: logo + title + shared controls ───────────────────
        html.Div(
            style={"display": "flex", "gap": "15px", "alignItems": "center",
                    "marginBottom": "12px", "flexWrap": "wrap"},
            children=[
                html.A(
                    href="https://catalina.lpl.arizona.edu",
                    target="_blank",
                    title="Catalina Sky Survey",
                    children=html.Img(
                        src="/assets/CSS_logo_transparent.png",
                        style={
                            "height": "98px", "width": "98px",
                            "borderRadius": "50%",
                            "background": "white", "padding": "3px",
                        },
                    ),
                ),
                # Title + subtitle + service health (takes remaining space)
                html.Div(
                    style={"marginRight": "auto"},
                    children=[
                        html.H1(
                            children=[
                                "Planetary Defense Dashboard ",
                                html.Span(
                                    "(βeta)",
                                    style={
                                        "fontFamily":
                                            "Georgia, 'Times New Roman', serif",
                                        "fontStyle": "italic",
                                        "fontWeight": "400",
                                        "fontSize": "0.7em",
                                        "opacity": "0.75",
                                        "marginLeft": "4px",
                                    },
                                ),
                            ],
                            style={"fontFamily": "sans-serif",
                                   "marginBottom": "0", "marginTop": "0"},
                        ),
                        html.P(
                            id="subtitle-text",
                            className="subtext",
                            style={"fontFamily": "sans-serif",
                                   "marginTop": "2px",
                                   "marginBottom": "0"},
                        ),
                        html.Div(
                            _cache_refresh_label(),
                            id="cache-refresh-label",
                            className="subtext",
                            style={"fontFamily": "sans-serif",
                                   "fontSize": "11px",
                                   "opacity": "0.65",
                                   "marginTop": "1px"},
                        ),
                        dcc.Interval(id="cache-refresh-poll",
                                     interval=300_000, n_intervals=0),
                        html.Div(id="service-health-bar"),
                    ],
                ),
                # Shared controls
                # Banner-level NEO source filter (R&D-only). Filters
                # every NEO-aware tab (Discoveries, Size dist, Multi-
                # survey, Follow-up, Circumstances) by source
                # membership from css_neo_consensus.v_membership_wide.
                # Hidden on the Consensus tab (which has its own
                # richer filter set). Always present in the layout so
                # callbacks can reference its id; container hides via
                # the tabs.value callback.
                *([html.Div(
                    id="neo-source-filter-container",
                    children=[
                        html.Label("NEO sources",
                                   style=LABEL_STYLE),
                        dcc.Dropdown(
                            id="neo-source-filter",
                            options=_NEO_SOURCE_FILTER_OPTIONS,
                            value="all_six",
                            clearable=False,
                            searchable=False,
                            style={"width": "230px",
                                   "fontSize": "12px"},
                        ),
                        html.Div(
                            id="neo-source-filter-caption",
                            className="subtext",
                            style={"fontSize": "11px",
                                   "marginTop": "2px",
                                   "minHeight": "13px"},
                        ),
                    ],
                )] if _RND else [
                    # Non-rnd: hidden Dropdown so callback Inputs
                    # binding to it still resolve.
                    html.Div(
                        style={"display": "none"},
                        children=[
                            dcc.Dropdown(
                                id="neo-source-filter",
                                options=_NEO_SOURCE_FILTER_OPTIONS,
                                value="all_six",
                            ),
                            html.Div(
                                id="neo-source-filter-caption"),
                            html.Div(
                                id="neo-source-filter-container"),
                        ],
                    ),
                ]),
                html.Div(id="group-by-container", children=[
                    html.Label("Group by", style=LABEL_STYLE),
                    dcc.RadioItems(
                        id="group-by",
                        options=[
                            {"label": " Combined", "value": "combined"},
                            {"label": " Project", "value": "project"},
                            {"label": " Station", "value": "station"},
                        ],
                        value="combined",
                        inline=True,
                        style=RADIO_STYLE,
                        labelStyle=RADIO_LABEL_STYLE,
                    ),
                ]),
                html.Div(id="plot-height-container", children=[
                    html.Label("Plot height", style=LABEL_STYLE),
                    dcc.RadioItems(
                        id="plot-height",
                        options=[
                            {"label": " Short", "value": "500"},
                            {"label": " Normal", "value": "700"},
                            {"label": " Tall", "value": "900"},
                        ],
                        value="700",
                        inline=True,
                        style=RADIO_STYLE,
                        labelStyle=RADIO_LABEL_STYLE,
                    ),
                ]),
                html.Div(children=[
                    html.Label("Theme", style=LABEL_STYLE),
                    dcc.RadioItems(
                        id="theme-toggle",
                        options=[
                            {"label": " Light", "value": "light"},
                            {"label": " Dark", "value": "dark"},
                        ],
                        value="dark",
                        inline=True,
                        style=RADIO_STYLE,
                        labelStyle=RADIO_LABEL_STYLE,
                    ),
                ]),
                html.Div(children=[
                    html.Label("Reset", style=LABEL_STYLE),
                    html.Div(
                        style={"display": "flex", "gap": "6px"},
                        children=[
                            html.Button(
                                "Tab", id="reset-tab-btn",
                                n_clicks=0,
                                style={
                                    "padding": "4px 12px",
                                    "fontSize": "12px",
                                    "fontFamily": "sans-serif",
                                    "cursor": "pointer",
                                },
                            ),
                            html.Button(
                                "All", id="reset-all-btn",
                                n_clicks=0,
                                style={
                                    "padding": "4px 12px",
                                    "fontSize": "12px",
                                    "fontFamily": "sans-serif",
                                    "cursor": "pointer",
                                },
                            ),
                        ],
                    ),
                ]),
            ],
        ),
        # ── Service health check (banner-level) ────────────────────
        dcc.Store(id="service-health-data", data={}),
        dcc.Interval(id="service-health-poll", interval=300_000,
                     n_intervals=0),  # every 5 minutes
        # ── Tab navigation ───────────────────────────────────────────
        # ── MPEC stores and intervals ─────────────────────────────
        dcc.Store(id="mpec-selected-path", data=None),
        dcc.Store(id="mpec-detail-data", storage_type="memory"),
        dcc.Store(id="mpec-auto-mode", data=True),
        dcc.Store(id="mpec-enrich-data", data=None),
        dcc.Store(id="mpec-item-paths", data=[]),
        dcc.Store(id="mpec-restore-list", data=0),
        # Hidden input written by keyboard.js — triggers nav callback
        dcc.Input(id="mpec-kb-nav", type="text", value="",
                  style={"display": "none"}),
        # Hidden input for designation search (set by keyboard.js)
        dcc.Input(id="mpec-desig-search", type="text", value="",
                  style={"display": "none"}),
        # Section open/closed state (persists across MPEC nav + tab switches)
        dcc.Store(id="mpec-section-state", storage_type="session",
                  data={"0": False, "1": False, "2": False, "3": False,
                        "4": False, "5": False, "6": False, "7": False}),
        # Hidden input written by keyboard.js — section state sync
        dcc.Input(id="mpec-section-state-input", type="text", value="",
                  style={"display": "none"}),
        dcc.Interval(id="mpec-refresh", interval=900_000,
                     n_intervals=0),  # 15 min
        dcc.Interval(id="mpec-enrich-poll", interval=60_000,
                     n_intervals=0, max_intervals=10, disabled=True),
        dcc.Tabs(
            id="tabs",
            value="tab-mpec",
            className="nav-tabs",
            children=[
                # ━━━ Tab 0: MPEC Browser ━━━━━━━━━━━━━━━━━━━━━━━━━━━━
                dcc.Tab(
                    label="MPEC Browser",
                    value="tab-mpec",
                    className="nav-tab",
                    selected_className="nav-tab--selected",
                    children=[
                        html.Div(
                            style={"paddingTop": "15px", "display": "flex",
                                   "gap": "20px", "minHeight": "600px"},
                            children=[
                                # ── Left panel: MPEC list ──
                                html.Div(
                                    style={
                                        "width": "30%", "minWidth": "280px",
                                        "maxHeight": "calc(85vh - 40px)",
                                        "overflowY": "auto",
                                        "borderRight":
                                            "1px solid var(--hr-color, #ccc)",
                                        "paddingRight": "15px",
                                        "display": "flex",
                                        "flexDirection": "column",
                                    },
                                    children=[
                                        # Auto-mode indicator row
                                        html.Div(
                                            id="mpec-auto-indicator",
                                            style={
                                                "display": "flex",
                                                "justifyContent": "space-between",
                                                "alignItems": "center",
                                                "marginBottom": "8px",
                                                "fontFamily": "sans-serif",
                                                "fontSize": "12px",
                                            },
                                            children=[
                                                html.Span(
                                                    id="mpec-auto-label",
                                                    children="",
                                                ),
                                                html.Div(
                                                    style={"display": "flex",
                                                           "alignItems": "center",
                                                           "gap": "8px"},
                                                    children=[
                                                        html.Button(
                                                            "Follow latest",
                                                            id="mpec-follow-btn",
                                                            n_clicks=0,
                                                            style={
                                                                "fontSize": "11px",
                                                                "padding": "2px 10px",
                                                                "display": "none",
                                                            },
                                                        ),
                                                        html.Span(
                                                            "? shortcuts",
                                                            title="Press ? for keyboard shortcuts",
                                                            style={
                                                                "fontSize": "11px",
                                                                "color": "var(--subtext-color, #888)",
                                                                "cursor": "default",
                                                                "fontFamily": "monospace",
                                                            },
                                                        ),
                                                    ],
                                                ),
                                            ],
                                        ),
                                        dcc.Input(
                                            id="mpec-search",
                                            type="text",
                                            placeholder="Search designation or MPEC ID...",
                                            debounce=True,
                                            className="mpec-search-input",
                                            style={
                                                "width": "100%",
                                                "fontSize": "13px",
                                                "fontFamily": "sans-serif",
                                                "padding": "6px 10px",
                                                "marginBottom": "8px",
                                                "borderRadius": "4px",
                                                "boxSizing": "border-box",
                                                "border": "none",
                                            },
                                        ),
                                        html.Div(
                                            id="mpec-list-panel",
                                            style={
                                                "flex": "1",
                                                "overflowY": "auto",
                                            },
                                            children=[
                                                html.Div(
                                                    "Loading recent MPECs...",
                                                    style={"fontFamily": "sans-serif",
                                                           "fontSize": "14px",
                                                           "color": "var(--subtext-color, #888)"},
                                                ),
                                            ],
                                        ),
                                    ],
                                ),
                                # ── Right panel: MPEC detail ──
                                html.Div(
                                    style={
                                        "width": "70%",
                                        "maxHeight": "calc(85vh - 40px)",
                                        "overflowY": "auto",
                                        "paddingLeft": "5px",
                                    },
                                    children=[
                                        html.Div(
                                            id="mpec-detail-summary",
                                            children=[
                                                html.Div(
                                                    "Select an MPEC from the list.",
                                                    style={"fontFamily": "sans-serif",
                                                           "fontSize": "14px",
                                                           "color": "var(--subtext-color, #888)",
                                                           "paddingTop": "20px"},
                                                ),
                                            ],
                                        ),
                                        dcc.Loading(
                                            html.Div(id="mpec-obs-timeline"),
                                            type="circle",
                                            color="#5b8def",
                                        ),
                                        dcc.Store(id="obs-timeline-click-sink"),
                                        dcc.Store(
                                            id="obs-site-selected",
                                            data=_OBS_SITES_DEFAULT,
                                        ),
                                        dcc.Loading(
                                            html.Div(id="mpec-obs-chart"),
                                            type="circle",
                                            color="#5b8def",
                                        ),
                                        html.Div(
                                            id="mpec-detail-panel",
                                        ),
                                    ],
                                ),
                            ],
                        ),
                    ],
                ),
                # ━━━ Tab: NEO Consensus (R&D-only, --rnd) ━━━━━━━━━━━━
                # Reads css_neo_consensus.v_membership_wide live (no
                # parquet cache). See docs/neo_consensus.md.
                *([dcc.Tab(
                    label="NEO Consensus",
                    value="tab-consensus",
                    className="nav-tab",
                    selected_className="nav-tab--selected",
                    children=[
                        html.Div(style={"paddingTop": "15px",
                                        "fontFamily": "sans-serif"},
                                 children=[
                            html.H2("NEO Consensus",
                                    style={"fontSize": "20px",
                                           "fontWeight": "600",
                                           "marginBottom": "4px"}),
                            html.Div(
                                "Cross-source NEO membership across MPC "
                                "(NEA.txt), the broader mpc_orbits q ≤ "
                                "1.3 view, JPL CNEOS, ESA NEOCC, "
                                "CSS NEOfixer, and Lowell Observatory's "
                                "astorb. For each source pick Inc, "
                                "Exc, or Any — the table shows "
                                "matching objects with diagnostic "
                                "columns. Orbit columns (q, e, i, H, U, "
                                "Nopp) come from MPC's mpc_orbits; "
                                "class is from css_utilities."
                                "classify_orbit(q, e, i). first_obs / "
                                "last_obs / arc / n_obs come from the "
                                "daily-refreshed obs_summary matview. "
                                "Names come from minor_planet_names.",
                                className="subtext",
                                style={"fontSize": "14px",
                                       "marginBottom": "12px"}),

                            # Snapshot stats — count of NEOs in
                            # any source vs all six. Computed once at
                            # module load (rebuilt on dashboard
                            # restart, which happens daily after the
                            # 06:00 MST refresh, so freshness matches
                            # the underlying source_membership data).
                            html.Div(
                                id="consensus-snapshot-stats",
                                className="subtext",
                                style={"fontSize": "13px",
                                       "marginBottom": "12px"},
                                children=_consensus_snapshot_text(),
                            ),

                            # Filter controls in four columns:
                            #   1. Hide-all-six toggle + buttons
                            #   2. Per-source three-way radios
                            #   3. Per-class radios + Numbered
                            #   4. Numeric and date ranges, stacked.
                            html.Div(
                                style={"display": "flex", "gap": "30px",
                                       "marginBottom": "16px",
                                       "flexWrap": "wrap",
                                       "alignItems": "flex-start"},
                                children=[
                                    # ── Col 1: hide-all + buttons + date ranges
                                    html.Div(
                                        style={"alignSelf": "flex-start",
                                               "display": "flex",
                                               "flexDirection": "column",
                                               "gap": "8px",
                                               "minWidth": "260px"},
                                        children=[
                                            dcc.Checklist(
                                                id="consensus-filter",
                                                options=[
                                                    {"label":
                                                     " Hide all-six-agree "
                                                     "(disagreements only)",
                                                     "value": "hide_all"},
                                                ],
                                                value=["hide_all"],
                                                labelStyle={
                                                    **RADIO_LABEL_STYLE,
                                                    "fontSize": "12px"},
                                            ),
                                            html.Button(
                                                "All-six consensus",
                                                id="consensus-preset-all",
                                                n_clicks=0,
                                                style=DOWNLOAD_BTN_STYLE,
                                                title=(
                                                    "Set every source "
                                                    "to Include and "
                                                    "untoggle the "
                                                    "disagreements "
                                                    "filter — strict "
                                                    "all-six-agree "
                                                    "set")),
                                            html.Button(
                                                "Reset to defaults",
                                                id="consensus-reset",
                                                n_clicks=0,
                                                style=DOWNLOAD_BTN_STYLE,
                                                title=(
                                                    "All filters back "
                                                    "to defaults: "
                                                    "every radio Any, "
                                                    "every range "
                                                    "empty, "
                                                    "disagreements "
                                                    "filter on.")),
                                            html.Div(style={"height":
                                                            "8px"}),
                                            *(
                                                _consensus_date_range(*spec)
                                                for spec in
                                                _CONSENSUS_DATE_RANGES
                                            ),
                                        ],
                                    ),
                                    # ── Col 2: source radios
                                    html.Div(
                                        style={"flex": "0 1 320px",
                                               "minWidth": "300px"},
                                        children=[
                                            html.Label(
                                                "Filter by source",
                                                style={**LABEL_STYLE,
                                                       "fontWeight":
                                                           "600"}),
                                            *(
                                                _consensus_source_row(
                                                    s,
                                                    _CONSENSUS_SOURCE_LABELS[s])
                                                for s in
                                                _CONSENSUS_SOURCES
                                            ),
                                        ],
                                    ),
                                    # ── Col 3: class radios + Numbered/Named
                                    html.Div(
                                        style={"flex": "0 1 260px",
                                               "minWidth": "240px"},
                                        children=[
                                            html.Label(
                                                "Filter by class",
                                                style={**LABEL_STYLE,
                                                       "fontWeight":
                                                           "600"}),
                                            *(
                                                _consensus_class_row(
                                                    c, label)
                                                for c, label in
                                                _CONSENSUS_CLASSES
                                            ),
                                            _consensus_bool_row(
                                                "consensus-numbered",
                                                "Numbered"),
                                            _consensus_bool_row(
                                                "consensus-named",
                                                "Named"),
                                        ],
                                    ),
                                    # ── Col 4: numeric ranges, stacked
                                    html.Div(
                                        style={"flex": "0 1 240px",
                                               "minWidth": "230px",
                                               "display": "flex",
                                               "flexDirection": "column"},
                                        children=[
                                            html.Label(
                                                "Filter by range",
                                                style={**LABEL_STYLE,
                                                       "fontWeight":
                                                           "600"}),
                                            *(
                                                _consensus_num_range(*spec)
                                                for spec in
                                                _CONSENSUS_NUM_RANGES
                                            ),
                                        ],
                                    ),
                                    # ── Col 5: misc filters that don't
                                    # fit into source / class / range /
                                    # date.  Currently the alias radio
                                    # (3-state any / is alias / has
                                    # alias); future additions like a
                                    # disc_by free-text or single-site
                                    # toggle would land here.
                                    html.Div(
                                        style={"flex": "0 1 240px",
                                               "minWidth": "230px",
                                               "display": "flex",
                                               "flexDirection": "column"},
                                        children=[
                                            html.Label(
                                                "Misc. filters",
                                                style={**LABEL_STYLE,
                                                       "fontWeight":
                                                           "600"}),
                                            html.Div(
                                                style={
                                                    "display": "flex",
                                                    "alignItems":
                                                        "center",
                                                    "gap": "10px",
                                                    "marginBottom":
                                                        "3px",
                                                    "flexWrap":
                                                        "nowrap",
                                                    "whiteSpace":
                                                        "nowrap"},
                                                children=[
                                                    html.Span(
                                                        "Alias",
                                                        style={
                                                            **LABEL_STYLE,
                                                            "minWidth":
                                                                "85px",
                                                            "flexShrink":
                                                                "0"}),
                                                    dcc.RadioItems(
                                                        id="consensus-"
                                                           "alias-"
                                                           "filter",
                                                        options=[
                                                            {"label":
                                                                " Any",
                                                             "value":
                                                                "any"},
                                                            {"label":
                                                                " Is alias",
                                                             "value":
                                                                "is"},
                                                            {"label":
                                                                " Has alias",
                                                             "value":
                                                                "has"},
                                                        ],
                                                        value="any",
                                                        inline=True,
                                                        labelStyle={
                                                            "marginRight":
                                                                "8px",
                                                            "fontSize":
                                                                "12px"},
                                                        inputStyle={
                                                            "marginRight":
                                                                "2px"},
                                                    ),
                                                ],
                                            ),
                                            # Discovery-station filter:
                                            # exact match on the MPC
                                            # obscode (e.g. "G45",
                                            # "C51", "X05").  Empty
                                            # means "any station".
                                            html.Div(
                                                style={
                                                    "display": "flex",
                                                    "alignItems":
                                                        "center",
                                                    "gap": "10px",
                                                    "marginBottom":
                                                        "3px",
                                                    "flexWrap":
                                                        "nowrap",
                                                    "whiteSpace":
                                                        "nowrap"},
                                                children=[
                                                    html.Span(
                                                        "Disc by",
                                                        style={
                                                            **LABEL_STYLE,
                                                            "minWidth":
                                                                "85px",
                                                            "flexShrink":
                                                                "0"}),
                                                    dcc.Input(
                                                        id="consensus-"
                                                           "disc-by",
                                                        type="text",
                                                        placeholder=(
                                                            "G45, C51, "
                                                            "X05, …"),
                                                        debounce=True,
                                                        style={
                                                            "width":
                                                                "110px",
                                                            "fontSize":
                                                                "12px",
                                                            "padding":
                                                                "3px 6px"},
                                                    ),
                                                ],
                                            ),
                                            # Arc-length class filter,
                                            # matched to the upset
                                            # overlay's bins.
                                            html.Div(
                                                style={
                                                    "display": "flex",
                                                    "alignItems":
                                                        "center",
                                                    "gap": "10px",
                                                    "marginBottom":
                                                        "3px",
                                                    "flexWrap":
                                                        "nowrap",
                                                    "whiteSpace":
                                                        "nowrap"},
                                                children=[
                                                    html.Span(
                                                        "Arc",
                                                        style={
                                                            **LABEL_STYLE,
                                                            "minWidth":
                                                                "85px",
                                                            "flexShrink":
                                                                "0"}),
                                                    dcc.Dropdown(
                                                        id="consensus-"
                                                           "arc-class",
                                                        options=[
                                                            {"label":
                                                                "Any",
                                                             "value":
                                                                "any"},
                                                            {"label":
                                                                "< 3 h",
                                                             "value":
                                                                "lt3h"},
                                                            {"label":
                                                                "3–6 h",
                                                             "value":
                                                                "3to6h"},
                                                            {"label":
                                                                "6–12 h",
                                                             "value":
                                                                "6to12h"},
                                                            {"label":
                                                                "12 h – 1 d",
                                                             "value":
                                                                "12hto1d"},
                                                            {"label":
                                                                "1–30 d",
                                                             "value":
                                                                "1to30d"},
                                                            {"label":
                                                                "30 d – 1 yr",
                                                             "value":
                                                                "30dto1y"},
                                                            {"label":
                                                                "≥ 1 yr",
                                                             "value":
                                                                "ge1y"},
                                                        ],
                                                        value="any",
                                                        clearable=False,
                                                        style={
                                                            "width":
                                                                "180px",
                                                            "fontSize":
                                                                "12px"},
                                                    ),
                                                ],
                                            ),
                                            # Precise arc range in hours.
                                            # Power-user lever for the
                                            # sub-day discoveries the
                                            # dropdown bins above only
                                            # approximate.  Empty min /
                                            # max means "no constraint
                                            # on that side"; both empty
                                            # leaves the filter off.
                                            html.Div(
                                                style={
                                                    "display": "flex",
                                                    "alignItems":
                                                        "center",
                                                    "gap": "10px",
                                                    "marginBottom":
                                                        "3px",
                                                    "flexWrap":
                                                        "nowrap",
                                                    "whiteSpace":
                                                        "nowrap"},
                                                children=[
                                                    html.Span(
                                                        "Arc (hr)",
                                                        style={
                                                            **LABEL_STYLE,
                                                            "minWidth":
                                                                "85px",
                                                            "flexShrink":
                                                                "0"}),
                                                    dcc.Input(
                                                        id="consensus-"
                                                           "arc-hr-min",
                                                        type="number",
                                                        placeholder="min",
                                                        min=0,
                                                        step=0.1,
                                                        debounce=True,
                                                        style={
                                                            "width": "70px",
                                                            "fontSize":
                                                                "12px",
                                                            "padding":
                                                                "3px 6px"},
                                                    ),
                                                    html.Span("to",
                                                              style={
                                                                "fontSize":
                                                                  "12px"}),
                                                    dcc.Input(
                                                        id="consensus-"
                                                           "arc-hr-max",
                                                        type="number",
                                                        placeholder="max",
                                                        min=0,
                                                        step=0.1,
                                                        debounce=True,
                                                        style={
                                                            "width": "70px",
                                                            "fontSize":
                                                                "12px",
                                                            "padding":
                                                                "3px 6px"},
                                                    ),
                                                ],
                                            ),
                                            # Site-class (n_stns) filter:
                                            # ≤2 = effectively single-
                                            # site detection; ≥3 = a
                                            # multi-facility confirmed
                                            # track.  Filter powered by
                                            # obs_summary.n_stns (added
                                            # to the matview alongside
                                            # this commit).
                                            html.Div(
                                                style={
                                                    "display": "flex",
                                                    "alignItems":
                                                        "center",
                                                    "gap": "10px",
                                                    "marginBottom":
                                                        "3px",
                                                    "flexWrap":
                                                        "nowrap",
                                                    "whiteSpace":
                                                        "nowrap"},
                                                children=[
                                                    html.Span(
                                                        "Sites",
                                                        style={
                                                            **LABEL_STYLE,
                                                            "minWidth":
                                                                "85px",
                                                            "flexShrink":
                                                                "0"}),
                                                    dcc.RadioItems(
                                                        id="consensus-"
                                                           "site-class",
                                                        options=[
                                                            {"label":
                                                                " Any",
                                                             "value":
                                                                "any"},
                                                            {"label":
                                                                " Single-site (≤2)",
                                                             "value":
                                                                "single"},
                                                            {"label":
                                                                " Multi (≥3)",
                                                             "value":
                                                                "multi"},
                                                        ],
                                                        value="any",
                                                        inline=True,
                                                        labelStyle={
                                                            "marginRight":
                                                                "8px",
                                                            "fontSize":
                                                                "12px"},
                                                        inputStyle={
                                                            "marginRight":
                                                                "2px"},
                                                    ),
                                                ],
                                            ),
                                        ],
                                    ),
                                ],
                            ),

                            # Live count
                            html.Div(
                                id="consensus-count",
                                style={"fontSize": "16px",
                                       "fontWeight": "600",
                                       "marginBottom": "4px"}),

                            # Disagreement breakdown bar — horizontal
                            # stacked, one segment per "Missing X" /
                            # "Only in X" / "Mixed" disagreement
                            # category. Updates with the current
                            # filter so you can ask "of Apollos in
                            # the all-six set, who disagrees about
                            # what?" Empty when the current view has
                            # no disagreements.
                            dcc.Graph(
                                id="consensus-breakdown",
                                config={"displayModeBar": False,
                                        "staticPlot": False},
                                style={"height": "60px",
                                       "marginBottom": "2px"},
                            ),
                            # Inline legend for the breakdown bar.
                            html.Div(
                                className="subtext",
                                style={"fontSize": "11px",
                                       "marginBottom": "8px",
                                       "display": "flex", "gap": "16px",
                                       "flexWrap": "wrap",
                                       "alignItems": "center"},
                                children=[
                                    html.Span([
                                        html.Span(style={
                                            "display": "inline-block",
                                            "width": "12px",
                                            "height": "10px",
                                            "background": "#1f77b4",
                                            "marginRight": "5px",
                                            "verticalAlign": "middle"}),
                                        "Solid: this source is the "
                                        "lone holdout (5 of 6 include)",
                                    ]),
                                    html.Span([
                                        html.Span(style={
                                            "display": "inline-block",
                                            "width": "12px",
                                            "height": "10px",
                                            "background": (
                                                "repeating-linear-"
                                                "gradient(45deg,"
                                                "#1f77b4,#1f77b4 3px,"
                                                "transparent 3px,"
                                                "transparent 6px)"),
                                            "marginRight": "5px",
                                            "verticalAlign": "middle"}),
                                        "Hatched: only this source "
                                        "has it (1 of 6 include)",
                                    ]),
                                    html.Span([
                                        html.Span(style={
                                            "display": "inline-block",
                                            "width": "12px",
                                            "height": "10px",
                                            "background": "#7f7f7f",
                                            "marginRight": "5px",
                                            "verticalAlign": "middle"}),
                                        "Gray: 2–4 sources disagree",
                                    ]),
                                ],
                            ),

                            # Color-overlay radio for plot #2.  Geometry
                            # (one column per pattern, dot matrix below)
                            # is unchanged; the radio chooses what each
                            # column's stack is broken up by.  Default
                            # "Pattern" preserves the original
                            # consensus-gradient single bar.
                            html.Div(
                                style={"display": "flex",
                                       "gap": "10px",
                                       "alignItems": "center",
                                       "flexWrap": "wrap",
                                       "marginBottom": "4px",
                                       "fontSize": "12px"},
                                children=[
                                    html.Span(
                                        "Color overlay:",
                                        className="subtext",
                                        style={"fontWeight": "600"}),
                                    dcc.RadioItems(
                                        id="consensus-upset-color",
                                        options=_UPSET_OVERLAY_OPTIONS,
                                        value="pattern",
                                        inline=True,
                                        labelStyle={
                                            "marginRight": "12px",
                                            "fontSize": "12px"},
                                        inputStyle={
                                            "marginRight": "4px"},
                                    ),
                                    # Mixed-sources toggle: adds a single
                                    # aggregated "Mixed (2-4 sources)"
                                    # column on the right of plot #2.
                                    # Geometry of the individual columns
                                    # is unchanged; the Mixed bin is
                                    # additive / informational.
                                    dcc.Checklist(
                                        id="consensus-upset-mixed",
                                        options=[{
                                            "label": " Show Mixed (2–4) bin",
                                            "value": "show",
                                        }],
                                        value=[],
                                        inline=True,
                                        style={"marginLeft": "12px"},
                                        labelStyle={"fontSize": "12px"},
                                        inputStyle={"marginRight": "4px"},
                                    ),
                                    # Rare-patterns toggle: adds a
                                    # separate "Rare (rank > 15)" bin
                                    # to the right of Mixed.  Distinct
                                    # from Mixed -- this is the long-
                                    # tail-by-rank, not by source-type.
                                    dcc.Checklist(
                                        id="consensus-upset-rare",
                                        options=[{
                                            "label": " Show Rare (rank >15) bin",
                                            "value": "show",
                                        }],
                                        value=[],
                                        inline=True,
                                        style={"marginLeft": "6px"},
                                        labelStyle={"fontSize": "12px"},
                                        inputStyle={"marginRight": "4px"},
                                    ),
                                    # Tab-local plot-height radio for
                                    # plot #2.  The banner's "Plot height"
                                    # uses 500/700/900 px (full-page
                                    # plots) which is far too tall for
                                    # an UpSet at this scale, so a
                                    # tab-local radio is the better fit.
                                    html.Span(
                                        "Height:",
                                        className="subtext",
                                        style={"fontWeight": "600",
                                               "marginLeft": "12px"}),
                                    dcc.RadioItems(
                                        id="consensus-upset-height",
                                        options=[
                                            {"label": " S", "value": "280"},
                                            {"label": " M", "value": "400"},
                                            {"label": " L", "value": "560"},
                                        ],
                                        value="400",
                                        inline=True,
                                        labelStyle={
                                            "marginRight": "6px",
                                            "fontSize": "12px"},
                                        inputStyle={"marginRight": "3px"},
                                    ),
                                ],
                            ),

                            # UpSet plot — top bar per intersection
                            # pattern (sorted descending), bottom dot
                            # matrix showing which sources participate
                            # in each pattern. Same df as the table
                            # and breakdown, so it tracks the filter.
                            dcc.Graph(
                                id="consensus-upset",
                                config={"displayModeBar": False},
                                # No fixed height -- the height radio
                                # above drives the figure's intrinsic
                                # height, and the wrapper grows to fit.
                                style={"marginBottom": "12px"},
                            ),

                            # Click-to-filter overlay chip.  Populated
                            # when the user clicks a colored segment or
                            # the Mixed bar; cleared by the chip's own
                            # Clear button, by switching the color
                            # overlay (categories don't translate), or
                            # by the snap-any / snap-all banner buttons.
                            dcc.Store(
                                id="consensus-overlay-filter",
                                data=None,
                            ),
                            html.Div(
                                id="consensus-overlay-chip",
                                style={"display": "none"},
                                children=[
                                    html.Span(
                                        id="consensus-overlay-chip-text",
                                        style={
                                            "backgroundColor":
                                                "rgba(91,141,239,0.18)",
                                            "border":
                                                "1px solid #5b8def",
                                            "padding": "2px 10px",
                                            "borderRadius": "10px",
                                            "fontSize": "11px"},
                                    ),
                                    html.Button(
                                        "✕ Clear plot filter",
                                        id="consensus-overlay-clear",
                                        n_clicks=0,
                                        style={
                                            "padding": "2px 10px",
                                            "marginLeft": "8px",
                                            "fontSize": "11px",
                                            "cursor": "pointer",
                                            "fontFamily": "sans-serif"},
                                    ),
                                ],
                            ),

                            # Download buttons
                            html.Div(
                                style={"display": "flex", "gap": "10px",
                                       "alignItems": "center",
                                       "marginBottom": "12px",
                                       "flexWrap": "wrap"},
                                children=[
                                    html.Button(
                                        "Download designations",
                                        id="consensus-btn-download-desigs",
                                        n_clicks=0,
                                        style=DOWNLOAD_BTN_STYLE,
                                        title=("Plain text, one primary "
                                               "designation per line, "
                                               "for the current table.")),
                                    # Packed-form toggle for the
                                    # designation download.  Default
                                    # off = unpacked primary
                                    # provisional (the canonical form
                                    # used everywhere in the schema).
                                    # On = packed permanent for
                                    # numbered NEOs (e.g. "00433" for
                                    # Eros, "~0fr6" for permid >=
                                    # 620000) and packed provisional
                                    # for unnumbered (e.g. "K24Y04R"
                                    # for 2024 YR4).
                                    dcc.Checklist(
                                        id="consensus-dl-packed",
                                        options=[{"label":
                                                    " packed format",
                                                  "value": "packed"}],
                                        value=[],
                                        inline=True,
                                        style={"fontSize": "12px"},
                                        labelStyle={"fontSize": "12px"},
                                        inputStyle={
                                            "marginRight": "3px"},
                                    ),
                                    html.Button(
                                        "Download NEA.txt subset",
                                        id="consensus-btn-download-nea",
                                        n_clicks=0,
                                        style=DOWNLOAD_BTN_STYLE,
                                        title=("Original NEA.txt MPCORB "
                                               "lines for those "
                                               "displayed objects that "
                                               "appear in MPC's NEA.txt. "
                                               "Objects not in NEA.txt "
                                               "are skipped (count "
                                               "noted in a header "
                                               "comment).")),
                                ],
                            ),
                            dcc.Download(id="consensus-download"),

                            # Above-the-table controls: navigation
                            # search + global "Open external in:" picker.
                            # The search box narrows the table to rows
                            # whose primary_desig / permid / iau_name
                            # match the typed string (case-insensitive,
                            # space-tolerant).  The picker drives the
                            # per-row "↗" markdown link column.
                            html.Div(
                                style={"display": "flex", "gap": "16px",
                                       "alignItems": "center",
                                       "marginBottom": "8px",
                                       "fontSize": "12px",
                                       "flexWrap": "wrap"},
                                children=[
                                    html.Span(
                                        "Find:",
                                        className="subtext",
                                        style={"fontWeight": "600"}),
                                    dcc.Input(
                                        id="consensus-search",
                                        type="text",
                                        placeholder=(
                                            "designation / number / "
                                            "name (e.g. 2004 MN4, "
                                            "99942, Apophis)"),
                                        debounce=True,
                                        style={"width": "320px",
                                               "fontSize": "12px",
                                               "padding": "3px 8px"},
                                    ),
                                    html.Span(
                                        "Open external links in:",
                                        className="subtext",
                                        style={"fontWeight": "600",
                                               "marginLeft": "12px"}),
                                    dcc.Dropdown(
                                        id="consensus-external-target",
                                        options=[
                                            {"label": label, "value": tid}
                                            for tid, label in
                                            _EXTERNAL_TARGETS
                                        ],
                                        value=_EXTERNAL_TARGETS_DEFAULT,
                                        clearable=False,
                                        style={"width": "200px",
                                               "fontSize": "12px"},
                                    ),
                                ],
                            ),

                            # Result table — declared once in the
                            # layout so updates only mutate `data` and
                            # `page_current` props, never replace the
                            # component. Avoids React-reconciliation
                            # weirdness where a "new" DataTable with
                            # the same id retains stale client state.
                            dash_table.DataTable(
                                id="consensus-table",
                                columns=_CONSENSUS_TABLE_COLUMNS,
                                data=[],
                                page_size=50,
                                page_current=0,
                                sort_action="native",
                                filter_action="native",
                                # Open all per-row markdown links in a
                                # new tab so users don't lose their
                                # filter state.
                                markdown_options={
                                    "link_target": "_blank"},
                                style_table={"overflowX": "auto"},
                                style_cell={
                                    "fontFamily": "sans-serif",
                                    "fontSize": "12px",
                                    "padding": "4px 8px",
                                    "textAlign": "left",
                                    "backgroundColor": "transparent",
                                    "color": "inherit",
                                    "borderColor":
                                        "var(--hr-color, #ccc)",
                                },
                                style_header={
                                    "fontWeight": "600",
                                    "backgroundColor":
                                        "var(--paper-bg, #f5f5f5)",
                                    "color": "inherit",
                                    "borderBottom":
                                        "2px solid var(--hr-color, #999)",
                                },
                                style_filter={
                                    "backgroundColor": "transparent",
                                    "color": "inherit",
                                },
                                style_data_conditional=[
                                    {"if": {"column_id": col,
                                            "filter_query":
                                                f"{{{col}}} = '✓'"},
                                     "backgroundColor":
                                         "rgba(70, 140, 70, 0.18)"}
                                    for col in _CONSENSUS_TABLE_BOOL_COLS
                                ],
                            ),

                            # Histogram strip below the table — one per
                            # upset-overlay dimension.  Same bins, same
                            # palettes; the histograms reflect the
                            # current filtered df so they always agree
                            # with the table contents.
                            html.Div(
                                style={"marginTop": "16px",
                                       "fontSize": "11px"},
                                children=[
                                    html.Span(
                                        "Distribution of the current "
                                        "selection across the upset "
                                        "overlay dimensions:",
                                        className="subtext",
                                        style={"display": "block",
                                               "marginBottom": "4px",
                                               "fontWeight": "600"}),
                                    dcc.Graph(
                                        id="consensus-histograms",
                                        config={"displayModeBar": False},
                                        style={"marginBottom": "8px"},
                                    ),
                                ],
                            ),

                            # Heatmap: discovery station × source-
                            # membership pattern.  Same patterns as
                            # plot #2's columns (P1..PN); rows are the
                            # top-N disc_by stations + Other +
                            # (unknown).  Cell color = count of NEOs
                            # at that intersection.  Surfaces the audit
                            # story at a glance (G45 row heavy on the
                            # missing-only-NF column, C51 heavy on the
                            # mpc_orbits-only column, etc.).
                            html.Div(
                                style={"marginTop": "12px",
                                       "fontSize": "11px"},
                                children=[
                                    html.Span(
                                        "Discovery station × source-"
                                        "membership pattern:",
                                        className="subtext",
                                        style={"display": "block",
                                               "marginBottom": "4px",
                                               "fontWeight": "600"}),
                                    dcc.Graph(
                                        id="consensus-pattern-heatmap",
                                        config={"displayModeBar": False},
                                        style={"marginBottom": "8px"},
                                    ),
                                ],
                            ),
                        ]),
                    ],
                )] if _RND else []),

                # ━━━ Tab 1: Discovery by Year ━━━━━━━━━━━━━━━━━━━━━━━━
                dcc.Tab(
                    label="Discoveries by Year",
                    value="tab-discovery",
                    className="nav-tab",
                    selected_className="nav-tab--selected",
                    children=[
                        html.Div(style={"paddingTop": "15px"}, children=[
                            # Controls row
                            html.Div(
                                style={"display": "flex", "gap": "30px",
                                        "flexWrap": "wrap",
                                        "marginBottom": "15px"},
                                children=[
                                    html.Div(
                                        style={"flex": "1",
                                               "minWidth": "300px"},
                                        children=[
                                            html.Label("Year Range",
                                                       style=LABEL_STYLE),
                                            dcc.RangeSlider(
                                                id="year-range",
                                                min=year_min, max=year_max,
                                                value=[1995, year_max],
                                                marks={
                                                    y: {"label": str(y)}
                                                    for y in range(
                                                        year_min,
                                                        year_max + 1, 5)
                                                },
                                                tooltip={
                                                    "placement": "bottom",
                                                    "always_visible":
                                                        False},
                                            ),
                                        ],
                                    ),
                                    html.Div(children=[
                                        html.Label("Size class",
                                                   style=LABEL_STYLE),
                                        dcc.Dropdown(
                                            id="size-filter",
                                            options=(
                                                [{"label": "All sizes",
                                                  "value": "all"},
                                                 {"label": "Split sizes",
                                                  "value": "split"}]
                                                + [{"label": l, "value": l}
                                                   for l, _, _ in H_BINS]
                                            ),
                                            value="split",
                                            clearable=False,
                                            style={"width": "270px"},
                                        ),
                                    ]),
                                    html.Div(children=[
                                        html.Label("View",
                                                   style=LABEL_STYLE),
                                        dcc.RadioItems(
                                            id="cumulative-toggle",
                                            options=[
                                                {"label": " Per year",
                                                 "value": "annual"},
                                                {"label": " Cumulative",
                                                 "value": "cumulative"},
                                            ],
                                            value="annual",
                                            inline=True,
                                            style=RADIO_STYLE,
                                            labelStyle=RADIO_LABEL_STYLE,
                                        ),
                                    ]),
                                    html.Div(
                                        style={"alignSelf": "flex-end"},
                                        children=[
                                            html.Button(
                                                "Download CSV",
                                                id="btn-download-discovery",
                                                n_clicks=0,
                                                style=DOWNLOAD_BTN_STYLE,
                                            ),
                                        ],
                                    ),
                                ],
                            ),
                            # Main chart
                            dcc.Graph(id="discovery-bar",
                                      config=GRAPH_CONFIG),
                            # Secondary row
                            html.Div(
                                style={"display": "flex", "gap": "20px",
                                        "flexWrap": "wrap"},
                                children=[
                                    dcc.Graph(
                                        id="size-histogram",
                                        style={"flex": "1",
                                               "minWidth": "400px",
                                               "height": "350px"},
                                        config=GRAPH_CONFIG),
                                    dcc.Graph(
                                        id="top-stations-table",
                                        style={"flex": "1",
                                               "minWidth": "400px",
                                               "height": "350px"},
                                        config=GRAPH_CONFIG),
                                ],
                            ),
                        ]),
                    ],
                ),
                # ━━━ Tab 2: Size Distribution vs. NEOMOD3 ━━━━━━━━━━━
                dcc.Tab(
                    label="Size Distribution vs. NEOMOD3",
                    value="tab-neomod",
                    className="nav-tab",
                    selected_className="nav-tab--selected",
                    children=[
                        html.Div(style={"paddingTop": "15px"}, children=[
                            # Discovery years — full width
                            html.Div(
                                style={"marginBottom": "10px"},
                                children=[
                                    html.Label("Discovery years",
                                               style=LABEL_STYLE),
                                    dcc.RangeSlider(
                                        id="h-year-range",
                                        min=year_min,
                                        max=year_max,
                                        value=[year_min, year_max],
                                        marks={
                                            y: {"label": str(y)}
                                            for y in range(
                                                year_min,
                                                year_max + 1, 10)
                                        },
                                        tooltip={
                                            "placement": "bottom",
                                            "always_visible": False},
                                    ),
                                ],
                            ),
                            # Controls row
                            html.Div(
                                style={"display": "flex", "gap": "20px",
                                        "flexWrap": "wrap",
                                        "alignItems": "flex-end",
                                        "marginBottom": "10px"},
                                children=[
                                    html.Div(
                                        style={"flex": "1",
                                               "minWidth": "300px"},
                                        children=[
                                            html.Label("H range",
                                                       style=LABEL_STYLE),
                                            dcc.RangeSlider(
                                                id="h-range",
                                                min=15.25, max=27.75,
                                                value=[16.25, 22.75],
                                                step=0.5,
                                                marks={
                                                    h: {"label": str(h)}
                                                    for h in range(16, 28)
                                                },
                                                tooltip={
                                                    "placement": "bottom",
                                                    "always_visible":
                                                        False},
                                            ),
                                        ],
                                    ),
                                    html.Div(children=[
                                        html.Label("Y scale",
                                                   style=LABEL_STYLE),
                                        dcc.RadioItems(
                                            id="h-yscale",
                                            options=[
                                                {"label": " Log",
                                                 "value": "log"},
                                                {"label": " Linear",
                                                 "value": "linear"},
                                            ],
                                            value="linear",
                                            inline=True,
                                            style=RADIO_STYLE,
                                            labelStyle=RADIO_LABEL_STYLE,
                                        ),
                                    ]),
                                    html.Div(children=[
                                        html.Label("Mode",
                                                   style=LABEL_STYLE),
                                        dcc.RadioItems(
                                            id="h-mode",
                                            options=[
                                                {"label": " Differential",
                                                 "value": "diff"},
                                                {"label": " Cumulative",
                                                 "value": "cumul"},
                                            ],
                                            value="cumul",
                                            inline=True,
                                            style=RADIO_STYLE,
                                            labelStyle=RADIO_LABEL_STYLE,
                                        ),
                                    ]),
                                    html.Div(children=[
                                        html.Label("Size lines",
                                                   style=LABEL_STYLE),
                                        dcc.RadioItems(
                                            id="size-mapping",
                                            options=[
                                                {"label": " Standard "
                                                 "(p\u1D65=0.14)",
                                                 "value": "standard"},
                                                {"label": " NEOMOD3 "
                                                 "(variable p\u1D65)",
                                                 "value": "neomod3"},
                                            ],
                                            value="neomod3",
                                            inline=True,
                                            style=RADIO_STYLE,
                                            labelStyle=RADIO_LABEL_STYLE,
                                        ),
                                    ]),
                                    html.Div(
                                        children=[
                                            dcc.Checklist(
                                                id="comp-labels-toggle",
                                                options=[
                                                    {"label": " Show "
                                                     "% labels",
                                                     "value": "show"}],
                                                value=["show"],
                                                style=RADIO_STYLE,
                                                labelStyle=
                                                    RADIO_LABEL_STYLE,
                                            ),
                                        ],
                                        style={"alignSelf": "flex-end"},
                                    ),
                                    html.Div(
                                        style={"alignSelf": "flex-end"},
                                        children=[
                                            html.Button(
                                                "Download CSV",
                                                id="btn-download-neomod",
                                                n_clicks=0,
                                                style=DOWNLOAD_BTN_STYLE,
                                            ),
                                        ],
                                    ),
                                ],
                            ),
                            # Distribution chart
                            dcc.Graph(id="h-distribution",
                                      config=GRAPH_CONFIG),
                            html.P(
                                "Half-magnitude bins (Nesvorny et al. "
                                "2024, Icarus 411). Solid bars = "
                                "discovered NEOs; outlined bars stacked "
                                "on top = estimated undiscovered "
                                "(NEOMOD3 total minus discovered); "
                                "line = per-bin completeness.",
                                className="subtext",
                                style={"fontFamily": "sans-serif",
                                       "marginTop": "6px"},
                            ),
                            # ── NEOMOD3 reference table ──────────────
                            html.Hr(
                                style={"margin": "30px 0 20px 0"}),
                            html.H2(
                                "NEOMOD3 Population Model Reference",
                                style={"fontFamily": "sans-serif",
                                       "marginBottom": "5px"},
                            ),
                            html.P(
                                "Nesvorny et al. 2024, Icarus 411, "
                                "Table 3. Half-magnitude bins with "
                                "estimated population, 1\u03C3 bounds, "
                                "and current discovery completeness "
                                "from MPC database.",
                                className="subtext",
                                style={"fontFamily": "sans-serif",
                                       "marginTop": "0"},
                            ),
                            dcc.Graph(id="neomod3-table",
                                      config=GRAPH_CONFIG),
                        ]),
                    ],
                ),
                # ━━━ Tab 3: Multi-survey Comparison ━━━━━━━━━━━━━━━━━
                dcc.Tab(
                    label="Multi-survey Comparison",
                    value="tab-comparison",
                    className="nav-tab",
                    selected_className="nav-tab--selected",
                    children=[
                        html.Div(style={"paddingTop": "15px"}, children=[
                            # Year slider — full width
                            html.Div(
                                style={"marginBottom": "10px"},
                                children=[
                                    html.Label("Discovery years",
                                               style=LABEL_STYLE),
                                    dcc.RangeSlider(
                                        id="comp-year-range",
                                        min=year_min,
                                        max=year_max,
                                        value=[2004, year_max],
                                        marks={
                                            y: {"label": str(y)}
                                            for y in range(
                                                year_min,
                                                year_max + 1, 5)
                                        },
                                        tooltip={
                                            "placement": "bottom",
                                            "always_visible": False},
                                    ),
                                ],
                            ),
                            # Controls row
                            html.Div(
                                style={"display": "flex", "gap": "20px",
                                        "flexWrap": "wrap",
                                        "alignItems": "flex-end",
                                        "marginBottom": "15px"},
                                children=[
                                    html.Div(children=[
                                        html.Label("Size class",
                                                   style=LABEL_STYLE),
                                        dcc.Dropdown(
                                            id="comp-size-filter",
                                            options=(
                                                [{"label": "All sizes",
                                                  "value": "all"}]
                                                + [{"label": l,
                                                    "value": l}
                                                   for l, _, _ in H_BINS]
                                            ),
                                            value="all",
                                            clearable=False,
                                            style={"width": "270px"},
                                        ),
                                    ]),
                                    html.Div(children=[
                                        html.Label("Surveys for Venn "
                                                   "(max 3)",
                                                   style=LABEL_STYLE),
                                        dcc.Dropdown(
                                            id="comp-survey-select",
                                            options=(
                                                [{"label": p, "value": p}
                                                 for p in PROJECT_ORDER
                                                 if p not in _BOTTOM_SURVEYS]
                                                + [{"label": "\u2500" * 20,
                                                    "value": "_sep",
                                                    "disabled": True}]
                                                + [{"label": p, "value": p}
                                                   for p in _BOTTOM_ORDER]
                                            ),
                                            value=["Catalina Survey",
                                                   "Pan-STARRS",
                                                   "ATLAS"],
                                            multi=True,
                                            style={"width": "350px"},
                                        ),
                                    ]),
                                    html.Div(children=[
                                        html.Label("Precovery",
                                                   style=LABEL_STYLE),
                                        dcc.RadioItems(
                                            id="comp-precovery",
                                            options=[
                                                {"label":
                                                    " Post-discovery",
                                                 "value": "post_only"},
                                                {"label":
                                                    " Include precoveries",
                                                 "value": "include"},
                                            ],
                                            value="post_only",
                                            inline=True,
                                            style=RADIO_STYLE,
                                            labelStyle=
                                                RADIO_LABEL_STYLE,
                                        ),
                                    ]),
                                    html.Div(children=[
                                        html.Label("Apparition window",
                                                   style=LABEL_STYLE),
                                        dcc.Dropdown(
                                            id="comp-window",
                                            options=[
                                                {"label": "\u00b150 days",
                                                 "value": 50},
                                                {"label": "\u00b1100 days",
                                                 "value": 100},
                                                {"label": "\u00b1150 days",
                                                 "value": 150},
                                                {"label": "\u00b1200 days",
                                                 "value": 200},
                                            ],
                                            value=200,
                                            clearable=False,
                                            style={"width": "130px"},
                                        ),
                                    ]),
                                    html.Div(children=[
                                        html.Label(
                                            "Metric (reach chart)",
                                            style=LABEL_STYLE),
                                        dcc.RadioItems(
                                            id="comp-metric",
                                            options=[
                                                {"label": " NEOs",
                                                 "value": "neos"},
                                                {"label": " Tracklets",
                                                 "value": "tracklets"},
                                                {"label": " Obs",
                                                 "value":
                                                    "observations"},
                                            ],
                                            value="neos",
                                            inline=True,
                                            style=RADIO_STYLE,
                                            labelStyle=
                                                RADIO_LABEL_STYLE,
                                        ),
                                    ]),
                                    html.Div(children=[
                                        html.Label("Group by",
                                                   style=LABEL_STYLE),
                                        dcc.RadioItems(
                                            id="comp-group-mode",
                                            options=[
                                                {"label": " Projects",
                                                 "value": "project"},
                                                {"label": " Stations",
                                                 "value": "station"},
                                            ],
                                            value="project",
                                            inline=True,
                                            style=RADIO_STYLE,
                                            labelStyle=
                                                RADIO_LABEL_STYLE,
                                        ),
                                    ]),
                                    html.Div(children=[
                                        html.Label("Venn labels",
                                                   style=LABEL_STYLE),
                                        dcc.RadioItems(
                                            id="comp-venn-labels",
                                            options=[
                                                {"label": " Counts",
                                                 "value": "counts"},
                                                {"label": " Percentages",
                                                 "value": "pct"},
                                                {"label": " Both",
                                                 "value": "both"},
                                            ],
                                            value="counts",
                                            inline=True,
                                            style=RADIO_STYLE,
                                            labelStyle=
                                                RADIO_LABEL_STYLE,
                                        ),
                                    ]),
                                    html.Div(
                                        style={"alignSelf": "flex-end"},
                                        children=[
                                            html.Button(
                                                "Download CSV",
                                                id="btn-download-comparison",
                                                n_clicks=0,
                                                style=DOWNLOAD_BTN_STYLE,
                                            ),
                                        ],
                                    ),
                                ],
                            ),
                            # MPC codes reference
                            html.Details(
                                style={"marginBottom": "12px",
                                       "fontFamily": "sans-serif",
                                       "fontSize": "12px"},
                                children=[
                                    html.Summary(
                                        "Survey group MPC codes",
                                        style={"cursor": "pointer",
                                               "fontWeight": "bold",
                                               "fontSize": "13px"}),
                                    html.Div(
                                        style={"display": "flex",
                                               "flexWrap": "wrap",
                                               "gap": "8px 24px",
                                               "padding": "8px 0"},
                                        children=[
                                            html.Span(
                                                f"{proj}: "
                                                f"{', '.join(sorted(stns))}",
                                            )
                                            for proj in PROJECT_ORDER
                                            if proj in PROJECT_STATIONS
                                            for stns in
                                                [PROJECT_STATIONS[proj]]
                                        ],
                                    ),
                                ],
                            ),
                            # 2x2 visualization grid + full-width
                            # annual overlap chart
                            dcc.Loading(
                                type="default",
                                children=[
                                    html.Div(
                                        style={
                                            "display": "grid",
                                            "gridTemplateColumns":
                                                "1fr 1fr",
                                            "gap": "10px"},
                                        children=[
                                            dcc.Graph(
                                                id="venn-diagram",
                                                config=GRAPH_CONFIG),
                                            dcc.Graph(
                                                id="survey-reach",
                                                config=GRAPH_CONFIG),
                                            dcc.Graph(
                                                id="pairwise-heatmap",
                                                config=GRAPH_CONFIG),
                                            dcc.Graph(
                                                id="comparison-summary",
                                                config=GRAPH_CONFIG),
                                        ],
                                    ),
                                    dcc.Graph(
                                        id="annual-overlap",
                                        config=GRAPH_CONFIG),
                                    # Station-level annual overlap
                                    html.Div(
                                        style={"marginTop": "15px",
                                               "display": "flex",
                                               "alignItems": "center",
                                               "gap": "10px"},
                                        children=[
                                            html.Label(
                                                "Station detail:",
                                                style={"fontWeight":
                                                       "bold",
                                                       "fontSize":
                                                       "12px"}),
                                            dcc.Dropdown(
                                                id="comp-station-select",
                                                options=[],
                                                value=[],
                                                multi=True,
                                                placeholder=(
                                                    "Select stations "
                                                    "to compare..."),
                                                style={
                                                    "width": "500px"},
                                            ),
                                        ],
                                    ),
                                    dcc.Graph(
                                        id="annual-overlap-station",
                                        config=GRAPH_CONFIG),
                                ],
                            ),
                        ]),
                    ],
                ),
                # ━━━ Follow-up Comparison ━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
                # Per-site (not per-survey) follow-up activity. World map
                # of all MPC obscodes; bar chart of follow-up tracklets
                # per site. Phase 1: discovery-apparition only (reuses
                # apparition_cache). See
                # docs/2026-05-09_followup_comparison_scoping.md.
                dcc.Tab(
                    label="Follow-up Comparison",
                    value="tab-followup-compare",
                    className="nav-tab",
                    selected_className="nav-tab--selected",
                    children=[
                        html.Div(style={"paddingTop": "15px"}, children=[
                            # Year-range slider
                            html.Div(
                                style={"marginBottom": "10px"},
                                children=[
                                    html.Label("Discovery years",
                                               style=LABEL_STYLE),
                                    dcc.RangeSlider(
                                        id="fuc-year-range",
                                        min=year_min,
                                        max=year_max,
                                        value=[2004, year_max],
                                        marks={
                                            y: {"label": str(y)}
                                            for y in range(
                                                year_min,
                                                year_max + 1, 5)
                                        },
                                        tooltip={
                                            "placement": "bottom",
                                            "always_visible": False},
                                    ),
                                ],
                            ),
                            # Controls row
                            html.Div(
                                style={"display": "flex", "gap": "20px",
                                       "flexWrap": "wrap",
                                       "alignItems": "flex-end",
                                       "marginBottom": "15px"},
                                children=[
                                    html.Div(children=[
                                        html.Label("Time scope",
                                                   style=LABEL_STYLE),
                                        dcc.RadioItems(
                                            id="fuc-time-scope",
                                            options=[
                                                {"label":
                                                    " Discovery apparition",
                                                 "value":
                                                    "apparition"},
                                                {"label": " All time",
                                                 "value": "all_time"},
                                                {"label":
                                                    " Recovery only",
                                                 "value": "recovery"},
                                            ],
                                            value="apparition",
                                            inline=True,
                                            style=RADIO_STYLE,
                                            labelStyle=
                                                RADIO_LABEL_STYLE,
                                        ),
                                    ]),
                                    html.Div(children=[
                                        html.Label("Follow-up window",
                                                   style=LABEL_STYLE),
                                        dcc.Dropdown(
                                            id="fuc-window",
                                            options=[
                                                {"label": "1 day",
                                                 "value": 1},
                                                {"label": "1 week",
                                                 "value": 7},
                                                {"label": "1 lunation "
                                                          "(29 d)",
                                                 "value": 29},
                                                {"label": "100 days",
                                                 "value": 100},
                                                {"label": "200 days",
                                                 "value": 200},
                                            ],
                                            value=200,
                                            clearable=False,
                                            style={"width": "180px"},
                                        ),
                                    ]),
                                    html.Div(children=[
                                        html.Label("Precovery",
                                                   style=LABEL_STYLE),
                                        dcc.RadioItems(
                                            id="fuc-precovery",
                                            options=[
                                                {"label":
                                                    " Post-discovery",
                                                 "value": "post_only"},
                                                {"label":
                                                    " Include precoveries",
                                                 "value": "include"},
                                            ],
                                            value="post_only",
                                            inline=True,
                                            style=RADIO_STYLE,
                                            labelStyle=
                                                RADIO_LABEL_STYLE,
                                        ),
                                    ]),
                                    html.Div(children=[
                                        html.Label("Metric",
                                                   style=LABEL_STYLE),
                                        dcc.RadioItems(
                                            id="fuc-metric",
                                            options=[
                                                {"label": " NEOs",
                                                 "value": "neos"},
                                                {"label": " Tracklets",
                                                 "value": "tracklets"},
                                                {"label": " Obs",
                                                 "value":
                                                    "observations"},
                                            ],
                                            value="neos",
                                            inline=True,
                                            style=RADIO_STYLE,
                                            labelStyle=
                                                RADIO_LABEL_STYLE,
                                        ),
                                    ]),
                                    html.Div(children=[
                                        html.Label("Site type",
                                                   style=LABEL_STYLE),
                                        dcc.Dropdown(
                                            id="fuc-site-type",
                                            options=[
                                                {"label": "Optical",
                                                 "value": "optical"},
                                                {"label": "All types",
                                                 "value": "all"},
                                                {"label": "Satellite",
                                                 "value": "satellite"},
                                                {"label": "Radar",
                                                 "value": "radar"},
                                                {"label": "Occultation",
                                                 "value": "occultation"},
                                                {"label": "Roving",
                                                 "value": "roving"},
                                            ],
                                            value="optical",
                                            clearable=False,
                                            style={"width": "150px"},
                                        ),
                                    ]),
                                    html.Div(children=[
                                        html.Label("Graticule",
                                                   style=LABEL_STYLE),
                                        dcc.RadioItems(
                                            id="fuc-graticule",
                                            options=[
                                                {"label": " Off",
                                                 "value": "off"},
                                                {"label": " On",
                                                 "value": "on"},
                                            ],
                                            value="off",
                                            inline=True,
                                            style=RADIO_STYLE,
                                            labelStyle=
                                                RADIO_LABEL_STYLE,
                                        ),
                                    ]),
                                    html.Div(children=[
                                        html.Label("Map projection",
                                                   style=LABEL_STYLE),
                                        dcc.Dropdown(
                                            id="fuc-projection",
                                            options=[
                                                {"label": "Equirectangular",
                                                 "value":
                                                    "equirectangular"},
                                                {"label": "Natural earth",
                                                 "value":
                                                    "natural earth"},
                                                {"label": "Robinson",
                                                 "value": "robinson"},
                                                {"label": "Mollweide",
                                                 "value": "mollweide"},
                                                {"label": "Mercator",
                                                 "value": "mercator"},
                                                {"label": "Miller",
                                                 "value": "miller"},
                                                {"label": "Kavrayskiy VII",
                                                 "value": "kavrayskiy7"},
                                                {"label": "Orthographic",
                                                 "value": "orthographic"},
                                            ],
                                            value="equirectangular",
                                            clearable=False,
                                            style={"width": "180px"},
                                        ),
                                    ]),
                                    html.Div(children=[
                                        html.Label("Sites shown",
                                                   style=LABEL_STYLE),
                                        dcc.RadioItems(
                                            id="fuc-sites-filter",
                                            options=[
                                                {"label":
                                                    " NEO-active only",
                                                 "value": "neo_active"},
                                                {"label":
                                                    " All MPC sites",
                                                 "value": "all"},
                                            ],
                                            value="neo_active",
                                            inline=True,
                                            style=RADIO_STYLE,
                                            labelStyle=
                                                RADIO_LABEL_STYLE,
                                        ),
                                    ]),
                                    html.Div(children=[
                                        html.Label(
                                            "Depth statistic",
                                            style=LABEL_STYLE),
                                        dcc.Dropdown(
                                            id="fuc-depth-stat",
                                            options=[
                                                {"label":
                                                    "Median + 1.4826·MAD",
                                                 "value": "median_mad"},
                                                {"label": "Mean + 1σ",
                                                 "value": "mean_sigma"},
                                                {"label":
                                                    "95th percentile",
                                                 "value": "pct95"},
                                            ],
                                            value="median_mad",
                                            clearable=False,
                                            style={"width": "200px"},
                                        ),
                                    ]),
                                    html.Div(
                                        style={"width": "260px"},
                                        children=[
                                            html.Label(
                                                "V-mag depth range",
                                                style=LABEL_STYLE),
                                            dcc.RangeSlider(
                                                id="fuc-depth-range",
                                                min=14.0, max=24.0,
                                                step=0.5,
                                                value=[14.0, 24.0],
                                                marks={
                                                    14: "14",
                                                    17: "17",
                                                    20: "20",
                                                    23: "23",
                                                },
                                                tooltip={
                                                    "placement":
                                                        "bottom",
                                                    "always_visible":
                                                        False},
                                                allowCross=False,
                                            ),
                                        ],
                                    ),
                                    html.Div(children=[
                                        html.Label("Color scale",
                                                   style=LABEL_STYLE),
                                        dcc.RadioItems(
                                            id="fuc-cscale",
                                            options=[
                                                {"label": " Log",
                                                 "value": "log"},
                                                {"label": " Linear",
                                                 "value": "linear"},
                                            ],
                                            value="log",
                                            inline=True,
                                            style=RADIO_STYLE,
                                            labelStyle=
                                                RADIO_LABEL_STYLE,
                                        ),
                                    ]),
                                    html.Div(children=[
                                        html.Label("Colormap",
                                                   style=LABEL_STYLE),
                                        dcc.Dropdown(
                                            id="fuc-colormap",
                                            options=[
                                                {"label": "Viridis",
                                                 "value": "Viridis"},
                                                {"label": "Plasma",
                                                 "value": "Plasma"},
                                                {"label": "Cividis",
                                                 "value": "Cividis"},
                                                {"label": "Turbo",
                                                 "value": "Turbo"},
                                                {"label": "Magma",
                                                 "value": "Magma"},
                                                {"label": "Inferno",
                                                 "value": "Inferno"},
                                                {"label": "RdYlBu (rev.)",
                                                 "value": "RdYlBu_r"},
                                                {"label": "Spectral (rev.)",
                                                 "value": "Spectral_r"},
                                            ],
                                            value="Viridis",
                                            clearable=False,
                                            style={"width": "150px"},
                                        ),
                                    ]),
                                    html.Div(
                                        style={"alignSelf": "flex-end"},
                                        children=[
                                            html.Button(
                                                "Download CSV",
                                                id="btn-download-fuc",
                                                n_clicks=0,
                                                style=DOWNLOAD_BTN_STYLE,
                                            ),
                                        ],
                                    ),
                                ],
                            ),
                            html.P(
                                "Phase 1: “follow-up” = distinct NEOs "
                                "observed at a site other than the "
                                "discovery site, within the chosen "
                                "follow-up window (capped by the "
                                "±200-day apparition cache). "
                                "Tracklet/observation counts and "
                                "multi-apparition recovery are Phase 2.",
                                className="subtext",
                                style={"fontFamily": "sans-serif",
                                       "marginBottom": "10px",
                                       "fontSize": "12px"},
                            ),
                            # Stats card
                            html.Div(
                                id="fuc-stats",
                                style={
                                    "border":
                                        "1px solid var(--hr-color, #ccc)",
                                    "borderRadius": "8px",
                                    "padding": "10px 14px",
                                    "marginBottom": "12px",
                                    "fontFamily": "sans-serif",
                                    "fontSize": "13px",
                                },
                            ),
                            # Persistent viewport bbox. Plotly fires
                            # a relayoutData event for every pan,
                            # zoom, AND map click — but click events
                            # carry no axis info, which would clear
                            # the bbox and snap the bar/stats back to
                            # 'global' even though the map is still
                            # zoomed. We funnel relayoutData through
                            # a Store that only updates when a real
                            # viewport change came in.
                            dcc.Store(id="fuc-viewport", data=None),
                            # Map + bar each in their own Loading
                            # wrapper with delay_show so fast updates
                            # (radio toggles, dropdowns) don't blink
                            # the contents. Spinner only appears if
                            # the callback actually takes >600 ms.
                            dcc.Loading(
                                type="circle",
                                delay_show=600,
                                children=dcc.Graph(
                                    id="fuc-world-map",
                                    config={**GRAPH_CONFIG,
                                            "scrollZoom": True}),
                            ),
                            html.Div(
                                "Trackpad pinch or scroll wheel "
                                "zooms; click-drag pans; "
                                "double-click resets.",
                                style={"marginTop": "4px",
                                       "fontSize": "11px",
                                       "fontStyle": "italic",
                                       "color":
                                           "var(--subtext-color, "
                                           "#888)"}),
                            html.Div(
                                style={"marginTop": "12px",
                                       "marginBottom": "8px",
                                       "display": "flex",
                                       "gap": "16px",
                                       "flexWrap": "wrap",
                                       "alignItems": "flex-end"},
                                children=[
                                    html.Div(children=[
                                        html.Label("Bars to show",
                                                   style=LABEL_STYLE),
                                        dcc.Dropdown(
                                            id="fuc-max-bars",
                                            options=[
                                                {"label": "5",
                                                 "value": 5},
                                                {"label": "10",
                                                 "value": 10},
                                                {"label": "20",
                                                 "value": 20},
                                                {"label": "50",
                                                 "value": 50},
                                                {"label": "100",
                                                 "value": 100},
                                            ],
                                            value=10,
                                            clearable=False,
                                            style={"width": "100px"},
                                        ),
                                    ]),
                                    html.Div(
                                        style={"flex": "1 1 360px",
                                               "minWidth": "260px"},
                                        children=[
                                            html.Label(
                                                "Sites for bar chart "
                                                "(blank = top N)",
                                                style=LABEL_STYLE),
                                            dcc.Dropdown(
                                                id="fuc-site-select",
                                                options=[],
                                                value=[],
                                                multi=True,
                                                placeholder=(
                                                    "Click to pick "
                                                    "(or paste a list "
                                                    "→)"),
                                            ),
                                        ],
                                    ),
                                    html.Div(
                                        style={"flex": "0 1 240px",
                                               "minWidth": "200px"},
                                        children=[
                                            html.Label(
                                                "Paste codes ↵",
                                                style=LABEL_STYLE),
                                            dcc.Input(
                                                id="fuc-paste-codes",
                                                type="text",
                                                value="",
                                                placeholder=(
                                                    "I52 V06 J95 …"),
                                                debounce=True,
                                                style={"width": "100%",
                                                       "padding": "6px",
                                                       "fontFamily":
                                                           "monospace"},
                                            ),
                                        ],
                                    ),
                                ],
                            ),
                            dcc.Loading(
                                type="circle",
                                delay_show=600,
                                children=dcc.Graph(
                                    id="fuc-bar",
                                    config=GRAPH_CONFIG),
                            ),
                            dcc.Download(id="dl-fuc"),
                        ]),
                    ],
                ),
                # ━━━ Tab 4: Follow-up Timing ━━━━━━━━━━━━━━━━━━━━━━━━━
                dcc.Tab(
                    label="Follow-up Timing",
                    value="tab-followup",
                    className="nav-tab",
                    selected_className="nav-tab--selected",
                    children=[
                        html.Div(style={"paddingTop": "15px"}, children=[
                            # Year slider — full width
                            html.Div(
                                style={"marginBottom": "10px"},
                                children=[
                                    html.Label("Discovery years",
                                               style=LABEL_STYLE),
                                    dcc.RangeSlider(
                                        id="fu-year-range",
                                        min=year_min,
                                        max=year_max,
                                        value=[2004, year_max],
                                        marks={
                                            y: {"label": str(y)}
                                            for y in range(
                                                year_min,
                                                year_max + 1, 5)
                                        },
                                        tooltip={
                                            "placement": "bottom",
                                            "always_visible": False},
                                    ),
                                ],
                            ),
                            # Controls row
                            html.Div(
                                style={"display": "flex", "gap": "20px",
                                        "flexWrap": "wrap",
                                        "alignItems": "flex-end",
                                        "marginBottom": "15px"},
                                children=[
                                    html.Div(children=[
                                        html.Label("Size class",
                                                   style=LABEL_STYLE),
                                        dcc.Dropdown(
                                            id="fu-size-filter",
                                            options=(
                                                [{"label": "All sizes",
                                                  "value": "all"}]
                                                + [{"label": l,
                                                    "value": l}
                                                   for l, _, _ in H_BINS]
                                            ),
                                            value="all",
                                            clearable=False,
                                            style={"width": "270px"},
                                        ),
                                    ]),
                                    html.Div(
                                        style={"width": "250px"},
                                        children=[
                                            html.Label("Max days shown",
                                                       style=LABEL_STYLE),
                                            dcc.Slider(
                                                id="fu-max-days",
                                                min=7, max=200,
                                                value=90,
                                                marks={
                                                    7: "7", 30: "30",
                                                    90: "90", 200: "200",
                                                },
                                                tooltip={
                                                    "placement": "bottom",
                                                    "always_visible":
                                                        False},
                                            ),
                                        ],
                                    ),
                                    html.Div(
                                        style={"alignSelf": "flex-end"},
                                        children=[
                                            html.Button(
                                                "Download CSV",
                                                id="btn-download-followup",
                                                n_clicks=0,
                                                style=DOWNLOAD_BTN_STYLE,
                                            ),
                                        ],
                                    ),
                                ],
                            ),
                            # Note
                            html.P(
                                "Follow-up = first post-discovery "
                                "observation by a different survey "
                                "project. The discovery survey's own "
                                "stations are excluded.",
                                className="subtext",
                                style={"fontFamily": "sans-serif",
                                       "marginBottom": "10px"},
                            ),
                            # 2x2 viz grid
                            html.Div(
                                style={
                                    "display": "grid",
                                    "gridTemplateColumns": "1fr 1fr",
                                    "gap": "10px"},
                                children=[
                                    dcc.Graph(id="response-curve",
                                              config=GRAPH_CONFIG),
                                    dcc.Graph(id="survey-response",
                                              config=GRAPH_CONFIG),
                                    dcc.Graph(id="followup-network",
                                              config=GRAPH_CONFIG),
                                    dcc.Graph(id="followup-trend",
                                              config=GRAPH_CONFIG),
                                ],
                            ),
                        ]),
                    ],
                ),
                # ━━━ Tab 5: Discovery Circumstances ━━━━━━━━━━━━━━━━━━━
                dcc.Tab(
                    label="Discovery Circumstances",
                    value="tab-circumstances",
                    className="nav-tab",
                    selected_className="nav-tab--selected",
                    children=[
                        html.Div(style={"paddingTop": "15px"}, children=[
                            # Year slider — full width
                            html.Div(
                                style={"marginBottom": "10px"},
                                children=[
                                    html.Label("Discovery years",
                                               style=LABEL_STYLE),
                                    dcc.RangeSlider(
                                        id="circ-year-range",
                                        min=year_min,
                                        max=year_max,
                                        value=[2004, year_max],
                                        marks={
                                            y: {"label": str(y)}
                                            for y in range(
                                                year_min,
                                                year_max + 1, 5)
                                        },
                                        tooltip={
                                            "placement": "bottom",
                                            "always_visible": False},
                                    ),
                                ],
                            ),
                            # Controls row
                            html.Div(
                                style={"display": "flex", "gap": "20px",
                                        "flexWrap": "wrap",
                                        "alignItems": "flex-end",
                                        "marginBottom": "15px"},
                                children=[
                                    html.Div(children=[
                                        html.Label("Size class",
                                                   style=LABEL_STYLE),
                                        dcc.Dropdown(
                                            id="circ-size-filter",
                                            options=(
                                                [{"label": "All sizes",
                                                  "value": "all"}]
                                                + [{"label": l,
                                                    "value": l}
                                                   for l, _, _ in H_BINS]
                                            ),
                                            value="all",
                                            clearable=False,
                                            style={"width": "270px"},
                                        ),
                                    ]),
                                    html.Div(children=[
                                        html.Label("Color by",
                                                   style=LABEL_STYLE),
                                        dcc.RadioItems(
                                            id="circ-color-by",
                                            options=[
                                                {"label": " Survey",
                                                 "value": "survey"},
                                                {"label": " Size class",
                                                 "value": "size"},
                                                {"label": " Year",
                                                 "value": "year"},
                                            ],
                                            value="survey",
                                            inline=True,
                                            style=RADIO_STYLE,
                                            labelStyle=
                                                RADIO_LABEL_STYLE,
                                        ),
                                    ]),
                                    html.Div(children=[
                                        html.Label("Discovery sites "
                                                   "(blank = all)",
                                                   style=LABEL_STYLE),
                                        dcc.Dropdown(
                                            id="circ-sites",
                                            options=_circ_site_options(),
                                            value=[],
                                            multi=True,
                                            placeholder="All sites",
                                            style={"width": "300px"},
                                        ),
                                    ]),
                                    html.Div(children=[
                                        html.Label("Motion units",
                                                   style=LABEL_STYLE),
                                        dcc.Dropdown(
                                            id="circ-rate-units",
                                            options=[
                                                {"label": lab,
                                                 "value": key}
                                                for key, (lab, _)
                                                in _RATE_UNITS.items()
                                            ],
                                            value=_RATE_UNIT_DEFAULT,
                                            clearable=False,
                                            style={"width": "150px"},
                                        ),
                                    ]),
                                    html.Div(
                                        style={"alignSelf": "flex-end"},
                                        children=[
                                            html.Button(
                                                "Download CSV",
                                                id="btn-download-circumstances",
                                                n_clicks=0,
                                                style=DOWNLOAD_BTN_STYLE,
                                            ),
                                        ],
                                    ),
                                ],
                            ),
                            # Full-width sky map
                            dcc.Graph(id="sky-map",
                                      config=GRAPH_CONFIG),
                            # 2x2 grid for remaining plots
                            html.Div(
                                style={
                                    "display": "grid",
                                    "gridTemplateColumns": "1fr 1fr",
                                    "gap": "20px 10px",
                                    "marginTop": "20px"},
                                children=[
                                    dcc.Graph(id="mag-distribution",
                                              config=GRAPH_CONFIG),
                                    dcc.Graph(id="elongation-hist",
                                              config=GRAPH_CONFIG),
                                    dcc.Graph(id="rate-plot",
                                              config=GRAPH_CONFIG),
                                    dcc.Graph(id="pa-rose",
                                              config=GRAPH_CONFIG),
                                ],
                            ),
                            # ── Sky-plane motion ───────────────────
                            html.Div(
                                style={"display": "flex", "gap": "20px",
                                       "flexWrap": "wrap",
                                       "alignItems": "flex-end",
                                       "marginTop": "25px",
                                       "marginBottom": "10px"},
                                children=[
                                    html.Div(children=[
                                        html.Label("Profile: x-axis",
                                                   style=LABEL_STYLE),
                                        dcc.Dropdown(
                                            id="circ-profile-x",
                                            options=[
                                                {"label": lab,
                                                 "value": key}
                                                for key, (lab, _)
                                                in _PROFILE_X.items()
                                            ],
                                            value="h",
                                            clearable=False,
                                            style={"width": "260px"},
                                        ),
                                    ]),
                                    html.Div(children=[
                                        html.Label("Profile: y-axis",
                                                   style=LABEL_STYLE),
                                        dcc.RadioItems(
                                            id="circ-profile-y",
                                            options=[
                                                {"label": " Median motion",
                                                 "value": "rate"},
                                                {"label": " Discovery count",
                                                 "value": "count"},
                                            ],
                                            value="rate",
                                            inline=True,
                                            style=RADIO_STYLE,
                                            labelStyle=RADIO_LABEL_STYLE,
                                        ),
                                    ]),
                                ],
                            ),
                            html.Div(
                                style={
                                    "display": "grid",
                                    "gridTemplateColumns": "1fr 1fr",
                                    "gap": "20px 10px"},
                                children=[
                                    dcc.Graph(id="circ-rate-hist",
                                              config=GRAPH_CONFIG),
                                    dcc.Graph(id="circ-rate-profile",
                                              config=GRAPH_CONFIG),
                                ],
                            ),
                        ]),
                    ],
                ),
                # ━━━ Tab: Observation history ━━━━━━━━━━━━━━━━━━━━━
                # Class-filtered catalog of mpc_orbits objects, with a
                # designation entry that resolves permid / provid /
                # iau_name / packed forms and a per-object plot
                # rendered above the table (V vs. obstime over obs_sbn,
                # site-code lifeline, elongation shading).  See
                # sandbox/observation_history_{eris,uz173}.py for the
                # standalone prototypes that seeded the design.
                dcc.Tab(
                    label="Observation history",
                    value="tab-obshist",
                    className="nav-tab",
                    selected_className="nav-tab--selected",
                    children=[
                        html.Div(style={"paddingTop": "15px",
                                        "fontFamily": "sans-serif"},
                                 children=[
                            html.H2("Observation history",
                                    style={"fontSize": "20px",
                                           "fontWeight": "600",
                                           "marginBottom": "4px"}),
                            html.Div(
                                "Sortable catalog of mpc_orbits objects "
                                "filtered by orbit class.  Click a row "
                                "(or use Random object) to load the "
                                "per-object observation-history plot "
                                "above the table — V vs. obstime over "
                                "the obs_sbn record, with elongation > "
                                "90 ° / ≤ 90 ° shaded.  first_obs / "
                                "last_obs / arc / n_obs / disc by come "
                                "from the nightly obs_summary_all "
                                "matview over the full obs_sbn record.",
                                className="subtext",
                                style={"fontSize": "13px",
                                       "marginBottom": "16px",
                                       "maxWidth": "780px"}),
                            # Controls row — mirrors the Asteroid
                            # Classes filter set with the addition of a
                            # class multi-select (the per-object view
                            # needs an explicit class pick, where the
                            # cross-tab view shows all classes at once).
                            html.Div(
                                style={"display": "flex", "gap": "20px",
                                       "flexWrap": "wrap",
                                       "alignItems": "flex-end",
                                       "marginBottom": "12px"},
                                children=[
                                    # Designation entry — resolves permid
                                    # / provid / iau_name / packed forms
                                    # via lib.mpc_convert.unpack_designation
                                    # and the boxscore cache, then
                                    # switches the table to the object's
                                    # orbit class and selects its row.
                                    # The status sub-line is absolutely
                                    # positioned so it doesn't add to the
                                    # div's height — without that, the
                                    # parent flex's `alignItems: flex-end`
                                    # pushes the Input above the other
                                    # controls' baseline.
                                    html.Div(style={"width": "220px",
                                                    "position": "relative"},
                                             children=[
                                        html.Label(
                                            "Designation",
                                            style=LABEL_STYLE),
                                        dcc.Input(
                                            id="obshist-designation",
                                            type="text",
                                            placeholder=(
                                                "e.g. Pluto, 134340, "
                                                "2024 YR4…"),
                                            debounce=True,
                                            style={"width": "100%",
                                                   "padding": "4px 8px",
                                                   "fontSize": "12px",
                                                   "fontFamily":
                                                       "sans-serif",
                                                   "boxSizing": "border-box"},
                                        ),
                                        html.Div(
                                            id="obshist-designation-status",
                                            className="subtext",
                                            style={"position": "absolute",
                                                   "top": "100%",
                                                   "left": 0, "right": 0,
                                                   "marginTop": "4px",
                                                   "fontSize": "11px",
                                                   "whiteSpace": "nowrap",
                                                   "overflow": "hidden",
                                                   "textOverflow":
                                                       "ellipsis"}),
                                    ]),
                                    html.Div(style={"minWidth": "320px",
                                                    "flex": "1"},
                                             children=[
                                        html.Label(
                                            "Classes (fine)",
                                            style=LABEL_STYLE),
                                        dcc.Dropdown(
                                            id="obshist-classes",
                                            options=(
                                                # "All NEOs" virtual option
                                                # — the callback below
                                                # expands it into the five
                                                # NEO sub-classes when
                                                # selected.
                                                [{"label": "All NEOs",
                                                  "value": "__all_neos__"}]
                                                + [
                                                    {"label": v[1],
                                                     "value": v[1]}
                                                    for k, v in
                                                    EXTENDED_ORBIT_TYPES
                                                    .items()
                                                    if k is not None
                                                ]
                                            ),
                                            value=["Atira", "Aten",
                                                   "Apollo", "Near Amor",
                                                   "Distant Amor"],
                                            multi=True,
                                            placeholder="Pick one or more "
                                                        "classes…",
                                            style={"fontSize": "12px"},
                                        ),
                                    ]),
                                    html.Div(children=[
                                        html.Label("Filters",
                                                   style=LABEL_STYLE),
                                        dcc.Checklist(
                                            id="obshist-filters",
                                            options=[
                                                {"label": " PHA only",
                                                 "value": "pha"},
                                                {"label": " Retrograde",
                                                 "value": "retro"},
                                            ],
                                            value=[],
                                            inline=True,
                                            labelStyle=RADIO_LABEL_STYLE,
                                            style=RADIO_STYLE,
                                        ),
                                    ]),
                                    html.Div(style={"width": "250px"},
                                             children=[
                                        html.Label("H range",
                                                   style=LABEL_STYLE),
                                        dcc.RangeSlider(
                                            id="obshist-h-range",
                                            min=0, max=32,
                                            value=[0, 32],
                                            marks={0: "0", 5: "5",
                                                   10: "10", 15: "15",
                                                   20: "20", 25: "25",
                                                   30: "30"},
                                            tooltip={
                                                "placement": "bottom",
                                                "always_visible": False,
                                            },
                                        ),
                                    ]),
                                    # Arc range (days).  Linear slider over a
                                    # span that comfortably covers historical
                                    # objects (Pluto's arc ≈ 41 kd ≈ 112 yr).
                                    # Marks calibrate the visual to
                                    # astronomically meaningful intervals
                                    # so the user can drag to "1 year" or
                                    # "10 year" without doing day math.
                                    html.Div(style={"width": "250px"},
                                             children=[
                                        html.Label("Arc range (d)",
                                                   style=LABEL_STYLE),
                                        dcc.RangeSlider(
                                            id="obshist-arc-range",
                                            min=0, max=50000,
                                            value=[0, 50000],
                                            marks={0: "0",
                                                   365: "1y",
                                                   3650: "10y",
                                                   18250: "50y",
                                                   36500: "100y",
                                                   50000: "100y+"},
                                            tooltip={
                                                "placement": "bottom",
                                                "always_visible": False,
                                            },
                                        ),
                                    ]),
                                    html.Div(style={"width": "250px"},
                                             children=[
                                        html.Label("Nopp range",
                                                   style=LABEL_STYLE),
                                        dcc.RangeSlider(
                                            id="obshist-nopp-range",
                                            min=0, max=30,
                                            value=[0, 30],
                                            marks={0: "0", 1: "1", 5: "5",
                                                   10: "10", 15: "15",
                                                   20: "20", 25: "25",
                                                   30: "30+"},
                                            tooltip={
                                                "placement": "bottom",
                                                "always_visible": False,
                                            },
                                        ),
                                    ]),
                                    html.Div(style={"width": "250px"},
                                             children=[
                                        html.Label("n_obs range",
                                                   style=LABEL_STYLE),
                                        dcc.RangeSlider(
                                            id="obshist-nobs-range",
                                            min=0, max=500,
                                            value=[0, 500],
                                            marks={0: "0", 10: "10",
                                                   100: "100",
                                                   250: "250",
                                                   500: "500+"},
                                            tooltip={
                                                "placement": "bottom",
                                                "always_visible": False,
                                            },
                                        ),
                                    ]),
                                    # Random pick from the current table —
                                    # convenient way to surface an object
                                    # the user hasn't seen before.
                                    html.Div(
                                        style={"alignSelf": "flex-end"},
                                        children=[
                                            html.Button(
                                                "Random object",
                                                id="obshist-random-btn",
                                                n_clicks=0,
                                                style={
                                                    "padding": "6px 14px",
                                                    "fontSize": "12px",
                                                    "fontFamily":
                                                        "sans-serif",
                                                    "cursor": "pointer",
                                                },
                                            ),
                                        ],
                                    ),
                                ],
                            ),
                            # Stores the last-rendered plot's resolved
                            # designation so callback changes from filter
                            # / theme / tab don't accidentally reset the
                            # figure to the default.
                            dcc.Store(id="obshist-plot-state",
                                      data={"key": None}),
                            # Per-object orbital details — populated by
                            # the plot callback from boxscore_cache.
                            # Provides the table-row context without
                            # crowding the figure with annotations.
                            html.Div(
                                id="obshist-details",
                                style={"fontSize": "12px",
                                       "marginBottom": "4px",
                                       "minHeight": "16px",
                                       "fontFamily": "sans-serif"}),
                            # Per-object observation-history plot sits
                            # above the table so it's the first thing
                            # the user sees after picking a class.
                            # dcc.Loading retains the previous figure
                            # while a new one is being fetched.
                            html.Div(
                                id="obshist-plot-status",
                                className="subtext",
                                style={"fontSize": "12px",
                                       "marginBottom": "4px",
                                       "minHeight": "16px"}),
                            dcc.Loading(
                                id="obshist-plot-loading",
                                type="circle",
                                children=dcc.Graph(
                                    id="obshist-plot",
                                    config={"displayModeBar": True},
                                ),
                            ),
                            # Plot controls — moved out of the Plotly
                            # figure so they inherit assets/theme.css
                            # button styling (the in-figure updatemenus
                            # ignored our theme on hover).  Wired via
                            # clientside callbacks below.
                            html.Div(
                                id="obshist-controls",
                                style={"display": "flex",
                                       "flexWrap": "wrap",
                                       "gap": "8px",
                                       "alignItems": "center",
                                       "marginTop": "8px",
                                       "marginBottom": "12px",
                                       "fontSize": "12px",
                                       "fontFamily": "sans-serif"},
                                children=[
                                    html.Button(
                                        "Reset axes",
                                        id="obshist-btn-reset",
                                        n_clicks=0,
                                        style={"padding": "4px 12px",
                                               "fontSize": "12px",
                                               "cursor": "pointer"}),
                                    html.Button(
                                        "Show all bands",
                                        id="obshist-btn-bands",
                                        n_clicks=0,
                                        style={"padding": "4px 12px",
                                               "fontSize": "12px",
                                               "cursor": "pointer"}),
                                    html.Button(
                                        "Toggle elongation shading",
                                        id="obshist-btn-shading",
                                        n_clicks=0,
                                        style={"padding": "4px 12px",
                                               "fontSize": "12px",
                                               "cursor": "pointer"}),
                                    # V range slider — driven by the
                                    # callback to reset on plot change
                                    # and hidden when the loaded object
                                    # has no V data.
                                    html.Div(
                                        id="obshist-vslider-container",
                                        style={"flex": "1",
                                               "minWidth": "260px",
                                               "marginLeft": "16px",
                                               "display": "flex",
                                               "alignItems": "center",
                                               "gap": "10px"},
                                        children=[
                                            html.Span(
                                                "V range:",
                                                style={"whiteSpace":
                                                       "nowrap"}),
                                            html.Div(
                                                style={"flex": "1"},
                                                children=dcc.RangeSlider(
                                                    id="obshist-vslider",
                                                    min=5, max=28,
                                                    step=0.5,
                                                    value=[5, 28],
                                                    marks={5: "5",
                                                           10: "10",
                                                           15: "15",
                                                           20: "20",
                                                           25: "25",
                                                           28: "28"},
                                                    tooltip={
                                                        "placement":
                                                            "bottom",
                                                        "always_visible":
                                                            False},
                                                    allowCross=False,
                                                ),
                                            ),
                                        ],
                                    ),
                                ],
                            ),
                            # Sink Stores absorb the clientside-callback
                            # returns (Plotly.relayout doesn't have a
                            # natural Output target).
                            dcc.Store(id="obshist-sink-bands"),
                            dcc.Store(id="obshist-sink-shading"),
                            dcc.Store(id="obshist-sink-vslider"),
                            # Carries the resolved designation between
                            # the entry-box submit handler and the
                            # row-selection follow-up that fires once
                            # `update_obshist` refreshes the table.
                            dcc.Store(id="obshist-pending-target"),
                            # Status banner + Collapse-to-selected toggle.
                            # When the Collapse switch is on, the table
                            # contracts to just the displayed object's
                            # row (header still shown) so the finding
                            # chart and the table header sit close
                            # together on screen.
                            html.Div(
                                style={"display": "flex",
                                       "alignItems": "center",
                                       "gap": "16px",
                                       "marginTop": "16px",
                                       "marginBottom": "8px"},
                                children=[
                                    html.Div(
                                        id="obshist-status",
                                        className="subtext",
                                        style={"fontSize": "12px",
                                               "minHeight": "16px",
                                               "flex": "1"}),
                                    dcc.Checklist(
                                        id="obshist-collapse",
                                        options=[{
                                            "label": " Collapse to "
                                                     "selected row",
                                            "value": "collapse"}],
                                        value=[],
                                        inline=True,
                                        labelStyle={"fontSize": "12px"},
                                    ),
                                ],
                            ),
                            # Result table — declared once in the layout
                            # so callbacks only mutate `data`, never
                            # replace the component (avoids React-state
                            # weirdness, same pattern as consensus).
                            dash_table.DataTable(
                                id="obshist-table",
                                columns=_OBS_HISTORY_TABLE_COLUMNS,
                                data=[],
                                page_size=50,
                                page_current=0,
                                sort_action="native",
                                filter_action="native",
                                style_table={"overflowX": "auto"},
                                style_cell={
                                    "fontFamily": "sans-serif",
                                    "fontSize": "12px",
                                    "padding": "4px 8px",
                                    "textAlign": "left",
                                    "backgroundColor": "transparent",
                                    "color": "inherit",
                                    "borderColor":
                                        "var(--hr-color, #ccc)",
                                },
                                style_header={
                                    "fontWeight": "600",
                                    "backgroundColor":
                                        "var(--paper-bg, #f5f5f5)",
                                    "color": "inherit",
                                    "borderBottom":
                                        "2px solid var(--hr-color, #999)",
                                },
                                style_filter={
                                    "backgroundColor": "transparent",
                                    "color": "inherit",
                                },
                                # Selected-row highlight is wired below
                                # via a callback on `derived_virtual_
                                # selected_rows` — dash-table's built-in
                                # `state: "selected"` rule only matches
                                # active cells, not radio-selected rows.
                                style_data_conditional=[],
                                # row_selectable lets the user click a row
                                # to load its observation-history plot
                                # above.  `cell_selectable=False` keeps
                                # clicks on data cells from triggering
                                # the same callback (active_cell would
                                # also fire on text-cell focus).
                                row_selectable="single",
                                cell_selectable=False,
                                selected_rows=[],
                            ),
                            # ── Finding chart ──────────────────────────
                            # Sky-plot of the displayed object's observed
                            # trail, projected into the chosen sky
                            # projection.  Bright-star + IAU constellation
                            # overlays toggleable; optional Chebyshev
                            # smoothing of each contiguous arc.  Phase 1
                            # is static — time-order is conveyed by the
                            # viridis color ramp on the trail markers.
                            # Animation (play/pause/step fwd/back) is
                            # planned as a follow-up.
                            html.Hr(style={"marginTop": "28px",
                                           "marginBottom": "12px",
                                           "borderColor":
                                               "var(--hr-color, #ccc)"}),
                            html.Div(
                                style={"display": "flex",
                                       "alignItems": "center",
                                       "gap": "12px",
                                       "flexWrap": "wrap",
                                       "marginBottom": "10px"},
                                children=[
                                    html.H3("Finding chart",
                                            style={"margin": 0,
                                                   "fontWeight": "600",
                                                   "fontSize": "16px"}),
                                    html.Div(style={"flex": "1"}),
                                    # Duplicate Designation entry +
                                    # Random-object button for the
                                    # finding-chart context — saves
                                    # scrolling back up to the table
                                    # block when changing object while
                                    # studying the sky map.  Mirrored
                                    # to/from the upper input via
                                    # `sync_obshist_designation_to_plot`
                                    # and shares the same resolver
                                    # body.
                                    html.Div(
                                        style={"position": "relative"},
                                        children=[
                                            dcc.Input(
                                                id="obshist-designation-fc",
                                                type="text",
                                                placeholder=("Designation…"),
                                                debounce=True,
                                                style={
                                                    "width": "180px",
                                                    "padding": "4px 8px",
                                                    "fontSize": "12px",
                                                    "fontFamily":
                                                        "sans-serif",
                                                    "boxSizing":
                                                        "border-box"},
                                            ),
                                            html.Div(
                                                id="obshist-designation"
                                                   "-fc-status",
                                                className="subtext",
                                                style={
                                                    "position": "absolute",
                                                    "top": "100%",
                                                    "left": 0,
                                                    "right": 0,
                                                    "marginTop": "4px",
                                                    "fontSize": "11px",
                                                    "whiteSpace": "nowrap",
                                                    "overflow": "hidden",
                                                    "textOverflow":
                                                        "ellipsis"}),
                                        ],
                                    ),
                                    html.Button(
                                        "Random",
                                        id="obshist-random-btn-fc",
                                        n_clicks=0,
                                        style={
                                            "padding": "5px 10px",
                                            "fontSize": "12px",
                                            "fontFamily": "sans-serif",
                                            "cursor": "pointer",
                                        },
                                    ),
                                    html.Label("Projection",
                                               style={"fontSize": "12px",
                                                      "color":
                                                      "var(--subtext-color,"
                                                      " #888)"}),
                                    dcc.Dropdown(
                                        id="fc-projection",
                                        options=[
                                            {"label": "Hammer",
                                             "value": "hammer"},
                                            {"label": "Aitoff",
                                             "value": "aitoff"},
                                            {"label": "Mollweide",
                                             "value": "mollweide"},
                                            {"label": "Rectangular",
                                             "value": "rectangular"},
                                        ],
                                        value="hammer",
                                        clearable=False,
                                        style={"width": "140px",
                                               "fontSize": "12px"},
                                    ),
                                    html.Label("Colormap",
                                               style={"fontSize": "12px",
                                                      "color":
                                                      "var(--subtext-color,"
                                                      " #888)"}),
                                    dcc.Dropdown(
                                        id="fc-colormap",
                                        options=[
                                            {"label": "Viridis",
                                             "value": "Viridis"},
                                            {"label": "Plasma",
                                             "value": "Plasma"},
                                            {"label": "Cividis",
                                             "value": "Cividis"},
                                            {"label": "Turbo",
                                             "value": "Turbo"},
                                            {"label": "Magma",
                                             "value": "Magma"},
                                            {"label": "Inferno",
                                             "value": "Inferno"},
                                            {"label": "RdYlBu (rev.)",
                                             "value": "RdYlBu_r"},
                                            {"label": "Spectral (rev.)",
                                             "value": "Spectral_r"},
                                        ],
                                        value="Viridis",
                                        clearable=False,
                                        style={"width": "150px",
                                                "fontSize": "12px"},
                                    ),
                                    html.Label("Center RA (h)",
                                               style={"fontSize": "12px",
                                                      "color":
                                                      "var(--subtext-color,"
                                                      " #888)"}),
                                    # Up/down spinner in hours of RA.
                                    # Default 0 h; step 0.25 h = 15
                                    # minutes of RA so the user can
                                    # nudge the view to frame a
                                    # particular apparition or the
                                    # predicted track.  Range −12 to
                                    # +12 hours covers a full
                                    # wrap-around in either direction.
                                    # Double-click resets to 0 h
                                    # (assets/finding_chart.js).
                                    # Double-click resets to 0 h
                                    # (assets/finding_chart.js).  The
                                    # tooltip would be a native HTML
                                    # `title` attribute, but this Dash
                                    # version's dcc.Input doesn't pass
                                    # arbitrary attrs through, so we
                                    # rely on the label / project
                                    # docs for that hint.
                                    dcc.Input(
                                        id="fc-center-ra",
                                        type="number",
                                        min=-12, max=12, step=0.25,
                                        value=0,
                                        debounce=True,
                                        style={"width": "90px",
                                               "fontSize": "12px",
                                               "padding": "3px 6px"},
                                    ),
                                    html.Label("Forecast",
                                               style={"fontSize": "12px",
                                                      "color":
                                                      "var(--subtext-color,"
                                                      " #888)"}),
                                    # Prediction window.  Step adapts
                                    # to length so Horizons responses
                                    # stay manageable: 1 yr / 1 d,
                                    # 5 yr / 7 d, 10 yr / 14 d,
                                    # 20 yr / 30 d.  All windows
                                    # disk-cache separately per object.
                                    dcc.Dropdown(
                                        id="fc-pred-window",
                                        options=[
                                            {"label": "1 year",
                                             "value": 1},
                                            {"label": "5 years",
                                             "value": 5},
                                            {"label": "10 years",
                                             "value": 10},
                                            {"label": "20 years",
                                             "value": 20},
                                        ],
                                        value=1,
                                        clearable=False,
                                        style={"width": "110px",
                                               "fontSize": "12px"},
                                    ),
                                ],
                            ),
                            html.Div(
                                style={"display": "flex",
                                       "flexWrap": "wrap",
                                       "gap": "10px 16px",
                                       "marginTop": "6px",
                                       "marginBottom": "8px"},
                                children=[
                                    dcc.Checklist(
                                        id="fc-overlays",
                                        options=[
                                            {"label": " Stars",
                                             "value": "stars"},
                                            {"label": " Constellations",
                                             "value": "constellations"},
                                            {"label": " Grid",
                                             "value": "grid"},
                                            {"label": " Ecliptic",
                                             "value": "ecliptic"},
                                            {"label": " Galactic plane",
                                             "value": "galactic"},
                                            {"label": " Ecliptic poles",
                                             "value": "ecliptic_poles"},
                                            {"label": " Galactic poles",
                                             "value": "galactic_poles"},
                                            {"label": " Predictions",
                                             "value": "predictions"},
                                            {"label": " Prediction labels",
                                             "value": "prediction_labels"},
                                            {"label": " Hide non-observable",
                                             "value": "hide_gray"},
                                            {"label": " Hide historical",
                                             "value": "hide_historical"},
                                        ],
                                        value=["grid", "ecliptic", "galactic",
                                               "prediction_labels"],
                                        inline=True,
                                        labelStyle={"marginRight": "10px",
                                                    "fontSize": "12px"},
                                    ),
                                ],
                            ),
                            # V-mag range + Min solar elongation share
                            # a single row.  V-mag brackets the
                            # "observable" predicted dates on both
                            # ends; min/max snap to the predicted span
                            # when a new object loads (or Predictions
                            # toggles on).  Min elongation defaults to
                            # 60° — conservative for medium-aperture
                            # survey work; 0° accepts everything on
                            # elongation, 90° is the strict cut.
                            html.Div(
                                style={"display": "flex",
                                       "gap": "30px",
                                       "marginBottom": "10px",
                                       "marginTop": "2px"},
                                children=[
                                    html.Div(
                                        style={"display": "flex",
                                               "alignItems": "center",
                                               "gap": "10px",
                                               "flex": "1"},
                                        children=[
                                            html.Label(
                                                "Horizons V-mag range",
                                                style={"fontSize": "12px",
                                                       "color":
                                                       "var(--subtext-"
                                                       "color, #888)",
                                                       "minWidth": "150px",
                                                       "whiteSpace":
                                                       "nowrap"}),
                                            html.Div(
                                                dcc.RangeSlider(
                                                    id="fc-vmag-limit",
                                                    min=14, max=28,
                                                    step=0.05,
                                                    value=[14, 28],
                                                    marks={14: "14",
                                                           28: "28"},
                                                    tooltip={
                                                        "always_visible":
                                                            False,
                                                        "placement":
                                                            "bottom"},
                                                    allowCross=False,
                                                ),
                                                style={"flex": "1"}),
                                        ],
                                    ),
                                    html.Div(
                                        style={"display": "flex",
                                               "alignItems": "center",
                                               "gap": "10px",
                                               "flex": "1"},
                                        children=[
                                            html.Label(
                                                "Min elongation",
                                                style={"fontSize": "12px",
                                                       "color":
                                                       "var(--subtext-"
                                                       "color, #888)",
                                                       "minWidth": "110px",
                                                       "whiteSpace":
                                                       "nowrap"}),
                                            html.Div(
                                                dcc.Slider(
                                                    id="fc-elong-min",
                                                    min=0, max=180,
                                                    step=5,
                                                    value=60,
                                                    marks={v: f"{v}°"
                                                           for v in
                                                           (0, 60, 120,
                                                            180)},
                                                    tooltip={
                                                        "always_visible":
                                                            False,
                                                        "placement":
                                                            "bottom"},
                                                ),
                                                style={"flex": "1"}),
                                        ],
                                    ),
                                ],
                            ),
                            dcc.Store(id="fc-slider-state"),
                            dcc.Loading(
                                id="fc-loading",
                                type="default",
                                # Only paint the spinner for genuinely
                                # slow callbacks (cold Horizons fetch);
                                # in-process callbacks like slider
                                # drags or overlay toggles take <100 ms
                                # and were causing a visible "blink"
                                # of the spinner / dim overlay on every
                                # tweak.
                                delay_show=400,
                                delay_hide=100,
                                children=[
                                    dcc.Graph(
                                        id="fc-plot",
                                        figure=go.Figure(),
                                        # scrollZoom OFF so trackpad
                                        # scrolls actually scroll the
                                        # page; users zoom by drawing
                                        # a rectangle (default
                                        # dragmode='zoom' on the
                                        # figure) and pan via the
                                        # modebar's pan toggle.  The
                                        # default double-click resets
                                        # the view.
                                        config={**GRAPH_CONFIG,
                                                "scrollZoom": False,
                                                "responsive": True,
                                                "doubleClick": "reset"},
                                        style={"width": "100%",
                                               "aspectRatio": "2 / 1",
                                               "border": "1px solid "
                                                   "var(--hr-color, #ccc)",
                                               "borderRadius": "3px",
                                               "boxSizing": "border-box"},
                                    ),
                                ],
                            ),
                            html.Div(
                                id="fc-status",
                                className="subtext",
                                style={"fontSize": "11px",
                                       "marginTop": "4px",
                                       "minHeight": "14px"}),
                        ]),
                    ],
                ),
                # ━━━ Tab 6: Asteroid Classes ━━━━━━━━━━━━━━━━━━━━━━
                dcc.Tab(
                    label="Asteroid Classes",
                    value="tab-boxscore",
                    className="nav-tab",
                    selected_className="nav-tab--selected",
                    children=[
                        html.Div(style={"paddingTop": "15px",
                                        "fontFamily": "sans-serif"},
                                 children=[
                            # Summary cards row
                            html.Div(
                                id="boxscore-cards",
                                style={
                                    "display": "flex", "gap": "12px",
                                    "flexWrap": "wrap",
                                    "marginBottom": "15px",
                                },
                            ),
                            # Controls row
                            html.Div(
                                style={"display": "flex", "gap": "20px",
                                        "flexWrap": "wrap",
                                        "alignItems": "flex-end",
                                        "marginBottom": "15px"},
                                children=[
                                    html.Div(children=[
                                        html.Label("Class grouping",
                                                   style=LABEL_STYLE),
                                        dcc.RadioItems(
                                            id="box-grouping",
                                            options=[
                                                {"label": "Fine (21)",
                                                 "value": "fine"},
                                                {"label": "Standard (17)",
                                                 "value": "standard"},
                                                {"label": "Coarse (7)",
                                                 "value": "coarse"},
                                            ],
                                            value="fine",
                                            inline=True,
                                            labelStyle=RADIO_LABEL_STYLE,
                                            style=RADIO_STYLE,
                                        ),
                                    ]),
                                    html.Div(children=[
                                        html.Label("Filters",
                                                   style=LABEL_STYLE),
                                        dcc.Checklist(
                                            id="box-filters",
                                            options=[
                                                {"label": " NEO only",
                                                 "value": "neo"},
                                                {"label": " PHA only",
                                                 "value": "pha"},
                                                {"label": " Retrograde",
                                                 "value": "retro"},
                                            ],
                                            value=[],
                                            inline=True,
                                            labelStyle=RADIO_LABEL_STYLE,
                                            style=RADIO_STYLE,
                                        ),
                                    ]),
                                    html.Div(children=[
                                        html.Label("H range",
                                                   style=LABEL_STYLE),
                                        dcc.RangeSlider(
                                            id="box-h-range",
                                            min=5, max=32,
                                            value=[5, 32],
                                            marks={
                                                5: "5", 10: "10",
                                                15: "15", 20: "20",
                                                25: "25", 30: "30",
                                            },
                                            tooltip={
                                                "placement": "bottom",
                                                "always_visible": False},
                                        ),
                                    ], style={"width": "250px"}),
                                    html.Div(
                                        style={"alignSelf": "flex-end"},
                                        children=[
                                            html.Button(
                                                "Download CSV",
                                                id="btn-download-boxscore",
                                                n_clicks=0,
                                                style=DOWNLOAD_BTN_STYLE,
                                            ),
                                        ],
                                    ),
                                ],
                            ),
                            # Cross-tabulation table
                            html.Div(
                                id="boxscore-table-container",
                                style={"overflowX": "auto",
                                       "marginBottom": "20px"},
                            ),
                            # Charts: H distribution + a-e scatter
                            html.Div(
                                style={
                                    "display": "grid",
                                    "gridTemplateColumns": "1fr 1fr",
                                    "gap": "10px"},
                                children=[
                                    dcc.Graph(id="box-h-dist",
                                              config=GRAPH_CONFIG),
                                    dcc.Graph(id="box-a-hist",
                                              config=GRAPH_CONFIG),
                                ],
                            ),
                        ]),
                    ],
                ),
                # ── Tab 7: Tools for Planetary Defenders ──────────
                dcc.Tab(
                    label="Tools",
                    value="tab-tools",
                    className="nav-tab",
                    selected_className="nav-tab--selected",
                    children=[
                        html.Div(style={"paddingTop": "15px",
                                        "fontFamily": "sans-serif"},
                                 children=[
                            html.H2("Tools for Planetary Defenders",
                                     style={"fontSize": "20px",
                                            "fontWeight": "600",
                                            "marginBottom": "4px"}),
                            html.Div("Calculators and converters for "
                                     "minor planet designations, orbits, "
                                     "and physical properties.",
                                     className="subtext",
                                     style={"fontSize": "13px",
                                            "marginBottom": "18px"}),
                            # Card grid — responsive 2-column
                            html.Div(
                                id="tools-grid",
                                style={
                                    "display": "grid",
                                    "gridTemplateColumns":
                                        "repeat(auto-fill, minmax(380px, 1fr))",
                                    "gap": "16px",
                                },
                                children=[
                                    # ── 1. Pack designation ──
                                    _tool_card(
                                        "Pack Designation",
                                        "Human-readable to MPC packed form.",
                                        [dcc.Input(
                                            id="tool-pack-input",
                                            type="text",
                                            placeholder="e.g. 2024 YR4, 433, "
                                                        "C/2023 A3",
                                            debounce=True,
                                            style=_tool_input_style(),
                                        )],
                                        output_id="tool-pack-output",
                                        info="MPC packed designations encode "
                                             "provisional designations into "
                                             "7 characters (e.g. 2024 YR4 "
                                             "\u2192 K24Y04R) and permanent "
                                             "numbers into 5 characters "
                                             "(e.g. 433 \u2192 00433, "
                                             "780896 \u2192 ~0fr6). "
                                             "Supports asteroids, comets, "
                                             "and natural satellites.",
                                    ),
                                    # ── 2. Unpack designation ──
                                    _tool_card(
                                        "Unpack Designation",
                                        "MPC packed form to human-readable.",
                                        [dcc.Input(
                                            id="tool-unpack-input",
                                            type="text",
                                            placeholder="e.g. K24Y04R, 00433, "
                                                        "~0fr6",
                                            debounce=True,
                                            style=_tool_input_style(),
                                        )],
                                        output_id="tool-unpack-output",
                                        info="Decodes packed designations: "
                                             "K24Y04R \u2192 2024 YR4, "
                                             "00433 \u2192 433, "
                                             "~0fr6 \u2192 780896. "
                                             "Tilde format (~xxxx) encodes "
                                             "permanent numbers \u2265 620000 "
                                             "in base-62.",
                                    ),
                                    # ── 3. Validate / identify designation ──
                                    _tool_card(
                                        "Validate Designation",
                                        "Check format, type, and validity.",
                                        [dcc.Input(
                                            id="tool-validate-input",
                                            type="text",
                                            placeholder="e.g. 2024 YR4, "
                                                        "K24Y04R, C/2023 A3",
                                            debounce=True,
                                            style=_tool_input_style(),
                                        )],
                                        output_id="tool-validate-output",
                                        info="Detects whether a designation "
                                             "is packed or unpacked, "
                                             "provisional or permanent, "
                                             "asteroid or comet. Shows the "
                                             "complementary conversion.",
                                    ),
                                    # ── 4. H mag ↔ diameter ──
                                    _tool_card(
                                        "H Magnitude \u2194 Diameter",
                                        "Convert between absolute magnitude "
                                             "and diameter.",
                                        [html.Div(
                                            style={"display": "flex",
                                                   "gap": "8px",
                                                   "flexWrap": "wrap",
                                                   "alignItems": "center"},
                                            children=[
                                                dcc.Input(
                                                    id="tool-hmag-h",
                                                    type="number",
                                                    placeholder="H mag",
                                                    debounce=True,
                                                    style={
                                                        **_tool_input_style(),
                                                        "width": "90px"},
                                                ),
                                                dcc.Input(
                                                    id="tool-hmag-diam",
                                                    type="number",
                                                    placeholder="D (m)",
                                                    debounce=True,
                                                    style={
                                                        **_tool_input_style(),
                                                        "width": "100px"},
                                                ),
                                                html.Div(
                                                    style={
                                                        "display": "flex",
                                                        "alignItems": "center",
                                                        "gap": "4px"},
                                                    children=[
                                                        html.Span(
                                                            "p\u2092",
                                                            style={
                                                                "fontSize":
                                                                    "12px"}),
                                                        dcc.RadioItems(
                                                            id="tool-hmag-albedo-mode",
                                                            options=[
                                                                {"label":
                                                                    " 0.14",
                                                                 "value":
                                                                    "fixed"},
                                                                {"label":
                                                                    " NEOMOD3",
                                                                 "value":
                                                                    "neomod3"},
                                                                {"label":
                                                                    " custom",
                                                                 "value":
                                                                    "custom"},
                                                            ],
                                                            value="fixed",
                                                            inline=True,
                                                            style={
                                                                "fontSize":
                                                                    "11px",
                                                                "display":
                                                                    "inline-flex",
                                                                "gap": "6px"},
                                                            labelStyle={
                                                                "fontSize":
                                                                    "11px"},
                                                        ),
                                                        dcc.Input(
                                                            id="tool-hmag-albedo",
                                                            type="number",
                                                            value=0.14,
                                                            min=0.01,
                                                            max=1.0,
                                                            step=0.01,
                                                            debounce=True,
                                                            style={
                                                                **_tool_input_style(),
                                                                "width":
                                                                    "70px",
                                                                "display":
                                                                    "none"},
                                                        ),
                                                    ],
                                                ),
                                            ],
                                        )],
                                        output_id="tool-hmag-output",
                                        info="D = 1329 / \u221A(p\u2092) "
                                             "\u00D7 10^(\u2212H/5) km.\n"
                                             "Standard albedo p\u2092 = 0.14 "
                                             "(Harris & Chodas 2021).\n"
                                             "NEOMOD3 uses size-dependent "
                                             "debiased albedos (Nesvorn\u00fd "
                                             "et al. 2024): ~0.15 for H<18, "
                                             "~0.16 for 18\u201422, "
                                             "~0.18 for H>22.",
                                    ),
                                    # ── 5. Tisserand parameter ──
                                    _tool_card(
                                        "Tisserand Parameter",
                                        "Compute T\u2c7c from orbital "
                                        "elements.",
                                        [html.Div(
                                            style={"display": "flex",
                                                   "gap": "8px",
                                                   "flexWrap": "wrap"},
                                            children=[
                                                dcc.Input(
                                                    id="tool-tj-a",
                                                    type="number",
                                                    placeholder="a (AU)",
                                                    debounce=True,
                                                    style={
                                                        **_tool_input_style(),
                                                        "width": "90px"},
                                                ),
                                                dcc.Input(
                                                    id="tool-tj-e",
                                                    type="number",
                                                    placeholder="e",
                                                    debounce=True,
                                                    style={
                                                        **_tool_input_style(),
                                                        "width": "80px"},
                                                ),
                                                dcc.Input(
                                                    id="tool-tj-i",
                                                    type="number",
                                                    placeholder="i (\u00b0)",
                                                    debounce=True,
                                                    style={
                                                        **_tool_input_style(),
                                                        "width": "80px"},
                                                ),
                                            ],
                                        )],
                                        output_id="tool-tj-output",
                                        info="T\u2c7c = a\u2c7c/a + 2\u00b7"
                                             "cos(i)\u00b7\u221A[(a/a\u2c7c)"
                                             "\u00b7(1\u2212e\u00b2)]  where "
                                             "a\u2c7c = 5.2 AU.\n"
                                             "T\u2c7c < 2: hyperbolic, "
                                             "2\u20133: Jupiter-family comet, "
                                             "> 3: asteroidal.",
                                    ),
                                    # ── 6. Orbit classification ──
                                    _tool_card(
                                        "Orbit Classification",
                                        "Classify from orbital elements.",
                                        [html.Div(
                                            style={"display": "flex",
                                                   "gap": "8px",
                                                   "flexWrap": "wrap"},
                                            children=[
                                                dcc.Input(
                                                    id="tool-class-a",
                                                    type="number",
                                                    placeholder="a (AU)",
                                                    debounce=True,
                                                    style={
                                                        **_tool_input_style(),
                                                        "width": "90px"},
                                                ),
                                                dcc.Input(
                                                    id="tool-class-e",
                                                    type="number",
                                                    placeholder="e",
                                                    debounce=True,
                                                    style={
                                                        **_tool_input_style(),
                                                        "width": "80px"},
                                                ),
                                                dcc.Input(
                                                    id="tool-class-i",
                                                    type="number",
                                                    placeholder="i (\u00b0)",
                                                    debounce=True,
                                                    style={
                                                        **_tool_input_style(),
                                                        "width": "80px"},
                                                ),
                                                dcc.Input(
                                                    id="tool-class-q",
                                                    type="number",
                                                    placeholder="q (AU)",
                                                    debounce=True,
                                                    style={
                                                        **_tool_input_style(),
                                                        "width": "90px"},
                                                ),
                                            ],
                                        )],
                                        output_id="tool-class-output",
                                        info="MPC orbit types: "
                                             "Atira (a<1, Q<0.983), "
                                             "Aten (a<1, Q\u22650.983), "
                                             "Apollo (a\u22651, q<1.017)"
                                             ", Amor (a\u22651, 1.017\u2264q<1.3)"
                                             ", Mars Crosser, Main Belt"
                                             ", Jupiter Trojan, Jupiter "
                                             "Coupled (T\u2c7c), Centaur, TNO. "
                                             "q is derived from a,e "
                                             "if not entered.",
                                    ),
                                    # ── 7. Parse obs80 line ──
                                    _tool_card(
                                        "Parse obs80 Line",
                                        "Decode an 80-column observation "
                                        "record.",
                                        [dcc.Input(
                                            id="tool-obs80-input",
                                            type="text",
                                            placeholder="Paste an 80-column "
                                                        "observation line",
                                            debounce=True,
                                            style={
                                                **_tool_input_style(),
                                                "fontFamily": "monospace",
                                                "fontSize": "11px",
                                                "width": "100%"},
                                        )],
                                        output_id="tool-obs80-output",
                                        info="The MPC 80-column format "
                                             "encodes designation (cols 1-12)"
                                             ", discovery flag, observation "
                                             "type, date, RA, Dec, magnitude,"
                                             " band, catalog, and station "
                                             "code in fixed-width fields. "
                                             "Being replaced by ADES format.",
                                    ),
                                    # ── 8. Date converter ──
                                    _tool_card(
                                        "Date Converter",
                                        "MJD, JD, ISO, decimal day, "
                                        "MPC packed.",
                                        [dcc.Input(
                                            id="tool-date-input",
                                            type="text",
                                            placeholder="e.g. 60700, "
                                                "2461087.5, 2024-12-27.238, "
                                                "K24CG",
                                            debounce=True,
                                            style={**_tool_input_style(),
                                                   "width": "320px"},
                                        )],
                                        output_id="tool-date-output",
                                        info="Accepts any of: Modified "
                                             "Julian Date (MJD, e.g. 60700),"
                                             " Julian Date (JD, e.g. "
                                             "2461087.5), ISO date "
                                             "(2024-12-27T05:42:49Z), "
                                             "decimal day (2024-12-27.238), "
                                             "or MPC packed date (K24CG). "
                                             "Shows ISO, JD, and MJD.",
                                    ),
                                    # ── 9. Airmass ↔ altitude ──
                                    _tool_card(
                                        "Airmass \u2194 Altitude",
                                        "Convert between airmass and "
                                        "elevation.",
                                        [html.Div(
                                            style={"display": "flex",
                                                   "gap": "8px",
                                                   "flexWrap": "wrap",
                                                   "alignItems": "center"},
                                            children=[
                                                dcc.Input(
                                                    id="tool-airmass-x",
                                                    type="number",
                                                    placeholder="Airmass",
                                                    debounce=True,
                                                    style={
                                                        **_tool_input_style(),
                                                        "width": "100px"},
                                                ),
                                                dcc.Input(
                                                    id="tool-airmass-alt",
                                                    type="number",
                                                    placeholder="Alt (\u00b0)",
                                                    debounce=True,
                                                    style={
                                                        **_tool_input_style(),
                                                        "width": "100px"},
                                                ),
                                            ],
                                        )],
                                        output_id="tool-airmass-output",
                                        info="X = 1/sin(alt) "
                                             "(plane-parallel). "
                                             "Airmass 1.0 = zenith (90\u00b0"
                                             "), 1.41 = 45\u00b0, "
                                             "2.0 = 30\u00b0, "
                                             "3.0 \u2248 19.5\u00b0. "
                                             "Kasten & Young (1989) "
                                             "refraction-corrected formula "
                                             "used for low altitudes.",
                                    ),
                                    # ── 10. CLN + offset ↔ UTC ──
                                    _tool_card(
                                        "CLN \u2194 UTC",
                                        "Convert between Catalina "
                                        "Lunation Number and UTC date.",
                                        [html.Div(
                                            style={"display": "flex",
                                                   "gap": "8px",
                                                   "flexWrap": "wrap",
                                                   "alignItems": "center"},
                                            children=[
                                                dcc.Input(
                                                    id="tool-cln-date",
                                                    type="text",
                                                    placeholder="CLN or "
                                                        "UTC datetime",
                                                    debounce=True,
                                                    style={
                                                        **_tool_input_style(),
                                                        "width": "200px"},
                                                ),
                                                dcc.Input(
                                                    id="tool-cln-offset",
                                                    type="number",
                                                    placeholder="\u0394 days",
                                                    debounce=True,
                                                    style={
                                                        **_tool_input_style(),
                                                        "width": "90px"},
                                                ),
                                                # hidden — no longer needed
                                                dcc.Input(
                                                    id="tool-cln-tz",
                                                    type="hidden",
                                                    value=7,
                                                ),
                                            ],
                                        )],
                                        output_id="tool-cln-output",
                                        info="Catalina Lunation Number "
                                             "(CLN): full moons since "
                                             "1980-01-02 (CLN 0).\n"
                                             "Mean synodic month = "
                                             "29.530589 days.\n"
                                             "Enter CLN (e.g. 570) with "
                                             "optional \u0394 days offset "
                                             "from that full moon.\n"
                                             "Enter a UTC date/datetime to "
                                             "get CLN + offset.",
                                    ),
                                ],
                            ),
                        ]),
                    ],
                ),
                # ━━━ Tab: Station Report (dev-only, --dev-tabs) ━━━━━━
                # Phase-1 placeholder. Lives on dev under
                # --dev-tabs while Phase-2 (ADS-backed MPEC literature
                # search + Q7 forensic stats) is in flight. Promote
                # by removing the gate.
                *([dcc.Tab(
                    label="Station Report",
                    value="tab-station",
                    className="nav-tab",
                    selected_className="nav-tab--selected",
                    children=[
                        html.Div(style={"paddingTop": "15px",
                                        "fontFamily": "sans-serif"},
                                 children=[
                            html.H2("Station Report",
                                    style={"fontSize": "20px",
                                           "fontWeight": "600",
                                           "marginBottom": "4px"}),
                            html.Div(
                                "Per-site rollup of observations, "
                                "tracklets, and discoveries from "
                                "obs_sbn. NEO vs. non-NEO is computed "
                                "from current orbital elements via "
                                "css_utilities.classify_orbit_label, "
                                "not from the (often-NULL) "
                                "orbit_type_int column. First query "
                                "for an active site can take 2-3 "
                                "minutes; subsequent queries are "
                                "cached for 24 h.",
                                className="subtext",
                                style={"fontSize": "13px",
                                       "marginBottom": "16px",
                                       "maxWidth": "780px"}),
                            # Controls row
                            html.Div(
                                style={"display": "flex",
                                       "gap": "16px",
                                       "alignItems": "flex-end",
                                       "marginBottom": "16px",
                                       "flexWrap": "wrap"},
                                children=[
                                    html.Div(children=[
                                        html.Label("Site code",
                                                   style=LABEL_STYLE),
                                        dcc.Input(
                                            id="station-site",
                                            type="text",
                                            value="V00",
                                            debounce=True,
                                            style={"width": "100px",
                                                   "padding": "4px 8px",
                                                   "fontSize": "13px"},
                                        ),
                                    ]),
                                    html.Div(children=[
                                        html.Label("From (optional)",
                                                   style=LABEL_STYLE),
                                        dcc.Input(
                                            id="station-date-start",
                                            type="date",
                                            value="",
                                            style={"width": "150px",
                                                   "padding": "4px 8px",
                                                   "fontSize": "13px"},
                                        ),
                                    ]),
                                    html.Div(children=[
                                        html.Label("To (optional)",
                                                   style=LABEL_STYLE),
                                        dcc.Input(
                                            id="station-date-end",
                                            type="date",
                                            value="",
                                            style={"width": "150px",
                                                   "padding": "4px 8px",
                                                   "fontSize": "13px"},
                                        ),
                                    ]),
                                    html.Button(
                                        "Run report",
                                        id="station-run-btn",
                                        n_clicks=0,
                                        style={
                                            "padding": "6px 16px",
                                            "fontSize": "13px",
                                            "fontFamily": "sans-serif",
                                            "cursor": "pointer",
                                        },
                                    ),
                                ],
                            ),
                            # Summary line
                            html.Div(
                                "Click 'Run report' to query.",
                                id="station-summary",
                                className="subtext",
                                style={"fontSize": "13px",
                                       "marginBottom": "16px"}),
                            # NEO breakdown
                            html.H3("NEOs",
                                    style={"fontSize": "16px",
                                           "fontWeight": "600",
                                           "marginTop": "20px",
                                           "marginBottom": "8px"}),
                            html.Div(id="station-neo-table",
                                     style={"marginBottom": "8px"}),
                            html.Button(
                                "Download NEO CSV",
                                id="station-neo-dl-btn",
                                n_clicks=0,
                                style={"padding": "4px 12px",
                                       "fontSize": "12px",
                                       "cursor": "pointer"},
                            ),
                            dcc.Download(id="station-neo-dl"),
                            # Non-NEO breakdown
                            html.H3("Non-NEOs (incl. Unclassified)",
                                    style={"fontSize": "16px",
                                           "fontWeight": "600",
                                           "marginTop": "24px",
                                           "marginBottom": "8px"}),
                            html.Div(id="station-non-neo-table",
                                     style={"marginBottom": "8px"}),
                            html.Button(
                                "Download non-NEO CSV",
                                id="station-non-neo-dl-btn",
                                n_clicks=0,
                                style={"padding": "4px 12px",
                                       "fontSize": "12px",
                                       "cursor": "pointer"},
                            ),
                            dcc.Download(id="station-non-neo-dl"),
                            # MPEC stub for Phase 2
                            html.H3("MPEC publications",
                                    style={"fontSize": "16px",
                                           "fontWeight": "600",
                                           "marginTop": "24px",
                                           "marginBottom": "8px"}),
                            html.Div(
                                "Coming in Phase 2 (ADS API "
                                "integration). Will list MPECs that "
                                "include observations from this "
                                "site, with bibcode and DOI links.",
                                className="subtext",
                                style={"fontSize": "13px"}),
                        ]),
                    ],
                )] if _DEV_TABS else []),
                # ━━━ Tab: About ━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
                dcc.Tab(
                    label="About",
                    value="tab-about",
                    className="nav-tab",
                    selected_className="nav-tab--selected",
                    children=[
                        html.Div(style={"paddingTop": "15px",
                                        "fontFamily": "sans-serif"},
                                 children=[
                            html.H2("About this dashboard",
                                     style={"fontSize": "22px",
                                            "fontWeight": "600",
                                            "marginBottom": "6px"}),
                            html.Div(
                                "Interactive views of NEO discovery "
                                "statistics, multi-survey reach, "
                                "follow-up timing, and the cross-source "
                                "NEO consensus catalog. Data is rebuilt "
                                "nightly from the MPC PostgreSQL replica "
                                "maintained at the Catalina Sky Survey, "
                                "University of Arizona.",
                                className="subtext",
                                style={"fontSize": "15px",
                                       "lineHeight": "1.5",
                                       "marginBottom": "20px",
                                       "maxWidth": "720px"}),
                            html.Div(
                                style={
                                    "display": "grid",
                                    "gridTemplateColumns":
                                        "repeat(auto-fill, minmax(380px, 1fr))",
                                    "gap": "16px",
                                },
                                children=[
                                    # ── Get in touch ──
                                    html.Div(
                                        style={
                                            "border":
                                                "1px solid var(--hr-color, #ccc)",
                                            "borderRadius": "8px",
                                            "padding": "14px 16px",
                                            "backgroundColor":
                                                "var(--paper-bg, white)",
                                        },
                                        children=[
                                            html.Div(
                                                html.Span(
                                                    "Get in touch",
                                                    style={
                                                        "fontWeight": "600",
                                                        "fontSize": "16px"}),
                                                style={"marginBottom": "12px"}),
                                            html.Div([
                                                html.Strong("Source code: "),
                                                html.A(
                                                    "github.com/rlseaman/"
                                                    "CSS_MPC_toolkit",
                                                    href="https://github.com/"
                                                         "rlseaman/"
                                                         "CSS_MPC_toolkit",
                                                    target="_blank",
                                                    rel="noopener noreferrer",
                                                ),
                                            ], style={"fontSize": "15px",
                                                      "lineHeight": "1.6",
                                                      "marginBottom": "8px"}),
                                            html.Div([
                                                html.Strong("Contact: "),
                                                html.A(
                                                    "contact@"
                                                    "hotwireduniverse.org",
                                                    href="mailto:contact@"
                                                         "hotwireduniverse.org",
                                                ),
                                            ], style={"fontSize": "15px",
                                                      "lineHeight": "1.6",
                                                      "marginBottom": "8px"}),
                                            html.Div([
                                                html.Strong("Maintainer: "),
                                                "Rob Seaman, Catalina Sky "
                                                "Survey / Lunar & Planetary "
                                                "Laboratory, University of "
                                                "Arizona.",
                                            ], style={"fontSize": "15px",
                                                      "lineHeight": "1.6"}),
                                        ],
                                    ),
                                    # ── Operations status (badges) ──
                                    *([c] if (c := _status_badge_card()) else []),
                                    # ── Release notes ──
                                    html.Div(
                                        style={
                                            "border":
                                                "1px solid var(--hr-color, #ccc)",
                                            "borderRadius": "8px",
                                            "padding": "14px 16px",
                                            "backgroundColor":
                                                "var(--paper-bg, white)",
                                        },
                                        children=[
                                            html.Div(
                                                html.Span(
                                                    "Release notes",
                                                    style={
                                                        "fontWeight": "600",
                                                        "fontSize": "16px"}),
                                                style={"marginBottom":
                                                       "12px"}),
                                            html.Ul(
                                                style={"fontSize": "14px",
                                                       "lineHeight": "1.55",
                                                       "paddingLeft":
                                                           "18px",
                                                       "margin": "0"},
                                                children=[
                                                    html.Li([
                                                        html.Strong(
                                                            "2026-05-10 "
                                                            "(Phase 3A) — "),
                                                        "Follow-up "
                                                        "Comparison "
                                                        "adds a V-mag "
                                                        "depth filter "
                                                        "with a "
                                                        "double-ended "
                                                        "range slider "
                                                        "and a choice "
                                                        "of three "
                                                        "depth "
                                                        "statistics "
                                                        "(Median + "
                                                        "1.4826·MAD, "
                                                        "Mean + 1σ, "
                                                        "95th "
                                                        "percentile). "
                                                        "Per-station "
                                                        "V-corrected "
                                                        "mag "
                                                        "distributions "
                                                        "are derived "
                                                        "from the most "
                                                        "recent 5 "
                                                        "years of NEO "
                                                        "observations.",
                                                    ]),
                                                    html.Li([
                                                        html.Strong(
                                                            "2026-05-10 "
                                                            "(Phase 2B) — "),
                                                        "Follow-up "
                                                        "Comparison adds "
                                                        "a Time scope "
                                                        "radio "
                                                        "(Discovery "
                                                        "apparition / "
                                                        "All time / "
                                                        "Recovery only). "
                                                        "All-time and "
                                                        "recovery modes "
                                                        "are backed by "
                                                        "a new lifetime "
                                                        "cache covering "
                                                        "every NEO × "
                                                        "station ever, "
                                                        "not just the "
                                                        "discovery "
                                                        "apparition. "
                                                        "Multi-survey "
                                                        "Comparison's "
                                                        "Survey-reach "
                                                        "chart also "
                                                        "gains a Metric "
                                                        "selector. "
                                                        "Follow-up "
                                                        "Comparison "
                                                        "promoted to "
                                                        "production.",
                                                    ]),
                                                    html.Li([
                                                        html.Strong(
                                                            "2026-05-09 "
                                                            "(Phase 2A) — "),
                                                        "Follow-up "
                                                        "Comparison adds "
                                                        "a Metric "
                                                        "selector "
                                                        "(NEOs / "
                                                        "Tracklets / "
                                                        "Observations). "
                                                        "Tracklet and "
                                                        "observation "
                                                        "counts come "
                                                        "from 28 pre-"
                                                        "aggregated "
                                                        "FILTER columns "
                                                        "added to the "
                                                        "apparition "
                                                        "cache.",
                                                    ]),
                                                    html.Li([
                                                        html.Strong(
                                                            "2026-05-09 "
                                                            "(Phase 1) — "),
                                                        "Follow-up "
                                                        "Comparison tab "
                                                        "lands on dev: "
                                                        "world map of "
                                                        "MPC obscodes, "
                                                        "selectable "
                                                        "projection, "
                                                        "log/linear "
                                                        "color-by-NEO-"
                                                        "count, "
                                                        "follow-up "
                                                        "window selector "
                                                        "(1 d / 1 wk / "
                                                        "1 lunation / "
                                                        "100 d / 200 d), "
                                                        "post-discovery vs "
                                                        "include-"
                                                        "precoveries "
                                                        "toggle.",
                                                    ]),
                                                    html.Li([
                                                        html.Strong(
                                                            "2026-05-07 — "),
                                                        "NEO Consensus: "
                                                        "smarter NEOfixer "
                                                        "rule (smart q-"
                                                        "rule keeps long-"
                                                        "arc divergences, "
                                                        "drops boundary "
                                                        "disagreements); "
                                                        "tab gains NF q / "
                                                        "NEO% / U columns "
                                                        "and a 'Disc by' "
                                                        "column from the "
                                                        "new obs_summary "
                                                        "matview.",
                                                    ]),
                                                    html.Li([
                                                        html.Strong(
                                                            "2026-04-28 — "),
                                                        "NEO Consensus + "
                                                        "banner-level "
                                                        "source-membership "
                                                        "filter promoted "
                                                        "to prod; default "
                                                        "filter is "
                                                        "all_six.",
                                                    ]),
                                                    html.Li([
                                                        html.Strong(
                                                            "2026-04-27 — "),
                                                        "Production "
                                                        "hardening: dash "
                                                        "under launchd, "
                                                        "waitress WSGI, "
                                                        "first pip-audit "
                                                        "pass.",
                                                    ]),
                                                    html.Li([
                                                        html.Strong(
                                                            "2026-04-24 — "),
                                                        "Gizmo replica "
                                                        "(PostgreSQL 18.3 "
                                                        "on NVMe) is now "
                                                        "the dev "
                                                        "platform. "
                                                        "obs_sbn_neo "
                                                        "matview drives "
                                                        "LOAD_SQL / "
                                                        "APPARITION_SQL.",
                                                    ]),
                                                ]),
                                        ],
                                    ),
                                ],
                            ),
                            # ── FAQ card (below the grid) ───────────────
                            html.Div(
                                style={
                                    "border":
                                        "1px solid var(--hr-color, #ccc)",
                                    "borderRadius": "8px",
                                    "padding": "14px 16px",
                                    "backgroundColor":
                                        "var(--paper-bg, white)",
                                    "marginTop": "16px",
                                    "maxWidth": "720px",
                                },
                                children=[
                                    html.Div(
                                        html.Span(
                                            "FAQ",
                                            style={"fontWeight": "600",
                                                   "fontSize": "16px"}),
                                        style={"marginBottom": "12px"}),
                                    # Q: data freshness
                                    html.Div([
                                        html.Strong(
                                            "How current is the data? "),
                                        "Caches rebuild nightly at 06:00 "
                                        "MST from the MPC PostgreSQL "
                                        "replica, so most views are up "
                                        "to ~24 hours behind MPC. The "
                                        "MPEC Browser fetches live."
                                    ], style={"fontSize": "15px",
                                              "lineHeight": "1.6",
                                              "marginBottom": "10px"}),
                                    # Q: NEO definition
                                    html.Div([
                                        html.Strong("What's a NEO here? "),
                                        "Perihelion distance q ≤ 1.3 AU. "
                                        "Almost every tab is NEO-only; "
                                        "Asteroid Classes is the one "
                                        "exception and shows the full "
                                        "~1.5M-object catalog."
                                    ], style={"fontSize": "15px",
                                              "lineHeight": "1.6",
                                              "marginBottom": "10px"}),
                                    # Q: six sources rationale
                                    html.Div([
                                        html.Strong(
                                            "Why six sources side by "
                                            "side? "),
                                        "MPC NEA.txt, mpc_orbits, JPL "
                                        "CNEOS, ESA NEOCC, CSS NEOfixer, "
                                        "and Lowell astorb each apply "
                                        "slightly different inclusion "
                                        "rules (NEOCP candidates, "
                                        "find_orb cutoffs, recently "
                                        "delisted objects, …). The "
                                        "Consensus tab surfaces "
                                        "agreements and disagreements; "
                                        "we don't pick a winner."
                                    ], style={"fontSize": "15px",
                                              "lineHeight": "1.6",
                                              "marginBottom": "10px"}),
                                    # Q: orbit class derivation
                                    html.Div([
                                        html.Strong(
                                            "How are orbit classes "
                                            "computed? "),
                                        "Derived from current orbital "
                                        "elements (q, e, i) using the "
                                        "MPC's published rules. The "
                                        "raw orbit_type_int column is "
                                        "missing for ~35% of objects, "
                                        "so we don't rely on it."
                                    ], style={"fontSize": "15px",
                                              "lineHeight": "1.6",
                                              "marginBottom": "10px"}),
                                    # Q: map projections
                                    html.Div([
                                        html.Strong(
                                            "Which map projection "
                                            "should I pick? "),
                                        html.Em("Equirectangular"),
                                        " is the simplest "
                                        "(lat/lon = x/y) and good for "
                                        "side-by-side numerical "
                                        "comparison. ",
                                        html.Em("Natural earth"),
                                        " (default) and ",
                                        html.Em("Robinson"),
                                        " are general-purpose "
                                        "compromises that minimize "
                                        "shape and area distortion "
                                        "globally. ",
                                        html.Em("Mollweide"),
                                        " is equal-area — useful when "
                                        "you care about relative "
                                        "geographic coverage. ",
                                        html.Em("Mercator"),
                                        " preserves angles and is "
                                        "familiar from web maps but "
                                        "wildly inflates polar "
                                        "regions. ",
                                        html.Em("Miller"),
                                        " is a Mercator variant that "
                                        "tames polar inflation. ",
                                        html.Em("Kavrayskiy VII"),
                                        " is a pseudo-cylindrical "
                                        "compromise favored by Soviet "
                                        "atlases. ",
                                        html.Em("Orthographic"),
                                        " shows the Earth as a globe "
                                        "from a fixed viewpoint — "
                                        "great for visualizing one "
                                        "hemisphere at a time, "
                                        "useless for the other. ",
                                        html.Em("Note: "),
                                        "the Follow-up Comparison "
                                        "tab's viewport-aware "
                                        "filtering (stats card and "
                                        "bar chart restricting to "
                                        "the visible map area) is "
                                        "exact for ",
                                        html.Em("equirectangular"),
                                        ", ",
                                        html.Em("Mercator"),
                                        ", and ",
                                        html.Em("Miller"),
                                        " — those projections expose "
                                        "their viewport rectangle "
                                        "directly. Other projections "
                                        "use an approximate bbox "
                                        "derived from center + zoom, "
                                        "so the filter is "
                                        "best-effort.",
                                    ], style={"fontSize": "15px",
                                              "lineHeight": "1.6",
                                              "marginBottom": "10px"}),
                                    # Q: mobile
                                    html.Div([
                                        html.Strong(
                                            "Why does my phone screen "
                                            "look cramped? "),
                                        "The dashboard is currently "
                                        "desktop-oriented. A "
                                        "mobile-friendly variant is on "
                                        "the roadmap."
                                    ], style={"fontSize": "15px",
                                              "lineHeight": "1.6",
                                              "marginBottom": "10px"}),
                                    # Q: contact / report a bug
                                    html.Div([
                                        html.Strong(
                                            "How do I report a bug or "
                                            "suggest a feature? "),
                                        "GitHub issues at the repo link "
                                        "above, or email ",
                                        html.A(
                                            "contact@"
                                            "hotwireduniverse.org",
                                            href="mailto:contact@"
                                                 "hotwireduniverse.org",
                                        ),
                                        ".",
                                    ], style={"fontSize": "15px",
                                              "lineHeight": "1.6"}),
                                ],
                            ),
                        ]),
                    ],
                ),
            ],
        ),
    ],
)


# ---------------------------------------------------------------------------
# Theme callback — update page background + text colors via CSS variables
# ---------------------------------------------------------------------------

@app.callback(
    Output("page-container", "style"),
    Input("theme-toggle", "value"),
)
def update_theme(theme_name):
    t = theme(theme_name)
    return {
        "backgroundColor": t["page"],
        "color": t["text"],
        "minHeight": "100vh",
        "padding": "20px",
        "--subtext-color": t["subtext"],
        "--hr-color": t["hr_color"],
        "--paper-bg": t["paper"],
        "--tab-border": t["hr_color"],
        "--row-hover": t["row_hover"],
    }


# ---------------------------------------------------------------------------
# Service health check — banner-level connectivity status
# ---------------------------------------------------------------------------

@app.callback(
    Output("service-health-bar", "children"),
    Output("service-health-data", "data"),
    Input("service-health-poll", "n_intervals"),
)
def update_service_health(_n):
    """Periodically check external service connectivity."""
    import threading

    results = {}

    def _check():
        nonlocal results
        results = check_service_health()

    # Run in a thread with a timeout so we don't block callbacks
    t = threading.Thread(target=_check, daemon=True)
    t.start()
    t.join(timeout=15)

    if not results:
        # Timed out or not yet checked
        return html.Div(), {}

    _ss = {"fontFamily": "sans-serif", "fontSize": "11px"}
    dots = []
    for name in ["NEOfixer", "MPC", "JPL", "Sentry", "NEOCC"]:
        ok = results.get(name, False)
        color = "#4caf50" if ok else "#f5a623"
        dots.append(html.Span(children=[
            html.Span("\u25cf ", className="color-explicit",
                      style={"--explicit-color": color}),
            name,
        ], style={**_ss, "marginRight": "10px"}))

    bar = html.Div(
        style={"display": "flex", "flexWrap": "wrap",
               "alignItems": "center", "gap": "2px",
               "padding": "2px 12px", "marginBottom": "4px"},
        children=[
            html.Span("Services: ", style={**_ss,
                       "color": "var(--subtext-color, #888)",
                       "marginRight": "6px"}),
            *dots,
        ],
    )
    return bar, results


# ---------------------------------------------------------------------------
# Observability site selector — buttons + custom input → Store
# ---------------------------------------------------------------------------

@app.callback(
    Output("obs-site-selected", "data"),
    Input({"type": "obs-site-btn", "code": ALL}, "n_clicks"),
    Input({"type": "obs-site-custom", "code": ALL}, "value"),
    prevent_initial_call=True,
)
def select_obs_site(btn_clicks, custom_values):
    """Update selected site from button click or custom code entry."""
    trigger = ctx.triggered_id
    if isinstance(trigger, dict):
        if trigger.get("type") == "obs-site-btn":
            return trigger["code"]
        if trigger.get("type") == "obs-site-custom":
            val = custom_values[0] if custom_values else ""
            if val and len(val.strip()) >= 2:
                return val.strip().upper()
    return no_update



# ---------------------------------------------------------------------------
# Refresh-banner callback — show notice when cron job is updating caches
# ---------------------------------------------------------------------------

_SENTINEL_FILE = os.path.join(_APP_DIR, ".refreshing")


@app.callback(
    Output("refresh-banner", "children"),
    Input("refresh-check", "n_intervals"),
)
def check_refresh_status(_n):
    if os.path.exists(_SENTINEL_FILE):
        return html.Div(
            f"Data refresh in progress \u2014 results shown are from "
            f"the previous update ({query_timestamp}).",
            className="status-banner",
            style={
                "backgroundColor": "#fff3cd",
                "--banner-color": "#856404",
                "padding": "10px 20px",
                "borderRadius": "4px",
                "marginBottom": "10px",
                "fontFamily": "sans-serif",
                "fontSize": "14px",
                "textAlign": "center",
                "border": "1px solid #ffc107",
            },
        )
    return None


# ---------------------------------------------------------------------------
# Loading-banner callback — shown while data loads at startup
# ---------------------------------------------------------------------------

@app.callback(
    Output("loading-banner", "children"),
    Output("loading-check", "disabled"),
    Output("subtitle-text", "children"),
    Input("loading-check", "n_intervals"),
)
def check_loading_status(_n):
    if _data_ready.is_set():
        if _data_error:
            banner = html.Div(
                f"Error loading data: {_data_error}",
                className="status-banner",
                style={
                    "backgroundColor": "#f8d7da",
                    "--banner-color": "#721c24",
                    "padding": "10px 20px",
                    "borderRadius": "4px",
                    "marginBottom": "10px",
                    "fontFamily": "sans-serif",
                    "fontSize": "14px",
                    "textAlign": "center",
                    "border": "1px solid #f5c6cb",
                },
            )
            return banner, True, "Data load failed"
        count = f"{len(df):,}" if df is not None else "?"
        subtitle = f"Source: MPC/SBN database ({count} NEO discoveries)"
        return None, True, subtitle
    return html.Div(
        "Loading data from cache (please wait)...",
        className="status-banner",
        style={
            "backgroundColor": "#cce5ff",
            "--banner-color": "#004085",
            "padding": "10px 20px",
            "borderRadius": "4px",
            "marginBottom": "10px",
            "fontFamily": "sans-serif",
            "fontSize": "14px",
            "textAlign": "center",
            "border": "1px solid #b8daff",
        },
    ), False, "Loading data..."


# ---------------------------------------------------------------------------
# Reset callback — restore default control values
# ---------------------------------------------------------------------------

def _get_defaults():
    """Return default control values using current year_min/year_max."""
    return {
        # Tab 1
        "year-range": [1995, year_max],
        "size-filter": "split",
        "cumulative-toggle": "annual",
        # Tab 2
        "h-year-range": [year_min, year_max],
        "h-range": [16.25, 22.75],
        "h-yscale": "linear",
        "h-mode": "cumul",
        "size-mapping": "neomod3",
        "comp-labels-toggle": ["show"],
        # Tab 3
        "comp-year-range": [2004, year_max],
        "comp-size-filter": "all",
        "comp-survey-select": ["Catalina Survey", "Pan-STARRS", "ATLAS"],
        "comp-precovery": "post_only",
        "comp-window": 200,
        "comp-group-mode": "project",
        "comp-venn-labels": "counts",
        # Tab 4
        "fu-year-range": [2004, year_max],
        "fu-size-filter": "all",
        "fu-max-days": 90,
        # Tab 5
        "circ-year-range": [2004, year_max],
        "circ-size-filter": "all",
        "circ-color-by": "survey",
        "circ-sites": [],
        "circ-rate-units": _RATE_UNIT_DEFAULT,
        "circ-profile-x": "h",
        "circ-profile-y": "rate",
        # Tab 6 — Boxscore
        "box-grouping": "fine",
        "box-filters": [],
        "box-h-range": [5, 32],
        # Tab 7 — Tools
        "tool-pack-input": "",
        "tool-unpack-input": "",
        "tool-validate-input": "",
        "tool-hmag-h": None,
        "tool-hmag-diam": None,
        "tool-hmag-albedo": 0.14,
        "tool-hmag-albedo-mode": "fixed",
        "tool-tj-a": None,
        "tool-tj-e": None,
        "tool-tj-i": None,
        "tool-class-a": None,
        "tool-class-e": None,
        "tool-class-i": None,
        "tool-class-q": None,
        "tool-obs80-input": "",
        "tool-date-input": "",
        "tool-airmass-x": None,
        "tool-airmass-alt": None,
        "tool-cln-date": "",
        "tool-cln-offset": None,
        "tool-cln-tz": 7,
        # Tab 10 — Station Report (dev only)
        **({"station-site": "V00",
            "station-date-start": "",
            "station-date-end": ""} if _DEV_TABS else {}),
        # Tab 11 — Observation history
        "obshist-designation": "",
        # Apophis is the default object, so default the class filter
        # to the NEO group it belongs to.  Matches `_NEO_GROUP_LABELS`
        # below — keep both lists in sync.
        "obshist-classes": ["Atira", "Aten", "Apollo",
                            "Near Amor", "Distant Amor"],
        "obshist-filters": [],
        "obshist-h-range": [0, 32],
        "obshist-arc-range": [0, 50000],
        "obshist-nopp-range": [0, 30],
        "obshist-nobs-range": [0, 500],
        "obshist-collapse": [],
        # Finding-chart controls below the table
        "fc-projection": "hammer",
        "fc-colormap": "Viridis",
        "fc-center-ra": 0,
        "fc-pred-window": 1,
        "fc-overlays": ["grid", "ecliptic", "galactic",
                        "prediction_labels"],
        "fc-vmag-limit": [14, 28],
        "fc-elong-min": 60,
        # Shared
        "group-by": "combined",
        "plot-height": "700",
        "neo-source-filter": "all_six",
    }

_TAB_KEYS = {
    "tab-mpec": set(),       # no resettable controls
    "tab-consensus": set(),  # has its own consensus-reset button
    "tab-about": set(),      # static content
    "tab-station": ({"station-site", "station-date-start",
                     "station-date-end"} if _DEV_TABS else set()),
    "tab-discovery": {"year-range", "size-filter", "cumulative-toggle"},
    "tab-neomod": {"h-year-range", "h-range", "h-yscale", "h-mode",
                    "size-mapping", "comp-labels-toggle"},
    "tab-comparison": {"comp-year-range", "comp-size-filter",
                       "comp-survey-select", "comp-precovery",
                       "comp-window", "comp-group-mode",
                       "comp-venn-labels"},
    "tab-followup": {"fu-year-range", "fu-size-filter", "fu-max-days"},
    "tab-circumstances": {"circ-year-range", "circ-size-filter",
                          "circ-color-by", "circ-sites",
                          "circ-rate-units", "circ-profile-x",
                          "circ-profile-y"},
    "tab-boxscore": {"box-grouping", "box-filters", "box-h-range"},
    "tab-tools": {"tool-pack-input", "tool-unpack-input",
                   "tool-validate-input", "tool-hmag-h", "tool-hmag-diam",
                   "tool-hmag-albedo", "tool-hmag-albedo-mode",
                   "tool-tj-a", "tool-tj-e", "tool-tj-i",
                   "tool-class-a", "tool-class-e", "tool-class-i",
                   "tool-class-q", "tool-obs80-input", "tool-date-input",
                   "tool-airmass-x", "tool-airmass-alt",
                   "tool-cln-date", "tool-cln-offset", "tool-cln-tz"},
    "tab-obshist": {"obshist-designation", "obshist-classes",
                    "obshist-filters", "obshist-h-range",
                    "obshist-arc-range", "obshist-nopp-range",
                    "obshist-nobs-range", "obshist-collapse",
                    "fc-projection", "fc-colormap", "fc-center-ra",
                    "fc-pred-window", "fc-overlays", "fc-vmag-limit",
                    "fc-elong-min"},
}
_SHARED_KEYS = {"group-by", "plot-height", "neo-source-filter"}

# Output order must match the tuple returned by reset_controls
_RESET_ORDER = [
    "year-range", "size-filter", "cumulative-toggle",
    "h-year-range", "h-range", "h-yscale", "h-mode",
    "size-mapping", "comp-labels-toggle",
    "comp-year-range", "comp-size-filter", "comp-survey-select",
    "comp-precovery", "comp-window", "comp-group-mode",
    "comp-venn-labels",
    "fu-year-range", "fu-size-filter", "fu-max-days",
    "circ-year-range", "circ-size-filter", "circ-color-by",
    "circ-sites", "circ-rate-units", "circ-profile-x", "circ-profile-y",
    "box-grouping", "box-filters", "box-h-range",
    "tool-pack-input", "tool-unpack-input", "tool-validate-input",
    "tool-hmag-h", "tool-hmag-diam", "tool-hmag-albedo",
    "tool-hmag-albedo-mode",
    "tool-tj-a", "tool-tj-e", "tool-tj-i",
    "tool-class-a", "tool-class-e", "tool-class-i", "tool-class-q",
    "tool-obs80-input", "tool-date-input",
    "tool-airmass-x", "tool-airmass-alt",
    "tool-cln-date", "tool-cln-offset", "tool-cln-tz",
    # Station Report controls are dev-only; on prod they aren't in
    # the layout, and listing them as Outputs on a non-allow_duplicate
    # callback silently breaks the whole callback on the client.
    *(["station-site", "station-date-start", "station-date-end"]
      if _DEV_TABS else []),
    "obshist-designation", "obshist-classes", "obshist-filters",
    "obshist-h-range", "obshist-arc-range", "obshist-nopp-range",
    "obshist-nobs-range", "obshist-collapse",
    "fc-projection", "fc-colormap", "fc-center-ra", "fc-pred-window",
    "fc-overlays", "fc-vmag-limit", "fc-elong-min",
    "group-by", "plot-height", "neo-source-filter",
]


@app.callback(
    Output("cache-refresh-label", "children"),
    Input("cache-refresh-poll", "n_intervals"),
)
def update_cache_refresh_label(_n):
    # Re-reads parquet mtimes so a long-open tab picks up the daily
    # 06:00 refresh without a manual reload. Cheap enough to fire
    # every 5 minutes (interval=300_000 ms).
    return _cache_refresh_label()


# ── Banner-level NEO source filter ─────────────────────────────────
# Show the dropdown only on tabs whose plots actually slice df by
# source. Hide on MPEC Browser, Asteroid Classes (full mpc_orbits),
# Tools (calculators), and the Consensus tab (which has its own
# richer filter set). The hidden state preserves the dropdown's
# value so users don't lose their pick when navigating elsewhere.
_NEO_SOURCE_FILTER_TABS = {
    "tab-discovery", "tab-neomod", "tab-comparison",
    "tab-followup", "tab-circumstances",
}


@app.callback(
    Output("neo-source-filter-container", "style"),
    Input("tabs", "value"),
)
def _toggle_source_filter_visibility(active_tab):
    if active_tab in _NEO_SOURCE_FILTER_TABS:
        return {"display": "block"}
    return {"display": "none"}


# ── Banner-level Group by — show only when it actually affects the
# active view. Three tabs read Input("group-by"), but two of them
# have orthogonal controls that override it:
#   tab-discovery     → size-filter="split" stacks by size class and
#                       ignores group-by (default state).
#   tab-circumstances → circ-color-by != "survey" colors by size or
#                       year and ignores group-by.
#   tab-neomod        → always uses group-by.
# Hiding when overridden keeps the banner uncluttered and avoids
# the "this control does nothing" confusion.
@app.callback(
    Output("group-by-container", "style"),
    Input("tabs", "value"),
    Input("size-filter", "value"),
    Input("circ-color-by", "value"),
)
def _toggle_group_by_visibility(active_tab, size_filter, circ_color_by):
    show = {"display": "block"}
    hide = {"display": "none"}
    if active_tab == "tab-discovery":
        return show if size_filter != "split" else hide
    if active_tab == "tab-neomod":
        return show
    if active_tab == "tab-circumstances":
        return show if circ_color_by == "survey" else hide
    return hide


# Plot-height has no effect on the Observation-history tab (the
# per-object plot ships at a fixed 720 px) — hide the selector when
# the user is on that tab so they don't think it's broken.
_NO_PLOT_HEIGHT_TABS = {"tab-mpec", "tab-tools", "tab-consensus",
                        "tab-about", "tab-obshist", "tab-station"}


@app.callback(
    Output("plot-height-container", "style"),
    Input("tabs", "value"),
)
def _toggle_plot_height_visibility(active_tab):
    if active_tab in _NO_PLOT_HEIGHT_TABS:
        return {"display": "none"}
    return {"display": "block"}


@app.callback(
    Output("neo-source-filter-caption", "children"),
    Input("neo-source-filter", "value"),
)
def _update_source_filter_caption(source):
    if df is None:
        return ""
    total = len(df)
    matched = len(_apply_source_filter(df, source))
    if source == "any" or matched == total:
        return f"{total:,} NEOs (no filter)"
    return f"{matched:,} of {total:,} matched"


@app.callback(
    [Output(k, "value", allow_duplicate=True) for k in _RESET_ORDER]
    # fc-vmag-limit's min/max/marks (not just value) need restoring
    # to defaults — `update_finding_chart` rewrites them when an
    # object's predicted-V range is known, and they'd otherwise stay
    # pinned to that range across a Reset.  Clearing fc-slider-state
    # also forces the next finding-chart rebuild to re-snap the slider
    # cleanly from the new object's predictions.
    + [Output("fc-vmag-limit", "min", allow_duplicate=True),
       Output("fc-vmag-limit", "max", allow_duplicate=True),
       Output("fc-vmag-limit", "marks", allow_duplicate=True),
       Output("fc-slider-state", "data", allow_duplicate=True),
       # Clearing plot-state and selected_rows together puts the
       # obshist plot callback into its "first activation" branch on
       # the next fire, which reloads the default object (Apophis).
       Output("obshist-plot-state", "data", allow_duplicate=True),
       Output("obshist-table", "selected_rows", allow_duplicate=True)],
    Input("reset-tab-btn", "n_clicks"),
    Input("reset-all-btn", "n_clicks"),
    State("tabs", "value"),
    prevent_initial_call=True,
)
def reset_controls(_tab_clicks, _all_clicks, active_tab):
    triggered = ctx.triggered_id
    defaults = _get_defaults()
    if triggered == "reset-all-btn":
        reset_keys = set(defaults)
    elif triggered == "reset-tab-btn":
        reset_keys = _TAB_KEYS.get(active_tab, set()) | _SHARED_KEYS
    else:
        raise PreventUpdate
    values = tuple(
        defaults[k] if k in reset_keys else no_update
        for k in _RESET_ORDER
    )
    if "fc-vmag-limit" in reset_keys:
        slider_extras = (14, 28, {14: "14", 28: "28"}, None)
    else:
        slider_extras = (no_update,) * 4
    # Obshist controls being reset → also snap the displayed object
    # back to Apophis.  Clearing plot-state and selected_rows lets
    # update_obshist_plot reload the default on its next fire.
    if "obshist-classes" in reset_keys:
        obj_extras = (None, [])
    else:
        obj_extras = (no_update, no_update)
    return values + slider_extras + obj_extras


# ---------------------------------------------------------------------------
# Discovery-by-year callback
# ---------------------------------------------------------------------------

@app.callback(
    Output("discovery-bar", "figure"),
    Output("size-histogram", "figure"),
    Output("top-stations-table", "figure"),
    Input("year-range", "value"),
    Input("group-by", "value"),
    Input("size-filter", "value"),
    Input("cumulative-toggle", "value"),
    Input("theme-toggle", "value"),
    Input("plot-height", "value"),
    Input("tabs", "value"),
    Input("neo-source-filter", "value"),
)
def update_charts(year_range, group_by, size_filter, view_mode, theme_name,
                  plot_height, _tab, neo_source):
    if df is None:
        raise PreventUpdate
    t = theme(theme_name)
    y0, y1 = year_range
    df_view = _apply_source_filter(df, neo_source)
    filtered = df_view[(df_view["disc_year"] >= y0) & (df_view["disc_year"] <= y1)]

    if size_filter not in ("all", "split"):
        filtered = filtered[filtered["size_class"] == size_filter]

    # -- Main bar chart --
    if size_filter == "split":
        # Stack by size class (overrides Group by)
        color_col = "size_class"
        counts = filtered.groupby(
            ["disc_year", color_col]).size().reset_index(name="count")

        if view_mode == "cumulative":
            all_years = range(
                int(counts["disc_year"].min()),
                int(counts["disc_year"].max()) + 1)
            all_groups = counts[color_col].unique()
            full_idx = pd.MultiIndex.from_product(
                [all_years, all_groups], names=["disc_year", color_col])
            counts = (counts.set_index(["disc_year", color_col])
                      .reindex(full_idx, fill_value=0).reset_index())
            counts = counts.sort_values("disc_year")
            counts["count"] = counts.groupby(color_col)["count"].cumsum()

        bar_fig = go.Figure()
        for i, (label, _, _) in enumerate(H_BINS):
            gdata = counts[counts[color_col] == label]
            if len(gdata) > 0:
                bar_fig.add_trace(go.Bar(
                    x=gdata["disc_year"], y=gdata["count"], name=label,
                    marker_color=SIZE_COLORS[i],
                    hovertemplate=("Year %{x}<br>" + label
                                   + ": %{y:,}<extra></extra>"),
                ))

    elif group_by == "combined":
        counts = filtered.groupby("disc_year").size().reset_index(name="count")
        if view_mode == "cumulative":
            counts = counts.sort_values("disc_year")
            counts["count"] = counts["count"].cumsum()
        bar_fig = go.Figure(go.Bar(
            x=counts["disc_year"], y=counts["count"],
            marker_color="#607D8B",
            hovertemplate="Year %{x}<br>%{y:,} discoveries<extra></extra>",
        ))
    else:
        color_col = "project" if group_by == "project" else "station_name"
        counts = filtered.groupby(
            ["disc_year", color_col]).size().reset_index(name="count")

        if view_mode == "cumulative":
            all_years = range(
                int(counts["disc_year"].min()),
                int(counts["disc_year"].max()) + 1)
            all_groups = counts[color_col].unique()
            full_idx = pd.MultiIndex.from_product(
                [all_years, all_groups], names=["disc_year", color_col])
            counts = (counts.set_index(["disc_year", color_col])
                      .reindex(full_idx, fill_value=0).reset_index())
            counts = counts.sort_values("disc_year")
            counts["count"] = counts.groupby(color_col)["count"].cumsum()

        if group_by == "project":
            color_order = [p for p in DISCOVERY_PROJECT_ORDER
                           if p in counts[color_col].unique()]
            color_map = PROJECT_COLORS
        else:
            top = (counts.groupby(color_col)["count"]
                   .sum().nlargest(15).index.tolist())
            counts.loc[~counts[color_col].isin(top), color_col] = "Others"
            counts = (counts.groupby(["disc_year", color_col])
                      .sum().reset_index())
            color_order = top + (
                ["Others"] if "Others" in counts[color_col].values else [])
            color_map = None

        bar_fig = go.Figure()
        for gname in color_order:
            gdata = counts[counts[color_col] == gname]
            bar_fig.add_trace(go.Bar(
                x=gdata["disc_year"], y=gdata["count"], name=gname,
                marker_color=(color_map or {}).get(gname),
                hovertemplate=("Year %{x}<br>" + gname
                               + ": %{y:,}<extra></extra>"),
            ))

    title = "NEO Discoveries"
    if size_filter == "split":
        title += " by Size Class"
    elif group_by != "combined":
        title += f" by {'Project' if group_by == 'project' else 'Station'}"
    if size_filter not in ("all", "split"):
        title += f" \u2014 {size_filter}"
    if view_mode == "cumulative":
        title += " (Cumulative)"

    chart_h = int(plot_height)
    bar_fig.update_layout(
        barmode="stack",
        height=chart_h,
        template=t["template"],
        paper_bgcolor=t["paper"], plot_bgcolor=t["plot"],
        title=title,
        bargap=0.1,
        legend=dict(orientation="h", yanchor="bottom", y=1.02,
                    xanchor="right", x=1),
        xaxis=dict(title="Year",
                   dtick=1 if (y1 - y0) <= 15 else 5),
        yaxis=dict(title="Discoveries"),
    )

    # -- Size distribution histogram --
    size_order = [l for l, _, _ in H_BINS] + ["Unknown H"]
    size_counts = filtered["size_class"].value_counts().reindex(
        size_order).dropna()
    size_fig = go.Figure(go.Bar(
        x=size_counts.index, y=size_counts.values,
        marker_color=["#440154", "#31688e", "#35b779", "#90d743", "#fde725"]
        [:len(size_counts)],
    ))
    size_fig.update_layout(
        template=t["template"],
        paper_bgcolor=t["paper"], plot_bgcolor=t["plot"],
        title="Size Distribution (selected range)",
        xaxis_title="Size Class (H magnitude)",
        yaxis_title="Count",
        showlegend=False,
    )

    # -- Top stations table --
    top_df = (
        filtered.groupby(["station_code", "station_name", "project"])
        .size().reset_index(name="discoveries")
        .sort_values("discoveries", ascending=False).head(15)
    )
    table_fig = go.Figure(go.Table(
        header=dict(
            values=["Station", "Project", "Discoveries"],
            fill_color=t["table_header"],
            font=dict(color=t["text"], size=13),
            align="left",
        ),
        cells=dict(
            values=[
                top_df["station_code"] + " " + top_df["station_name"],
                top_df["project"],
                top_df["discoveries"].map("{:,}".format),
            ],
            fill_color=t["table_cell"],
            font=dict(color=t["table_font"], size=12),
            align="left",
        ),
    ))
    table_fig.update_layout(
        title="Top 15 Discovery Sites (selected range)",
        template=t["template"],
        paper_bgcolor=t["paper"],
        margin=dict(l=10, r=10, t=40, b=10),
    )

    return bar_fig, size_fig, table_fig


# ---------------------------------------------------------------------------
# H-magnitude distribution callback
# ---------------------------------------------------------------------------

@app.callback(
    Output("h-distribution", "figure"),
    Input("h-year-range", "value"),
    Input("group-by", "value"),
    Input("h-range", "value"),
    Input("h-yscale", "value"),
    Input("h-mode", "value"),
    Input("size-mapping", "value"),
    Input("comp-labels-toggle", "value"),
    Input("theme-toggle", "value"),
    Input("plot-height", "value"),
    Input("tabs", "value"),
    Input("neo-source-filter", "value"),
)
def update_h_distribution(h_year_range, group_by, h_range, yscale, h_mode,
                          size_mapping, comp_labels, theme_name, plot_height,
                          _tab, neo_source):
    if df is None:
        raise PreventUpdate
    t = theme(theme_name)
    hy0, hy1 = h_year_range
    # Snap slider values to nearest bin center to avoid floating-point drift
    h_lo = round(h_range[0] * 4) / 4  # snap to 0.25 grid
    h_hi = round(h_range[1] * 4) / 4
    df_view = _apply_source_filter(df, neo_source)
    filtered = df_view[(df_view["disc_year"] >= hy0) & (df_view["disc_year"] <= hy1)]

    # Only rows with valid H in the bin range
    valid = filtered[
        (filtered["h_bin_idx"] >= 0)
        & (filtered["h_bin_idx"] < len(H_BIN_CENTERS))
    ].copy()

    # Mask of bin indices within the selected H range
    bin_mask = (H_BIN_CENTERS >= h_lo) & (H_BIN_CENTERS <= h_hi)
    vis_centers = H_BIN_CENTERS[bin_mask]

    fig = make_subplots(specs=[[{"secondary_y": True}]])

    # ── Total count per bin (for completeness) ───────────────────
    total_per_bin = np.zeros(len(H_BIN_CENTERS))
    for idx, cnt in valid["h_bin_idx"].value_counts().items():
        if 0 <= idx < len(total_per_bin):
            total_per_bin[idx] = cnt

    # Slice to visible range
    vis_total = total_per_bin[bin_mask]

    # In cumulative mode, count ALL discovered with H < each bin's upper
    # edge (including objects brighter than our first bin at H=15.25).
    # This matches NEOMOD3's N_cumul = N(H < H2) definition.
    if h_mode == "cumul":
        h_vals = filtered["h"]
        vis_cumul = np.array([
            int((h_vals < H_BIN_EDGES[i + 1]).sum())
            for i, m in enumerate(bin_mask) if m
        ])

    # ── Discovered bars (stacked by group or combined) ───────────
    if group_by == "combined":
        if h_mode == "diff":
            y_vals = vis_total
        else:
            y_vals = vis_cumul
        fig.add_trace(
            go.Bar(
                x=vis_centers, y=y_vals,
                name="Discovered",
                marker_color="#607D8B",
                width=0.36,
                hovertemplate="%{x:.2f}<br>Discovered: %{y:,}<extra></extra>",
            ),
            secondary_y=False,
        )
    else:
        color_col = "project" if group_by == "project" else "station_name"
        if group_by == "project":
            groups = [p for p in PROJECT_ORDER
                      if p in valid[color_col].unique()]
            colors = PROJECT_COLORS
        else:
            top = valid[color_col].value_counts().nlargest(10).index.tolist()
            valid.loc[~valid[color_col].isin(top), color_col] = "Others"
            filtered.loc[
                ~filtered[color_col].isin(top), color_col
            ] = "Others"
            groups = top + (
                ["Others"] if "Others" in valid[color_col].values else [])
            colors = {}

        for gname in groups:
            subset = valid[valid[color_col] == gname]
            counts = np.zeros(len(H_BIN_CENTERS))
            for idx, cnt in subset["h_bin_idx"].value_counts().items():
                if 0 <= idx < len(counts):
                    counts[idx] = cnt
            vis_counts = counts[bin_mask]
            if h_mode == "cumul":
                # True cumulative per group: count objects with H < each
                # bin upper edge, including objects brighter than first bin.
                # Stacking works because each object belongs to exactly one
                # group — sum of per-group cumulatives = combined cumulative.
                grp_h = filtered.loc[
                    filtered[color_col] == gname, "h"
                ]
                vis_counts = np.array([
                    int((grp_h < H_BIN_EDGES[i + 1]).sum())
                    for i, m in enumerate(bin_mask) if m
                ])
            fig.add_trace(
                go.Bar(
                    x=vis_centers, y=vis_counts, name=gname,
                    marker_color=colors.get(gname),
                    width=0.36,
                    hovertemplate=("%{x:.2f}<br>" + gname
                                   + ": %{y:,}<extra></extra>"),
                ),
                secondary_y=False,
            )

    # ── NEOMOD3 undiscovered remainder ──────────────────────────
    # The "remaining" bar stacks on top of discovered so the total
    # height = model prediction.  Clamped to 0 when discovered > model.
    nm = NEOMOD3_DF[
        (NEOMOD3_DF["h_center"] >= h_lo) & (NEOMOD3_DF["h_center"] <= h_hi)
    ].copy()

    model_col = "dn_model" if h_mode == "diff" else "n_cumul"

    # For differential: lookup per-bin discovered count
    # For cumulative: count ALL discovered with H < bin upper edge,
    #   including objects brighter than our first bin (H < 15.25).
    #   NEOMOD3 N_cumul is N(H < H2), so we must match that definition.
    diff_by_center = dict(zip(vis_centers, vis_total))

    if h_mode == "cumul":
        h_vals = filtered["h"]
        cumul_by_center = {}
        for _, row in nm.iterrows():
            cumul_by_center[row["h_center"]] = int((h_vals < row["h2"]).sum())

    def get_disc(hc):
        if h_mode == "diff":
            return diff_by_center.get(hc, 0)
        return cumul_by_center.get(hc, 0)

    remainder = []
    disc_for_hover = []
    for _, row in nm.iterrows():
        disc = get_disc(row["h_center"])
        disc_for_hover.append(disc)
        remainder.append(max(0, row[model_col] - disc))
    nm["remainder"] = remainder
    nm["disc_count"] = disc_for_hover

    model_outline_color = "rgba(160,160,160,0.6)" if theme_name == "dark" \
        else "rgba(120,120,120,0.5)"
    remainder_label = "Est. undiscovered" if h_mode == "diff" \
        else "Est. undiscovered (cumul)"
    fig.add_trace(
        go.Bar(
            x=nm["h_center"], y=nm["remainder"],
            name=remainder_label,
            marker=dict(
                color="rgba(0,0,0,0)",
                line=dict(color=model_outline_color, width=0.75),
            ),
            width=0.36,
            customdata=np.stack([
                nm[model_col].values,
                np.array(remainder),
            ], axis=-1),
            hovertemplate=(
                "%{x:.2f}<br>"
                "NEOMOD3 total: %{customdata[0]:,}<br>"
                "Undiscovered: %{customdata[1]:,}<extra></extra>"
            ),
        ),
        secondary_y=False,
    )

    # ── Completeness line with 1-sigma error bars ───────────────
    # Error bars come from NEOMOD3's N_min/N_max (1σ on cumulative).
    # For differential mode, scale dN by the fractional uncertainty
    # from the cumulative bounds: dN_lo = dN * N_min/N, dN_hi = dN * N_max/N.
    # In cumulative mode, N_cumul = N(H < H2) so completeness points
    # belong at the right bin edge (h2), not the center.
    # In differential mode, dN covers the full bin so center is correct.
    comp_x, comp_y, err_lo, err_hi = [], [], [], []
    for _, row in nm.iterrows():
        hc = row["h_center"]
        disc = get_disc(hc)
        if h_mode == "cumul":
            model_val = row["n_cumul"]
            model_lo = row["n_min"]
            model_hi = row["n_max"]
        else:
            model_val = row["dn_model"]
            # Scale dN by fractional cumulative bounds
            frac_lo = row["n_min"] / row["n_cumul"] if row["n_cumul"] else 1
            frac_hi = row["n_max"] / row["n_cumul"] if row["n_cumul"] else 1
            model_lo = model_val * frac_lo
            model_hi = model_val * frac_hi
        if model_val > 0:
            comp = min(disc / model_val * 100, 100)
            # Higher model → lower completeness and vice versa
            c_lo = min(disc / model_hi * 100, 100) if model_hi > 0 else 0
            c_hi = min(disc / model_lo * 100, 100) if model_lo > 0 else 100
            comp_x.append(row["h2"] if h_mode == "cumul" else hc)
            comp_y.append(comp)
            err_lo.append(comp - c_lo)
            err_hi.append(c_hi - comp)

    show_labels = "show" in (comp_labels or [])

    fig.add_trace(
        go.Scatter(
            x=comp_x, y=comp_y,
            name="Completeness (%)",
            mode="lines+markers",
            line=dict(color="#ff6961", width=2.5, dash="dot"),
            marker=dict(size=5),
            error_y=dict(
                type="data",
                symmetric=False,
                array=err_hi,
                arrayminus=err_lo,
                color="rgba(255,105,97,0.4)",
                thickness=1.5,
                width=3,
            ),
            hovertemplate=(
                "%{x:.2f}<br>"
                "Completeness: %{y:.1f}%<br>"
                "1\u03C3 range: %{customdata[0]:.1f}\u2013%{customdata[1]:.1f}%"
                "<extra></extra>"
            ),
            customdata=list(zip(
                [comp_y[i] - err_lo[i] for i in range(len(comp_y))],
                [comp_y[i] + err_hi[i] for i in range(len(comp_y))],
            )),
        ),
        secondary_y=True,
    )

    # Completeness labels as annotations
    if show_labels:
        label_bg = "rgba(30,30,30,0.85)" if theme_name == "dark" \
            else "rgba(255,255,255,0.85)"
        for i in range(len(comp_x)):
            fig.add_annotation(
                x=comp_x[i], y=comp_y[i], yref="y2",
                text=f"{comp_y[i]:.0f}%",
                showarrow=False,
                xshift=18,
                font=dict(size=9, color="#ff6961"),
                bgcolor=label_bg,
                borderpad=1,
            )

    # Scale secondary y-axis so 100% aligns with the rightmost bin's
    # model value on the primary axis (linear/sqrt modes only).
    rightmost_model = nm[model_col].iloc[-1] if len(nm) > 0 else 1
    if yscale != "log":
        y_primary_max = rightmost_model * 1.1
        fig.update_yaxes(
            range=[0, y_primary_max],
            secondary_y=False,
        )
    fig.update_yaxes(
        range=[0, 110],
        showticklabels=False,
        title_text="",
        showgrid=False,
        side="right",
        secondary_y=True,
    )
    # Reclaim the space reserved for the hidden secondary axis
    fig.update_layout(xaxis_domain=[0, 1])

    # Size reference lines from selected H-diameter mapping
    for h_val, label in SIZE_REFS[size_mapping]:
        fig.add_vline(x=h_val, line=dict(color="#ffcc00", width=1, dash="dash"),
                      annotation_text=label, annotation_position="top",
                      annotation_font_color="#ffcc00")

    # Annotate cumulative completeness at the 140m threshold
    h_140m = SIZE_REFS[size_mapping][_140M_IDX][0]
    if h_mode == "cumul" and h_lo <= h_140m <= h_hi:
        # Interpolate NEOMOD3 model N(<h_140m) between surrounding bin edges
        h_vals_all = filtered["h"]
        n_disc_140m = int((h_vals_all < h_140m).sum())
        # Find the bin containing h_140m
        n_model_140m = None
        for j, row in NEOMOD3_DF.iterrows():
            if row["h1"] <= h_140m < row["h2"]:
                n_prev = NEOMOD3_DF.iloc[j - 1]["n_cumul"] if j > 0 else (
                    row["n_cumul"] - row["dn_model"])
                frac = (h_140m - row["h1"]) / (row["h2"] - row["h1"])
                n_model_140m = n_prev + frac * (row["n_cumul"] - n_prev)
                break
        if n_model_140m and n_model_140m > 0:
            comp_140m = min(n_disc_140m / n_model_140m * 100, 100)
            fig.add_annotation(
                x=h_140m, y=comp_140m, yref="y2",
                text=f" {comp_140m:.1f}% at H={h_140m}",
                showarrow=True, arrowhead=2, arrowcolor=t["text"],
                ax=45, ay=-28,
                font=dict(size=12, color=t["text"]),
            )

    mode_label = "Differential" if h_mode == "diff" else "Cumulative"
    # Compute x-axis range that clips cleanly at bin edges (no half-bin overhang)
    x_range = [h_lo - 0.25, h_hi + 0.25]

    year_note = f" \u2014 {hy0}\u2013{hy1}" if hy0 != year_min or hy1 != year_max \
        else ""
    fig.update_layout(
        barmode="stack",
        height=int(plot_height),
        margin=dict(r=20),
        template=t["template"],
        paper_bgcolor=t["paper"], plot_bgcolor=t["plot"],
        title=(f"NEO Discoveries vs. NEOMOD3 ({mode_label}, half-mag bins)"
               + year_note),
        legend=dict(orientation="h", yanchor="bottom", y=1.02,
                    xanchor="right", x=1),
        xaxis=dict(
            title="Absolute magnitude H",
            range=x_range,
            dtick=1,
        ),
    )
    fig.add_annotation(
        text=f"MPC data queried {query_timestamp} \u00b7 {len(df):,} NEOs (q \u2264 1.30 AU)",
        xref="paper", yref="paper",
        x=0.02, y=-0.08,
        showarrow=False,
        font=dict(size=10, color=t["subtext"]),
    )
    y_label = "NEOs per bin" if h_mode == "diff" else "Cumulative N(<H)"
    fig.update_yaxes(
        title_text=y_label,
        type="log" if yscale == "log" else "linear",
        secondary_y=False,
    )

    return fig


# ---------------------------------------------------------------------------
# NEOMOD3 reference table callback
# ---------------------------------------------------------------------------

@app.callback(
    Output("neomod3-table", "figure"),
    Input("h-year-range", "value"),
    Input("theme-toggle", "value"),
    Input("tabs", "value"),
    Input("neo-source-filter", "value"),
)
def update_neomod3_table(h_year_range, theme_name, _tab, neo_source):
    if df is None:
        raise PreventUpdate
    t = theme(theme_name)
    hy0, hy1 = h_year_range
    df_view = _apply_source_filter(df, neo_source)
    filtered = df_view[(df_view["disc_year"] >= hy0) & (df_view["disc_year"] <= hy1)]

    # Count discovered NEOs per half-magnitude bin
    valid = filtered[
        (filtered["h_bin_idx"] >= 0)
        & (filtered["h_bin_idx"] < len(H_BIN_CENTERS))
    ]
    disc_per_bin = np.zeros(len(H_BIN_CENTERS))
    for idx, cnt in valid["h_bin_idx"].value_counts().items():
        if 0 <= idx < len(disc_per_bin):
            disc_per_bin[idx] = cnt

    # Build table rows aligned to NEOMOD3 bins
    # Cumulative completeness uses count of ALL discovered with H < H2
    # (including objects brighter than first bin edge) to match NEOMOD3's
    # N_cumul = N(H < H2) definition.
    h_vals = filtered["h"]
    rows = []
    for _, row in NEOMOD3_DF.iterrows():
        bin_idx = int(round((row["h_center"] - H_BIN_CENTERS[0]) / 0.5))
        disc = int(disc_per_bin[bin_idx]) if 0 <= bin_idx < len(disc_per_bin) else 0
        disc_below_h2 = int((h_vals < row["h2"]).sum())
        comp_diff = min(disc / row["dn_model"] * 100, 100) \
            if row["dn_model"] > 0 else 0
        comp_cumul = min(disc_below_h2 / row["n_cumul"] * 100, 100) \
            if row["n_cumul"] > 0 else 0
        rows.append({
            "bin": row["bin_label"],
            "dn_model": f"{row['dn_model']:,.0f}",
            "n_cumul": f"{row['n_cumul']:,.0f}",
            "n_range": f"{row['n_min']:,.0f}\u2013{row['n_max']:,.0f}",
            "disc": f"{disc:,}",
            "disc_cumul": f"{disc_below_h2:,}",
            "comp_diff": f"{comp_diff:.1f}%",
            "comp_cumul": f"{comp_cumul:.1f}%",
        })

    tbl = pd.DataFrame(rows)
    fig = go.Figure(go.Table(
        header=dict(
            values=["H bin", "Model dN", "Model N(&lt;H)",
                    "N 1\u03C3 range", "Discovered", "Disc. cumul.",
                    "Compl. (bin)", "Compl. (cumul.)"],
            fill_color=t["table_header"],
            font=dict(color=t["text"], size=12),
            align="center",
        ),
        cells=dict(
            values=[tbl[c] for c in tbl.columns],
            fill_color=t["table_cell"],
            font=dict(color=t["table_font"], size=11),
            align=["center", "right", "right", "center",
                   "right", "right", "right", "right"],
        ),
    ))
    fig.update_layout(
        template=t["template"],
        paper_bgcolor=t["paper"],
        margin=dict(l=10, r=10, t=10, b=10),
        height=700,
    )
    return fig


# ---------------------------------------------------------------------------
# Multi-survey comparison callback
# ---------------------------------------------------------------------------

@app.callback(
    Output("venn-diagram", "figure"),
    Output("survey-reach", "figure"),
    Output("pairwise-heatmap", "figure"),
    Output("comparison-summary", "figure"),
    Output("annual-overlap", "figure"),
    Input("comp-year-range", "value"),
    Input("comp-size-filter", "value"),
    Input("comp-survey-select", "value"),
    Input("comp-precovery", "value"),
    Input("comp-window", "value"),
    Input("comp-metric", "value"),
    Input("comp-group-mode", "value"),
    Input("comp-venn-labels", "value"),
    Input("theme-toggle", "value"),
    Input("plot-height", "value"),
    Input("tabs", "value"),
    Input("neo-source-filter", "value"),
)
def update_comparison(year_range, size_filter, survey_select,
                      precovery, window_days, metric, group_mode,
                      venn_labels, theme_name, plot_height, active_tab,
                      neo_source):
    if active_tab != "tab-comparison" or df is None or df_apparition is None:
        raise PreventUpdate

    t = theme(theme_name)
    height = int(plot_height)
    exclude_precovery = precovery == "post_only"
    window_days = int(window_days or 200)
    metric = metric or "neos"
    group_col = ("station_code" if group_mode == "station"
                 else "project")
    color_map = (STATION_COLORS if group_mode == "station"
                 else PROJECT_COLORS)

    df_view = _apply_source_filter(df, neo_source)
    df_app_view = _apply_source_filter(df_apparition, neo_source)
    survey_sets, eligible = build_survey_sets(
        df_view, df_app_view, year_range, size_filter, exclude_precovery,
        window_days, group_col)
    if metric == "neos":
        reach_totals = None
    else:
        reach_totals = build_survey_metric_totals(
            df_view, df_app_view, year_range, size_filter,
            exclude_precovery, window_days, group_col, metric)
        if not reach_totals:
            # Fallback: pre-agg cols missing (cache pre-Phase-2A) →
            # render the chart at NEO counts and fall through.
            metric = "neos"

    eligible_total = len(eligible)
    y0, y1 = year_range
    yr_tag = (f"({y0})" if y0 == y1
              else f"({y0}\u2013{str(y1)[-2:]})")

    # Venn diagram
    survey_select = survey_select or []
    if len(survey_select) < 1:
        venn_fig = _empty_figure(
            "Select 1\u20133 surveys for Venn diagram", t, height)
    elif len(survey_select) == 1:
        s = survey_sets.get(survey_select[0], set())
        c = color_map.get(survey_select[0], "#a9a9a9")
        venn_fig = _make_venn1(s, survey_select[0], c, t, height,
                               venn_labels, eligible_total, yr_tag)
    elif len(survey_select) == 2:
        venn_sets = [survey_sets.get(s, set()) for s in survey_select]
        venn_colors = [color_map.get(s, "#a9a9a9")
                       for s in survey_select]
        venn_fig = _make_venn2(
            venn_sets, survey_select, venn_colors, t, height,
            venn_labels, eligible_total, yr_tag)
    else:
        sel = survey_select[:3]
        venn_sets = [survey_sets.get(s, set()) for s in sel]
        venn_colors = [color_map.get(s, "#a9a9a9") for s in sel]
        venn_fig = _make_venn3(
            venn_sets, sel, venn_colors, t, height,
            venn_labels, eligible_total, yr_tag)

    reach_fig = _make_survey_reach(
        survey_sets, t, height, yr_tag, color_map,
        totals=reach_totals, metric=metric)
    heatmap_fig = _make_pairwise_heatmap(survey_sets, t, height, yr_tag)
    summary_fig = _make_comparison_summary(
        survey_sets, eligible, t, height, yr_tag)

    # Annual overlap: show all surveys with enough data, not just Venn selection.
    # Selected surveys are visible; others are hidden but toggleable via legend.
    all_surveys = [k for k, v in survey_sets.items()
                   if len(v) >= 10 and k not in _BOTTOM_SURVEYS]
    # Put selected surveys first, then the rest
    selected_set = set(survey_select or [])
    ordered_surveys = ([s for s in all_surveys if s in selected_set]
                       + [s for s in all_surveys if s not in selected_set])
    overlap_fig = _make_annual_overlap(
        df, df_apparition, ordered_surveys, year_range,
        size_filter, exclude_precovery, venn_labels, t, height,
        window_days, group_col, color_map,
        visible_surveys=selected_set)

    return venn_fig, reach_fig, heatmap_fig, summary_fig, overlap_fig


# ---------------------------------------------------------------------------
# Station-level annual overlap — dropdown + chart
# ---------------------------------------------------------------------------

@app.callback(
    Output("comp-station-select", "options"),
    Output("comp-station-select", "value"),
    Input("comp-survey-select", "value"),
    State("comp-station-select", "value"),
)
def update_station_dropdown(survey_select, current_value):
    """Populate station dropdown from selected projects' stations."""
    opts = []
    suggested = []
    for proj in (survey_select or []):
        stns = sorted(PROJECT_STATIONS.get(proj, []))
        for stn in stns:
            name = STATION_NAMES.get(stn, stn)
            opts.append({"label": f"{stn} ({name})", "value": stn})
            suggested.append(stn)
    # Add a separator and then all survey stations for free selection
    if opts:
        opts.append({"label": "\u2500" * 20, "value": "_sep",
                     "disabled": True})
    for stn in _SURVEY_STATIONS:
        if stn not in suggested:
            name = STATION_NAMES.get(stn, stn)
            proj = STATION_TO_PROJECT.get(stn, "")
            opts.append({"label": f"{stn} ({name} \u2014 {proj})",
                         "value": stn})
    # Preserve current selection if still valid, else suggest project stns
    valid_values = {o["value"] for o in opts if not o.get("disabled")}
    if current_value:
        kept = [v for v in current_value if v in valid_values]
        if kept:
            return opts, kept
    return opts, suggested


@app.callback(
    Output("annual-overlap-station", "figure"),
    Input("comp-station-select", "value"),
    Input("comp-year-range", "value"),
    Input("comp-size-filter", "value"),
    Input("comp-precovery", "value"),
    Input("comp-window", "value"),
    Input("comp-venn-labels", "value"),
    Input("theme-toggle", "value"),
    Input("plot-height", "value"),
    Input("tabs", "value"),
    Input("neo-source-filter", "value"),
)
def update_station_overlap(station_select, year_range, size_filter,
                           precovery, window_days, venn_labels,
                           theme_name, plot_height, active_tab, neo_source):
    if active_tab != "tab-comparison" or df is None or df_apparition is None:
        raise PreventUpdate

    stations_sel = [s for s in (station_select or []) if s != "_sep"]
    if not stations_sel:
        t = theme(theme_name)
        return _empty_figure(
            "Select stations above for detail chart",
            t, int(plot_height))

    t = theme(theme_name)
    height = int(plot_height)
    exclude_precovery = precovery == "post_only"
    window_days = int(window_days or 200)

    df_view = _apply_source_filter(df, neo_source)
    df_app_view = _apply_source_filter(df_apparition, neo_source)
    fig = _make_annual_overlap(
        df_view, df_app_view, stations_sel, year_range,
        size_filter, exclude_precovery, venn_labels, t, height,
        window_days, group_col="station_code",
        color_map=STATION_COLORS)
    fig.update_layout(
        title="Annual detections by station (discovery apparition)")
    return fig


# ---------------------------------------------------------------------------
# Follow-up timing callback
# ---------------------------------------------------------------------------

@app.callback(
    Output("response-curve", "figure"),
    Output("survey-response", "figure"),
    Output("followup-network", "figure"),
    Output("followup-trend", "figure"),
    Input("fu-year-range", "value"),
    Input("fu-size-filter", "value"),
    Input("fu-max-days", "value"),
    Input("theme-toggle", "value"),
    Input("plot-height", "value"),
    Input("tabs", "value"),
    Input("neo-source-filter", "value"),
)
def update_followup(year_range, size_filter, max_days, theme_name,
                    plot_height, active_tab, neo_source):
    if active_tab != "tab-followup" or df is None or df_apparition is None:
        raise PreventUpdate

    t = theme(theme_name)
    height = int(plot_height)

    df_view = _apply_source_filter(df, neo_source)
    df_app_view = _apply_source_filter(df_apparition, neo_source)
    fu_data, total = build_followup_data(
        df_view, df_app_view, year_range, size_filter)

    if total == 0 or len(fu_data) == 0:
        empty = _empty_figure(
            "No follow-up data for selection", t, height)
        return empty, empty, empty, empty

    curve = _make_response_curve(fu_data, total, max_days, t, height)
    boxes = _make_survey_response_box(fu_data, max_days, t, height)
    network = _make_followup_network(fu_data, t, height)
    trend = _make_followup_trend(fu_data, t, height)

    return curve, boxes, network, trend


# ---------------------------------------------------------------------------
# Discovery circumstances callback
# ---------------------------------------------------------------------------

@app.callback(
    Output("sky-map", "figure"),
    Output("mag-distribution", "figure"),
    Output("elongation-hist", "figure"),
    Output("rate-plot", "figure"),
    Output("pa-rose", "figure"),
    Output("circ-rate-hist", "figure"),
    Output("circ-rate-profile", "figure"),
    Input("circ-year-range", "value"),
    Input("circ-size-filter", "value"),
    Input("circ-color-by", "value"),
    Input("circ-sites", "value"),
    Input("circ-rate-units", "value"),
    Input("circ-profile-x", "value"),
    Input("circ-profile-y", "value"),
    Input("group-by", "value"),
    Input("theme-toggle", "value"),
    Input("plot-height", "value"),
    Input("tabs", "value"),
    Input("neo-source-filter", "value"),
)
def update_circumstances(year_range, size_filter, color_by, sites,
                          rate_units, profile_x, profile_y, group_by,
                          theme_name, plot_height, active_tab, neo_source):
    if active_tab != "tab-circumstances" or df is None:
        raise PreventUpdate

    t = theme(theme_name)
    height = int(plot_height)
    y0, y1 = year_range

    df_view = _apply_source_filter(df, neo_source)
    filtered = df_view[(df_view["disc_year"] >= y0) & (df_view["disc_year"] <= y1)]
    if size_filter != "all":
        filtered = filtered[filtered["size_class"] == size_filter]
    if sites:
        filtered = filtered[filtered["station_code"].isin(sites)]

    sky = _make_sky_map(filtered, color_by, group_by, t, height)
    mag = _make_mag_distribution(filtered, color_by, group_by, t, height)
    elong = _make_elongation_hist(filtered, color_by, group_by, t, height)
    rate = _make_rate_plot(filtered, color_by, group_by, t, height)
    pa = _make_pa_rose(filtered, t, height)
    rate_hist = _make_rate_hist(filtered, rate_units, t, height)
    rate_prof = _make_rate_profile(filtered, profile_x, profile_y,
                                   rate_units, t, height)

    return sky, mag, elong, rate, pa, rate_hist, rate_prof


# ---------------------------------------------------------------------------
# MPEC Browser callbacks
# ---------------------------------------------------------------------------

_MPEC_CACHE_DIR = os.path.join(_APP_DIR, ".mpec_cache")

# Badge styles
_BADGE_STYLE = {
    "display": "inline-block",
    "padding": "2px 8px",
    "borderRadius": "4px",
    "fontSize": "11px",
    "fontWeight": "600",
    "fontFamily": "sans-serif",
    "marginLeft": "8px",
    "verticalAlign": "middle",
}
_DISCOVERY_BADGE = {**_BADGE_STYLE,
                    "backgroundColor": "#2e7d32", "color": "white"}
_RECOVERY_BADGE = {**_BADGE_STYLE,
                   "backgroundColor": "#1565c0", "color": "white"}
_PHA_BADGE = {**_BADGE_STYLE,
              "backgroundColor": "#c62828", "color": "white"}
_140M_BADGE = {**_BADGE_STYLE,
               "backgroundColor": "#e65100", "color": "white"}
_1KM_BADGE = {**_BADGE_STYLE,
              "backgroundColor": "#b71c1c", "color": "white"}
_DOU_BADGE = {**_BADGE_STYLE,
              "backgroundColor": "#7b1fa2", "color": "white"}
_COMET_ORBITS_BADGE = {**_BADGE_STYLE,
                       "backgroundColor": "#4527a0", "color": "white"}
_SATELLITE_BADGE = {**_BADGE_STYLE,
                    "backgroundColor": "#00695c", "color": "white"}
_RETRACTION_BADGE = {**_BADGE_STYLE,
                     "backgroundColor": "#d84315", "color": "white"}
_EDITORIAL_BADGE = {**_BADGE_STYLE,
                    "backgroundColor": "#e68a00", "color": "white"}
_IDENTIFICATION_BADGE = {**_BADGE_STYLE,
                         "backgroundColor": "#00838f", "color": "white"}

# List item styles
_MPEC_ITEM_STYLE = {
    "padding": "10px 12px",
    "marginBottom": "6px",
    "borderRadius": "6px",
    "cursor": "pointer",
    "fontFamily": "sans-serif",
    "border": "1px solid var(--hr-color, #ccc)",
    "boxShadow": "none",
    "transition": "background-color 0.15s",
}
_MPEC_ITEM_SELECTED = {
    **_MPEC_ITEM_STYLE,
    "border": "1px solid #5b8def",
    "boxShadow": "inset 3px 0 0 #5b8def",
}


_MPEC_TYPE_LABELS = {
    "discovery": ("Discovery", _DISCOVERY_BADGE),
    "recovery": ("Recovery", _RECOVERY_BADGE),
    "dou": ("DOU", _DOU_BADGE),
    "comet_orbits": ("Comets", _COMET_ORBITS_BADGE),
    "satellite": ("Satellite", _SATELLITE_BADGE),
    "retraction": ("Retraction", _RETRACTION_BADGE),
    "editorial": ("Editorial", _EDITORIAL_BADGE),
    "identification": ("Identification", _IDENTIFICATION_BADGE),
}


def _mpec_badge(mpec_type):
    label, style = _MPEC_TYPE_LABELS.get(mpec_type, ("Editorial", _EDITORIAL_BADGE))
    return html.Span(label, className="mpec-badge", style=style)


def _get_cached_summary(mpec_path, title=""):
    """Extract orbit summary from a cached MPEC (fast, disk-only)."""
    if not mpec_path:
        return None
    safe_name = mpec_path.replace("/", "_").strip("_") + ".txt"
    cache_path = os.path.join(_MPEC_CACHE_DIR, safe_name)
    if not os.path.exists(cache_path):
        return None
    try:
        with open(cache_path, "r") as f:
            text = f.read()
    except OSError:
        return None
    import re as _re
    summary = {}

    # Classify MPEC type from cached content
    from lib.mpec_parser import classify_mpec
    summary["type"] = classify_mpec(title, text)
    # Extract UTC time from MPEC header: "Issued YYYY Month DD, HH:MM UT"
    m_time = _re.search(r"Issued\s+\d{4}\s+\w+\s+\d{1,2},\s*(\d{2}:\d{2})\s*UT",
                         text)
    if m_time:
        summary["utc_time"] = m_time.group(1)

    # Extract discovery station from observations (disc='*' at col 12)
    obs_start = text.find("Observations:")
    if obs_start >= 0:
        obs_end = text.find("Observer detail", obs_start)
        if obs_end < 0:
            obs_end = len(text)
        for line in text[obs_start:obs_end].split("\n"):
            if len(line) > 12 and line[12] == "*" and len(line) >= 80:
                summary["disc_stn"] = line[77:80].strip()
                break

    # Extract orbital elements section to avoid false matches elsewhere
    oe_start = text.find("Orbital elements")
    if oe_start < 0:
        return summary or None
    # Section ends at next known header or end of text
    oe_end = len(text)
    for hdr in ["Residual", "Ephemeris:", "Observer detail"]:
        idx = text.find(hdr, oe_start + 20)
        if idx > 0 and idx < oe_end:
            oe_end = idx
    oe_text = text[oe_start:oe_end]

    # Earth MOID (appears on first line of section)
    m = _re.search(r"Earth MOID\s*=\s*([\d.]+)", oe_text)
    if m:
        summary["moid"] = float(m.group(1))
    # Check explicit PHA flag from MPC
    if "PHA," in oe_text or "PHA " in oe_text:
        summary["is_pha_explicit"] = True
    # H and G from the P/H/G/U line
    m = _re.search(r"H\s+([\d.]+)\s+G\s+([\d.]+)", oe_text)
    if m:
        summary["H"] = float(m.group(1))
    # a, e, q from dedicated element lines (start-of-line)
    m = _re.search(r"^a\s+([\d.]+)", oe_text, _re.MULTILINE)
    if m:
        summary["a"] = float(m.group(1))
    m = _re.search(r"^e\s+([\d.]+)", oe_text, _re.MULTILINE)
    if m:
        summary["e"] = float(m.group(1))
    m = _re.search(r"^q\s+([\d.]+)", oe_text, _re.MULTILINE)
    if m:
        summary["q"] = float(m.group(1))
    m = _re.search(r"Incl\.\s+([\d.]+)", oe_text)
    if m:
        summary["i"] = float(m.group(1))
    # Derive q from a and e if not directly present
    if "q" not in summary and "a" in summary and "e" in summary:
        summary["q"] = summary["a"] * (1 - summary["e"])
    # Extract designation for orbit classification
    from lib.mpec_parser import _extract_designation
    desig = _extract_designation(text) or ""
    summary["designation"] = desig

    # Classify orbit
    q = summary.get("q")
    if q is not None:
        summary["is_neo"] = q <= NEO_Q_MAX
        a = summary.get("a")
        e = summary.get("e")
        i_deg = summary.get("i")
        cls = _classify_orbit(a, e, q, i_deg=i_deg, designation=desig)
        if cls:
            summary["class"] = cls
        # PHA: explicit flag from MPC, or MOID <= 0.05 AU and H <= 22
        moid = summary.get("moid")
        h_val = summary.get("H")
        if summary.get("is_pha_explicit"):
            summary["is_pha"] = True
        elif moid is not None and h_val is not None:
            summary["is_pha"] = moid <= 0.05 and h_val <= 22.0
    return summary


def _build_mpec_list_item(entry, idx):
    """Build a clickable MPEC list card."""
    entry_type = entry.get("type", "discovery")
    # Orbit-class / H / MOID / PHA annotations only make sense when the
    # MPEC has a single subject AND that subject is a heliocentric
    # minor body.  Bulk updates (DOU, comet_orbits) and
    # editorial/retraction pages parse incidentally-matching orbital
    # elements from whichever object happens to be first, which then
    # leaks into the listing as a misleading label like "Hyperbolic".
    # Satellites are single-subject but their orbital elements are
    # planetocentric — interpreting them as heliocentric would label
    # a moon as "Atira" — so they get disc_stn only, no orbit class.
    is_single_subject = entry_type in ("discovery", "recovery",
                                       "identification", "satellite")
    is_minor_body = entry_type in ("discovery", "recovery",
                                    "identification")
    summary = _get_cached_summary(entry.get("path"),
                                   title=entry.get("title", "")) \
        if is_single_subject else None
    # Build summary annotation line
    _sub = {"fontSize": "11px", "color": "var(--subtext-color, #888)",
            "fontFamily": "monospace"}
    annot_spans = []
    badge_spans = []
    if summary:
        disc_stn = summary.get("disc_stn", "")
        if disc_stn:
            annot_spans.append(html.Span(disc_stn))
        if is_minor_body:
            cls = summary.get("class", "")
            if cls:
                annot_spans.append(html.Span(cls))
            h_val = summary.get("H")
            if h_val is not None:
                annot_spans.append(html.Span(f"H={h_val:.1f}"))
            moid = summary.get("moid")
            if moid is not None:
                annot_spans.append(html.Span(f"MOID={moid:.3f}"))
            if summary.get("is_pha"):
                badge_spans.append(html.Span("PHA", className="mpec-badge",
                                              style=_PHA_BADGE))
            # Size badges based on H magnitude
            if h_val is not None and h_val <= 17.75:
                badge_spans.append(html.Span("1km", className="mpec-badge",
                                              style=_1KM_BADGE))
            elif h_val is not None and h_val <= 22.0 \
                    and not summary.get("is_pha"):
                badge_spans.append(html.Span("140m", className="mpec-badge",
                                              style=_140M_BADGE))

    title = entry.get("title", "")
    mpec_id = entry.get("mpec_id", "")

    # Row 1: title text + type badge.  MPEC id goes on its own row
    # below so long titles (e.g. bulk comet-orbit updates) don't
    # wrap awkwardly around the (MPEC XXXX-YYY) parenthetical.
    children = [
        html.Div(
            style={"display": "flex", "justifyContent": "space-between",
                   "alignItems": "flex-start", "gap": "8px"},
            children=[
                html.Span(
                    title,
                    style={"fontSize": "14px", "fontWeight": "600",
                           "wordBreak": "break-word"},
                ),
                _mpec_badge(
                    (summary or {}).get("type")
                    or entry.get("type", "discovery")),
            ],
        ),
    ]
    if mpec_id:
        children.append(html.Div(
            mpec_id,
            style={"fontSize": "12px",
                   "color": "var(--subtext-color, #888)",
                   "marginTop": "2px"},
        ))
    children.append(html.Div(
        (entry.get("date", "") +
         (f"  {summary['utc_time']} UT"
          if summary and summary.get("utc_time") else "")),
        style={"fontSize": "12px",
               "color": "var(--subtext-color, #888)",
               "marginTop": "2px"},
    ))
    if annot_spans or badge_spans:
        # Interleave text spans with dot separators
        interleaved = []
        for i, sp in enumerate(annot_spans):
            if i > 0:
                interleaved.append(html.Span(" \u00b7 "))
            interleaved.append(sp)
        annot_row = [html.Span(children=interleaved, style=_sub)] if interleaved else []
        badge_row = html.Span(children=badge_spans,
                              style={"marginLeft": "auto"}) if badge_spans else None
        row_children = annot_row + ([badge_row] if badge_row else [])
        children.append(html.Div(
            children=row_children,
            style={"display": "flex", "justifyContent": "space-between",
                   "alignItems": "center", "marginTop": "3px"},
        ))

    return html.Div(
        id={"type": "mpec-item", "index": idx},
        n_clicks=0,
        style=_MPEC_ITEM_STYLE,
        children=children,
        **{"data-path": entry.get("path", "")},
    )


def _classify_orbit(a, e, q, i_deg=None, designation=""):
    """Classify orbit from elements using full MPC scheme.

    Delegates to lib.orbit_classes.classify_from_elements() for the
    canonical 17-type classification.  Returns the long_name string
    (e.g. 'Apollo', 'Main Belt') or 'Comet' for cometary designations.
    """
    # Comets don't get asteroid orbit class labels
    if designation and designation.startswith(("C/", "P/", "D/")):
        return "Comet"
    if e is None and q is None:
        return ""
    from lib.orbit_classes import classify_from_elements, long_name
    oti = classify_from_elements(a, e, i_deg, q)
    if oti is None:
        return ""
    return long_name(oti)


def _get_orbit_class(oe, detail=None):
    """Return the orbit class label (e.g. 'Apollo') from elements."""
    if not oe:
        return ""
    a = oe.get("a")
    e = oe.get("e")
    q = oe.get("q")
    i_deg = oe.get("incl")
    desig = detail.get("designation", "") if detail else ""
    return _classify_orbit(a, e, q, i_deg=i_deg, designation=desig)


def _validate_orbit_class(orbit_class, oe, detail=None):
    """Validate an orbit class label against elements-based classification.

    Returns None if consistent or elements are insufficient, or a warning
    string describing the discrepancy.
    """
    if not orbit_class or orbit_class == "Comet":
        return None
    if not oe:
        return None
    desig = detail.get("designation", "") if detail else ""
    if desig and desig.startswith(("C/", "P/", "D/")):
        return None
    a = oe.get("a")
    e = oe.get("e")
    q = oe.get("q")
    i_deg = oe.get("incl")
    if q is None or e is None:
        return None
    from lib.orbit_classes import classify_from_elements, long_name
    oti = classify_from_elements(a, e, i_deg, q)
    if oti is None:
        return None
    elem_class = long_name(oti)
    if elem_class != orbit_class:
        # Derive display values for the warning
        if a is None and e < 1.0:
            a = q / (1.0 - e)
        Q_aph = a * (1.0 + e) if a is not None else None
        parts = [f"DB says {orbit_class} but elements give {elem_class}"]
        if a is not None:
            parts.append(f"a={a:.4f}")
        parts.append(f"q={q:.4f}")
        if Q_aph is not None:
            parts.append(f"Q={Q_aph:.4f}")
        return f"{parts[0]} ({', '.join(parts[1:])})"
    return None


def _is_pha(oe, detail=None):
    """Check if object is a PHA from elements and raw text."""
    if not oe:
        return False
    oe_raw = detail.get("orbital_elements_raw", "") if detail else ""
    if "PHA," in oe_raw or "PHA " in oe_raw:
        return True
    moid = oe.get("earth_moid")
    h_val = oe.get("H")
    if moid is not None and h_val is not None:
        return moid <= 0.05 and h_val <= 22.0
    return False


def _build_orbit_info_line(oe, detail=None):
    """Build a single-line H / MOID / U / arc / obs summary."""
    if not oe:
        return html.Div()

    h_val = oe.get("H")
    moid = oe.get("earth_moid")

    parts = []
    if h_val is not None:
        parts.append(html.Span(f"H {h_val:.1f}"))
    if moid is not None:
        parts.append(html.Span(f"MOID {moid:.3f} au"))

    u_val = oe.get("U")
    if u_val is not None:
        parts.append(html.Span(f"U {int(u_val)}"))
    if detail:
        arc = detail.get("arc_days")
        if arc is not None:
            parts.append(html.Span(f"arc {arc:.0f} days"))
        n_obs = detail.get("n_obs")
        if n_obs:
            parts.append(html.Span(f"obs {n_obs}"))

    if not parts:
        return html.Div()

    interleaved = []
    for i, sp in enumerate(parts):
        if i > 0:
            interleaved.append(html.Span(" \u00b7 "))
        interleaved.append(sp)

    return html.Div(
        children=interleaved,
        style={"fontFamily": "monospace", "fontSize": "15px",
               "color": "var(--subtext-color, #888)",
               "marginTop": "1px", "marginBottom": "10px"},
    )


def _linkify_preamble(text):
    """Convert MPEC references and URLs in preamble text to clickable links.

    Patterns matched:
    - "M.P.E.C. 2026-C105" → link to that MPEC on MPC
    - "MPEC 2024-F104" → link to that MPEC on MPC
    - "https://www.minorplanetcenter.net/" → clickable link
    """
    import re as _re
    _LINK_STYLE = {"color": "#5b8def", "textDecoration": "none"}
    # Combined pattern: MPEC references and the MPC URL
    pattern = _re.compile(
        r"(M\.P\.E\.C\.\s+(\d{4}-[A-Z]\d+))"   # "M.P.E.C. 2026-C105"
        r"|(MPEC\s+(\d{4}-[A-Z]\d+))"            # "MPEC 2024-F104"
        r"|(https://www\.minorplanetcenter\.net/)" # MPC URL
    )
    parts = []
    pos = 0
    for m in pattern.finditer(text):
        # Add plain text before this match
        if m.start() > pos:
            parts.append(html.Span(text[pos:m.start()]))
        if m.group(1):
            # M.P.E.C. reference
            url = mpec_id_to_url(m.group(2))
            parts.append(html.A(m.group(1), href=url, target="_blank",
                                style=_LINK_STYLE) if url
                         else html.Span(m.group(1)))
        elif m.group(3):
            # MPEC reference (in revision lines)
            url = mpec_id_to_url(m.group(4))
            parts.append(html.A(m.group(3), href=url, target="_blank",
                                style=_LINK_STYLE) if url
                         else html.Span(m.group(3)))
        elif m.group(5):
            # MPC URL
            parts.append(html.A(m.group(5), href=m.group(5),
                                target="_blank", style=_LINK_STYLE))
        pos = m.end()
    # Trailing text
    if pos < len(text):
        parts.append(html.Span(text[pos:]))
    return parts if parts else [html.Span(text)]


_DEFAULT_SECTION_STATE = {
    "0": False, "1": False, "2": False, "3": False,
    "4": False, "5": False, "6": False, "7": False,
}


def _build_mpec_detail(detail, section_state=None, in_recent=True):
    """Build the right-panel detail view for a selected MPEC."""
    if not detail:
        return html.Div("Could not load MPEC.",
                        style={"fontFamily": "sans-serif",
                               "color": "var(--subtext-color, #888)"})

    if section_state is None:
        section_state = _DEFAULT_SECTION_STATE

    def _is_open(idx):
        return section_state.get(str(idx), _DEFAULT_SECTION_STATE.get(str(idx), False))

    designation = detail.get("designation", detail.get("title", ""))
    mpec_id = detail.get("mpec_id", "")
    date = detail.get("date", "")
    mpec_type = detail.get("type", "discovery")
    mpec_url = detail.get("mpec_url", "")

    # Detect identification MPECs ("1993 TA = 1985 FF") and recover
    # the subject designation from the packed obs80 observations.
    identification_title = ""
    # Satellites get the structured multi-section layout (Preamble,
    # Observations, Observer details, Orbital elements, etc.) — only
    # bulk-update types (DOU, comet_orbits, retraction, editorial)
    # fall back to the single-section "editorial" rendering.
    is_editorial = mpec_type not in ("discovery", "recovery", "satellite")
    # "Minor body" = heliocentric asteroid/comet: the subset for which
    # orbit classification, PHA designation, NEOfixer, NEOCC, and other
    # asteroid-specific machinery is meaningful.  Satellites have
    # planetocentric elements and are excluded.
    is_minor_body = mpec_type in ("discovery", "recovery")
    if " = " in designation and not is_editorial and mpec_type != "satellite":
        identification_title = designation  # preserve for subtitle
        mpec_type = "identification"
        is_minor_body = True
        obs_text = detail.get("observations", "")
        if obs_text:
            packed_obs = obs_text.strip().split("\n")[0][:12].strip()
            if packed_obs:
                try:
                    designation = unpack_designation(packed_obs)
                except Exception:
                    pass  # keep original designation

    # Resolve designation to current identity (asteroid DB only)
    resolved = None
    if is_minor_body and designation:
        try:
            resolved = resolve_designation(designation)
        except Exception:
            resolved = None

    # Build packed designation for external links (asteroid-only)
    packed = ""
    if designation and is_minor_body:
        try:
            packed = pack_designation(designation).strip()
        except Exception:
            packed = ""

    # External links — use resolved designation for better lookup on
    # external services (permanent number or current primary designation)
    from urllib.parse import quote as _urlquote
    links = []
    link_desig = designation  # default to MPEC designation
    if resolved and resolved["permid"]:
        link_desig = resolved["permid"]
    elif resolved and resolved["is_secondary"] and resolved["primary_desig"]:
        link_desig = resolved["primary_desig"]
    link_packed = ""
    if link_desig:
        try:
            link_packed = pack_designation(link_desig).strip()
        except Exception:
            link_packed = packed  # fall back to original
    if not link_packed:
        link_packed = packed
    # For interstellar/comet designations, strip name after "/" for MPC
    # lookups (e.g. "3I/ATLAS" -> "3I", "C/2025 A1 (MAPS)" -> "C/2025 A1")
    import re as _re_link
    mpc_desig = link_desig
    if _re_link.match(r"^\d+I/", link_desig):
        mpc_desig = link_desig.split("/")[0]  # "3I"
    elif _re_link.match(r"^[CPD]/", link_desig):
        mpc_desig = _re_link.sub(r"\s*\(.*?\)\s*$", "", link_desig)  # strip "(name)"
    link_encoded = _urlquote(link_desig, safe="")
    # NEOfixer and NEOCC only apply to heliocentric asteroids/comets —
    # skip for satellites (no useful target records there).
    if is_minor_body and link_packed and link_packed != link_desig:
        # Has a real packed form — likely an asteroid
        links.append(html.A(
            "NEOfixer",
            href=f"https://neofixer.arizona.edu/site/500/{link_packed}",
            target="_blank", style=_link_btn_style()))
    if link_desig:
        links.append(html.A(
            "JPL SBDB",
            href=f"https://ssd.jpl.nasa.gov/tools/sbdb_lookup.html#/?sstr={link_encoded}",
            target="_blank", style=_link_btn_style()))
        link_nospace = link_desig.replace(" ", "")
        if is_minor_body and link_packed and link_packed != link_desig:
            links.append(html.A(
                "NEOCC",
                href=f"https://neo.ssa.esa.int/search-for-asteroids?sum=1&des={link_nospace}",
                target="_blank", style=_link_btn_style()))
        links.append(html.A(
            "MPC Explorer",
            href=f"https://data.minorplanetcenter.net/explorer/?tab=Designated&search={_urlquote(mpc_desig, safe='')}",
            target="_blank", style=_link_btn_style()))
        links.append(html.A(
            "MPC DB",
            href=f"https://www.minorplanetcenter.net/db_search/show_object?utf8=✓&object_id={_urlquote(mpc_desig, safe='')}",
            target="_blank", style=_link_btn_style()))
    if mpec_url:
        links.append(html.A("MPEC", href=mpec_url, target="_blank",
                            style=_link_btn_style()))

    # Parse observations to find discovery station (skip for editorials)
    disc_stn = None
    obs_text = detail.get("observations", "")
    if obs_text and not is_editorial:
        _, disc_stn = _build_obs_section(obs_text)

    # Parse discoverer info from observer credits
    observers = detail.get("observers", "")
    disc_info_line = _build_discoverer_line(observers, disc_stn) if not is_editorial else html.Div()

    # Build orbit summary line and class label from parsed elements.
    # Asteroids/comets only — satellites have planetocentric elements
    # that would misclassify as "Atira" / "Jupiter Coupled" etc.
    oe = detail.get("orbital_elements", {})
    orbit_class = _get_orbit_class(oe, detail) if is_minor_body else ""
    if resolved and resolved.get("orbit_class"):
        orbit_class = resolved["orbit_class"]
    # Validate orbit class against JPL boundaries (silent unless mismatch)
    orbit_class_warning = _validate_orbit_class(orbit_class, oe, detail) \
        if is_minor_body else None
    is_pha = _is_pha(oe, detail) if is_minor_body else False
    # orbit_info (H / arc / obs / MOID / U) is meaningful for satellites
    # too — MOID naturally doesn't appear for satellites since MPEC
    # element format for moons omits earth_moid.  Show it for anything
    # non-editorial.
    orbit_info = _build_orbit_info_line(oe, detail) \
        if not is_editorial else html.Div()

    # Assemble accordion sections.
    #
    # Discovery / Recovery: full section treatment:
    #   0. Preamble, 1. Observations, 2. Observer details,
    #   3. Comparison with prediction (recovery only),
    #   4. Orbital elements, 5. Residuals, 6. Ephemeris, 7. Copyright
    #
    # All other types (DOU, Retraction, Editorial): single section
    # with the full content, labeled by type.
    is_recovery = (mpec_type == "recovery")
    sections = []
    header = detail.get("header", "")

    if is_editorial:
        # Single section with full content, labeled by type.
        # Use a distinct id so toggle events don't overwrite section-0
        # state (which is the Preamble for discovery/recovery MPECs).
        # Prefer full pre_text so bulk updates (DOU, comet_orbits) show
        # all objects — otherwise `header` alone is just the preamble,
        # since the parser's section splitter carves content at the
        # first 'Observations:'/'Orbital elements:' heading.
        _section_labels = {"dou": "Daily Orbit Update",
                           "comet_orbits":
                               "Observations and Orbits of Comets and A/ Objects",
                           "retraction": "Retraction",
                           "editorial": "Editorial"}
        section_label = _section_labels.get(mpec_type, "Editorial")
        full_text = detail.get("pre_text", "") or header
        content = full_text or "(no content)"
        sections.append(_mpec_section(
            section_label, _linkify_preamble(content) if full_text else content,
            open_default=True, mono=True, section_id="mpec-section-editorial",
            max_height=None))
    else:
        if header:
            sections.append(_mpec_section(
                "Preamble", _linkify_preamble(header),
                open_default=_is_open(0),
                mono=True, section_id="mpec-section-0"))
        else:
            sections.append(_mpec_section(
                "Preamble", "(no header)", open_default=_is_open(0),
                mono=False, section_id="mpec-section-0"))

        obs_label = "Additional Observations" if is_recovery else "Observations"
        if obs_text:
            obs_section, _ = _build_obs_section(
                obs_text, open_default=_is_open(1),
                section_id="mpec-section-1", label=obs_label)
            sections.append(obs_section)
        else:
            sections.append(_mpec_section(
                obs_label, "(none)", open_default=_is_open(1),
                mono=False, section_id="mpec-section-1"))

        if observers:
            obs_credit = _build_observer_sections(
                observers, disc_stn, open_default=_is_open(2),
                section_id="mpec-section-2")
            if obs_credit:
                sections.append(obs_credit)
            else:
                sections.append(_mpec_section(
                    "Observer details", "(none)", open_default=_is_open(2),
                    mono=False, section_id="mpec-section-2"))
        else:
            sections.append(_mpec_section(
                "Observer details", "(none)", open_default=_is_open(2),
                mono=False, section_id="mpec-section-2"))

        comparison = detail.get("comparison", "")
        if comparison:
            sections.append(_mpec_section(
                "Comparison with prediction", comparison,
                open_default=_is_open(3), mono=True,
                section_id="mpec-section-3"))

        oe_raw = detail.get("orbital_elements_raw", "")
        if oe_raw:
            sections.append(_mpec_section(
                "Orbital elements", oe_raw, open_default=_is_open(4),
                mono=True, section_id="mpec-section-4"))
        else:
            sections.append(_mpec_section(
                "Orbital elements", "(none)", open_default=_is_open(4),
                mono=False, section_id="mpec-section-4"))

        residuals = detail.get("residuals", "")
        if residuals:
            sections.append(_build_residuals_section(
                residuals, disc_stn, obs_text,
                open_default=_is_open(5), section_id="mpec-section-5"))
        else:
            sections.append(_mpec_section(
                "Residuals", "(none)", open_default=_is_open(5),
                mono=False, section_id="mpec-section-5"))

        ephemeris = detail.get("ephemeris", "")
        if ephemeris:
            sections.append(_mpec_section(
                "Ephemeris", ephemeris, open_default=_is_open(6),
                mono=True, section_id="mpec-section-6"))
        else:
            sections.append(_mpec_section(
                "Ephemeris", "(none)", open_default=_is_open(6),
                mono=False, section_id="mpec-section-6"))

        copyright_line = detail.get("copyright", "")
        if copyright_line:
            sections.append(_mpec_section(
                "Copyright", _linkify_preamble(copyright_line),
                open_default=_is_open(7),
                mono=False, section_id="mpec-section-7"))
        else:
            sections.append(_mpec_section(
                "Copyright", "(none)", open_default=_is_open(7),
                mono=False, section_id="mpec-section-7"))

    # Larger badge styles for summary (not used in MPEC list)
    _SUMMARY_BADGE = {"display": "inline-block", "padding": "3px 10px",
                      "borderRadius": "4px", "fontSize": "13px",
                      "fontWeight": "600", "fontFamily": "sans-serif",
                      "marginLeft": "10px", "verticalAlign": "middle"}

    # Line 1: designation + badge + orbit class + PHA (inline)
    line1_children = [
        html.Span(designation,
                   style={"fontFamily": "sans-serif", "fontSize": "26px",
                          "fontWeight": "700"}),
    ]
    _type_label, _type_badge_style = _MPEC_TYPE_LABELS.get(
        mpec_type, ("Editorial", _EDITORIAL_BADGE))
    line1_children.append(html.Span(
        _type_label, className="mpec-badge", style={**_SUMMARY_BADGE,
                            "backgroundColor": _type_badge_style["backgroundColor"],
                            "color": _type_badge_style["color"]}))
    if orbit_class:
        line1_children.append(html.Span(
            orbit_class,
            style={"fontFamily": "sans-serif", "fontSize": "18px",
                   "fontWeight": "600", "marginLeft": "10px",
                   "verticalAlign": "middle"}))
    if orbit_class_warning:
        line1_children.append(html.Span(
            html.Span("*", style={"cursor": "help"}),
            title=orbit_class_warning,
            style={"color": "#e65100", "fontSize": "16px",
                   "fontWeight": "700", "marginLeft": "2px",
                   "verticalAlign": "super"}))
    if is_pha:
        line1_children.append(html.Span(
            "PHA", className="mpec-badge", style={**_SUMMARY_BADGE,
                          "backgroundColor": "#c62828",
                          "color": "white"}))
    # Size badges based on H magnitude (NEOs only)
    _NEO_CLASSES = {"Atira", "Aten", "Apollo", "Amor",
                    "Dual-status (NEO/comet)"}
    is_neo = orbit_class in _NEO_CLASSES
    h_for_badge = oe.get("H")
    if is_neo and h_for_badge is not None and h_for_badge <= 17.75:
        line1_children.append(html.Span(
            "1km", className="mpec-badge", style={**_SUMMARY_BADGE,
                          "backgroundColor": "#b71c1c",
                          "color": "white"}))
    elif is_neo and h_for_badge is not None and h_for_badge <= 22.0 and not is_pha:
        line1_children.append(html.Span(
            "140m", className="mpec-badge", style={**_SUMMARY_BADGE,
                          "backgroundColor": "#e65100",
                          "color": "white"}))

    if resolved:
        id_text = ""
        has_secondary = resolved["is_secondary"] and resolved["primary_desig"]
        has_number = resolved["is_numbered"] and resolved["permid"]
        if has_secondary and has_number:
            name_suffix = f" {resolved['iau_name']}" if resolved["iau_name"] else ""
            id_text = f"{resolved['primary_desig']} ({resolved['permid']}{name_suffix})"
        elif has_secondary:
            id_text = resolved["primary_desig"]
        elif has_number:
            name_suffix = f" {resolved['iau_name']}" if resolved["iau_name"] else ""
            id_text = f"{resolved['permid']}{name_suffix}"
        if id_text:
            line1_children.append(html.Span(
                id_text,
                style={"fontFamily": "sans-serif", "fontSize": "26px",
                       "fontWeight": "700",
                       "marginLeft": "auto", "whiteSpace": "nowrap"}))

    # Line 2: linked MPEC ID + date + prev/next nav
    # mpec_id may already contain "MPEC " prefix (from web fetch / API)
    # or may be bare "2026-C105" (from cache). Normalize for display.
    _bare_id = mpec_id.replace("MPEC ", "", 1).strip() if mpec_id else ""
    mpec_display = f"MPEC {_bare_id}" if _bare_id else ""
    if mpec_display and mpec_url:
        mpec_id_el = html.A(
            mpec_display, href=mpec_url, target="_blank",
            style={"fontFamily": "sans-serif", "fontSize": "16px",
                   "color": "#5b8def", "textDecoration": "none"})
    else:
        mpec_id_el = html.Span(
            mpec_display,
            style={"fontFamily": "sans-serif", "fontSize": "16px",
                   "color": "var(--subtext-color, #888)"})

    # Compute ISO date for the date picker display
    _nav_date_iso = ""
    if date:
        try:
            from datetime import datetime as _dt
            _nav_date_iso = _dt.strptime(
                date.split(",")[0].strip(), "%Y %b %d").strftime("%Y-%m-%d")
        except Exception:
            pass
    if not _nav_date_iso and mpec_id:
        import re as _re2
        _m = _re2.search(r"(\d{4})-([A-Z])", mpec_id)
        if _m:
            _letters = "ABCDEFGHJKLMNOPQRSTUVWXY"
            _idx = _letters.find(_m.group(2))
            if _idx >= 0:
                _mo = _idx // 2 + 1
                _dy = 1 if _idx % 2 == 0 else 16
                _nav_date_iso = f"{int(_m.group(1)):04d}-{_mo:02d}-{_dy:02d}"

    # MPEC navigation row: Earliest / Prev / Next / Most Recent … Random
    _EARLIEST_MPEC_PATH = "/mpec/J93/J93S01.html"
    prev_path = detail.get("prev_path", "")
    next_path = detail.get("next_path", "")
    _nav_btn = {"display": "inline-block", "padding": "4px 12px",
                "borderRadius": "4px", "fontSize": "13px",
                "fontFamily": "sans-serif", "fontWeight": "500",
                "border": "1px solid var(--hr-color, #ccc)",
                "color": "inherit",
                "backgroundColor": "var(--paper-bg, white)",
                "cursor": "pointer"}
    _nav_btn_subtle = {**_nav_btn, "fontSize": "12px", "padding": "3px 10px",
                       "color": "var(--subtext-color, #888)"}
    _nav_disabled = {**_nav_btn, "visibility": "hidden",
                     "padding": "4px 12px"}
    nav_children = [
        html.Div(style={"flex": "1"}),
        html.Div(
            style={"display": "flex", "gap": "2px", "alignItems": "center"},
            children=[
                html.Button(
                    "\u21e4 Earliest", id="mpec-nav-earliest",
                    **{"data-path": _EARLIEST_MPEC_PATH},
                    style=_nav_btn_subtle),
                html.Button(
                    "\u2190 Prev", id="mpec-nav-prev",
                    **{"data-path": prev_path or ""},
                    style=_nav_btn if prev_path else _nav_disabled),
                dcc.Input(
                    id="mpec-nav-date", type="date",
                    value=_nav_date_iso,
                    min="1993-09-16",
                    style={**_nav_btn, "width": "130px",
                           "padding": "3px 6px", "fontSize": "12px"},
                ),
                html.Button(
                    "Next \u2192", id="mpec-nav-next",
                    **{"data-path": next_path or ""},
                    style=_nav_btn if next_path else _nav_disabled),
                html.Button(
                    "Most Recent \u21e5", id="mpec-nav-latest",
                    style=_nav_btn_subtle),
            ],
        ),
        html.Div(style={"flex": "1", "display": "flex",
                         "justifyContent": "flex-end"}),
        html.Button(
            "Random", id="mpec-nav-random",
            style=_nav_btn_subtle),
    ]
    nav_row = html.Div(
        nav_children,
        style={"display": "flex", "alignItems": "center",
               "marginBottom": "8px",
               "position": "sticky", "top": "0",
               "zIndex": "10",
               "backgroundColor": "var(--paper-bg, white)",
               "paddingTop": "4px", "paddingBottom": "4px"})

    _SUMMARY_HEIGHT = "150px"  # fixed height so all MPECs align

    summary = html.Div(children=[
        # Navigation row
        nav_row,
        # Summary section (fixed height)
        html.Div(
            style={"marginBottom": "10px", "minHeight": _SUMMARY_HEIGHT,
                   "display": "flex", "flexDirection": "column"},
            children=[
                html.Div(children=[
                    # Line 1: designation + badge + class + PHA
                    html.Div(children=line1_children,
                             style={"display": "flex",
                                    "alignItems": "center",
                                    "flexWrap": "wrap",
                                    "marginBottom": "10px"}),
                    # Identification subtitle (e.g. "1993 TA = 1985 FF")
                    html.Div(
                        identification_title,
                        style={"fontFamily": "sans-serif",
                               "fontSize": "15px", "fontStyle": "italic",
                               "color": "var(--subtext-color, #888)",
                               "marginBottom": "6px"},
                    ) if identification_title else None,
                    # Satellite subtitle (e.g. "Satellite of Jupiter") —
                    # makes the natural identity of the object explicit,
                    # since satellites share no structural cues with
                    # heliocentric minor bodies.
                    html.Div(
                        f"Satellite of {detail.get('satellite_of', '')}"
                        if detail.get('satellite_of') else "",
                        style={"fontFamily": "sans-serif",
                               "fontSize": "15px", "fontStyle": "italic",
                               "color": "var(--subtext-color, #888)",
                               "marginBottom": "6px"},
                    ) if mpec_type == "satellite"
                      and detail.get("satellite_of") else None,
                    # Line 2: MPEC ID (linked) + date
                    html.Div(children=[
                        mpec_id_el,
                        html.Span(f"  {date}",
                                   style={"fontFamily": "sans-serif",
                                          "fontSize": "16px",
                                          "color": "var(--subtext-color, #888)",
                                          "marginLeft": "10px"}),
                    ], style={"marginBottom": "10px"}),
                    # Line 3: discoverer
                    orbit_info,
                    # Line 4: orbit params (combined)
                    disc_info_line,
                ]),
                # Spacer pushes annotations to bottom
                html.Div(style={"flex": "1"}),
                # Bottom row: Sentry/NEOCC annotations + direct lookup note
                html.Div(
                    style={"display": "flex", "alignItems": "flex-end"},
                    children=[
                        html.Div(id="mpec-risk-line",
                                 style={"flex": "1"}),
                    ] + ([html.Span(
                        "Direct lookup",
                        style={"fontFamily": "sans-serif",
                               "fontSize": "11px",
                               "color": "var(--subtext-color, #888)",
                               "fontStyle": "italic",
                               "whiteSpace": "nowrap"})]
                         if not in_recent else []),
                ),
            ],
        ),
        # External links row
        html.Div(
            style={"display": "flex", "gap": "8px", "marginBottom": "14px",
                   "flexWrap": "wrap", "alignItems": "flex-end"},
            children=links + ([
                html.Span(style={"flex": "1"}),  # spacer pushes right
                html.Span("NEOfixer download:",
                          style={"fontSize": "11px", "whiteSpace": "nowrap",
                                 "color": "var(--subtext-color, #888)",
                                 "fontFamily": "sans-serif",
                                 "alignSelf": "center"}),
                html.A("Orbit",
                       href=f"https://neofixerapi.arizona.edu/orbit/?object={link_packed}",
                       target="_blank", style=_link_btn_style()),
                html.A("Obs",
                       href=f"https://neofixerapi.arizona.edu/obs/?object={link_packed}",
                       target="_blank", style=_link_btn_style()),
                html.A("ADES",
                       href=f"https://neofixerapi.arizona.edu/obs/?object={link_packed}&format=xml",
                       target="_blank", style=_link_btn_style()),
            ] if link_packed and is_minor_body else []),
        ) if links else html.Div(),
    ])

    section_panel = html.Div(children=sections)

    return summary, section_panel


def _link_btn_style():
    return {
        "display": "inline-block",
        "padding": "5px 14px",
        "borderRadius": "4px",
        "fontSize": "13px",
        "fontFamily": "sans-serif",
        "fontWeight": "500",
        "textDecoration": "none",
        "border": "1px solid var(--hr-color, #ccc)",
        "color": "inherit",
        "backgroundColor": "var(--paper-bg, white)",
    }


# ---------------------------------------------------------------------------
# Observability chart (NEOfixer ephemeris)
# ---------------------------------------------------------------------------

_MIN_ALTITUDE = 20  # typical CSS minimum working altitude


def _obs_site_buttons(selected_site):
    """Build the site selector row (buttons + custom input)."""
    base = {"fontSize": "12px", "fontFamily": "monospace",
            "padding": "3px 10px", "marginRight": "4px",
            "cursor": "pointer", "borderRadius": "3px"}
    active = {**base, "fontWeight": "700",
              "borderColor": "#5b8def",
              "boxShadow": "0 0 0 1px #5b8def"}
    buttons = []
    for code in _OBS_SITES:
        buttons.append(html.Button(
            code,
            id={"type": "obs-site-btn", "code": code},
            n_clicks=0,
            style=active if code == selected_site else base,
        ))
    return html.Div(
        children=[
            html.Span("Site: ",
                       style={"fontSize": "12px",
                              "color": "var(--subtext-color, #aaa)",
                              "marginRight": "6px",
                              "fontFamily": "sans-serif"}),
            *buttons,
            dcc.Input(id={"type": "obs-site-custom", "code": "input"},
                      type="text", placeholder="code", debounce=True,
                      className="obs-site-input",
                      style={"width": "70px", "fontSize": "12px",
                             "fontFamily": "monospace",
                             "padding": "3px 6px", "marginLeft": "4px",
                             "borderRadius": "3px",
                             "border": "none"}),
        ],
        style={"display": "flex", "alignItems": "center",
               "flexWrap": "wrap", "padding": "8px 10px 4px"},
    )


def _build_observability_section(packed_desig, designation, site="I52",
                                 chart_height=300):
    """Build observability chart using NEOfixer ephemeris data."""
    from datetime import datetime, timezone

    # Fetch ephemeris for requested site
    ephem_data = fetch_neofixer_ephem(site, packed_desig)
    if not ephem_data or not ephem_data.get("entries"):
        return None

    entries = ephem_data["entries"]
    if len(entries) < 10:
        return None

    # Parse into arrays
    times = []
    alts = []
    mags = []
    expts = []
    rates = []
    sky_brs = []
    for e in entries:
        iso = e.get("ISO_time", "")
        if not iso:
            continue
        try:
            t = datetime.fromisoformat(iso.replace("Z", "+00:00"))
        except (ValueError, TypeError):
            continue
        times.append(t)
        alts.append(e.get("alt", -90))
        mags.append(e.get("mag"))
        expts.append(e.get("ExpT"))
        rates.append(e.get("motion_rate"))
        sky_brs.append(e.get("SkyBr", 0))

    if not times:
        return None

    now = datetime.now(timezone.utc)

    # Find nights: periods where altitude > 0 and SkyBr > 19 (dark sky)
    # Show up to 5 nights from now
    from datetime import timedelta
    t_start = now - timedelta(hours=6)
    t_end = now + timedelta(days=5)

    # Filter to time window
    filtered_t = []
    filtered_alt = []
    filtered_mag = []
    filtered_expt = []
    filtered_rate = []
    hover_texts = []
    for i, t in enumerate(times):
        if t_start <= t <= t_end:
            filtered_t.append(t)
            filtered_alt.append(alts[i])
            m = mags[i]
            filtered_mag.append(m)
            filtered_expt.append(expts[i])
            filtered_rate.append(rates[i])
            # Hover text
            parts = [t.strftime("%Y-%m-%d %H:%M UT")]
            parts.append(f"Alt: {alts[i]:.1f}\u00b0")
            if m is not None:
                parts.append(f"V: {m:.1f}")
            if expts[i] is not None:
                parts.append(f"Exp: {expts[i]:.0f}s")
            if rates[i] is not None:
                parts.append(f"Rate: {rates[i]:.1f}\u00b0/d")
            hover_texts.append("<br>".join(parts))

    if not filtered_t:
        return None

    # Build figure
    fig = go.Figure()

    # Horizon band (alt < 0)
    fig.add_hrect(y0=-90, y1=0, fillcolor="rgba(50,50,50,0.3)",
                  line_width=0, layer="below")

    # Minimum working altitude line (as a trace so it renders reliably
    # in dynamically-sized containers — add_hline uses paper coords that
    # can fail on first paint)
    fig.add_trace(go.Scattergl(
        x=[filtered_t[0], filtered_t[-1]],
        y=[_MIN_ALTITUDE, _MIN_ALTITUDE],
        mode="lines",
        line={"color": "rgba(255,165,0,0.5)", "width": 1, "dash": "dash"},
        name=f"Min alt {_MIN_ALTITUDE}\u00b0",
        hoverinfo="skip",
        showlegend=True,
    ))

    # Altitude trace — color by whether object is observable
    # (above min alt and sky is dark)
    obs_colors = []
    for i, alt in enumerate(filtered_alt):
        if alt >= _MIN_ALTITUDE:
            obs_colors.append("#3cb44b")  # green = observable
        elif alt >= 0:
            obs_colors.append("#f0ad4e")  # amber = low
        else:
            obs_colors.append("#999")     # grey = below horizon

    fig.add_trace(go.Scattergl(
        x=filtered_t,
        y=filtered_alt,
        mode="lines",
        line={"color": "#3cb44b", "width": 2},
        name=f"Altitude ({site})",
        hovertext=hover_texts,
        hoverinfo="text",
        fill="tozeroy",
        fillcolor="rgba(60, 180, 75, 0.08)",
    ))

    # Magnitude on secondary y-axis
    valid_mag_t = []
    valid_mag_v = []
    mag_hover = []
    for i, m in enumerate(filtered_mag):
        if m is not None and filtered_alt[i] >= 0:
            valid_mag_t.append(filtered_t[i])
            valid_mag_v.append(m)
            mag_hover.append(f"V={m:.1f}")

    if valid_mag_v:
        fig.add_trace(go.Scattergl(
            x=valid_mag_t,
            y=valid_mag_v,
            mode="lines",
            line={"color": "#f032e6", "width": 1.5, "dash": "dot"},
            name="V mag",
            yaxis="y2",
            hovertext=mag_hover,
            hoverinfo="text",
        ))

    # Current time marker (as a trace — shapes with yref="paper" can
    # fail to render in dynamically-sized containers)
    fig.add_trace(go.Scattergl(
        x=[now, now],
        y=[-10, 90],
        mode="lines",
        line={"color": "rgba(255,80,80,0.7)", "width": 1.5},
        name="Now",
        hoverinfo="skip",
        showlegend=True,
    ))

    # Night shading — approximate using sky brightness data or
    # simple time-based heuristic.  Mark sunset/sunrise bands.
    # For Mt. Lemmon (lat ~32.4°N), rough sunset ~01:30 UT, sunrise ~13:30 UT
    # in February.  We'll shade these bands.
    for day_offset in range(-1, 6):
        night_start = now.replace(hour=1, minute=30, second=0,
                                  microsecond=0) + timedelta(days=day_offset)
        night_end = night_start.replace(hour=13, minute=30)
        if night_end < t_start or night_start > t_end:
            continue
        ns = night_start.isoformat()
        ne = night_end.isoformat()
        tw_s = (night_start - timedelta(hours=1)).isoformat()
        tw_e = (night_end + timedelta(hours=1)).isoformat()
        # Twilight bands (approximate)
        fig.add_vrect(x0=tw_s, x1=ns,
                      fillcolor="rgba(30,30,80,0.1)", line_width=0,
                      layer="below")
        fig.add_vrect(x0=ne, x1=tw_e,
                      fillcolor="rgba(30,30,80,0.1)", line_width=0,
                      layer="below")
        # Dark time
        fig.add_vrect(x0=ns, x1=ne,
                      fillcolor="rgba(15,15,50,0.08)", line_width=0,
                      layer="below")

    # Find peak observable altitude and annotate
    peak_alt = -90
    peak_idx = 0
    for i, alt in enumerate(filtered_alt):
        if alt > peak_alt:
            peak_alt = alt
            peak_idx = i

    # Key statistics text
    stats_parts = []
    if peak_alt > 0:
        stats_parts.append(f"Peak alt: {peak_alt:.0f}\u00b0")
        peak_mag = filtered_mag[peak_idx]
        if peak_mag is not None:
            stats_parts.append(f"V at peak: {peak_mag:.1f}")
        peak_expt = filtered_expt[peak_idx]
        if peak_expt is not None:
            stats_parts.append(f"Exp: {peak_expt:.0f}s")
        peak_rate = filtered_rate[peak_idx]
        if peak_rate is not None:
            stats_parts.append(f"Rate: {peak_rate:.1f}\u00b0/d")

    fig.update_layout(
        height=chart_height,
        margin={"l": 50, "r": 50, "t": 45, "b": 40},
        xaxis={"title": "", "gridcolor": "rgba(128,128,128,0.15)"},
        yaxis={"title": "Altitude (\u00b0)", "range": [-10, 90],
               "gridcolor": "rgba(128,128,128,0.15)"},
        yaxis2={"title": "V mag", "overlaying": "y", "side": "right",
                "autorange": "reversed",
                "gridcolor": "rgba(128,128,128,0.05)"},
        plot_bgcolor="rgba(0,0,0,0)",
        paper_bgcolor="rgba(0,0,0,0)",
        font={"family": "sans-serif", "size": 12, "color": "#aaa"},
        legend={"orientation": "h", "y": 1.18, "x": 0,
                "font": {"size": 11}},
        hovermode="x unified",
    )

    # Build the section
    chart_div = dcc.Graph(
        figure=fig,
        config={"displayModeBar": "hover",
                "modeBarButtonsToRemove": [
                    "lasso2d", "select2d", "autoScale2d"],
                "toImageButtonOptions": {
                    "format": "png", "scale": 2},
                "displaylogo": False},
        responsive=True,
        style={"height": f"{chart_height}px"},
    )

    _stats_style = {"fontFamily": "sans-serif", "fontSize": "11px",
                    "color": "var(--subtext-color, #888)"}
    stats_line = html.Div(
        style={"display": "flex", "justifyContent": "space-between",
               "padding": "0 10px 6px"},
        children=[
            html.Span(
                " \u2502 ".join(stats_parts) if stats_parts else "Below horizon",
                style=_stats_style),
            html.Span("powered by NEOfixer",
                       style={**_stats_style, "fontStyle": "italic"}),
        ],
    )

    return html.Div(children=[
        _obs_site_buttons(site),
        chart_div,
        stats_line,
    ], style={"padding": "4px"})


# Alternating tracklet background colors (light, theme-aware)
_TRACKLET_COLORS = [
    "rgba(100, 150, 255, 0.18)",  # blue tint
    "rgba(100, 200, 130, 0.18)",  # green tint
    "rgba(200, 150, 80, 0.18)",   # amber tint
    "rgba(180, 100, 200, 0.18)",  # purple tint
    "rgba(200, 100, 100, 0.18)",  # red tint
    "rgba(100, 200, 200, 0.18)",  # teal tint
]


def _build_obs_section(obs_text, open_default=False, section_id=None,
                        label="Observations"):
    """Build the Observations accordion with tracklet color-coding.

    Returns (section_element, discovery_station_code).
    """
    lines = obs_text.split("\n")
    # Find the discovery station (line with '*' at column 12)
    disc_stn = None
    disc_key = None
    for line in lines:
        if len(line) > 12 and line[12] == "*" and len(line) >= 80:
            disc_stn = line[77:80].strip()
            date_part = line[15:25].strip()
            day_key = date_part.split(".")[0] if "." in date_part else date_part
            disc_key = f"{disc_stn}:{day_key}"
            break

    # Group lines by station code (columns 78-80 in 80-col format)
    # and date (columns 16-25).  A tracklet = same station + same night.
    tracklet_groups = []
    current_key = None
    current_lines = []
    for line in lines:
        if len(line) >= 80:
            stn = line[77:80].strip()
            date_part = line[15:25].strip()  # "YYYY MM DD"
            # Use station + integer date as tracklet key
            day_key = date_part.split(".")[0] if "." in date_part else date_part
            key = f"{stn}:{day_key}"
        elif line.strip():
            key = current_key  # continuation line
        else:
            key = None  # blank line

        if key != current_key and current_lines:
            tracklet_groups.append((current_key, current_lines))
            current_lines = []
        current_key = key
        current_lines.append(line)

    if current_lines:
        tracklet_groups.append((current_key, current_lines))

    # Assign colors to unique station-date tracklets
    seen_keys = {}
    color_idx = 0
    children = []
    # Discovery tracklet color — stronger green highlight
    _DISC_BG = "rgba(60, 180, 75, 0.22)"
    for key, grp_lines in tracklet_groups:
        is_disc_tracklet = (key == disc_key)
        if key and key not in seen_keys:
            if is_disc_tracklet:
                seen_keys[key] = _DISC_BG
            else:
                seen_keys[key] = _TRACKLET_COLORS[
                    color_idx % len(_TRACKLET_COLORS)]
                color_idx += 1
        bg = seen_keys.get(key, "transparent")
        for line in grp_lines:
            # Mark discovery observation (has '*' at column 13)
            is_disc_obs = len(line) > 12 and line[12] == "*"
            style = {
                "backgroundColor": bg,
                "fontWeight": "700" if is_disc_obs else "normal",
            }
            if is_disc_tracklet:
                style["boxShadow"] = "inset 3px 0 0 #3cb44b"
            children.append(html.Div(line, style=style))

    content_style = {
        "padding": "10px",
        "fontSize": "13px",
        "lineHeight": "1.5",
        "overflowX": "auto",
        "maxHeight": "400px",
        "overflowY": "auto",
        "fontFamily": "monospace",
        "whiteSpace": "pre",
    }

    props = {
        "open": open_default,
        "style": {"marginBottom": "12px",
                  "border": "1px solid var(--hr-color, #ccc)",
                  "borderRadius": "6px"},
        "children": [
            html.Summary(
                label,
                style={"padding": "10px 14px", "cursor": "pointer",
                       "fontFamily": "sans-serif", "fontWeight": "600",
                       "fontSize": "14px",
                       "backgroundColor": "var(--paper-bg, white)",
                       "borderRadius": "6px"},
            ),
            html.Div(children=children, style=content_style),
        ],
    }
    if section_id is not None:
        props["id"] = section_id
    section = html.Details(**props)
    return section, disc_stn


def _build_discoverer_line(observers_text, disc_stn):
    """Parse discovery station block to extract site ID, name, observers.

    Returns a compact Div: "G96 Mt. Lemmon Survey — D. Rankin, E. Smith"
    MPC observer blocks use double-spacing between sentences.
    Observer list continues until "Measurers" or telescope description.
    """
    if not observers_text or not disc_stn:
        return html.Div()
    import re as _re
    blocks = _re.split(r"(?=^[A-Z0-9]{3} )", observers_text, flags=_re.MULTILINE)
    for block in blocks:
        block = block.strip()
        stn_match = _re.match(r"^([A-Z0-9]{3})\s+", block)
        if not stn_match or stn_match.group(1) != disc_stn:
            continue
        # Site name: from after station code to first double-spaced period
        name_m = _re.match(r"^[A-Z0-9]{3}\s+(.+?)\.\s{2,}", block, _re.DOTALL)
        site_name = " ".join(name_m.group(1).split()) if name_m else ""
        # Observer(s): from "Observer(s) " up to ".  Measurer" if present,
        # otherwise up to ".  " followed by a digit (telescope description).
        obs_m = _re.search(
            r"Observers?\s+(.+?)\.(?=\s{2,}Measurer)", block, _re.DOTALL)
        if not obs_m:
            # No measurers — observers run to period before telescope desc
            obs_m = _re.search(
                r"Observers?\s+(.+?)\.(?=\s{2,}\d)", block, _re.DOTALL)
        if not obs_m:
            # Fallback: observers to end of block
            obs_m = _re.search(
                r"Observers?\s+(.+)\.", block, _re.DOTALL)
        observer = " ".join(obs_m.group(1).split()) if obs_m else ""

        parts = [
            html.Span(f"{disc_stn} {site_name}",
                       style={"fontWeight": "600"}),
        ]
        if observer:
            parts.append(html.Span(f" \u2014 {observer}",
                         style={"color": "var(--subtext-color, #888)"}))
        return html.Div(
            children=parts,
            style={"fontFamily": "sans-serif", "fontSize": "15px",
                   "marginTop": "2px", "marginBottom": "10px"},
        )
    return html.Div()


def _build_observer_sections(observers_text, disc_stn, followup_stn=None,
                              open_default=False, section_id=None):
    """Build Observer details section with discovery station highlighted.

    Returns a single collapsible Details section (closed by default).
    """
    import re as _re
    if not observers_text:
        return None

    # Split into station blocks
    blocks = _re.split(r"(?=^[A-Z0-9]{3} )", observers_text, flags=_re.MULTILINE)
    children = []
    _block_style = {
        "padding": "4px 8px",
        "fontSize": "13px",
        "lineHeight": "1.5",
        "fontFamily": "sans-serif",
        "whiteSpace": "pre-wrap",
    }

    for block in blocks:
        block = block.rstrip()
        if not block:
            continue
        stn_match = _re.match(r"^([A-Z0-9]{3}) ", block)
        stn_code = stn_match.group(1) if stn_match else None

        style = {**_block_style}
        if stn_code and stn_code == disc_stn:
            style["backgroundColor"] = "rgba(60, 180, 75, 0.15)"
            style["boxShadow"] = "inset 3px 0 0 #3cb44b"
            style["borderRadius"] = "4px"
        children.append(html.Div(block, style=style))

    if not children:
        return None

    content_div = html.Div(
        children=children,
        style={"padding": "10px", "maxHeight": "400px",
               "overflowY": "auto"},
    )
    props = {
        "open": open_default,
        "style": {"marginBottom": "12px",
                  "border": "1px solid var(--hr-color, #ccc)",
                  "borderRadius": "6px"},
        "children": [
            html.Summary(
                "Observer details",
                style={"padding": "10px 14px", "cursor": "pointer",
                       "fontFamily": "sans-serif", "fontWeight": "600",
                       "fontSize": "14px",
                       "backgroundColor": "var(--paper-bg, white)",
                       "borderRadius": "6px"},
            ),
            content_div,
        ],
    }
    if section_id is not None:
        props["id"] = section_id
    return html.Details(**props)


def _build_residuals_section(residuals_text, disc_stn, obs_text,
                              open_default=False, section_id=None):
    """Build Residuals section with discovery tracklet entries highlighted.

    Residual entries look like: "260210 G96  0.5+  0.1-"
    Multiple entries per line, separated by whitespace.
    """
    import re as _re
    # Derive YYMMDD for discovery date from observations
    disc_yymmdd = None
    if disc_stn and obs_text:
        for line in obs_text.split("\n"):
            if len(line) > 12 and line[12] == "*" and len(line) >= 80:
                # Date is at cols 15-25: "2026 02 10.xxxxx"
                date_part = line[15:25].strip()
                # Extract YYYY MM DD
                m = _re.match(r"(\d{4})\s+(\d{2})\s+(\d{2})", date_part)
                if m:
                    disc_yymmdd = m.group(1)[2:] + m.group(2) + m.group(3)
                break

    if not disc_yymmdd or not disc_stn:
        return _mpec_section("Residuals", residuals_text,
                             open_default=open_default, mono=True,
                             section_id=section_id)

    # The discovery tracklet residual marker: "YYMMDD STN"
    disc_marker = f"{disc_yymmdd} {disc_stn}"

    # Parse each line and highlight spans matching discovery tracklet
    lines = residuals_text.split("\n")
    children = []
    _DISC_BG = "rgba(60, 180, 75, 0.22)"
    for line in lines:
        if disc_marker in line:
            # Highlight individual entries containing the marker
            # Each entry is ~20 chars: "YYMMDD STN  RA+  Dec-"
            parts = []
            pos = 0
            while pos < len(line):
                idx = line.find(disc_marker, pos)
                if idx < 0:
                    parts.append(html.Span(line[pos:]))
                    break
                if idx > pos:
                    parts.append(html.Span(line[pos:idx]))
                # Find the end of this entry (next entry starts with digit
                # after whitespace, or end of line)
                entry_end = idx + len(disc_marker)
                # Grab the residual values that follow
                rest = line[entry_end:]
                m = _re.match(r"(\s+\S+\s+\S+)", rest)
                if m:
                    entry_end += len(m.group(1))
                parts.append(html.Span(
                    line[idx:entry_end],
                    style={"backgroundColor": _DISC_BG,
                           "borderRadius": "2px"}))
                pos = entry_end
            children.append(html.Div(children=parts))
        else:
            children.append(html.Div(line))

    content_div = html.Div(
        children=children,
        style={
            "padding": "10px", "fontSize": "13px", "lineHeight": "1.5",
            "overflowX": "auto", "maxHeight": "400px", "overflowY": "auto",
            "fontFamily": "monospace", "whiteSpace": "pre",
        },
    )
    props = {
        "open": open_default,
        "style": {"marginBottom": "12px",
                  "border": "1px solid var(--hr-color, #ccc)",
                  "borderRadius": "6px"},
        "children": [
            html.Summary(
                "Residuals",
                style={"padding": "10px 14px", "cursor": "pointer",
                       "fontFamily": "sans-serif", "fontWeight": "600",
                       "fontSize": "14px",
                       "backgroundColor": "var(--paper-bg, white)",
                       "borderRadius": "6px"},
            ),
            content_div,
        ],
    }
    if section_id is not None:
        props["id"] = section_id
    return html.Details(**props)


def _mpec_section(title, content, open_default=False, mono=True,
                   section_id=None, max_height="400px"):
    """Build a collapsible section using html.Details/Summary."""
    content_style = {
        "padding": "10px",
        "fontSize": "13px",
        "lineHeight": "1.5",
        "overflowX": "auto",
    }
    if max_height:
        content_style["maxHeight"] = max_height
        content_style["overflowY"] = "auto"
    if mono:
        content_style["fontFamily"] = "monospace"
        content_style["whiteSpace"] = "pre"
    else:
        content_style["fontFamily"] = "sans-serif"
        content_style["whiteSpace"] = "pre-wrap"

    props = {
        "open": open_default,
        "style": {"marginBottom": "12px",
                  "border": "1px solid var(--hr-color, #ccc)",
                  "borderRadius": "6px"},
        "children": [
            html.Summary(
                title,
                style={"padding": "10px 14px", "cursor": "pointer",
                       "fontFamily": "sans-serif", "fontWeight": "600",
                       "fontSize": "14px",
                       "backgroundColor": "var(--paper-bg, white)",
                       "borderRadius": "6px"},
            ),
            html.Div(content, style=content_style),
        ],
    }
    if section_id is not None:
        props["id"] = section_id

    return html.Details(**props)


def _prefetch_mpec_details(entries):
    """Background-fetch all MPEC details so disk cache populates.

    Pacing is enforced upstream in lib/mpec_parser.py::_mpc_throttle
    (5 req/s for all outbound MPC calls), so no per-call sleep is
    needed here.  At steady state this function is mostly a no-op
    (disk cache already has everything); on a cold cache the
    throttle spreads the seed fetches out politely.
    """
    for entry in entries:
        path = entry.get("path", "")
        if not path:
            continue
        safe_name = path.replace("/", "_").strip("_") + ".txt"
        cache_path = os.path.join(_MPEC_CACHE_DIR, safe_name)
        if os.path.exists(cache_path):
            continue
        try:
            fetch_mpec_detail(path, cache_dir=_MPEC_CACHE_DIR)
        except Exception as e:
            print(f"Prefetch error for {path}: {e}")


@app.callback(
    Output("mpec-list-panel", "children"),
    Output("mpec-selected-path", "data"),
    Output("mpec-item-paths", "data"),
    Input("mpec-refresh", "n_intervals"),
    Input("tabs", "value"),
    Input("mpec-restore-list", "data"),
    State("mpec-auto-mode", "data"),
    State("mpec-selected-path", "data"),
)
def refresh_mpec_list(_n, active_tab, _restore, auto_mode, current_path):
    if active_tab != "tab-mpec":
        return no_update, no_update, no_update
    entries = fetch_recent_mpecs()
    if not entries:
        return ([html.Div("No MPECs available.",
                          style={"fontFamily": "sans-serif", "fontSize": "14px",
                                 "color": "var(--subtext-color, #888)"})],
                no_update, [])
    # Pre-fetch all MPECs in background so annotations appear on next render
    threading.Thread(target=_prefetch_mpec_details, args=(entries,),
                     daemon=True).start()
    items = [_build_mpec_list_item(e, i) for i, e in enumerate(entries)]
    paths = [e.get("path", "") for e in entries]

    # Auto-select: pick the latest MPEC (first in list)
    if auto_mode:
        return items, entries[0]["path"], paths

    return items, no_update, paths


@app.callback(
    Output("mpec-selected-path", "data", allow_duplicate=True),
    Output("mpec-auto-mode", "data"),
    Output("mpec-restore-list", "data", allow_duplicate=True),
    Input({"type": "mpec-item", "index": dash.ALL}, "n_clicks"),
    Input("mpec-follow-btn", "n_clicks"),
    State("mpec-item-paths", "data"),
    State("mpec-restore-list", "data"),
    prevent_initial_call=True,
)
def select_mpec(item_clicks, follow_clicks, item_paths, restore_count):
    triggered = ctx.triggered_id

    # "Follow latest" button re-enables auto mode and restores list
    if triggered == "mpec-follow-btn":
        entries = fetch_recent_mpecs()
        if entries:
            return entries[0]["path"], True, (restore_count or 0) + 1
        raise PreventUpdate

    # User clicked an MPEC item — disable auto mode
    if isinstance(triggered, dict) and triggered.get("type") == "mpec-item":
        if not any(item_clicks):
            raise PreventUpdate
        idx = triggered["index"]
        if item_paths and idx < len(item_paths):
            return item_paths[idx], False, no_update

    raise PreventUpdate


@app.callback(
    Output("mpec-selected-path", "data", allow_duplicate=True),
    Output("mpec-auto-mode", "data", allow_duplicate=True),
    Input("mpec-kb-nav", "value"),
    prevent_initial_call=True,
)
def keyboard_navigate(value):
    """Handle keyboard navigation from keyboard.js."""
    if not value:
        raise PreventUpdate
    # JS appends "|<timestamp>" to force uniqueness — strip it
    path = value.rsplit("|", 1)[0] if "|" in value else value
    if not path:
        raise PreventUpdate
    if path == "PIN":
        # F key toggle: switch from Following to Pinned (no path change)
        return no_update, False
    return path, False


@app.callback(
    Output("mpec-selected-path", "data", allow_duplicate=True),
    Output("mpec-auto-mode", "data", allow_duplicate=True),
    Output("mpec-list-panel", "children", allow_duplicate=True),
    Output("mpec-item-paths", "data", allow_duplicate=True),
    Input("mpec-desig-search", "value"),
    prevent_initial_call=True,
)
def search_designation(value):
    """Resolve a designation to its MPEC(s) via the MPC API."""
    if not value:
        raise PreventUpdate
    query = value.rsplit("|", 1)[0] if "|" in value else value
    query = query.strip()
    if not query:
        raise PreventUpdate

    results = lookup_mpecs_by_designation(query)
    if not results:
        raise PreventUpdate

    if len(results) == 1:
        return results[0]["path"], False, no_update, no_update

    # Multiple results — build a list panel showing all MPECs
    header = html.Div(
        f"{len(results)} MPECs for {results[0].get('title') or query}",
        style={"fontSize": "13px", "fontWeight": "700",
               "fontFamily": "sans-serif", "padding": "8px 12px 4px",
               "color": "var(--subtext-color, #888)"},
    )
    items = []
    for i, r in enumerate(results):
        items.append(html.Div(
            id={"type": "mpec-item", "index": i},
            n_clicks=0,
            style=_MPEC_ITEM_SELECTED if i == 0 else _MPEC_ITEM_STYLE,
            children=[
                html.Div(
                    style={"display": "flex", "justifyContent": "space-between",
                           "alignItems": "center"},
                    children=[
                        html.Span([
                            html.Span(r.get("title", ""),
                                      style={"fontSize": "14px",
                                             "fontWeight": "600"}),
                            html.Span(
                                f" ({r.get('mpec_id', '')})",
                                style={"fontSize": "12px", "fontWeight": "400",
                                       "color": "var(--subtext-color, #888)"}),
                        ]),
                    ],
                ),
                html.Div(
                    r.get("date", ""),
                    style={"fontSize": "12px",
                           "color": "var(--subtext-color, #888)",
                           "marginTop": "2px"},
                ),
            ],
            **{"data-path": r.get("path", "")},
        ))

    paths = [r.get("path", "") for r in results]
    return results[0]["path"], False, [header] + items, paths


@app.callback(
    Output({"type": "mpec-item", "index": dash.ALL}, "style"),
    Input("mpec-selected-path", "data"),
    State("mpec-item-paths", "data"),
    prevent_initial_call=True,
)
def highlight_selected_mpec(selected_path, item_paths):
    """Highlight the selected MPEC in the list."""
    if not item_paths:
        raise PreventUpdate
    styles = []
    for path in item_paths:
        if path == selected_path:
            styles.append(_MPEC_ITEM_SELECTED)
        else:
            styles.append(_MPEC_ITEM_STYLE)
    return styles


@app.callback(
    Output("mpec-auto-label", "children"),
    Output("mpec-auto-label", "style"),
    Output("mpec-follow-btn", "style"),
    Input("mpec-auto-mode", "data"),
)
def update_auto_indicator(auto_mode):
    if auto_mode:
        return (
            "\u25CF Following latest",
            {"color": "#2e7d32", "fontWeight": "600"},
            {"fontSize": "11px", "padding": "2px 10px", "display": "none"},
        )
    return (
        "\u25CB Pinned",
        {"color": "var(--subtext-color, #888)"},
        {"fontSize": "11px", "padding": "2px 10px", "display": "inline-block"},
    )


@app.callback(
    Output("mpec-detail-summary", "children"),
    Output("mpec-detail-panel", "children"),
    Output("mpec-enrich-poll", "disabled"),
    Output("mpec-enrich-poll", "n_intervals"),
    Output("mpec-enrich-data", "data"),
    Input("mpec-selected-path", "data"),
    State("mpec-section-state", "data"),
)
def show_mpec_detail(path, section_state):
    if not path:
        placeholder = html.Div("Select an MPEC from the list.",
                               style={"fontFamily": "sans-serif", "fontSize": "14px",
                                      "color": "var(--subtext-color, #888)",
                                      "paddingTop": "20px"})
        return placeholder, html.Div(), True, 0, None
    detail = fetch_mpec_detail(path, cache_dir=_MPEC_CACHE_DIR)
    if not detail:
        err = html.Div("Could not load MPEC.",
                        style={"fontFamily": "sans-serif",
                               "color": "var(--subtext-color, #888)",
                               "paddingTop": "20px"})
        return err, html.Div(), True, 0, None
    # Pass whether this MPEC is in the recent list
    recent = fetch_recent_mpecs()
    recent_paths = {e.get("path") for e in recent}
    in_recent = path in recent_paths
    summary, sections = _build_mpec_detail(detail, section_state,
                                           in_recent=in_recent)
    # Skip enrichment polling for DOUs/editorials (no object to query)
    mpec_type = detail.get("type", "discovery")
    enable_enrich = mpec_type in ("discovery", "recovery")
    return summary, sections, not enable_enrich, 0, None


@app.callback(
    Output("mpec-section-state", "data"),
    Input("mpec-section-state-input", "value"),
    State("mpec-section-state", "data"),
    prevent_initial_call=True,
)
def sync_section_state(json_val, current_state):
    """Sync section open/closed state from JS toggle events."""
    if not json_val:
        raise PreventUpdate
    import json
    # JS appends "|<timestamp>" to force uniqueness — strip it
    raw = json_val.rsplit("|", 1)[0] if "|" in json_val else json_val
    try:
        new_state = json.loads(raw)
        if isinstance(new_state, dict):
            return new_state
    except (json.JSONDecodeError, TypeError):
        pass
    raise PreventUpdate


# ---------------------------------------------------------------------------
# Observation timeline
# ---------------------------------------------------------------------------

def _build_obs_timeline(ades_data, designation, chart_height=250):
    """Build observation history timeline from ADES data.

    Returns html.Details wrapping a Plotly figure + stats line.

    Marker shapes:
        star     — discovery tracklet
        diamond  — tracklet published in an MPEC
        circle   — tracklet published in another document (MPS, etc.)
        circle-open — tracklet with no resolved publication link
    """
    import re as _re
    tracklets = ades_data.get("tracklets", [])

    if not tracklets:
        return html.Details(
            open=False,
            style={"marginBottom": "12px",
                   "border": "1px solid var(--hr-color, #ccc)",
                   "borderRadius": "6px"},
            children=[
                html.Summary(
                    f"Observation history — {designation}",
                    style={"padding": "10px 14px", "cursor": "pointer",
                           "fontFamily": "sans-serif", "fontWeight": "600",
                           "fontSize": "14px",
                           "backgroundColor": "var(--paper-bg, white)",
                           "borderRadius": "6px"},
                ),
                html.Div("No observation data available.",
                         style={"padding": "10px", "fontFamily": "sans-serif",
                                "fontSize": "12px",
                                "color": "var(--subtext-color, #888)"}),
            ],
        )

    # Pre-resolve all unique refs to URLs in one pass
    all_refs = set()
    for t in tracklets:
        all_refs.update(t["refs"])
    ref_url_cache = {}
    for ref in all_refs:
        m = _re.match(r"MPEC (\d{4}-\w+)", ref)
        if m:
            ref_url_cache[ref] = mpec_id_to_url(m.group(1))
            continue
        m = _re.match(r"MPS\s+(\d+)", ref)
        if m:
            ref_url_cache[ref] = resolve_mps_url(m.group(1))
            continue
        ref_url_cache[ref] = ""

    def _ref_url(ref):
        return ref_url_cache.get(ref, "")

    def _is_mpec_ref(ref):
        return bool(_re.match(r"MPEC \d{4}-\w+", ref))

    # Ensure chart is tall enough for all project lines
    n_projects = len({t["project"] for t in tracklets})
    min_height = max(n_projects * 28 + 80, 180)
    chart_height = max(chart_height, min_height)

    fig = go.Figure()
    fig.update_layout(
        height=chart_height,
        margin=dict(l=10, r=10, t=10, b=30),
        paper_bgcolor="rgba(0,0,0,0)",
        plot_bgcolor="rgba(0,0,0,0)",
        font=dict(family="sans-serif", size=11, color="#aaa"),
        xaxis=dict(
            type="date",
            gridcolor="rgba(128,128,128,0.15)",
            zeroline=False,
            rangeslider=dict(visible=True, thickness=0.08),
        ),
        yaxis=dict(
            type="category",
            gridcolor="rgba(128,128,128,0.15)",
            zeroline=False,
            autorange="reversed",
            fixedrange=True,
        ),
        showlegend=True,
        legend=dict(
            orientation="h", yanchor="bottom", y=1.02,
            xanchor="left", x=0, font=dict(size=10),
            itemdoubleclick=False,
        ),
        hovermode="closest",
    )

    # Build traces by project, separating discovery tracklets
    by_project = {}
    for t in tracklets:
        by_project.setdefault(t["project"], []).append(t)

    for proj, trk_list in by_project.items():
        regular = [t for t in trk_list if not t["is_discovery"]]
        disc = [t for t in trk_list if t["is_discovery"]]
        color = PROJECT_COLORS.get(proj, "#d4bc9a")

        for subset, is_disc in [(regular, False), (disc, True)]:
            if not subset:
                continue
            times = [t["first_obs"] for t in subset]
            projects = [proj] * len(subset)
            hovers = []
            urls = []
            for t in subset:
                parts = [f"{t['stn']} · {t['first_obs'][:10]}",
                         f"{t['n_obs']} obs"]
                if t["mag_median"] is not None:
                    parts.append(f"mag {t['mag_median']} {t['band']}")
                if t["refs"]:
                    parts.append("<br>".join(sorted(t["refs"])))
                hovers.append("<br>".join(parts))
                # Link to first MPEC ref, else first MPS ref
                mpec_refs = [r for r in t["refs"]
                             if _is_mpec_ref(r)]
                mps_refs = [r for r in t["refs"]
                            if _re.match(r"MPS\s", r)]
                url = ""
                if mpec_refs:
                    url = _ref_url(sorted(mpec_refs)[0])
                elif mps_refs:
                    url = _ref_url(sorted(mps_refs)[0])
                urls.append(url)

            # Symbols: star=discovery, diamond=MPEC, circle=other pub,
            # circle-open=no link
            if is_disc:
                symbols = "star"
            else:
                symbols = ["diamond" if any(_is_mpec_ref(r)
                            for r in t["refs"]) else "circle"
                           for t in subset]

            fig.add_trace(go.Scattergl(
                x=times, y=projects,
                mode="markers",
                marker=dict(
                    size=12 if is_disc else 9,
                    symbol=symbols,
                    color=color,
                    opacity=0.85,
                    line=dict(width=1, color="white") if is_disc else {},
                ),
                name=proj,
                text=hovers,
                hoverinfo="text",
                customdata=urls,
                legendgroup=proj,
                showlegend=(not is_disc),
            ))

    # Discovery vertical dashed line
    disc_tracklets = [t for t in tracklets if t["is_discovery"]]
    if disc_tracklets:
        disc_time = disc_tracklets[0]["first_obs"]
        fig.add_vline(
            x=disc_time, line_dash="dash",
            line_color="rgba(128,128,128,0.5)", line_width=1,
        )

    # Deduplicate legend entries (multiple traces per project)
    seen_legend = set()
    for trace in fig.data:
        lg = trace.legendgroup
        if lg in seen_legend:
            trace.showlegend = False
        else:
            seen_legend.add(lg)

    # Stats line
    n_tracklets = len(tracklets)
    stations = {t["stn"] for t in tracklets}
    first_date = tracklets[0]["first_obs"][:10] if tracklets else ""
    last_date = tracklets[-1]["first_obs"][:10] if tracklets else ""
    disc_t = [t for t in tracklets if t["is_discovery"]]
    disc_info = ""
    if disc_t:
        d = disc_t[0]
        disc_info = f" · disc: {d['first_obs'][:10]} ({d['stn']})"

    stats_text = (f"{n_tracklets} tracklets · {len(stations)} stations · "
                  f"{first_date} – {last_date}{disc_info}")

    stats_line = html.Div(
        style={"display": "flex", "justifyContent": "space-between",
               "fontFamily": "sans-serif", "fontSize": "11px",
               "color": "var(--subtext-color, #888)", "padding": "0 10px 6px"},
        children=[
            html.Span(stats_text),
            html.Span("powered by NEOfixer",
                       style={"fontStyle": "italic"}),
        ],
    )

    return html.Details(
        open=True,
        style={"marginBottom": "12px",
               "border": "1px solid var(--hr-color, #ccc)",
               "borderRadius": "6px"},
        children=[
            html.Summary(
                f"Observation history — {designation}",
                style={"padding": "10px 14px", "cursor": "pointer",
                       "fontFamily": "sans-serif", "fontWeight": "600",
                       "fontSize": "14px",
                       "backgroundColor": "var(--paper-bg, white)",
                       "borderRadius": "6px"},
            ),
            dcc.Graph(id="obs-timeline-graph", figure=fig,
                      config={"displayModeBar": "hover",
                              "modeBarButtonsToRemove": [
                                  "lasso2d", "select2d",
                                  "autoScale2d"],
                              "toImageButtonOptions": {
                                  "format": "png", "scale": 2},
                              "displaylogo": False,
                              "scrollZoom": True,
                              "doubleClick": "reset"},
                      style={"padding": "0 4px"}),
            stats_line,
        ],
    )


# Clientside callback: click a tracklet marker to open its MPC ref URL
app.clientside_callback(
    """
    function(clickData) {
        if (clickData && clickData.points && clickData.points.length) {
            var url = clickData.points[0].customdata;
            if (url) { window.open(url, "mpc_pub"); }
        }
        return null;
    }
    """,
    Output("obs-timeline-click-sink", "data"),
    Input("obs-timeline-graph", "clickData"),
    prevent_initial_call=True,
)


@app.callback(
    Output("mpec-obs-timeline", "children"),
    Input("mpec-selected-path", "data"),
    Input("plot-height", "value"),
)
def update_obs_timeline(path, plot_height):
    """Fetch ADES data and render observation timeline."""
    if not path:
        return html.Div()

    detail = fetch_mpec_detail(path, cache_dir=_MPEC_CACHE_DIR)
    if not detail:
        return html.Div()

    mpec_type = detail.get("type", "discovery")
    # Observation History is NEOfixer-sourced (ADES); satellites aren't
    # tracked by NEOfixer so the panel adds nothing but visual noise.
    if mpec_type not in ("discovery", "recovery"):
        return html.Div()

    designation = detail.get("designation", "")
    if not designation:
        return html.Div()

    # Handle identification MPECs — extract subject from obs80
    if " = " in designation:
        obs_text = detail.get("observations", "")
        if obs_text:
            packed_obs = obs_text.strip().split("\n")[0][:12].strip()
            if packed_obs:
                try:
                    designation = unpack_designation(packed_obs)
                except Exception:
                    pass

    # Resolve to current identity (permanent number if available)
    # — mirrors the download-button logic in _build_mpec_detail
    link_desig = designation
    try:
        resolved = resolve_designation(designation)
        if resolved and resolved["permid"]:
            link_desig = resolved["permid"]
        elif resolved and resolved["is_secondary"] and resolved["primary_desig"]:
            link_desig = resolved["primary_desig"]
    except Exception:
        pass

    try:
        packed = pack_designation(link_desig).strip()
    except Exception:
        packed = ""
    if not packed:
        try:
            packed = pack_designation(designation).strip()
        except Exception:
            return html.Div()
    if not packed:
        return html.Div()

    ades_data = fetch_neofixer_ades(packed, STATION_TO_PROJECT)
    if not ades_data:
        # Non-NEO or fetch failed — collapsed section
        return html.Details(
            open=False,
            style={"marginBottom": "12px",
                   "border": "1px solid var(--hr-color, #ccc)",
                   "borderRadius": "6px"},
            children=[
                html.Summary(
                    f"Observation history — {designation}",
                    style={"padding": "10px 14px", "cursor": "pointer",
                           "fontFamily": "sans-serif", "fontWeight": "600",
                           "fontSize": "14px",
                           "backgroundColor": "var(--paper-bg, white)",
                           "borderRadius": "6px"},
                ),
                html.Div("Not available (NEOs only, via NEOfixer).",
                         style={"padding": "10px", "fontFamily": "sans-serif",
                                "fontSize": "12px",
                                "color": "var(--subtext-color, #888)"}),
            ],
        )

    chart_h = max(int(plot_height) // 2, 220) if plot_height else 250

    return _build_obs_timeline(
        ades_data, designation, chart_height=chart_h,
    )


# ---------------------------------------------------------------------------
# Observability chart callback
# ---------------------------------------------------------------------------

def _obs_details_wrapper(site, designation, content, open_default=True):
    """Wrap observability content in a Details/Summary accordion."""
    return html.Details(
        open=open_default,
        style={"marginBottom": "12px",
               "border": "1px solid var(--hr-color, #ccc)",
               "borderRadius": "6px"},
        children=[
            html.Summary(
                f"Current observability \u2014 {site} ({designation})",
                style={"padding": "10px 14px", "cursor": "pointer",
                       "fontFamily": "sans-serif", "fontWeight": "600",
                       "fontSize": "14px",
                       "backgroundColor": "var(--paper-bg, white)",
                       "borderRadius": "6px"},
            ),
            content,
        ],
    )


@app.callback(
    Output("mpec-obs-chart", "children"),
    Input("mpec-selected-path", "data"),
    Input("obs-site-selected", "data"),
    Input("plot-height", "value"),
)
def update_obs_chart(path, site, plot_height):
    if not path:
        return html.Div()

    site = site or _OBS_SITES_DEFAULT
    chart_h = max(int(plot_height) // 2, 250) if plot_height else 350

    detail = fetch_mpec_detail(path, cache_dir=_MPEC_CACHE_DIR)
    if not detail:
        return html.Div()

    # Current observability applies only to heliocentric minor bodies —
    # satellites have planetocentric orbits, NEOfixer has no ephemeris
    # for them, and the collapsed empty panel is just visual noise.
    mpec_type = detail.get("type", "discovery")
    if mpec_type not in ("discovery", "recovery"):
        return html.Div()

    designation = detail.get("designation", "")
    packed = ""
    if designation:
        try:
            packed = pack_designation(designation).strip()
        except Exception:
            packed = ""
    if not packed:
        return html.Div()

    try:
        chart_content = _build_observability_section(
            packed, designation, site=site, chart_height=chart_h)
    except Exception as e:
        print(f"Observability chart error: {e}")
        chart_content = None

    if chart_content:
        return _obs_details_wrapper(site, designation, chart_content)

    # No data — collapsed; still show site buttons so user can try a different site
    return _obs_details_wrapper(site, designation, html.Div(children=[
        _obs_site_buttons(site),
        html.Div("No ephemeris available from NEOfixer for this object or site.",
                 style={"fontFamily": "sans-serif", "fontSize": "12px",
                        "color": "var(--subtext-color, #888)",
                        "padding": "10px"}),
    ]), open_default=False)


# ---------------------------------------------------------------------------
# Enrichment callback — fetches SBDB, Sentry, NEOfixer, NEOCC
# ---------------------------------------------------------------------------

def _build_risk_line(sentry, neocc_risk, designation=""):
    """Build compact Sentry/NEOCC risk status for MPEC detail header."""
    import urllib.parse
    parts = []
    _ss = {"fontFamily": "sans-serif", "fontSize": "13px"}
    _dim = {"color": "var(--subtext-color, #888)"}
    _link = {"color": "inherit", "textDecoration": "underline",
             "textUnderlineOffset": "2px"}

    encoded = urllib.parse.quote(designation) if designation else ""

    # Sentry status
    if sentry is not None:
        if sentry.get("on_list"):
            ip_raw = sentry.get("ip", "?")
            try:
                ip_val = float(ip_raw)
                ip = f"{ip_val:.2e}" if ip_val < 0.01 else f"{ip_val:.4f}"
            except (ValueError, TypeError):
                ip = str(ip_raw)
            ts_max = sentry.get("ts_max", "0")
            ps_cum = sentry.get("ps_cum", "")
            risk_color = "#c62828" if str(ts_max) != "0" else "#f57f17"
            sentry_url = (f"https://cneos.jpl.nasa.gov/sentry/details.html"
                          f"#?des={encoded}")
            parts.append(html.Span(children=[
                html.Span("Sentry: ", style={**_ss, "fontWeight": "600",
                           "color": risk_color}),
                html.A(f"Torino {ts_max}, IP={ip}, Palermo={ps_cum}",
                       href=sentry_url, target="_blank",
                       className="color-explicit",
                       style={**_ss, **_link,
                              "--explicit-color": risk_color,
                              "fontWeight": "600"}),
            ]))
        # If not on list, say nothing (normal case)
    else:
        parts.append(html.Span(
            "Sentry: checking\u2026",
            className="color-explicit",
            style={**_ss, "--explicit-color": "var(--subtext-color, #888)"}))

    # NEOCC status
    if neocc_risk:
        lines = [l for l in neocc_risk.strip().split("\n") if l.strip()]
        if lines:
            desig_nospace = designation.replace(" ", "")
            neocc_url = (f"https://neo.ssa.esa.int/"
                         f"search-for-asteroids?tab=closeapp&des={desig_nospace}")
            parts.append(html.Span(children=[
                html.Span("NEOCC: ", style={**_ss, "fontWeight": "600",
                           "color": "#f57f17"}),
                html.A(f"listed ({len(lines)} VI)",
                       href=neocc_url, target="_blank",
                       className="color-explicit",
                       style={**_ss, **_link,
                              "--explicit-color": "#f57f17",
                              "fontWeight": "600"}),
            ]))
    # If not listed, say nothing (normal case)

    if not parts:
        return html.Div()

    interleaved = []
    for i, sp in enumerate(parts):
        if i > 0:
            interleaved.append(html.Span(
                " \u00b7 ", style={**_ss, **_dim}))
        interleaved.append(sp)

    return html.Div(
        children=interleaved,
        style={"marginTop": "2px", "marginBottom": "2px"},
    )



@app.callback(
    Output("mpec-risk-line", "children", allow_duplicate=True),
    Output("mpec-enrich-poll", "disabled", allow_duplicate=True),
    Output("mpec-enrich-data", "data", allow_duplicate=True),
    Input("mpec-enrich-poll", "n_intervals"),
    Input("mpec-selected-path", "data"),
    State("mpec-enrich-data", "data"),
    prevent_initial_call="initial_duplicate",
)
def enrich_mpec_detail(n_intervals, path, prev_data):
    """Poll external APIs for per-object risk info."""
    if not path:
        return html.Div(), True, None

    # Get the detail so we have the designation
    detail = fetch_mpec_detail(path, cache_dir=_MPEC_CACHE_DIR)
    if not detail:
        return html.Div(), True, None

    # Skip enrichment for DOUs/editorials — no object to query
    if detail.get("type") not in ("discovery", "recovery"):
        return html.Div(), True, None

    designation = detail.get("designation", "")
    packed = ""
    if designation:
        try:
            packed = pack_designation(designation).strip()
        except Exception:
            packed = ""

    # Look up permid for this object — NEOfixer's /orbit/ endpoint
    # rejects packed-provisional designations for objects that have been
    # numbered. We need the permid to reach those records.
    permid = None
    if packed:
        try:
            with connect() as conn:
                with conn.cursor() as cur:
                    cur.execute(
                        "SELECT permid FROM public.numbered_identifications "
                        "WHERE packed_primary_provisional_designation = %s",
                        (packed,),
                    )
                    row = cur.fetchone()
                    if row:
                        permid = row[0]
        except Exception:
            permid = None

    # Fetch from APIs (cached with 5-min TTL)
    sbdb = fetch_sbdb(designation) if designation else None
    sentry = fetch_sentry(designation) if designation else None
    neofixer = fetch_neofixer_orbit(packed, permid=permid) if packed else None
    neocc_risk = fetch_neocc_risk(designation) if designation else None

    # Track which sources responded (to decide whether to keep polling)
    sources_pending = 0
    if designation and sbdb is None:
        sources_pending += 1
    if packed and neofixer is None:
        sources_pending += 1
    if designation and sentry is None:
        sources_pending += 1

    # Build Sentry/NEOCC risk line for MPEC header
    risk_line = _build_risk_line(sentry, neocc_risk, designation)

    # Stop polling if all sources responded or max intervals reached
    stop_poll = (sources_pending == 0) or (n_intervals >= 10)

    enrichment_state = {
        "sbdb_ok": sbdb is not None,
        "sentry_ok": sentry is not None,
        "neofixer_ok": neofixer is not None,
        "neocc_ok": neocc_risk is not None,
    }

    return risk_line, stop_poll, enrichment_state


# ---------------------------------------------------------------------------
# Boxscore tab callbacks
# ---------------------------------------------------------------------------

@app.callback(
    Output("boxscore-cards", "children"),
    Output("boxscore-table-container", "children"),
    Output("box-h-dist", "figure"),
    Output("box-a-hist", "figure"),
    Input("box-grouping", "value"),
    Input("box-filters", "value"),
    Input("box-h-range", "value"),
    Input("theme-toggle", "value"),
    Input("tabs", "value"),
)
def update_boxscore(grouping, filters, h_range, theme_name, active_tab):
    if active_tab != "tab-boxscore":
        raise PreventUpdate

    from lib.orbit_classes import (
        EXTENDED_ORBIT_TYPES, ORBIT_TYPES,
        COARSE_GROUPS, COARSE_ORDER, COARSE_COLORS,
        extended_category_order, extended_color_map,
        category_order, color_map,
    )

    bdf = load_boxscore_data()
    if bdf is None or len(bdf) == 0:
        raise PreventUpdate

    t = theme(theme_name)
    filt = bdf.copy()

    # Apply filters
    if "neo" in filters:
        filt = filt[filt["neo"]]
    if "pha" in filters:
        filt = filt[filt["pha"]]
    if "retro" in filters:
        filt = filt[filt["retrograde"]]

    # H magnitude range
    h_lo, h_hi = h_range
    if h_lo > 5 or h_hi < 32:
        h_mask = filt["h"].between(h_lo, h_hi) | filt["h"].isna()
        filt = filt[h_mask]

    # Determine grouping column, labels, colors
    if grouping == "fine":
        grp_col = "ext_name"
        cat_order = extended_category_order()
        clr_map = extended_color_map()
    elif grouping == "standard":
        # Map back to MPC 17-type names
        from lib.orbit_classes import EXTENDED_TO_PARENT, long_name as _ln
        def _std_name(row):
            ec = row["ext_class"]
            parent = EXTENDED_TO_PARENT.get(
                int(ec) if pd.notna(ec) else None, ec)
            if pd.isna(parent):
                return "Unclassified"
            return _ln(int(parent) if pd.notna(parent) else None)
        filt = filt.copy()
        filt["_grp"] = filt.apply(_std_name, axis=1)
        grp_col = "_grp"
        cat_order = category_order()
        clr_map = color_map()
    else:  # coarse
        grp_col = "coarse_class"
        cat_order = COARSE_ORDER
        clr_map = COARSE_COLORS

    # === Summary cards ===
    card_style = {
        "padding": "12px 18px",
        "borderRadius": "6px",
        "backgroundColor": t["paper"],
        "border": f"1px solid {t['hr_color']}",
        "textAlign": "center",
        "minWidth": "120px",
    }
    card_data = [
        ("Total Objects", f"{len(filt):,}"),
        ("NEOs", f"{filt['neo'].sum():,}"),
        ("PHAs", f"{filt['pha'].sum():,}"),
        ("Retrograde", f"{filt['retrograde'].sum():,}"),
    ]
    cards = []
    for label, value in card_data:
        cards.append(html.Div(style=card_style, children=[
            html.Div(value,
                      style={"fontSize": "22px", "fontWeight": "700",
                             "lineHeight": "1.2"}),
            html.Div(label,
                      style={"fontSize": "12px", "color": t["subtext"],
                             "marginTop": "2px"}),
        ]))

    # === Cross-tabulation table ===
    counts = filt.groupby(grp_col).agg(
        objects=("provid", "size"),
        median_h=("h", "median"),
        mean_e=("e", "mean"),
        mean_i=("i", "mean"),
        pct_numbered=("permid", lambda x: 100.0 * x.notna().sum() / max(len(x), 1)),
    ).reindex([c for c in cat_order if c in filt[grp_col].values])
    counts = counts.dropna(subset=["objects"])
    counts = counts[counts["objects"] > 0]

    # Build a Plotly Table figure
    header_vals = ["Class", "Objects", "Median H", "Mean e",
                   "Mean i (deg)", "% Numbered"]
    cell_vals = [
        counts.index.tolist(),
        [f"{v:,}" for v in counts["objects"]],
        [f"{v:.1f}" if pd.notna(v) else "—" for v in counts["median_h"]],
        [f"{v:.3f}" if pd.notna(v) else "—" for v in counts["mean_e"]],
        [f"{v:.1f}" if pd.notna(v) else "—" for v in counts["mean_i"]],
        [f"{v:.1f}%" for v in counts["pct_numbered"]],
    ]

    # Color the class column cells — convert hex to rgba with low alpha
    def _hex_to_rgba(h, alpha=0.15):
        h = h.lstrip("#")
        r, g, b = int(h[0:2], 16), int(h[2:4], 16), int(h[4:6], 16)
        return f"rgba({r},{g},{b},{alpha})"

    class_colors = [_hex_to_rgba(clr_map.get(c, "#888888"))
                    for c in counts.index]

    tbl_fig = go.Figure(data=[go.Table(
        header=dict(
            values=[f"<b>{h}</b>" for h in header_vals],
            fill_color=t["table_header"],
            font=dict(color=t["table_font"], size=12,
                      family="sans-serif"),
            align=["left"] + ["right"] * 5,
            height=28,
        ),
        cells=dict(
            values=cell_vals,
            fill_color=[
                class_colors,
                t["table_cell"], t["table_cell"],
                t["table_cell"], t["table_cell"], t["table_cell"],
            ],
            font=dict(color=t["table_font"], size=11,
                      family="sans-serif"),
            align=["left"] + ["right"] * 5,
            height=24,
        ),
    )])
    n_rows = len(counts)
    tbl_height = max(200, 28 + n_rows * 24 + 30)
    tbl_fig.update_layout(
        template=t["template"],
        paper_bgcolor=t["paper"],
        margin=dict(l=10, r=10, t=30, b=10),
        height=tbl_height,
        title=dict(
            text=f"Object Census — {len(filt):,} objects",
            font=dict(size=14, family="sans-serif"),
        ),
    )
    tbl_container = dcc.Graph(figure=tbl_fig, config=GRAPH_CONFIG,
                              style={"height": f"{tbl_height}px"})

    # === H magnitude distribution ===
    h_valid = filt.dropna(subset=["h"])
    h_fig = go.Figure()

    if grouping == "coarse":
        plot_order = COARSE_ORDER
        color_key = "coarse_class"
    elif grouping == "standard":
        plot_order = cat_order
        color_key = "_grp"
    else:
        plot_order = cat_order
        color_key = "ext_name"

    for cls_name in plot_order:
        sub = h_valid[h_valid[color_key] == cls_name]
        if len(sub) == 0:
            continue
        h_fig.add_trace(go.Histogram(
            x=sub["h"], xbins=dict(start=5, end=32, size=0.5),
            name=cls_name,
            marker_color=clr_map.get(cls_name, "#888"),
            opacity=0.85,
        ))
    h_fig.update_layout(
        template=t["template"],
        paper_bgcolor=t["paper"],
        plot_bgcolor=t["plot"],
        barmode="stack",
        xaxis_title="H magnitude",
        yaxis_title="Objects",
        yaxis_type="log",
        title=dict(text="Absolute Magnitude Distribution",
                   font=dict(size=14, family="sans-serif")),
        legend=dict(font=dict(size=10)),
        margin=dict(l=60, r=20, t=40, b=50),
        height=400,
    )

    # === Semi-major axis distribution ===
    a_valid = filt.dropna(subset=["a"])
    a_valid = a_valid[a_valid["a"].between(0, 50)]
    a_fig = go.Figure()
    for cls_name in plot_order:
        sub = a_valid[a_valid[color_key] == cls_name]
        if len(sub) == 0:
            continue
        a_fig.add_trace(go.Histogram(
            x=sub["a"], xbins=dict(start=0, end=50, size=0.1),
            name=cls_name,
            marker_color=clr_map.get(cls_name, "#888"),
            opacity=0.85,
        ))
    a_fig.update_layout(
        template=t["template"],
        paper_bgcolor=t["paper"],
        plot_bgcolor=t["plot"],
        barmode="stack",
        xaxis_title="Semi-major axis (AU)",
        yaxis_title="Objects",
        yaxis_type="log",
        title=dict(text="Semi-major Axis Distribution",
                   font=dict(size=14, family="sans-serif")),
        legend=dict(font=dict(size=10)),
        margin=dict(l=60, r=20, t=40, b=50),
        height=400,
    )

    return cards, tbl_container, h_fig, a_fig


@app.callback(
    Output("download-boxscore", "data"),
    Input("btn-download-boxscore", "n_clicks"),
    State("box-grouping", "value"),
    State("box-filters", "value"),
    State("box-h-range", "value"),
    prevent_initial_call=True,
)
def download_boxscore(n_clicks, grouping, filters, h_range):
    if not n_clicks:
        raise PreventUpdate

    bdf = load_boxscore_data()
    filt = bdf.copy()
    if "neo" in filters:
        filt = filt[filt["neo"]]
    if "pha" in filters:
        filt = filt[filt["pha"]]
    if "retro" in filters:
        filt = filt[filt["retrograde"]]
    h_lo, h_hi = h_range
    if h_lo > 5 or h_hi < 32:
        filt = filt[filt["h"].between(h_lo, h_hi) | filt["h"].isna()]

    export_cols = ["provid", "packed_provid", "permid", "ext_name",
                   "coarse_class", "q", "e", "i", "a", "h",
                   "earth_moid", "neo", "pha", "retrograde"]
    avail = [c for c in export_cols if c in filt.columns]
    return send_data_frame(filt[avail].to_csv, "boxscore_objects.csv",
                           index=False)


# ---------------------------------------------------------------------------
# Observation history (dev-only tab) — Phase 1: catalog table
# ---------------------------------------------------------------------------

@app.callback(
    Output("obshist-table", "data"),
    Output("obshist-status", "children"),
    Input("obshist-classes", "value"),
    Input("obshist-filters", "value"),
    Input("obshist-h-range", "value"),
    Input("obshist-arc-range", "value"),
    Input("obshist-nopp-range", "value"),
    Input("obshist-nobs-range", "value"),
    Input("tabs", "value"),
    # pending_target is an Input — not just a State — so that a
    # newly-resolved designation forces a refilter even when the
    # resolver's class/slider values happen to equal the current
    # filter state.  (Typing "Haumea" while already on TNO with
    # default filters used to leave the resolved row unselected
    # because none of the other inputs changed value.)
    Input("obshist-pending-target", "data"),
    Input("obshist-collapse", "value"),
    # plot-state stays State: filter-driven refilters honour the
    # pin, but the plot callback rewriting plot-state mustn't
    # itself refire this callback.
    State("obshist-plot-state", "data"),
)
def update_obshist(classes, filters, h_range, arc_range, nopp_range,
                   nobs_range, active_tab, pending_target, collapse,
                   plot_state):
    if active_tab != "tab-obshist":
        raise PreventUpdate

    # When select_obshist_pending finishes locating a resolved row it
    # clears pending_target back to None.  That clear shows up here
    # as a pending_target Input change with value=None — but the
    # filter inputs haven't actually changed, and a second refilter
    # would race against the in-flight plot callback (plot-state
    # still points at the previously-displayed object, so the
    # plot-state-fallback pin would yank the table away from the
    # newly-resolved row before the plot has loaded it).  Skip.
    triggered = ctx.triggered_id
    if triggered == "obshist-pending-target" and not pending_target:
        raise PreventUpdate

    bdf = load_boxscore_data()
    if bdf is None or len(bdf) == 0:
        return [], "No catalog data loaded."

    # Collapse-to-selected: bypass the filter pipeline entirely and
    # emit a single-row table containing only the displayed object.
    # The user gets the table header + one row, sitting near the
    # finding chart.  Falls back to the normal filter view when no
    # object is pinned (e.g. before initial load).
    collapse_on = bool(collapse) and "collapse" in collapse
    sel_permid = sel_provid = ""
    if collapse_on:
        if pending_target:
            sel_permid = (pending_target.get("permid") or "").strip()
            sel_provid = (pending_target.get("provid") or "").strip()
        if not sel_permid and not sel_provid:
            if plot_state and plot_state.get("key"):
                k = plot_state["key"]
                if isinstance(k, (list, tuple)) and len(k) >= 2:
                    sel_permid = str(k[0] or "").strip()
                    sel_provid = str(k[1] or "").strip()
        if sel_permid or sel_provid:
            mask = pd.Series(False, index=bdf.index)
            if sel_permid:
                mask |= bdf["permid"].astype(str).str.strip() == sel_permid
            if sel_provid:
                mask |= bdf["provid"].astype(str).str.strip() == sel_provid
            sel = bdf[mask].head(1).copy()
            if len(sel):
                bound = sel["e"].lt(1.0).fillna(False)
                sel.loc[bound, "Q"] = (
                    sel.loc[bound, "a"] * (1.0 + sel.loc[bound, "e"]))
                cols = [c["id"] for c in _OBS_HISTORY_TABLE_COLUMNS]
                cols_present = [c for c in cols if c in sel.columns]
                disp = sel[cols_present].copy()
                for c in cols:
                    if c not in disp.columns:
                        disp[c] = ""
                fmt_map = {"h": "%.2f", "q": "%.4f", "Q": "%.4f",
                           "e": "%.4f", "i": "%.3f", "a": "%.4f"}
                for col, fmt in fmt_map.items():
                    if col in disp.columns:
                        disp[col] = disp[col].apply(
                            lambda v, f=fmt:
                                f % v if pd.notna(v) else "")
                for col in ("arc_days_obs", "nobs_obs",
                            "u_param", "nopp"):
                    if col in disp.columns:
                        disp[col] = disp[col].apply(
                            lambda v: int(v) if pd.notna(v) else "")
                for col in ("first_obs", "last_obs"):
                    if col in disp.columns:
                        disp[col] = disp[col].apply(
                            lambda v: str(v) if pd.notna(v) else "")
                for col in ("permid", "iau_name", "ext_name",
                            "disc_by"):
                    if col in disp.columns:
                        disp[col] = disp[col].fillna("").astype(object)
                return (disp.to_dict("records"),
                        "Collapsed view — showing only the displayed "
                        "object.")

    # Locate the pinned row (whatever the user is currently looking
    # at) in the *unfiltered* catalog.  Used after truncation to
    # guarantee the displayed object stays in the table regardless
    # of class/H/etc. filters or the 5000-row cap.  Order of
    # precedence:
    #   1. pending_target — just-typed designation, plot hasn't
    #      yet caught up,
    #   2. plot-state.key — currently-displayed object.
    pin_permid = pin_provid = ""
    if pending_target:
        pin_permid = (pending_target.get("permid") or "").strip()
        pin_provid = (pending_target.get("provid") or "").strip()
    if not pin_permid and not pin_provid:
        if plot_state and plot_state.get("key"):
            key = plot_state["key"]
            if isinstance(key, (list, tuple)) and len(key) >= 2:
                pin_permid = str(key[0] or "").strip()
                pin_provid = str(key[1] or "").strip()
    pin_mask = None
    if pin_permid or pin_provid:
        permid_str = bdf["permid"].astype(str).str.strip()
        provid_str = bdf["provid"].astype(str).str.strip()
        candidate = pd.Series(False, index=bdf.index)
        if pin_permid:
            candidate |= permid_str == pin_permid
        if pin_provid:
            candidate |= provid_str == pin_provid
        if candidate.any():
            pin_mask = candidate

    filt = bdf
    if classes:
        filt = filt[filt["ext_name"].isin(classes)]
    if "pha" in (filters or []):
        filt = filt[filt["pha"]]
    if "retro" in (filters or []):
        filt = filt[filt["retrograde"]]
    h_lo, h_hi = h_range
    if h_lo > 0 or h_hi < 32:
        filt = filt[filt["h"].between(h_lo, h_hi) | filt["h"].isna()]
    arc_lo, arc_hi = arc_range
    if arc_lo > 0 or arc_hi < 50000:
        # "100y+" upper-end: unbounded above when the user keeps the
        # slider at max.  Prefer the matview's arc_days_obs (always
        # present); fall back to MPC's arc_length_total only if the
        # matview column didn't land in this build.
        arc_col = ("arc_days_obs" if "arc_days_obs" in filt.columns
                   else "arc_length_total")
        if arc_hi >= 50000:
            mask = filt[arc_col].ge(arc_lo) | filt[arc_col].isna()
        else:
            mask = (filt[arc_col].between(arc_lo, arc_hi)
                    | filt[arc_col].isna())
        filt = filt[mask]
    nopp_lo, nopp_hi = nopp_range
    if nopp_lo > 0 or nopp_hi < 30:
        # Treat the upper-end mark as "30 or more".  NaN nopp passes the
        # filter so newly-fitted objects without a recorded count aren't
        # silently hidden.
        if nopp_hi >= 30:
            mask = filt["nopp"].ge(nopp_lo) | filt["nopp"].isna()
        else:
            mask = filt["nopp"].between(nopp_lo, nopp_hi) | filt["nopp"].isna()
        filt = filt[mask]
    nobs_lo, nobs_hi = nobs_range
    if nobs_lo > 0 or nobs_hi < 500:
        # "500+" upper-end: unbounded above when the user keeps the
        # slider at max.  Prefer the obs_summary_all-derived count
        # (`nobs_obs`) over MPC's patchy `nobs_total` — the matview
        # value is always present.
        nobs_col = "nobs_obs" if "nobs_obs" in filt.columns else "nobs_total"
        if nobs_hi >= 500:
            mask = filt[nobs_col].ge(nobs_lo) | filt[nobs_col].isna()
        else:
            mask = (filt[nobs_col].between(nobs_lo, nobs_hi)
                    | filt[nobs_col].isna())
        filt = filt[mask]

    n_match = len(filt)
    truncated = n_match > _OBS_HISTORY_ROW_CAP
    if truncated:
        # Sort by H ascending (biggest objects first) when truncating,
        # so the cap-limited view picks the most useful tail of the
        # selected class rather than a random alphabetic slice.
        filt = filt.sort_values("h", na_position="last").head(
            _OBS_HISTORY_ROW_CAP)

    # Pin the currently-displayed row into the visible set so the
    # table↔plot pairing survives the 5000-row H-sort cap *and*
    # arbitrary user filter changes.  Inner Main Belt + Lewseaman
    # (399979, H 17.0, ranks 77,744th in IMB) is the canonical
    # case — without this any later filter change would drop the
    # row that the plot above is actually about.
    pinned_extra = False
    if pin_mask is not None:
        pin_rows = bdf.loc[pin_mask]
        already = pin_rows.index.isin(filt.index).any()
        if not already and len(pin_rows):
            filt = pd.concat([pin_rows, filt])
            pinned_extra = True

    # Compute Q (aphelion) for bound orbits.  For e≥1 (hyperbolic /
    # parabolic) Q is undefined — leave NaN so the row renders blank.
    filt = filt.copy()
    bound = filt["e"].lt(1.0).fillna(False)
    filt.loc[bound, "Q"] = (
        filt.loc[bound, "a"] * (1.0 + filt.loc[bound, "e"]))

    cols = [c["id"] for c in _OBS_HISTORY_TABLE_COLUMNS]
    # Tolerate missing matview columns when the obs_summary_all join
    # didn't run (e.g. matview not yet built locally).
    cols_present = [c for c in cols if c in filt.columns]
    display = filt[cols_present].copy()
    for c in cols:
        if c not in display.columns:
            display[c] = ""

    # Numeric formatting for legibility.  Pandas writes NaN as NaN when
    # serialised to dict, which the DataTable renders as the string
    # "NaN" — so we coerce missing values to "" up front.
    fmt_map = {"h": "%.2f", "q": "%.4f", "Q": "%.4f", "e": "%.4f",
               "i": "%.3f", "a": "%.4f"}
    for col, fmt in fmt_map.items():
        display[col] = display[col].apply(
            lambda v, f=fmt: f % v if pd.notna(v) else "")
    for col in ("arc_days_obs", "nobs_obs", "u_param", "nopp"):
        if col in display.columns:
            display[col] = display[col].apply(
                lambda v: int(v) if pd.notna(v) else "")
    for col in ("first_obs", "last_obs"):
        if col in display.columns:
            display[col] = display[col].apply(
                lambda v: str(v) if pd.notna(v) else "")
    for col in ("permid", "iau_name", "ext_name", "disc_by"):
        if col in display.columns:
            display[col] = display[col].fillna("").astype(object)

    if truncated:
        status = (f"{n_match:,} objects match; showing the brightest "
                  f"{_OBS_HISTORY_ROW_CAP:,} (sorted by H).  Narrow the "
                  "class or H filter to see the rest.")
        if pinned_extra:
            status += "  Displayed object pinned to top."
    else:
        status = f"{n_match:,} objects match."
        if pinned_extra:
            status += "  Displayed object pinned to top."

    return display.to_dict("records"), status


# In-process memo of the per-object obs_sbn fetch.  fetch_obs is
# ~1 s on Gizmo for an average asteroid (and >10 s for Pluto's
# 11K rows), so without this every range-slider rebuild would
# stutter.  Keyed on (permid, provid); unbounded but each entry
# is tens of MB at most and the dashboard tab is short-lived
# session state.
_OBSHIST_OBS_CACHE: dict = {}


def _fetch_obshist_obs(*, permid=None, provid=None):
    # fetch_obs requires *exactly one* of permid/provid — passing
    # both raises ValueError.  Numbered objects (like Haumea) have
    # both, so prefer permid and ignore provid in that case.  Cache
    # keyed on the chosen identifier so a later by-provid call for
    # the same numbered object doesn't double-cache.
    from lib.observation_history import fetch_obs as _fetch
    if permid:
        key = ("permid", permid)
        if key not in _OBSHIST_OBS_CACHE:
            _OBSHIST_OBS_CACHE[key] = _fetch(permid=permid)
        return _OBSHIST_OBS_CACHE[key]
    if provid:
        key = ("provid", provid)
        if key not in _OBSHIST_OBS_CACHE:
            _OBSHIST_OBS_CACHE[key] = _fetch(provid=provid)
        return _OBSHIST_OBS_CACHE[key]
    raise ValueError("supply permid or provid")


_OBSHIST_DEFAULT_PERMID = "99942"   # Apophis — first thing rendered when
                                    # the user has not yet clicked a row.
                                    # Picked because it's the canonical
                                    # planetary-defense NEO and exercises
                                    # the finding-chart predictions cleanly.
_OBSHIST_DEFAULT_NAME = "Apophis"


@app.callback(
    Output("obshist-plot", "figure"),
    Output("obshist-plot-status", "children"),
    Output("obshist-plot-state", "data"),
    Output("obshist-details", "children"),
    Output("obshist-vslider-container", "style"),
    Output("obshist-vslider", "value"),
    # `derived_virtual_selected_rows` is the right index into
    # `derived_virtual_data` because both refer to the *visible*
    # (sorted + filtered + paginated) view.  `derived_virtual_data`
    # itself is State, not Input — we don't want a filter change to
    # refetch the plot.  If a filter happens to drop the currently
    # selected row out of view, the callback fires with an empty
    # selection; the stored `key` lets us keep the previous plot
    # instead of falling back to the Pluto default.
    Input("obshist-table", "derived_virtual_selected_rows"),
    Input("theme-toggle", "value"),
    Input("tabs", "value"),
    State("obshist-table", "derived_virtual_data"),
    State("obshist-plot-state", "data"),
)
def update_obshist_plot(selected_rows, theme_name, active_tab,
                        derived_data, plot_state):
    if active_tab != "tab-obshist":
        raise PreventUpdate

    from lib.observation_history import fetch_obs, build_history_figure

    triggered = ctx.triggered_id
    state = plot_state or {"key": None}

    permid = provid = name = None
    if selected_rows and derived_data:
        idx = selected_rows[0]
        if 0 <= idx < len(derived_data):
            row = derived_data[idx]
            permid = (row.get("permid") or "").strip() or None
            provid = (row.get("provid") or "").strip() or None
            name = row.get("iau_name") or None

    if permid or provid:
        # Active selection — fetch this object.
        new_key = [permid, provid, name]
        # Programmatic re-selection of the already-displayed object
        # (typical after a filter change resnaps selected_rows to
        # the pinned row's new index).  Plot is already correct.
        if (state.get("key") == new_key
                and triggered == "obshist-table"):
            return (no_update, no_update, no_update, no_update,
                    no_update, no_update)
    elif state["key"] and triggered in ("theme-toggle", "tabs"):
        # Theme or tab change with prior state — re-render the same
        # object in the new context.
        permid, provid, name = state["key"]
        new_key = state["key"]
    elif state["key"] is None:
        # First ever activation of the tab → default object.
        permid = _OBSHIST_DEFAULT_PERMID
        name = _OBSHIST_DEFAULT_NAME
        new_key = [permid, None, name]
    else:
        # Filter cleared the selection (not a theme/tab event) — keep
        # the previous plot rather than snapping back to Pluto.
        return (no_update, no_update, no_update, no_update,
                no_update, no_update)

    label_bits = []
    if name:
        label_bits.append(name)
    if provid:
        label_bits.append(provid)
    if permid:
        label_bits.append(f"permid {permid}")
    label = " — ".join(label_bits) if label_bits else "?"

    # Look up orbital details from boxscore so the panel above the
    # plot stays in sync even when the selection was triggered from
    # outside the table (e.g., Random object, default Pluto).
    details = _obshist_details_for(permid=permid, provid=provid)

    # Style dict for the V-slider container — hidden when the loaded
    # object has no V data (slider wouldn't have a target).
    vslider_visible = {"flex": "1", "minWidth": "260px",
                       "marginLeft": "16px",
                       "display": "flex",
                       "alignItems": "center", "gap": "10px"}
    vslider_hidden = {**vslider_visible, "display": "none"}
    vslider_reset = [5, 28]

    try:
        df = _fetch_obshist_obs(permid=permid, provid=provid)
    except Exception as e:
        return (go.Figure(), f"Query failed for {label}: {e}",
                no_update, details, vslider_hidden, vslider_reset)

    if df.empty:
        return (go.Figure(), f"No obs_sbn rows for {label}.",
                no_update, details, vslider_hidden, vslider_reset)

    theme_dict = theme(theme_name)
    fig = build_history_figure(
        df, name=label, height=900, theme=theme_dict,
        with_controls=False)
    status = (f"Plotted {len(df):,} obs for {label} "
              f"({df['stn'].nunique()} stations, "
              f"{df['obstime'].min():%Y} – {df['obstime'].max():%Y}).")
    has_v = bool(df["v_mag"].notna().any())
    return (fig, status, {"key": new_key}, details,
            vslider_visible if has_v else vslider_hidden,
            vslider_reset)


# When the user drags the rangeslider, re-rank the site panel's
# top-10 against observations *in the visible window*.  The
# in-process memo on `_fetch_obshist_obs` keeps the per-object DB
# fetch one-shot, so the rebuild is ~50 ms.  Reset is handled by
# a separate callback below (it fires on the Reset button's
# n_clicks, not on relayoutData — going through Plotly.react's
# autorange path proved unreliable for reverting an explicit range).
@app.callback(
    Output("obshist-plot", "figure", allow_duplicate=True),
    Output("obshist-plot-status", "children", allow_duplicate=True),
    Input("obshist-plot", "relayoutData"),
    State("obshist-plot-state", "data"),
    State("theme-toggle", "value"),
    State("tabs", "value"),
    prevent_initial_call=True,
)
def reorder_obshist_sites_on_range(relayout_data, plot_state,
                                   theme_name, active_tab):
    if (active_tab != "tab-obshist" or not relayout_data
            or not plot_state or not plot_state.get("key")):
        raise PreventUpdate

    # Only react to xaxis range edits (slider drag / box-zoom).
    # Ignore autorange events — those come from Reset Axes, which
    # is handled by `reset_obshist_plot` below.  Also ignore
    # y-axis, shading, legend, and other relayout chatter.
    xrange = None
    for key, val in relayout_data.items():
        if not key.startswith("xaxis"):
            continue
        if key.endswith(".range") and isinstance(val, list) and len(val) == 2:
            xrange = val
            break
        if key.endswith(".range[0]"):
            base = key[: -len(".range[0]")]
            x1_key = base + ".range[1]"
            if x1_key in relayout_data:
                xrange = [val, relayout_data[x1_key]]
                break
    if xrange is None:
        raise PreventUpdate

    permid, provid, name = plot_state["key"]
    try:
        df = _fetch_obshist_obs(permid=permid, provid=provid)
    except Exception:
        raise PreventUpdate
    if df is None or df.empty:
        raise PreventUpdate

    start = pd.to_datetime(xrange[0])
    end = pd.to_datetime(xrange[1])
    df_win = df[(df["obstime"] >= start) & (df["obstime"] <= end)]
    if df_win.empty:
        raise PreventUpdate

    label_bits = []
    if name:
        label_bits.append(name)
    if provid:
        label_bits.append(provid)
    if permid:
        label_bits.append(f"permid {permid}")
    label = " — ".join(label_bits) if label_bits else "?"

    from lib.observation_history import build_history_figure
    theme_dict = theme(theme_name)
    fig = build_history_figure(
        df_win, name=label, height=900, theme=theme_dict,
        with_controls=False)
    # Keep uirevision stable so the user's slider window survives
    # the figure swap.  Reset's own callback stamps a fresh value
    # to discard that state.
    fig.update_layout(uirevision="windowed")
    if len(df_win) == len(df):
        status = (f"Plotted {len(df_win):,} obs for {label} "
                  f"({df_win['stn'].nunique()} stations, "
                  f"{df_win['obstime'].min():%Y} – "
                  f"{df_win['obstime'].max():%Y}).")
    else:
        status = (f"Windowed: {len(df_win):,} of {len(df):,} obs "
                  f"({df_win['stn'].nunique()} stations in window). "
                  "Reset axes to restore the full timeline.")
    return fig, status


# Reset Axes: dedicated rebuild path.  Going through Plotly.react's
# autorange semantics couldn't reliably discard an explicit range
# from the previous (windowed) figure, so Reset gets its own
# server callback that fires on the button's n_clicks — the same
# path used for initial plot loads.  uirevision is stamped fresh
# to drop any preserved user-interaction state.
@app.callback(
    Output("obshist-plot", "figure", allow_duplicate=True),
    Output("obshist-plot-status", "children", allow_duplicate=True),
    Input("obshist-btn-reset", "n_clicks"),
    State("obshist-plot-state", "data"),
    State("theme-toggle", "value"),
    State("tabs", "value"),
    prevent_initial_call=True,
)
def reset_obshist_plot(n_clicks, plot_state, theme_name, active_tab):
    if (not n_clicks or active_tab != "tab-obshist"
            or not plot_state or not plot_state.get("key")):
        raise PreventUpdate
    permid, provid, name = plot_state["key"]
    try:
        df = _fetch_obshist_obs(permid=permid, provid=provid)
    except Exception:
        raise PreventUpdate
    if df is None or df.empty:
        raise PreventUpdate
    label_bits = []
    if name:
        label_bits.append(name)
    if provid:
        label_bits.append(provid)
    if permid:
        label_bits.append(f"permid {permid}")
    label = " — ".join(label_bits) if label_bits else "?"
    from lib.observation_history import build_history_figure
    theme_dict = theme(theme_name)
    fig = build_history_figure(
        df, name=label, height=900, theme=theme_dict,
        with_controls=False)
    import time as _t
    fig.update_layout(uirevision=f"reset-{_t.time_ns()}")
    status = (f"Plotted {len(df):,} obs for {label} "
              f"({df['stn'].nunique()} stations, "
              f"{df['obstime'].min():%Y} – {df['obstime'].max():%Y}).")
    return fig, status


def _obshist_details_for(*, permid=None, provid=None):
    """Render an inline orbital-parameter panel for one object.

    Looks up the row in boxscore_cache so the panel works regardless
    of whether the object is in the table's current filter (the
    Random-pick and default-Pluto code paths bypass the table).
    """
    bdf = load_boxscore_data()
    row = None
    if permid:
        match = bdf[bdf["permid"] == permid]
        if len(match):
            row = match.iloc[0]
    if row is None and provid:
        match = bdf[bdf["provid"] == provid]
        if len(match):
            row = match.iloc[0]
    if row is None:
        return ""

    def _f(v, fmt):
        return fmt % v if pd.notna(v) else "—"

    a = row.get("a")
    e = row.get("e")
    Q = a * (1 + e) if pd.notna(a) and pd.notna(e) and e < 1 else None
    # Prefer obs_sbn-derived nobs_obs / arc_days_obs (always present)
    # over MPC's nobs_total / arc_length_total which are NULL for
    # ~50% of mpc_orbits rows.
    nobs_val = row.get("nobs_obs")
    if not pd.notna(nobs_val):
        nobs_val = row.get("nobs_total")
    arc_val = row.get("arc_days_obs")
    if not pd.notna(arc_val):
        arc_val = row.get("arc_length_total")
    disc_by = row.get("disc_by")
    if pd.notna(disc_by) and str(disc_by).strip() and str(disc_by) != "nan":
        disc_by_display = str(disc_by).strip()
    else:
        disc_by_display = "—"
    items = [
        ("Class", row.get("ext_name") or "—"),
        ("H",    _f(row.get("h"), "%.2f")),
        ("q",    _f(row.get("q"), "%.4f AU")),
        ("Q",    _f(Q, "%.4f AU")),
        ("e",    _f(row.get("e"), "%.4f")),
        ("i",    _f(row.get("i"), "%.3f°")),
        ("a",    _f(row.get("a"), "%.4f AU")),
        ("U",    _f(row.get("u_param"), "%d")
                 if pd.notna(row.get("u_param")) else "—"),
        ("Nopp", _f(row.get("nopp"), "%d")
                 if pd.notna(row.get("nopp")) else "—"),
        ("n_obs", _f(nobs_val, "%d") if pd.notna(nobs_val) else "—"),
        ("arc",  (_f(arc_val, "%d d") if pd.notna(arc_val) else "—")),
        ("disc by", disc_by_display),
    ]
    chips = []
    for label, value in items:
        chips.extend([
            html.Span(f"{label}: ",
                      style={"color": "var(--subtext, #888)",
                             "marginRight": "2px"}),
            html.Span(str(value),
                      style={"fontWeight": "600",
                             "marginRight": "14px"}),
        ])
    # External-lookup buttons (JPL SBDB, MPC Explorer).  Match the
    # MPEC viewer's styling so they read as the same affordance.
    # Prefer the IAU name → provid → permid as the search key.
    from urllib.parse import quote as _urlquote
    sbdb_key = (row.get("iau_name") or row.get("provid")
                or row.get("permid") or "")
    sbdb_key = str(sbdb_key).strip()
    # MPC Explorer dislikes whitespace less than SBDB does — the
    # `Designated` tab matches on the unpacked form with the space
    # in place (e.g. "2024 YR4").
    mpc_key = (row.get("provid") or row.get("permid")
               or row.get("iau_name") or "")
    mpc_key = str(mpc_key).strip()
    buttons = []
    if sbdb_key:
        buttons.append(html.A(
            "JPL SBDB",
            href=("https://ssd.jpl.nasa.gov/tools/sbdb_lookup.html"
                  f"#/?sstr={_urlquote(sbdb_key, safe='')}"),
            target="_blank", style=_link_btn_style()))
    if mpc_key:
        buttons.append(html.A(
            "MPC Explorer",
            href=("https://data.minorplanetcenter.net/explorer/"
                  f"?tab=Designated&search={_urlquote(mpc_key, safe='')}"),
            target="_blank", style=_link_btn_style()))
    # NEOfixer button — only useful for NEOs (CSS site 500 ephemeris
    # target list).  NEOfixer indexes by packed designation; mpc_orbits
    # exposes the packed primary provisional for every row.
    if bool(row.get("neo")):
        packed = str(row.get("packed_provid") or "").strip()
        if packed and packed != "nan":
            buttons.append(html.A(
                "NEOfixer",
                href=("https://neofixer.arizona.edu/site/500/"
                      f"{_urlquote(packed, safe='')}"),
                target="_blank", style=_link_btn_style()))
    if buttons:
        chips.append(html.Span(
            buttons,
            style={"display": "inline-flex", "gap": "6px",
                   "marginLeft": "8px",
                   "verticalAlign": "middle"}))
    return chips


@app.callback(
    Output("obshist-table", "selected_rows", allow_duplicate=True),
    Output("obshist-table", "page_current", allow_duplicate=True),
    Input("obshist-random-btn", "n_clicks"),
    Input("obshist-random-btn-fc", "n_clicks"),
    State("obshist-table", "data"),
    State("obshist-table", "page_size"),
    prevent_initial_call=True,
)
def random_obshist_row(_n_table, _n_fc, data, page_size):
    """Pick a uniform-random row from the current table data.

    Listens to either Random-object button — the one above the table
    or the duplicate next to the finding-chart projection dropdown.
    Setting `selected_rows` triggers the plot callback through the
    normal `derived_virtual_selected_rows` chain, so the random pick
    flows through the same code path as a user click.
    """
    if not data:
        raise PreventUpdate
    import random
    idx = random.randrange(len(data))
    page = idx // (page_size or 50)
    return [idx], page


# Expand "All NEOs" into the five NEO sub-classes whenever it lands
# in the obshist-classes value.  The dropdown lists this option at
# the top as a convenience for the canonical NEO group — Atira, Aten,
# Apollo, Near Amor, Distant Amor (codes 0, 1, 2, 30, 31 in
# EXTENDED_ORBIT_TYPES).  Replaces (rather than augments) any other
# current selection so picking "All NEOs" gives the clean group.
_NEO_GROUP_LABELS = ["Atira", "Aten", "Apollo", "Near Amor",
                     "Distant Amor"]


@app.callback(
    Output("obshist-classes", "value", allow_duplicate=True),
    Input("obshist-classes", "value"),
    prevent_initial_call=True,
)
def expand_all_neos(classes):
    if not classes or "__all_neos__" not in classes:
        raise PreventUpdate
    return list(_NEO_GROUP_LABELS)


def _resolve_obshist_designation(text):
    """Resolve a free-form designation to a boxscore row.

    Accepts permid (digits), provid ("2019 UZ173", "2024 YR4"), iau_name
    ("Pluto"), or packed forms ("K24Y04R", "00433  ", "~0fr6").  Returns
    a (permid, provid, iau_name, ext_name) tuple or None.

    Packed forms route through `lib.mpc_convert.unpack_designation`
    (which delegates to the `mpc_designation` library), then the result
    is re-resolved as a normal designation.
    """
    if not text:
        return None
    bdf = load_boxscore_data()
    if bdf is None or len(bdf) == 0:
        return None
    raw = text.strip()
    if not raw:
        return None

    def _cell(row, col):
        v = row.get(col)
        if v is None or (isinstance(v, float) and pd.isna(v)):
            return None
        s = str(v).strip()
        return s or None

    def _row_tuple(row):
        return (_cell(row, "permid"), _cell(row, "provid"),
                _cell(row, "iau_name"), _cell(row, "ext_name"))

    # Pure-numeric → try permid first.
    if raw.isdigit():
        m = bdf[bdf["permid"].astype(str) == raw]
        if len(m):
            return _row_tuple(m.iloc[0])

    # Provid (case + whitespace normalised — provids are upper-case
    # with a single space between the year and the half-month code).
    norm = " ".join(raw.upper().split())
    m = bdf[bdf["provid"].astype(str).str.upper().str.strip() == norm]
    if len(m):
        return _row_tuple(m.iloc[0])

    # IAU name (case-insensitive).
    lower = raw.lower()
    m = bdf[bdf["iau_name"].astype(str).str.lower().str.strip() == lower]
    if len(m):
        return _row_tuple(m.iloc[0])

    # Last resort: try unpacking via the mpc_designation library.  If
    # the result looks different from the input, recurse once.
    try:
        from lib.mpc_convert import unpack_designation
        unpacked = unpack_designation(raw)
    except Exception:
        unpacked = raw
    if unpacked and unpacked.strip() != raw:
        return _resolve_obshist_designation(unpacked)
    return None


@app.callback(
    Output("obshist-classes", "value", allow_duplicate=True),
    Output("obshist-filters", "value", allow_duplicate=True),
    Output("obshist-h-range", "value", allow_duplicate=True),
    Output("obshist-arc-range", "value", allow_duplicate=True),
    Output("obshist-nopp-range", "value", allow_duplicate=True),
    Output("obshist-nobs-range", "value", allow_duplicate=True),
    Output("obshist-pending-target", "data"),
    Output("obshist-designation-status", "children"),
    # Fire on Enter only.  Driving the callback off `value` makes
    # every programmatic box-update (the sync-to-plot callback
    # below) re-enter this handler, which flashes the status line
    # and re-resolves on each load.  `n_submit` increments only on
    # explicit user Enter, so programmatic value-set is invisible.
    Input("obshist-designation", "n_submit"),
    State("obshist-designation", "value"),
    prevent_initial_call=True,
)
def _resolve_for_callback(value):
    """Shared body of the designation-submit handler.

    Used by both the table-region input (`obshist-designation`) and
    the finding-chart input (`obshist-designation-fc`).  Returns the
    eight-element tuple the surrounding callbacks emit, with index 7
    being the status message string.
    """
    if not value or not value.strip():
        return (no_update,) * 6 + (None, no_update)
    result = _resolve_obshist_designation(value.strip())
    if result is None:
        return ((no_update,) * 6
                + (None, f"Not found: '{value.strip()}'"))
    permid, provid, iau_name, ext_name = result
    label = iau_name or provid or permid or value.strip()
    target = {"permid": permid, "provid": provid, "iau_name": iau_name}
    msg = (f"Resolved: {label}"
           + (f" — class {ext_name}" if ext_name else ""))
    return ([ext_name] if ext_name else no_update,
            [], [0, 32], [0, 50000], [0, 30], [0, 500], target, msg)


def resolve_obshist_designation_input(_n_submit, value):
    """Designation entry submit → broaden filters to the object's class."""
    return _resolve_for_callback(value)


# Parallel resolver for the second Designation input that lives next
# to the finding-chart projection dropdown.  Same shared-output set,
# different status div.  allow_duplicate=True because every output
# already has a primary writer registered above.
@app.callback(
    Output("obshist-classes", "value", allow_duplicate=True),
    Output("obshist-filters", "value", allow_duplicate=True),
    Output("obshist-h-range", "value", allow_duplicate=True),
    Output("obshist-arc-range", "value", allow_duplicate=True),
    Output("obshist-nopp-range", "value", allow_duplicate=True),
    Output("obshist-nobs-range", "value", allow_duplicate=True),
    Output("obshist-pending-target", "data", allow_duplicate=True),
    Output("obshist-designation-fc-status", "children"),
    Input("obshist-designation-fc", "n_submit"),
    State("obshist-designation-fc", "value"),
    prevent_initial_call=True,
)
def resolve_obshist_designation_fc(_n_submit, value):
    return _resolve_for_callback(value)


@app.callback(
    Output("obshist-table", "selected_rows", allow_duplicate=True),
    Output("obshist-table", "page_current", allow_duplicate=True),
    Output("obshist-pending-target", "data", allow_duplicate=True),
    Input("obshist-table", "data"),
    State("obshist-pending-target", "data"),
    State("obshist-plot-state", "data"),
    State("obshist-table", "page_size"),
    prevent_initial_call=True,
)
def select_obshist_pending(data, target, plot_state, page_size):
    """When `update_obshist` rewrites the table, snap to the displayed row.

    Source preference:
      1. pending_target — a just-typed designation that the plot
         hasn't yet caught up to.  Cleared once the row is located.
      2. plot-state.key — the currently-displayed object.  Persists,
         so subsequent filter changes (which re-fire this callback
         on the data update) keep the selection pointed at the same
         object — at whatever new index it lands on once
         update_obshist pins it to row 0.
    """
    if not data:
        raise PreventUpdate
    permid = provid = ""
    target_was_source = False
    if target:
        permid = (target.get("permid") or "").strip()
        provid = (target.get("provid") or "").strip()
        if permid or provid:
            target_was_source = True
    if not permid and not provid and plot_state and plot_state.get("key"):
        key = plot_state["key"]
        if isinstance(key, (list, tuple)) and len(key) >= 2:
            permid = str(key[0] or "").strip() if key[0] else ""
            provid = str(key[1] or "").strip() if key[1] else ""
    if not permid and not provid:
        raise PreventUpdate
    for idx, row in enumerate(data):
        row_permid = str(row.get("permid") or "").strip()
        row_provid = str(row.get("provid") or "").strip()
        if (permid and row_permid == permid) or \
           (provid and row_provid == provid):
            page = idx // (page_size or 50)
            # Only clear pending_target when it was the source — if
            # we found the displayed object via plot-state, leave
            # pending_target alone.
            target_clear = None if target_was_source else no_update
            return [idx], page, target_clear
    target_clear = None if target_was_source else no_update
    return no_update, no_update, target_clear


# Reset axes also resets the V-range slider widget.  The clientside
# callback wired below restores the figure's autorange, but the
# slider's stored value is a Dash-side state — without this it
# would still show whatever range the user dragged it to.
@app.callback(
    Output("obshist-vslider", "value", allow_duplicate=True),
    Input("obshist-btn-reset", "n_clicks"),
    prevent_initial_call=True,
)
def reset_obshist_vslider_on_reset(n_clicks):
    if not n_clicks:
        raise PreventUpdate
    return [5, 28]


# Mirror the loaded-plot object back into the designation entry
# box so it always shows what's currently displayed.  Same store
# the plot callback writes after a successful fetch, so this fires
# uniformly for typed queries, Random clicks, row selections, and
# the default Pluto load.  The resolver above is wired on
# `n_submit` (not `value`), so this programmatic write doesn't
# re-enter it.
@app.callback(
    Output("obshist-designation", "value", allow_duplicate=True),
    Output("obshist-designation-fc", "value", allow_duplicate=True),
    Input("obshist-plot-state", "data"),
    prevent_initial_call=True,
)
def sync_obshist_designation_to_plot(state):
    if not state or not state.get("key"):
        return no_update, no_update
    permid, provid, name = state["key"]
    label = name or provid or permid or ""
    return label, label


# Finding chart — sky-plot of the displayed object's observed trail in
# the chosen projection (Hammer / Aitoff / Mollweide / Rectangular),
# optionally over Hipparcos bright-stars + IAU constellation boundaries.
# Shares the `_OBSHIST_OBS_CACHE` memo with the V-vs-time plot above,
# so a per-object DB fetch happens at most once.  Phase 1 is static —
# the viridis color ramp on the trail markers conveys time order.
@app.callback(
    Output("fc-plot", "figure"),
    Output("fc-status", "children"),
    Output("fc-vmag-limit", "min"),
    Output("fc-vmag-limit", "max"),
    Output("fc-vmag-limit", "marks"),
    Output("fc-vmag-limit", "value"),
    Output("fc-slider-state", "data"),
    Input("obshist-plot-state", "data"),
    Input("fc-projection", "value"),
    Input("fc-overlays", "value"),
    Input("fc-vmag-limit", "value"),
    Input("fc-elong-min", "value"),
    Input("fc-colormap", "value"),
    Input("fc-center-ra", "value"),
    Input("fc-pred-window", "value"),
    Input("theme-toggle", "value"),
    State("tabs", "value"),
    State("fc-slider-state", "data"),
    prevent_initial_call=False,
)
def update_finding_chart(plot_state, projection, overlays, vmag_value,
                         elong_min, colormap, center_ra, pred_window_yrs,
                         theme_name, active_tab, slider_state):
    from lib.finding_chart import build_finding_figure
    t = theme(theme_name)
    if theme_name == "dark":
        theme_dict = {
            "fg": t["text"], "plot": t["plot"],
            "grid": "rgba(180,190,220,0.45)",
            "boundary": "rgba(220,225,240,0.85)",
            "constellation": "rgba(130,150,210,0.50)",
            "star": "rgba(235,235,235,0.92)",
        }
    else:
        theme_dict = {
            "fg": t["text"], "plot": t["plot"],
            "grid": "rgba(60,70,110,0.40)",
            "boundary": "rgba(40,50,80,0.85)",
            "constellation": "rgba(60,90,170,0.55)",
            "star": "rgba(20,20,30,0.88)",
        }
    overlays = overlays or []
    show_stars = "stars" in overlays
    show_constellations = "constellations" in overlays
    show_grid = "grid" in overlays
    show_ecliptic = "ecliptic" in overlays
    show_galactic = "galactic" in overlays
    # One toggle controls both poles in each pair so the chart never
    # shows just one hemisphere's pole — they're symmetric reference
    # points and you almost always want them together.
    show_galactic_poles = "galactic_poles" in overlays
    show_ecliptic_poles = "ecliptic_poles" in overlays
    show_ngp = show_galactic_poles
    show_sgp = show_galactic_poles
    show_nep = show_ecliptic_poles
    show_sep = show_ecliptic_poles
    show_predictions = "predictions" in overlays
    show_prediction_labels = "prediction_labels" in overlays
    hide_gray_predictions = "hide_gray" in overlays
    hide_historical = "hide_historical" in overlays
    # Forecast window: years → (t_stop offset, Horizons step).  Step
    # widens with the window so responses stay manageable for the
    # multi-year cases.
    try:
        window_yrs = int(pred_window_yrs or 1)
    except (TypeError, ValueError):
        window_yrs = 1
    _STEP_FOR_WINDOW = {1: "1 d", 5: "7 d", 10: "14 d", 20: "30 d"}
    pred_step = _STEP_FOR_WINDOW.get(window_yrs, "1 d")
    # Slider value comes through as a 2-element list from RangeSlider.
    if isinstance(vmag_value, (list, tuple)) and len(vmag_value) == 2:
        v_lo, v_hi = float(vmag_value[0]), float(vmag_value[1])
    else:
        # Defensive fallback if the slider hasn't initialized yet.
        v_lo, v_hi = 14.0, 28.0
    v_range = (v_lo, v_hi)
    elong_floor = float(elong_min) if elong_min is not None else 60.0
    cmap = colormap or "Viridis"
    # The spinner exposes hours of RA; convert to degrees (× 15) and
    # wrap into [0, 360) so spinning past ±12 h doesn't blow up the
    # projection math.
    try:
        center_ra_hours = float(center_ra) if center_ra is not None else 0.0
    except (TypeError, ValueError):
        center_ra_hours = 0.0
    center_ra_val = (center_ra_hours * 15.0) % 360.0

    # Empty figure when no object loaded yet (initial page render).
    if not plot_state or not plot_state.get("key"):
        return (build_finding_figure(
            pd.DataFrame(columns=["obstime", "ra", "dec"]),
            projection=projection or "hammer",
            center_ra_deg=center_ra_val,
            show_stars=show_stars,
            show_constellations=show_constellations,
            show_grid=show_grid,
            show_ecliptic=show_ecliptic,
            show_galactic=show_galactic,
            show_ngp=show_ngp, show_sgp=show_sgp,
            show_nep=show_nep, show_sep=show_sep,
            colorscale=cmap,
            theme=theme_dict,
            uirevision=(f"empty|{projection or 'hammer'}|"
                        f"{center_ra_val:.1f}")),
            "Select an object to populate the finding chart.",
            no_update, no_update, no_update, no_update, no_update)

    permid, provid, name = plot_state["key"]
    try:
        df = _fetch_obshist_obs(permid=permid, provid=provid)
    except Exception as e:
        return (go.Figure(),
                f"Finding chart: fetch failed — {e}",
                no_update, no_update, no_update, no_update, no_update)
    if df is None or df.empty:
        return (go.Figure(),
                "Finding chart: no observations for this object.",
                no_update, no_update, no_update, no_update, no_update)

    label = name or provid or (f"permid {permid}" if permid else "?")

    # Predicted-track fetch (forward-only — today through today+365 d,
    # 1-day step, geocentric).  Disk-cached per object via
    # lib.horizons.fetch_predictions; cache hits return in < 50 ms.
    # Failure modes (Horizons down, designation not resolved) degrade
    # quietly to the observed-only chart.
    predictions = None
    prediction_note = ""
    if show_predictions:
        from lib.horizons import fetch_predictions
        try:
            today = pd.Timestamp(pd.Timestamp.now("UTC").date())
            predictions = fetch_predictions(
                permid=permid or None,
                provid=provid or None,
                t_start=today,
                t_stop=today + pd.Timedelta(days=365 * window_yrs),
                step=pred_step,
            )
            if predictions is None or predictions.empty:
                prediction_note = (" · predictions unavailable for "
                                   "this designation")
            else:
                prediction_note = (f" · {len(predictions)} predicted "
                                   f"positions over next "
                                   f"{window_yrs} y")
        except Exception as e:
            prediction_note = f" · predictions unavailable ({type(e).__name__})"

    # Slider min/max should track the object's predicted V range so
    # the user can pull either handle to filter dates.  Reset whenever
    # the (object, predictions-on) tuple changes — but not on every
    # callback fire (otherwise the user's drag-narrowed range would
    # snap back on every projection switch or overlay toggle).
    object_key = plot_state.get("key") if plot_state else None
    reset_key = [object_key, bool(show_predictions), window_yrs]
    new_min = no_update
    new_max = no_update
    new_marks = no_update
    new_value = no_update
    new_state = no_update
    if reset_key != slider_state:
        new_state = reset_key
        if show_predictions and predictions is not None \
                and not predictions.empty:
            v = predictions["v_pred"].dropna().to_numpy()
            if len(v):
                lo = float(np.floor(v.min() * 10.0) / 10.0)
                hi = float(np.ceil(v.max() * 10.0) / 10.0)
                if hi - lo < 0.2:
                    hi = lo + 0.2
                new_min = lo
                new_max = hi
                new_marks = {lo: f"{lo:.1f}", hi: f"{hi:.1f}"}
                new_value = [lo, hi]
                v_range = (lo, hi)

    # Stable tag for plotly's `uirevision`.  Built from the inputs
    # whose change actually requires a viewport reset (object identity,
    # projection, and center RA — each rotates or remaps the
    # coordinate space).  Overlay toggles, slider drags, and theme
    # changes share the same tag so plotly preserves zoom/pan state.
    uir = (f"{permid}|{provid}|{projection or 'hammer'}|"
           f"{center_ra_val:.1f}")
    fig = build_finding_figure(
        df if not hide_historical else df.iloc[0:0],
        projection=projection or "hammer",
        center_ra_deg=center_ra_val,
        show_stars=show_stars,
        show_constellations=show_constellations,
        show_grid=show_grid,
        show_ecliptic=show_ecliptic,
        show_galactic=show_galactic,
        show_ngp=show_ngp, show_sgp=show_sgp,
        show_nep=show_nep, show_sep=show_sep,
        colorscale=cmap,
        theme=theme_dict, label=label,
        predictions_df=predictions,
        show_prediction_labels=show_prediction_labels,
        prediction_v_limit=v_range,
        prediction_elong_min=elong_floor,
        hide_gray_predictions=hide_gray_predictions,
        uirevision=uir)
    n = len(df)
    ra_span = float(df["ra"].max() - df["ra"].min())
    dec_span = float(df["dec"].max() - df["dec"].min())
    status = (f"{n:,} observations · RA span {ra_span:.2f}° · "
              f"Dec span {dec_span:.2f}° · "
              "drag to zoom (modebar Pan to drag-pan, "
              "double-click resets)" + prediction_note + ".")
    return fig, status, new_min, new_max, new_marks, new_value, new_state


# Clientside controls for the observation-history plot.  These used
# to live as Plotly updatemenus inside the figure, but those buttons
# render in SVG and don't pick up our theme CSS on hover (light-on-
# light in dark mode).  Driving the same Plotly.relayout / restyle
# calls from html.Button clicks lets the controls inherit the page
# button styling instead.

# NOTE: Each callback's JS string must be a single function expression
# — Dash assigns it as `window.dash_clientside.<id> = <JS>`, so any
# extra statements (e.g. a prepended `function _helper() {}`) make
# the trailing anonymous function a statement-level function
# declaration without a name, which is a SyntaxError and the
# callback silently fails to register.  Keep the wrapper-to-
# plotly-div lookup inline.
#
# The wrapper div carries the React id `obshist-plot`; Plotly
# attaches `.data` / `.layout` / `._fullLayout` only to the inner
# `.js-plotly-plot` child it controls.

# Reset Axes: the actual figure rebuild lives server-side in
# `reset_obshist_plot` (above).  No clientside Plotly.relayout — a
# client-side autorange call on the windowed figure would flash an
# autoranged-on-subset view before the server rebuild swapped in
# the full-data figure.  Letting the server own the swap removes
# that flash.  The V-slider widget reset is still handled
# server-side by `reset_obshist_vslider_on_reset`.

app.clientside_callback(
    """
    function(n_clicks) {
        if (!n_clicks) { return null; }
        var c = document.getElementById('obshist-plot');
        var gd = c ? c.querySelector('.js-plotly-plot') : null;
        if (!gd || !gd.data) { return null; }
        var indices = gd.data.map(function(_, i) { return i; });
        Plotly.restyle(gd, {visible: true}, indices);
        return n_clicks;
    }
    """,
    Output("obshist-sink-bands", "data"),
    Input("obshist-btn-bands", "n_clicks"),
    prevent_initial_call=True,
)

app.clientside_callback(
    """
    function(n_clicks) {
        if (!n_clicks) { return null; }
        var c = document.getElementById('obshist-plot');
        var gd = c ? c.querySelector('.js-plotly-plot') : null;
        if (!gd || !gd.layout || !gd.layout.shapes) { return null; }
        var newShapes = gd.layout.shapes.map(function(s) {
            return Object.assign({}, s, {visible: s.visible === false});
        });
        Plotly.relayout(gd, {shapes: newShapes});
        return n_clicks;
    }
    """,
    Output("obshist-sink-shading", "data"),
    Input("obshist-btn-shading", "n_clicks"),
    prevent_initial_call=True,
)

# V range slider — reversed axis convention (V grows downward).
# Slider returns [low, high] with low < high; the relayout reverses
# to [high, low].  At full-extent the slider acts as "auto" and we
# restore autorange='reversed'.
app.clientside_callback(
    """
    function(value) {
        if (!value || value.length !== 2) { return null; }
        var c = document.getElementById('obshist-plot');
        var gd = c ? c.querySelector('.js-plotly-plot') : null;
        if (!gd || !gd._fullLayout || !gd._fullLayout.yaxis2) {
            return null;
        }
        if (value[0] <= 5 && value[1] >= 28) {
            Plotly.relayout(gd, {'yaxis.autorange': 'reversed'});
        } else {
            Plotly.relayout(gd, {
                'yaxis.autorange': false,
                'yaxis.range': [value[1], value[0]]
            });
        }
        return value;
    }
    """,
    Output("obshist-sink-vslider", "data"),
    Input("obshist-vslider", "value"),
    prevent_initial_call=True,
)


# Selected-row highlight for the obshist table.  dash-table's
# `state: "selected"` style_data_conditional only matches active
# cells, not radio-selected rows.  `row_index` semantics in
# style_data_conditional are also unreliable across sort/filter
# states.  Match by the row's actual permid (or provid for
# unnumbered objects) via `filter_query` — index-independent.
@app.callback(
    Output("obshist-table", "style_data_conditional"),
    Input("obshist-table", "selected_rows"),
    State("obshist-table", "data"),
)
def highlight_obshist_selected(selected, data):
    if not selected or not data:
        return []
    idx = selected[0]
    if not (0 <= idx < len(data)):
        return []
    row = data[idx]
    permid = str(row.get("permid") or "").strip()
    provid = str(row.get("provid") or "").strip()
    if permid:
        query = '{permid} eq "' + permid + '"'
    elif provid:
        query = '{provid} eq "' + provid + '"'
    else:
        return []
    return [{
        "if": {"filter_query": query},
        "backgroundColor": "rgba(70, 140, 70, 0.32)",
        "borderTop": "1px solid rgba(70, 140, 70, 0.75)",
        "borderBottom": "1px solid rgba(70, 140, 70, 0.75)",
    }]


# ---------------------------------------------------------------------------
# Tools tab callbacks
# ---------------------------------------------------------------------------

@app.callback(
    Output("tool-pack-output", "children"),
    Input("tool-pack-input", "value"),
    prevent_initial_call=True,
)
def tool_pack(value):
    if not value or not value.strip():
        return ""
    s = value.strip()
    try:
        packed = pack_designation(s)
        return html.Span([
            html.Code(packed,
                      style={"fontSize": "14px", "fontWeight": "600",
                             "letterSpacing": "1px"}),
            html.Span(f"  ({len(packed)} chars)",
                       className="subtext",
                       style={"fontSize": "11px", "marginLeft": "8px"}),
        ])
    except Exception as exc:
        return html.Span(f"Error: {exc}",
                          style={"color": "#c0392b", "fontSize": "12px"})


@app.callback(
    Output("tool-unpack-output", "children"),
    Input("tool-unpack-input", "value"),
    prevent_initial_call=True,
)
def tool_unpack(value):
    if not value or not value.strip():
        return ""
    s = value.strip()
    try:
        unpacked = unpack_designation(s)
        return html.Code(unpacked,
                         style={"fontSize": "14px", "fontWeight": "600"})
    except Exception as exc:
        return html.Span(f"Error: {exc}",
                          style={"color": "#c0392b", "fontSize": "12px"})


@app.callback(
    Output("tool-validate-output", "children"),
    Input("tool-validate-input", "value"),
    prevent_initial_call=True,
)
def tool_validate(value):
    if not value or not value.strip():
        return ""
    from mpc_designation import detect_format, is_valid_designation
    s = value.strip()
    try:
        fmt = detect_format(s)
    except Exception as exc:
        return html.Span(f"Not recognized: {exc}",
                          style={"color": "#c0392b", "fontSize": "12px"})
    valid = is_valid_designation(s)
    items = []
    items.append(html.Span(
        "\u2714 Valid" if valid else "\u2718 Invalid",
        style={"color": "#27ae60" if valid else "#c0392b",
               "fontWeight": "600", "marginRight": "10px"}))
    for k in ("format", "type", "subtype"):
        if k in fmt:
            items.append(html.Span([
                html.Span(f"{k}: ", className="subtext",
                           style={"fontSize": "11px"}),
                html.Span(fmt[k],
                           style={"fontSize": "12px", "marginRight": "10px"}),
            ]))
    # Show pack/unpack conversion
    try:
        if fmt.get("format") == "unpacked":
            packed = pack_designation(s)
            items.append(html.Span([
                html.Span(" \u2192 packed: ", className="subtext",
                           style={"fontSize": "11px"}),
                html.Code(packed, style={"fontSize": "12px"}),
            ]))
        elif fmt.get("format") == "packed":
            unpacked = unpack_designation(s)
            items.append(html.Span([
                html.Span(" \u2192 unpacked: ", className="subtext",
                           style={"fontSize": "11px"}),
                html.Code(unpacked, style={"fontSize": "12px"}),
            ]))
    except Exception:
        pass
    return html.Div(items)


def _neomod3_albedo(h):
    """Size-dependent debiased albedo from NEOMOD3 (Nesvorny et al. 2024)."""
    if h < 18:
        return 0.15
    elif h <= 22:
        return 0.16
    else:
        return 0.18


def _hmag_to_diam_m(h, albedo):
    """H magnitude → diameter in meters."""
    import math
    d_km = 1329 / math.sqrt(albedo) * 10 ** (-h / 5)
    return d_km * 1000


def _diam_m_to_hmag(d_m, albedo):
    """Diameter in meters → H magnitude."""
    import math
    d_km = d_m / 1000
    return 5 * math.log10(1329 / (d_km * math.sqrt(albedo)))


def _format_diam(d_m):
    """Format diameter in meters with km shown for large values."""
    if d_m >= 1000:
        return f"{d_m / 1000:.2f} km ({d_m:,.0f} m)"
    elif d_m >= 1:
        return f"{d_m:,.1f} m"
    else:
        return f"{d_m:.2f} m"


# Show/hide custom albedo input based on mode selection
@app.callback(
    Output("tool-hmag-albedo", "style"),
    Input("tool-hmag-albedo-mode", "value"),
)
def toggle_albedo_input(mode):
    base = {**_tool_input_style(), "width": "70px"}
    if mode == "custom":
        base["display"] = "inline-block"
    else:
        base["display"] = "none"
    return base


@app.callback(
    Output("tool-hmag-output", "children"),
    Output("tool-hmag-h", "value", allow_duplicate=True),
    Output("tool-hmag-diam", "value", allow_duplicate=True),
    Input("tool-hmag-h", "value"),
    Input("tool-hmag-diam", "value"),
    Input("tool-hmag-albedo", "value"),
    Input("tool-hmag-albedo-mode", "value"),
    prevent_initial_call=True,
)
def tool_hmag(h_val, d_m, custom_albedo, albedo_mode):
    triggered = dash.callback_context.triggered[0]["prop_id"] if dash.callback_context.triggered else ""
    _sub = {"fontSize": "11px", "marginLeft": "6px"}

    def _get_albedo(h=None):
        if albedo_mode == "neomod3" and h is not None:
            return _neomod3_albedo(h), "NEOMOD3"
        elif albedo_mode == "custom":
            p = custom_albedo if custom_albedo and custom_albedo > 0 else 0.14
            return p, f"{p}"
        else:
            return 0.14, "0.14"

    # D (m) → H
    if "tool-hmag-diam" in triggered and d_m is not None and d_m > 0:
        # For D→H with NEOMOD3, we need to iterate since albedo depends on H
        if albedo_mode == "neomod3":
            # Initial guess with p=0.16, then refine
            h_est = _diam_m_to_hmag(d_m, 0.16)
            for _ in range(3):
                p = _neomod3_albedo(h_est)
                h_est = _diam_m_to_hmag(d_m, p)
            albedo, label = p, "NEOMOD3"
        else:
            albedo, label = _get_albedo()
        h_calc = _diam_m_to_hmag(d_m, albedo)
        d_str = f"{d_m:g} m" if d_m >= 1 else f"{d_m:.2f} m"
        return html.Span([
            html.Span(f"D = {d_str}  \u2192  ",
                       style={"fontSize": "12px"}),
            html.Span(f"H = {h_calc:.2f}",
                       style={"fontWeight": "600", "fontSize": "14px"}),
            html.Span(f"  (p\u2092 = {label})",
                       className="subtext", style=_sub),
        ]), None, no_update

    # H → D (m)
    if "tool-hmag-h" in triggered and h_val is not None:
        albedo, label = _get_albedo(h_val)
        d_m_calc = _hmag_to_diam_m(h_val, albedo)
        return html.Span([
            html.Span(f"H = {h_val}  \u2192  ",
                       style={"fontSize": "12px"}),
            html.Span(f"D \u2248 {_format_diam(d_m_calc)}",
                       style={"fontWeight": "600", "fontSize": "14px"}),
            html.Span(f"  (p\u2092 = {label})",
                       className="subtext", style=_sub),
        ]), no_update, None

    # Albedo mode/value changed — recompute from whichever field has data
    if h_val is not None:
        albedo, label = _get_albedo(h_val)
        d_m_calc = _hmag_to_diam_m(h_val, albedo)
        return html.Span([
            html.Span(f"H = {h_val}  \u2192  ",
                       style={"fontSize": "12px"}),
            html.Span(f"D \u2248 {_format_diam(d_m_calc)}",
                       style={"fontWeight": "600", "fontSize": "14px"}),
            html.Span(f"  (p\u2092 = {label})",
                       className="subtext", style=_sub),
        ]), no_update, no_update
    elif d_m is not None and d_m > 0:
        if albedo_mode == "neomod3":
            h_est = _diam_m_to_hmag(d_m, 0.16)
            for _ in range(3):
                p = _neomod3_albedo(h_est)
                h_est = _diam_m_to_hmag(d_m, p)
            albedo, label = p, "NEOMOD3"
        else:
            albedo, label = _get_albedo()
        h_calc = _diam_m_to_hmag(d_m, albedo)
        d_str = f"{d_m:g} m" if d_m >= 1 else f"{d_m:.2f} m"
        return html.Span([
            html.Span(f"D = {d_str}  \u2192  ",
                       style={"fontSize": "12px"}),
            html.Span(f"H = {h_calc:.2f}",
                       style={"fontWeight": "600", "fontSize": "14px"}),
            html.Span(f"  (p\u2092 = {label})",
                       className="subtext", style=_sub),
        ]), no_update, no_update

    return "", no_update, no_update


@app.callback(
    Output("tool-tj-output", "children"),
    Input("tool-tj-a", "value"),
    Input("tool-tj-e", "value"),
    Input("tool-tj-i", "value"),
    prevent_initial_call=True,
)
def tool_tisserand(a, e, i_deg):
    if a is None or e is None or i_deg is None:
        return ""
    if a <= 0 or e < 0 or e >= 1:
        return html.Span("Invalid elements (need a > 0, 0 \u2264 e < 1)",
                          style={"color": "#c0392b", "fontSize": "12px"})
    from lib.orbit_classes import tisserand_jupiter
    tj = tisserand_jupiter(a, e, i_deg)
    # Classify based on Tisserand
    if tj < 2:
        note = "Hyperbolic / interstellar"
    elif tj < 3:
        note = "Jupiter-family comet regime"
    elif tj < 3.05:
        note = "Near the JFC/asteroid boundary"
    else:
        note = "Asteroidal"
    return html.Span([
        html.Span("T", style={"fontStyle": "italic"}),
        html.Sub("J"),
        html.Span(f" = {tj:.3f}",
                   style={"fontWeight": "600", "fontSize": "14px"}),
        html.Span(f"  ({note})",
                   className="subtext",
                   style={"fontSize": "11px", "marginLeft": "6px"}),
    ])


@app.callback(
    Output("tool-class-output", "children"),
    Output("tool-class-a", "value", allow_duplicate=True),
    Output("tool-class-e", "value", allow_duplicate=True),
    Output("tool-class-q", "value", allow_duplicate=True),
    Input("tool-class-a", "value"),
    Input("tool-class-e", "value"),
    Input("tool-class-i", "value"),
    Input("tool-class-q", "value"),
    prevent_initial_call=True,
)
def tool_orbit_class(a, e, i_deg, q):
    triggered = dash.callback_context.triggered[0]["prop_id"] if dash.callback_context.triggered else ""
    clear_a, clear_e, clear_q = no_update, no_update, no_update

    # a, e, q are linked: q = a(1-e).  When any two of the three are
    # present and the user just entered one, clear the odd one out.
    if "tool-class-a" in triggered and a is not None:
        if e is not None:
            clear_q = None  # a+e entered → clear q
        elif q is not None:
            clear_e = None  # a+q entered → clear e
    elif "tool-class-e" in triggered and e is not None:
        if a is not None:
            clear_q = None  # e+a entered → clear q
        elif q is not None:
            clear_a = None  # e+q entered → clear a
    elif "tool-class-q" in triggered and q is not None:
        if a is not None:
            clear_e = None  # q+a entered → clear e
        elif e is not None:
            clear_a = None  # q+e entered → clear a

    # Apply clears for classification logic
    if clear_a is None:
        a = None
    if clear_e is None:
        e = None
    if clear_q is None:
        q = None

    # Derive missing element from the other two
    if a is not None and e is not None and q is None:
        q = a * (1 - e)
    elif a is not None and q is not None and e is None:
        e = 1 - q / a if a > 0 else None
    elif e is not None and q is not None and a is None:
        a = q / (1 - e) if e != 1 else None

    if e is None:
        return "", clear_a, clear_e, clear_q
    if e < 0:
        return html.Span(
            "Invalid eccentricity (need e \u2265 0)",
            style={"color": "#c0392b", "fontSize": "12px"},
        ), clear_a, clear_e, clear_q

    # Hyperbolic/parabolic: only need q and e
    # Elliptical: need a (or derivable from q,e)
    if e < 1 and (a is None or a <= 0):
        return "", clear_a, clear_e, clear_q

    from lib.orbit_classes import classify_from_elements, long_name
    oti = classify_from_elements(a, e, i_deg, q)
    if oti is None:
        return html.Span(
            "Could not classify (insufficient elements)",
            style={"fontSize": "12px"},
        ), clear_a, clear_e, clear_q
    name = long_name(oti)
    items = [
        html.Span(name, style={"fontWeight": "600", "fontSize": "14px"}),
        html.Span(f"  (orbit_type_int = {oti})",
                   className="subtext",
                   style={"fontSize": "11px", "marginLeft": "6px"}),
    ]
    if q is not None and q <= NEO_Q_MAX:
        items.append(html.Span(
            "  NEO",
            style={"backgroundColor": "#e74c3c", "color": "white",
                    "padding": "1px 6px", "borderRadius": "3px",
                    "fontSize": "11px", "fontWeight": "600",
                    "marginLeft": "6px"}))
        if a is not None and e < 1:
            Q = a * (1 + e)
            if q <= 1.05 and Q >= 0.95:
                items.append(html.Span(
                    "  Earth-crossing",
                    style={"fontSize": "11px", "marginLeft": "6px",
                           "color": "#e67e22"}))
    return html.Div(items), clear_a, clear_e, clear_q


@app.callback(
    Output("tool-obs80-output", "children"),
    Input("tool-obs80-input", "value"),
    prevent_initial_call=True,
)
def tool_obs80(value):
    if not value or len(value.strip()) < 60:
        return ""
    from lib.mpc_convert import parse_obs80
    try:
        fields = parse_obs80(value)
    except Exception as exc:
        return html.Span(f"Parse error: {exc}",
                          style={"color": "#c0392b", "fontSize": "12px"})
    if not fields:
        return html.Span("Could not parse line",
                          style={"color": "#c0392b", "fontSize": "12px"})
    # Format as key-value pairs
    _kv_style = {"fontSize": "12px", "marginRight": "12px",
                 "whiteSpace": "nowrap"}
    _key_style = {"fontSize": "11px"}
    items = []
    display_order = [
        ("provID", "Designation"), ("disc", "Discovery"),
        ("obsTime", "Date"), ("ra", "RA (\u00b0)"), ("dec", "Dec (\u00b0)"),
        ("mag", "Mag"), ("band", "Band"), ("mode", "Mode"),
        ("stn", "Station"), ("astCat", "Catalog"),
    ]
    for key, label in display_order:
        val = fields.get(key)
        if val is None or val == "":
            continue
        if isinstance(val, float):
            val = f"{val:.5f}"
        items.append(html.Span([
            html.Span(f"{label}: ", className="subtext", style=_key_style),
            html.Span(str(val), style={"fontWeight": "500"}),
        ], style=_kv_style))
    return html.Div(items, style={"display": "flex", "flexWrap": "wrap",
                                   "gap": "4px 0"})


@app.callback(
    Output("tool-date-output", "children"),
    Input("tool-date-input", "value"),
    prevent_initial_call=True,
)
def tool_date(value):
    if not value or not value.strip():
        return ""
    s = value.strip()
    from lib.mpc_convert import mpc_date_to_iso8601
    from datetime import datetime as _dt, timedelta as _td
    import re as _re

    _arrow = "  \u2192  "
    _bold = {"fontWeight": "600", "fontSize": "14px"}
    _small = {"fontSize": "12px"}
    _sub = {"fontSize": "11px", "marginLeft": "8px"}

    # --- MPC packed date (e.g. K24CG) ---
    if _re.match(r"^[A-Za-z]\d{2}", s) and len(s) <= 5:
        try:
            iso = mpc_date_to_iso8601(s)
            return html.Span([
                html.Code(s, style={"fontSize": "13px"}),
                html.Span(_arrow, style=_small),
                html.Span(iso, style=_bold),
                html.Span("  (MPC packed date)",
                           className="subtext", style=_sub),
            ])
        except Exception as exc:
            return html.Span(f"Error: {exc}",
                              style={"color": "#c0392b", "fontSize": "12px"})

    # --- Pure numeric: MJD or JD ---
    try:
        num = float(s)
        # JD is ~2.4M+ for modern dates; MJD is ~40000-70000
        if num > 2400000:
            # Julian Date → ISO
            jd_epoch = _dt(2000, 1, 1, 12, 0, 0)  # J2000.0 = JD 2451545.0
            dt = jd_epoch + _td(days=num - 2451545.0)
            mjd = num - 2400000.5
            return html.Span([
                html.Span(f"JD {s}", style=_small),
                html.Span(_arrow, style=_small),
                html.Span(dt.strftime("%Y-%m-%d %H:%M:%S UT"), style=_bold),
                html.Span(f"  (MJD {mjd:.5f})",
                           className="subtext", style=_sub),
            ])
        elif 10000 < num < 99999:
            # MJD → ISO
            mjd_epoch = _dt(1858, 11, 17, 0, 0, 0)  # MJD 0
            dt = mjd_epoch + _td(days=num)
            jd = num + 2400000.5
            return html.Span([
                html.Span(f"MJD {s}", style=_small),
                html.Span(_arrow, style=_small),
                html.Span(dt.strftime("%Y-%m-%d %H:%M:%S UT"), style=_bold),
                html.Span(f"  (JD {jd:.5f})",
                           className="subtext", style=_sub),
            ])
    except ValueError:
        pass

    # --- ISO / decimal day (e.g. 2024-12-27.238 or 2024-12-27T05:42:49Z) ---
    if _re.match(r"^\d{4}", s):
        try:
            if _re.match(r"^\d{4}[-/]\d{1,2}[-/]\d{1,2}\.\d+$", s):
                # Decimal day
                parts = s.replace("/", "-").split(".")
                base = _dt.strptime(parts[0], "%Y-%m-%d")
                frac = float("0." + parts[1])
                dt = base + _td(days=frac)
            else:
                dt = _dt.fromisoformat(s.replace("Z", "+00:00")
                                        .replace("+00:00", ""))
            # Compute JD and MJD
            jd = (dt - _dt(2000, 1, 1, 12, 0, 0)).total_seconds() / 86400 + 2451545.0
            mjd = jd - 2400000.5
            return html.Span([
                html.Span(s, style=_small),
                html.Span(_arrow, style=_small),
                html.Span(dt.strftime("%Y-%m-%d %H:%M:%S UT"), style=_bold),
                html.Span(f"  (JD {jd:.5f}, MJD {mjd:.5f})",
                           className="subtext", style=_sub),
            ])
        except Exception:
            pass

    return html.Span("Accepts: MJD, JD, ISO date, decimal day "
                      "(2024-12-27.238), MPC packed date (K24CG).",
                      className="subtext", style={"fontSize": "12px"})


# ---------------------------------------------------------------------------
# Tool: Airmass ↔ Altitude
# ---------------------------------------------------------------------------

@app.callback(
    Output("tool-airmass-output", "children"),
    Output("tool-airmass-x", "value", allow_duplicate=True),
    Output("tool-airmass-alt", "value", allow_duplicate=True),
    Input("tool-airmass-x", "value"),
    Input("tool-airmass-alt", "value"),
    prevent_initial_call=True,
)
def tool_airmass(x_val, alt_val):
    import math
    triggered = dash.callback_context.triggered[0]["prop_id"]

    _arrow = "  \u2192  "
    _bold = {"fontWeight": "600", "fontSize": "14px"}
    _small = {"fontSize": "12px"}

    if "tool-airmass-x" in triggered:
        if x_val is None or x_val == "":
            return "", no_update, no_update
        try:
            x = float(x_val)
            if x < 1.0:
                return html.Span("Airmass must be \u2265 1.0",
                                  style={"color": "#c0392b",
                                         "fontSize": "12px"}), \
                    no_update, no_update
            alt_deg = math.degrees(math.asin(1.0 / x))
            msg = html.Span([
                html.Span(f"X = {x:.3f}", style=_small),
                html.Span(_arrow, style=_small),
                html.Span(f"{alt_deg:.2f}\u00b0 altitude", style=_bold),
            ])
            return msg, no_update, None
        except (ValueError, ZeroDivisionError):
            return html.Span("Invalid airmass",
                              style={"color": "#c0392b",
                                     "fontSize": "12px"}), \
                no_update, no_update

    if "tool-airmass-alt" in triggered:
        if alt_val is None or alt_val == "":
            return "", no_update, no_update
        try:
            alt = float(alt_val)
            if alt <= 0 or alt > 90:
                return html.Span("Altitude must be 0\u00b0 < alt \u2264 90\u00b0",
                                  style={"color": "#c0392b",
                                         "fontSize": "12px"}), \
                    no_update, no_update
            alt_rad = math.radians(alt)
            if alt >= 10:
                x = 1.0 / math.sin(alt_rad)
            else:
                # Kasten & Young (1989) for low altitudes
                x = 1.0 / (math.sin(alt_rad) + 0.50572
                            * (alt + 6.07995) ** -1.6364)
            msg = html.Span([
                html.Span(f"{alt:.2f}\u00b0 altitude", style=_small),
                html.Span(_arrow, style=_small),
                html.Span(f"X = {x:.3f}", style=_bold),
                html.Span(
                    "  (Kasten & Young)" if alt < 10 else "",
                    className="subtext",
                    style={"fontSize": "11px", "marginLeft": "8px"}),
            ])
            return msg, None, no_update
        except ValueError:
            return html.Span("Invalid altitude",
                              style={"color": "#c0392b",
                                     "fontSize": "12px"}), \
                no_update, no_update

    raise PreventUpdate


# ---------------------------------------------------------------------------
# Tool: CLN ↔ UTC  (Catalina Lunation Number)
# ---------------------------------------------------------------------------
# CLN 0 = full moon on 1980-01-02 (UTC).
# Mean synodic month = 29.530588853 days.

_CLN_EPOCH_JD = 2444240.87639  # JD of 1980-01-02 09:02 UTC (full moon)
_SYNODIC_MONTH = 29.530588853

@app.callback(
    Output("tool-cln-output", "children"),
    Input("tool-cln-date", "value"),
    Input("tool-cln-offset", "value"),
    Input("tool-cln-tz", "value"),
    prevent_initial_call=True,
)
def tool_cln(date_str, offset, _tz_unused):
    from datetime import datetime as _dt, timedelta as _td
    import re as _re
    import math

    _arrow = "  \u2192  "
    _bold = {"fontWeight": "600", "fontSize": "14px"}
    _small = {"fontSize": "12px"}
    _sub = {"fontSize": "11px", "marginLeft": "8px"}

    if not date_str or not str(date_str).strip():
        return ""
    s = str(date_str).strip()
    day_offset = float(offset) if offset is not None else 0.0

    # Helper: JD ↔ datetime
    _J2000 = _dt(2000, 1, 1, 12, 0, 0)  # JD 2451545.0

    def _jd_to_dt(jd):
        return _J2000 + _td(days=jd - 2451545.0)

    def _dt_to_jd(dt):
        return (dt - _J2000).total_seconds() / 86400.0 + 2451545.0

    # --- Input is a number → treat as CLN ---
    try:
        cln = int(s)
        # CLN → full moon JD, then apply offset
        fm_jd = _CLN_EPOCH_JD + cln * _SYNODIC_MONTH
        target_jd = fm_jd + day_offset
        dt = _jd_to_dt(target_jd)
        sign = "+" if day_offset >= 0 else ""
        offset_part = (f"  \u0394{sign}{day_offset:g} d"
                       if day_offset != 0 else "")
        return html.Span([
            html.Span(f"CLN {cln}{offset_part}", style=_small),
            html.Span(_arrow, style=_small),
            html.Span(dt.strftime("%Y-%m-%d %H:%M:%S UT"), style=_bold),
            html.Span(f"  (full moon JD {fm_jd:.2f})",
                       className="subtext", style=_sub),
        ])
    except ValueError:
        pass

    # --- Input is a date/datetime → compute CLN + offset ---
    try:
        # Try ISO datetime
        dt = _dt.fromisoformat(
            s.replace("Z", "").replace("/", "-"))
    except ValueError:
        return html.Span(
            "Enter CLN number (e.g. 570) or UTC date "
            "(YYYY-MM-DD or YYYY-MM-DD HH:MM:SS).",
            className="subtext", style={"fontSize": "12px"})

    jd = _dt_to_jd(dt)
    # Fractional lunations since epoch
    lunations = (jd - _CLN_EPOCH_JD) / _SYNODIC_MONTH
    cln = math.floor(lunations)
    fm_jd = _CLN_EPOCH_JD + cln * _SYNODIC_MONTH
    delta_days = jd - fm_jd
    sign = "+" if delta_days >= 0 else ""
    fm_dt = _jd_to_dt(fm_jd)
    return html.Span([
        html.Span(s, style=_small),
        html.Span(_arrow, style=_small),
        html.Span(f"CLN {cln}", style=_bold),
        html.Span(f"  \u0394 = {sign}{delta_days:.4f} d", style=_bold),
        html.Span(f"  (full moon {fm_dt.strftime('%Y-%m-%d %H:%M')} UT)",
                   className="subtext", style=_sub),
    ])


# ---------------------------------------------------------------------------
# Download CSV callbacks
# ---------------------------------------------------------------------------

# Columns to export for the discovery dataset (excludes internal indices)
_DISCOVERY_EXPORT_COLS = [
    "designation", "disc_year", "disc_month", "station_code", "station_name",
    "project", "h", "h_nea", "h_mpc", "size_class",
    "orbit_type_int", "q", "e", "i",
    "avg_ra_deg", "avg_dec_deg", "median_v_mag", "tracklet_nobs",
    "rate_deg_per_day", "position_angle_deg", "solar_elong_deg",
    "sun_alt_deg", "twilight_class",
]


@app.callback(
    Output("download-discovery", "data"),
    Input("btn-download-discovery", "n_clicks"),
    State("year-range", "value"),
    State("size-filter", "value"),
    prevent_initial_call=True,
)
def download_discovery(n_clicks, year_range, size_filter):
    if not n_clicks or df is None:
        raise PreventUpdate
    y0, y1 = year_range
    filtered = df[(df["disc_year"] >= y0) & (df["disc_year"] <= y1)]
    if size_filter not in ("all", "split"):
        filtered = filtered[filtered["size_class"] == size_filter]
    cols = [c for c in _DISCOVERY_EXPORT_COLS if c in filtered.columns]
    return send_data_frame(
        filtered[cols].to_csv, "neo_discoveries.csv", index=False)


@app.callback(
    Output("download-neomod", "data"),
    Input("btn-download-neomod", "n_clicks"),
    State("h-year-range", "value"),
    State("h-range", "value"),
    prevent_initial_call=True,
)
def download_neomod(n_clicks, h_year_range, h_range):
    if not n_clicks or df is None:
        raise PreventUpdate
    hy0, hy1 = h_year_range
    h_lo = round(h_range[0] * 4) / 4
    h_hi = round(h_range[1] * 4) / 4
    filtered = df[(df["disc_year"] >= hy0) & (df["disc_year"] <= hy1)]
    valid = filtered[
        (filtered["h_bin_idx"] >= 0)
        & (filtered["h_bin_idx"] < len(H_BIN_CENTERS))
    ].copy()
    valid["h_bin_center"] = H_BIN_CENTERS[valid["h_bin_idx"]]
    valid = valid[
        (valid["h_bin_center"] >= h_lo) & (valid["h_bin_center"] <= h_hi)]
    # Build per-bin summary with NEOMOD3 comparison
    bin_counts = valid.groupby("h_bin_idx").size()
    rows = []
    for idx in range(len(H_BIN_CENTERS)):
        center = H_BIN_CENTERS[idx]
        if center < h_lo or center > h_hi:
            continue
        discovered = int(bin_counts.get(idx, 0))
        neomod_row = NEOMOD3_DF[
            (NEOMOD3_DF["h_center"] - center).abs() < 0.01]
        if len(neomod_row):
            nr = neomod_row.iloc[0]
            rows.append({
                "h_bin": f"{nr['h1']:.2f}-{nr['h2']:.2f}",
                "h_center": center,
                "discovered": discovered,
                "neomod3_estimated": int(nr["dn_model"]),
                "neomod3_cumulative": int(nr["n_cumul"]),
                "neomod3_min": int(nr["n_min"]),
                "neomod3_max": int(nr["n_max"]),
                "completeness_pct": round(
                    discovered / nr["dn_model"] * 100, 1)
                if nr["dn_model"] > 0 else None,
            })
    out = pd.DataFrame(rows)
    return send_data_frame(
        out.to_csv, "neo_size_distribution_vs_neomod3.csv", index=False)


@app.callback(
    Output("download-comparison", "data"),
    Input("btn-download-comparison", "n_clicks"),
    State("comp-year-range", "value"),
    State("comp-size-filter", "value"),
    State("comp-precovery", "value"),
    State("comp-window", "value"),
    State("comp-group-mode", "value"),
    prevent_initial_call=True,
)
def download_comparison(n_clicks, year_range, size_filter, precovery,
                        window_days, group_mode):
    if not n_clicks or df is None or df_apparition is None:
        raise PreventUpdate
    exclude_precovery = precovery == "post_only"
    group_col = ("station_code" if group_mode == "station"
                 else "project")
    survey_sets, eligible = build_survey_sets(
        df, df_apparition, year_range, size_filter, exclude_precovery,
        int(window_days or 200), group_col)
    # Build per-survey summary
    rows = []
    for proj in sorted(survey_sets.keys(),
                       key=lambda k: -len(survey_sets[k])):
        s = survey_sets.get(proj, set())
        if s:
            rows.append({
                "survey": proj,
                "neos_observed": len(s),
                "fraction_of_eligible": round(
                    len(s) / len(eligible) * 100, 1)
                if eligible else 0,
            })
    out = pd.DataFrame(rows)
    out.loc[len(out)] = {
        "survey": "TOTAL eligible",
        "neos_observed": len(eligible),
        "fraction_of_eligible": 100.0,
    }
    return send_data_frame(
        out.to_csv, "neo_survey_comparison.csv", index=False)


@app.callback(
    Output("download-followup", "data"),
    Input("btn-download-followup", "n_clicks"),
    State("fu-year-range", "value"),
    State("fu-size-filter", "value"),
    prevent_initial_call=True,
)
def download_followup(n_clicks, year_range, size_filter):
    if not n_clicks or df is None or df_apparition is None:
        raise PreventUpdate
    fu_data, total = build_followup_data(
        df, df_apparition, year_range, size_filter)
    if len(fu_data) == 0:
        raise PreventUpdate
    return send_data_frame(
        fu_data.to_csv, "neo_followup_timing.csv", index=False)


@app.callback(
    Output("download-circumstances", "data"),
    Input("btn-download-circumstances", "n_clicks"),
    State("circ-year-range", "value"),
    State("circ-size-filter", "value"),
    State("circ-sites", "value"),
    prevent_initial_call=True,
)
def download_circumstances(n_clicks, year_range, size_filter, sites):
    if not n_clicks or df is None:
        raise PreventUpdate
    y0, y1 = year_range
    filtered = df[(df["disc_year"] >= y0) & (df["disc_year"] <= y1)]
    if size_filter != "all":
        filtered = filtered[filtered["size_class"] == size_filter]
    if sites:
        filtered = filtered[filtered["station_code"].isin(sites)]
    cols = [c for c in _DISCOVERY_EXPORT_COLS if c in filtered.columns]
    return send_data_frame(
        filtered[cols].to_csv, "neo_discovery_circumstances.csv", index=False)


# ---------------------------------------------------------------------------
# Enforce max 3 surveys for Venn
# ---------------------------------------------------------------------------

def _project_dropdown_options():
    """Dropdown options for project-level grouping."""
    return (
        [{"label": p, "value": p}
         for p in PROJECT_ORDER
         if p not in _BOTTOM_SURVEYS]
        + [{"label": "\u2500" * 20, "value": "_sep",
            "disabled": True}]
        + [{"label": p, "value": p}
           for p in _BOTTOM_ORDER]
    )


def _station_dropdown_options():
    """Dropdown options for station-level grouping."""
    opts = []
    for stn in _SURVEY_STATIONS:
        name = STATION_NAMES.get(stn, stn)
        proj = STATION_TO_PROJECT[stn]
        opts.append({"label": f"{stn} ({name} \u2014 {proj})",
                     "value": stn})
    opts.append({"label": "\u2500" * 20, "value": "_sep",
                 "disabled": True})
    # Follow-up and grouped categories
    for proj in ("Catalina Follow-up",):
        for stn in sorted(PROJECT_STATIONS.get(proj, [])):
            name = STATION_NAMES.get(stn, stn)
            opts.append({"label": f"{stn} ({name} \u2014 {proj})",
                         "value": stn})
    for proj in ("Historical", "Other Surveys", "Other Follow-up"):
        opts.append({"label": proj, "value": proj})
    return opts


_DEFAULT_PROJECT_SELECTION = ["Catalina Survey", "Pan-STARRS", "ATLAS"]
_DEFAULT_STATION_SELECTION = ["G96", "F51", "T05"]


@app.callback(
    Output("comp-survey-select", "options", allow_duplicate=True),
    Output("comp-survey-select", "value", allow_duplicate=True),
    Input("comp-group-mode", "value"),
    Input("comp-survey-select", "value"),
    prevent_initial_call=True,
)
def update_survey_dropdown(group_mode, current_value):
    trigger = ctx.triggered_id
    if trigger == "comp-group-mode":
        if group_mode == "station":
            return _station_dropdown_options(), _DEFAULT_STATION_SELECTION
        else:
            return _project_dropdown_options(), _DEFAULT_PROJECT_SELECTION
    # Cap at 3 selections
    if current_value and len(current_value) > 3:
        return no_update, current_value[:3]
    raise PreventUpdate


# ---------------------------------------------------------------------------
# NEO Consensus tab — query helper and callbacks (R&D-only).
# Active only when --rnd was passed; the layout doesn't include the
# tab otherwise, but the callbacks register unconditionally because Dash
# resolves them by component id.
# ---------------------------------------------------------------------------


_DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
# Navigation-search whitelist: alphanumerics + space + designation
# decorations.  Anything else gets rejected (whole filter skipped) so
# the interpolation downstream can't be turned into SQL injection.
_re_search_term = re.compile(r"^[A-Za-z0-9 ./\-()]+$")
# MPC observatory codes: 3 chars (numeric or alphanumeric) or 4 chars
# for the newer extended set (e.g. F51, F52, T08, G45, C51, X05).
_re_obscode = re.compile(r"^[A-Z0-9]{3,4}$")
_CONSENSUS_NUM_FIELD_SQL = {
    "q":       "mo.q::float",
    "e":       "mo.e::float",
    "i":       "mo.i::float",
    "h":       "mo.h::float",
    "u_param": "mo.u_param",
    "nopp":    "mo.nopp",
}
_CONSENSUS_DATE_FIELD_SQL = {
    "first_obs": "obs.first_obs",
    "last_obs":  "obs.last_obs",
}
_CONSENSUS_VALID_CLASSES = {c for c, _ in _CONSENSUS_CLASSES}


def _consensus_query(include, exclude, hide_all_agree=False,
                     class_includes=None, class_excludes=None,
                     numbered="any", named="any",
                     num_ranges=None, date_ranges=None,
                     alias="any", search=None,
                     disc_by=None, arc_class="any", site_class="any",
                     arc_hr_min=None, arc_hr_max=None,
                     limit=_CONSENSUS_TABLE_LIMIT):
    """Query the consensus view + mpc_orbits + obs_summary, filtered
    by the dashboard's full set of controls.

    Filter semantics:
      - `include` / `exclude` (source lists): AND across the boolean
        columns (in_mpc, in_cneos, ...). Each source is independent.
      - `hide_all_agree`: NOT (in_mpc AND ... AND in_lowell).
      - `class_includes`: row's classify_orbit ∈ class_includes (OR).
      - `class_excludes`: row's classify_orbit ∉ class_excludes (or
        IS NULL — NULL classify means "not classified", so a NULL row
        is not in the excluded set).
      - `numbered`: 'include' = permid IS NOT NULL, 'exclude' = IS NULL.
      - `num_ranges`: {field: (min_or_None, max_or_None)} for q, e, i,
        h, u_param, nopp; each side optional.
      - `date_ranges`: {field: (min_str_or_None, max_str_or_None)} for
        first_obs, last_obs; strings validated YYYY-MM-DD.

    All values that could carry user input are validated against
    whitelists (sources, classes, fields) or coerced (floats / ints)
    or regex-checked (dates) before being interpolated into SQL.

    Returns (df, total_match_count). df is capped at `limit`; the
    count is the unbounded match count.
    """
    include = [s for s in (include or []) if s in _CONSENSUS_SOURCES]
    exclude = [s for s in (exclude or []) if s in _CONSENSUS_SOURCES]
    class_includes = [int(c) for c in (class_includes or [])
                      if int(c) in _CONSENSUS_VALID_CLASSES]
    class_excludes = [int(c) for c in (class_excludes or [])
                      if int(c) in _CONSENSUS_VALID_CLASSES]
    num_ranges = num_ranges or {}
    date_ranges = date_ranges or {}

    parts = []
    parts += [f"v.in_{s}" for s in include]
    parts += [f"NOT v.in_{s}" for s in exclude]
    if hide_all_agree:
        parts.append("NOT (" + " AND ".join(f"v.in_{s}" for s in
                     _CONSENSUS_SOURCES) + ")")

    if class_includes:
        ids = ",".join(str(c) for c in class_includes)
        parts.append(
            f"css_utilities.classify_orbit(mo.q, mo.e, mo.i) IN ({ids})")
    if class_excludes:
        ids = ",".join(str(c) for c in class_excludes)
        parts.append(
            "(css_utilities.classify_orbit(mo.q, mo.e, mo.i) IS NULL "
            f"OR css_utilities.classify_orbit(mo.q, mo.e, mo.i) "
            f"NOT IN ({ids}))")

    if numbered == "include":
        parts.append("v.permid IS NOT NULL")
    elif numbered == "exclude":
        parts.append("v.permid IS NULL")

    if named == "include":
        parts.append("mpn.name IS NOT NULL")
    elif named == "exclude":
        parts.append("mpn.name IS NULL")

    # Alias filter — three states.  Both "is" and "has" are scoped to
    # the consensus table itself (v_membership_wide), NOT to MPC's full
    # current_identifications: the question we want to answer is
    # "where in *this* table does the aliasing show up", which forms a
    # tight 1-to-1 pairing whose other half is also in the table.
    #
    #   "is"  -> this row's primary_desig is itself a secondary in
    #           current_identifications (reuses the same LEFT JOIN
    #           that populates the is_alias display column).
    #   "has" -> this row's primary_desig IS the true_primary that some
    #           OTHER is-alias row in v_membership_wide points to.
    #           The match set is a small subquery -- today's 9 is_alias
    #           rows resolve to 9 distinct true primaries, 7 of which
    #           are themselves NEAs in v_membership_wide (the other 2
    #           resolve to comets, which the NOT is_comet filter on
    #           v_membership_wide excludes by design).
    if alias == "is":
        parts.append(
            "(ci.id IS NOT NULL"
            " AND ci.packed_primary_provisional_designation"
            "  <> ci.packed_secondary_provisional_designation)")
    elif alias == "has":
        parts.append("v.primary_desig IN ("
                     "  SELECT DISTINCT ci_h.unpacked_primary_provisional_designation"
                     "  FROM css_neo_consensus.v_membership_wide v_h"
                     "  JOIN public.current_identifications ci_h"
                     "    ON ci_h.packed_secondary_provisional_designation"
                     "     = v_h.packed_desig"
                     "  WHERE ci_h.packed_primary_provisional_designation"
                     "     <> ci_h.packed_secondary_provisional_designation"
                     ")")

    # Discovery-station filter.  Whitelist-validate: MPC obscodes are
    # 3 or 4 chars from [A-Z0-9].  Exact match on obs.disc_by.
    if disc_by and str(disc_by).strip():
        code = str(disc_by).strip().upper()
        if _re_obscode.match(code):
            parts.append(f"obs.disc_by = '{code}'")

    # Arc-class filter.  Seven sub-day-aware bins, matching what the
    # 2026-05-29 G45-missing-NF audit needed (every one of those 50
    # NEAs sits in 1.3-7.3 h).  "any" is the no-op default.  The
    # obs_summary matview keeps arc_days as numeric, so sub-day arcs
    # carry full precision down to seconds.
    _arc_class_sql = {
        "lt3h":     "obs.arc_days * 24 < 3",
        "3to6h":    "obs.arc_days * 24 >= 3  AND obs.arc_days * 24 < 6",
        "6to12h":   "obs.arc_days * 24 >= 6  AND obs.arc_days * 24 < 12",
        "12hto1d":  "obs.arc_days >= 0.5     AND obs.arc_days < 1",
        "1to30d":   "obs.arc_days >= 1       AND obs.arc_days < 30",
        "30dto1y":  "obs.arc_days >= 30      AND obs.arc_days < 365",
        "ge1y":     "obs.arc_days >= 365",
    }
    if arc_class in _arc_class_sql:
        parts.append(_arc_class_sql[arc_class])

    # Arc range in hours -- power-user lever in the Misc. column for
    # precise queries beneath the dropdown's bin granularity.
    for bound, op in [(arc_hr_min, ">="), (arc_hr_max, "<=")]:
        if bound is None or bound == "":
            continue
        try:
            hrs = float(bound)
        except (TypeError, ValueError):
            continue
        if hrs >= 0:
            parts.append(f"obs.arc_days * 24 {op} {hrs}")

    # Site-class filter (n_stns from the obs_summary matview).  The
    # ≤2 threshold matches the audit's "single-site detection" line:
    # 1–2 stations means the object was effectively observed by one
    # facility (a single-night track plus maybe one follow-up).
    if site_class == "single":
        parts.append("obs.n_stns <= 2")
    elif site_class == "multi":
        parts.append("obs.n_stns >= 3")

    # Navigation search.  Matches primary_desig (case-insensitive,
    # space-tolerant), permid (exact), iau_name (case-insensitive).
    # Whitelist-sanitised: only alphanumerics, space, slash, hyphen,
    # period, and parens are allowed -- enough to express any MPC
    # designation form including A/2019 Q2 and (433) Eros, without
    # opening room for SQL injection via single-quote interpolation.
    if search and str(search).strip():
        term = str(search).strip()
        if _re_search_term.match(term):
            esc = term.replace("\\", "\\\\").replace("'", "''")
            esc_ns = term.replace(" ", "").replace("\\", "\\\\").replace("'", "''")
            parts.append(
                "(v.primary_desig ILIKE '%" + esc + "%'"
                " OR REGEXP_REPLACE(v.primary_desig, '\\s+', '', 'g')"
                "    ILIKE '%" + esc_ns + "%'"
                " OR v.permid = '" + esc + "'"
                " OR mpn.name ILIKE '%" + esc + "%')")

    for field, bounds in num_ranges.items():
        if field not in _CONSENSUS_NUM_FIELD_SQL or not bounds:
            continue
        lo, hi = bounds
        col = _CONSENSUS_NUM_FIELD_SQL[field]
        if lo is not None and lo != "":
            parts.append(f"{col} >= {float(lo)}")
        if hi is not None and hi != "":
            parts.append(f"{col} <= {float(hi)}")

    for field, bounds in date_ranges.items():
        if field not in _CONSENSUS_DATE_FIELD_SQL or not bounds:
            continue
        lo, hi = bounds
        col = _CONSENSUS_DATE_FIELD_SQL[field]
        if lo and _DATE_RE.match(str(lo)):
            parts.append(f"{col} >= DATE '{lo}'")
        if hi and _DATE_RE.match(str(hi)):
            parts.append(f"{col} <= DATE '{hi}'")

    where_clause = " AND ".join(parts) if parts else "TRUE"

    # Shared base CTE: v_membership_wide × mpc_orbits × obs_summary,
    # one row per primary_desig (joins are 1:1 on packed_desig /
    # primary_desig). Both the count and the detail query share this
    # CTE so they apply the same filters.
    # The minor_planet_names join is in the base CTE so the Named
    # filter participates in the count. iau_name is empty in
    # numbered_identifications across the entire SBN replica (~887K
    # rows, all NULL); names live in public.minor_planet_names keyed
    # on mp_number TEXT, matching numbered_identifications.permid.
    # Coverage is small (~183 of 41K NEOs) but consists of the famous
    # ones (Eros, Apophis, Apollo, Toro, …).
    base_cte = f"""
        WITH base AS (
            SELECT
                v.primary_desig,
                v.permid,
                v.packed_desig,
                v.in_mpc, v.in_mpc_orbits, v.in_cneos,
                v.in_neocc, v.in_neofixer, v.in_lowell,
                v.nf_q::float        AS nf_q,
                v.nf_neo_prob::float AS nf_neo_prob,
                v.nf_u::float        AS nf_u,
                css_utilities.classify_orbit(mo.q, mo.e, mo.i)
                    AS orbit_type_int,
                mo.q::float       AS q,
                mo.e::float       AS e,
                mo.i::float       AS i,
                mo.h::float       AS h,
                mo.u_param,
                mo.nopp,
                obs.first_obs,
                obs.last_obs,
                obs.arc_days::int AS arc,
                obs.nobs::int     AS nobs,
                obs.n_stns::int   AS n_stns,
                obs.disc_by       AS disc_by,
                mpn.name          AS iau_name,
                -- Alias resolution: is this row's primary_desig actually a
                -- secondary per current_identifications?  Yes when ci has a
                -- row keyed on it AS secondary, AND that row's primary
                -- differs.  For non-aliased rows (the vast majority), ci's
                -- self-row matches with primary == secondary, so is_alias
                -- is FALSE.  For rows ci has no row for at all (e.g. brand-
                -- new designations not yet in the snapshot), is_alias is
                -- also FALSE (treat unknown as primary).
                (ci.id IS NOT NULL
                 AND ci.packed_primary_provisional_designation
                    <> ci.packed_secondary_provisional_designation)
                                                              AS is_alias,
                CASE WHEN ci.id IS NOT NULL
                          AND ci.packed_primary_provisional_designation
                             <> ci.packed_secondary_provisional_designation
                     THEN ci.unpacked_primary_provisional_designation
                     ELSE NULL
                END                                           AS true_primary
              FROM css_neo_consensus.v_membership_wide v
              LEFT JOIN public.mpc_orbits mo
                ON mo.packed_primary_provisional_designation = v.packed_desig
              LEFT JOIN css_neo_consensus.obs_summary obs
                ON obs.primary_desig = v.primary_desig
              LEFT JOIN public.numbered_identifications ni
                ON ni.packed_primary_provisional_designation = v.packed_desig
              LEFT JOIN public.minor_planet_names mpn
                ON mpn.mp_number = ni.permid
              LEFT JOIN public.current_identifications ci
                ON ci.packed_secondary_provisional_designation
                 = v.packed_desig
             WHERE {where_clause}
        )
    """

    count_sql = base_cte + "SELECT count(*) AS n FROM base"
    detail_sql = base_cte + f"""
        SELECT * FROM base
         ORDER BY primary_desig
         LIMIT {int(limit)}
    """
    with connect() as conn:
        n_total = pd.read_sql(count_sql, conn).iloc[0, 0]
        df = pd.read_sql(detail_sql, conn)
    return df, int(n_total)


def _format_table_rows(df, external_target=_EXTERNAL_TARGETS_DEFAULT):
    """Build the list-of-records data payload for the consensus DataTable.

    Returns a list of dicts ready to assign to dash_table.DataTable.data.
    The DataTable component itself lives permanently in the layout — we
    only update the data prop, not the whole component.

    `external_target` selects which service the per-row "↗" markdown
    link points at; whitelist-checked against _EXTERNAL_TARGETS_VALID
    before use (defaults to sbdb on bad input).
    """
    display_df = df.copy()
    # Per-row external link as a Markdown cell.  The icon doubles as
    # affordance and target hint; hover shows the URL.
    if external_target not in _EXTERNAL_TARGETS_VALID:
        external_target = _EXTERNAL_TARGETS_DEFAULT
    def _ext_link(row):
        url = _consensus_external_url(row.get("primary_desig"),
                                      row.get("packed_desig"),
                                      row.get("permid"),
                                      external_target)
        return f"[↗]({url})" if url else ""
    display_df["external_link"] = display_df.apply(_ext_link, axis=1)
    # Boolean columns rendered as ✓ / blank for compactness.
    for col in _CONSENSUS_TABLE_BOOL_COLS:
        display_df[col] = display_df[col].map({True: "✓", False: ""})
    # Round numeric columns for legibility.
    for col, fmt in [("q", "%.4f"), ("e", "%.4f"),
                     ("i", "%.2f"), ("h", "%.2f"),
                     ("nf_q", "%.3f"), ("nf_u", "%.2f")]:
        display_df[col] = display_df[col].apply(
            lambda v, f=fmt: f % v if pd.notna(v) else "")
    # NEOfixer's "neo" probability is 0..100 — render as integer percent.
    display_df["nf_neo_prob"] = display_df["nf_neo_prob"].apply(
        lambda v: f"{int(round(v))}" if pd.notna(v) else "")
    # MPC orbit_type_int → short label.
    display_df["class"] = display_df["orbit_type_int"].map(
        _ORBIT_TYPE_LABELS).fillna("")
    # Replace NaN with empty string so the table doesn't render "nan".
    for col in ["iau_name", "permid", "true_primary",
                "u_param", "nopp", "arc", "nobs",
                "first_obs", "last_obs", "disc_by"]:
        display_df[col] = display_df[col].fillna("").astype(object)
        if col in ("u_param", "nopp", "arc", "nobs"):
            display_df[col] = display_df[col].apply(
                lambda v: int(v) if v != "" else "")
    return display_df.to_dict("records")


def _build_breakdown_figure(df, theme="dark"):
    """Render the disagreement breakdown as a horizontal stacked bar.

    Categories (max 13):
      * Six "Missing X" segments — 5 of 6 sources include this NEO,
        X is the holdout. Filled.
      * Six "Only in X" segments — X is the singleton; 5 others miss
        it. Hatched (same source color, different fill pattern).
      * One "Mixed" segment for any 2–4-source disagreement that
        doesn't fit the single-holdout or singleton patterns.

    The chart works off the already-fetched `df` (no extra DB query),
    so it costs ~ms per filter change. Returns a Plotly Figure ready
    to assign to dcc.Graph(id='consensus-breakdown').figure.
    """
    bool_cols = ["in_mpc", "in_mpc_orbits", "in_cneos",
                 "in_neocc", "in_neofixer", "in_lowell"]
    fg = "#e0e0e0" if theme == "dark" else "#222"

    def empty(msg):
        return go.Figure(layout={
            "height": 60,
            "margin": {"l": 8, "r": 8, "t": 4, "b": 4},
            "xaxis": {"visible": False},
            "yaxis": {"visible": False},
            "paper_bgcolor": "rgba(0,0,0,0)",
            "plot_bgcolor": "rgba(0,0,0,0)",
            "annotations": [{
                "text": msg,
                "showarrow": False,
                "x": 0.5, "y": 0.5,
                "xref": "paper", "yref": "paper",
                "font": {"color": fg, "size": 12},
            }],
        })

    if df.empty:
        return empty("No matches in current filter.")

    n_src = df[bool_cols].sum(axis=1)
    is_dis = n_src < 6
    if not is_dis.any():
        return empty("No disagreements in current view "
                     "(all rows agreed across all six sources).")

    dis = df[is_dis]
    n_dis = n_src[is_dis]

    # Build segment list. Skip zero-count segments so the bar isn't
    # padded with invisible-but-legend-noise traces.
    segs = []
    for col in bool_cols:
        src = col[len("in_"):]
        # 5/6 include — single-source holdout (this source missing)
        cnt = int(((n_dis == 5) & (~dis[col])).sum())
        if cnt > 0:
            segs.append({
                "label": f"Missing from {_CONSENSUS_SOURCE_LABELS[src]}"
                         f" (5 others have it)",
                "count": cnt,
                "color": _CONSENSUS_SOURCE_COLORS[src],
                "pattern": None,
            })
    for col in bool_cols:
        src = col[len("in_"):]
        # 1/6 include — singleton (this source only)
        cnt = int(((n_dis == 1) & dis[col]).sum())
        if cnt > 0:
            segs.append({
                "label": f"Only in {_CONSENSUS_SOURCE_LABELS[src]}",
                "count": cnt,
                "color": _CONSENSUS_SOURCE_COLORS[src],
                "pattern": "/",
            })
    cnt = int(((n_dis >= 2) & (n_dis <= 4)).sum())
    if cnt > 0:
        segs.append({
            "label": "Mixed (2–4 sources)",
            "count": cnt,
            "color": "#7f7f7f",
            "pattern": None,
        })

    fig = go.Figure()
    total = sum(s["count"] for s in segs)
    for s in segs:
        # Show the count inside the segment when it's wide enough; the
        # full descriptive label is in the hover.
        text = str(s["count"]) if s["count"] / total >= 0.04 else ""
        fig.add_trace(go.Bar(
            y=[""],
            x=[s["count"]],
            name=s["label"],
            orientation="h",
            text=text,
            textposition="inside",
            textfont={"color": "white", "size": 11},
            hovertemplate=f"<b>{s['label']}</b><br>%{{x:,}} NEOs<extra></extra>",
            marker=dict(
                color=s["color"],
                pattern=dict(shape=s["pattern"]) if s["pattern"] else None,
                line=dict(width=0),
            ),
        ))
    fig.update_layout(
        barmode="stack",
        height=60,
        margin=dict(l=8, r=8, t=4, b=4),
        showlegend=False,
        xaxis=dict(showticklabels=False, showgrid=False, zeroline=False),
        yaxis=dict(showticklabels=False, showgrid=False, zeroline=False),
        paper_bgcolor="rgba(0,0,0,0)",
        plot_bgcolor="rgba(0,0,0,0)",
        bargap=0,
    )
    return fig


def _upset_overlay_categories(df, color_by):
    """Return a same-length Series of category labels for the chosen
    UpSet overlay.  Always string-typed (never NaN) so the downstream
    groupby is deterministic; rows with missing input land in
    "(unknown)".  Returns None if `color_by` is the no-op default
    ("pattern") or not in the whitelist.
    """
    if color_by not in _UPSET_OVERLAY_VALID or color_by == "pattern":
        return None
    if color_by == "disc_site":
        s = df.get("disc_by", pd.Series([""] * len(df))).fillna("").astype(str)
        return s.where(s.isin(_UPSET_TOP_STATIONS),
                       s.where(s == "", "Other").where(s != "", "(unknown)"))
    if color_by == "h_size":
        h = pd.to_numeric(df.get("h"), errors="coerce")
        return pd.Series(
            np.where(h.isna(), "(unknown)",
                np.where(h < 19.25, "≥ 500 m",
                np.where(h < 24.25, "50–500 m", "< 50 m"))),
            index=df.index)
    if color_by == "year_disc":
        y = pd.to_datetime(df.get("first_obs"), errors="coerce").dt.year
        return pd.Series(
            np.where(y.isna(), "(unknown)",
                np.where(y < 2010, "pre-2010",
                np.where(y < 2020, "2010s", "2020+"))),
            index=df.index)
    if color_by == "arc_class":
        a = pd.to_numeric(df.get("arc"), errors="coerce")
        return pd.Series(
            np.where(a.isna(), "(unknown)",
                np.where(a < 1,   "single-night (<1 d)",
                np.where(a < 30,  "1–30 d",
                np.where(a < 365, "30 d – 1 yr", "≥ 1 yr")))),
            index=df.index)
    if color_by == "q_proximity":
        q = pd.to_numeric(df.get("q"), errors="coerce")
        d = (q - 1.3).abs()
        return pd.Series(
            np.where(d.isna(), "(unknown)",
                np.where(d < 0.01, "within 0.01 of 1.3",
                np.where(d < 0.10, "0.01–0.10", ">0.10 from 1.3"))),
            index=df.index)
    return None


def _build_histograms_figure(df, theme="dark"):
    """Five small histograms in a row, one per overlay dimension, that
    reflect the current filtered df.  Reuses the same bin definitions
    and palettes as `_build_upset_figure`'s overlay options so the
    histograms and the upset stacks tell the same story in different
    geometric form.  Categories with zero rows in the current view are
    omitted from each subplot so empty filter states stay legible.
    """
    fg_neutral = "rgba(150,150,150,1)"
    dims = [
        ("disc_site",   "Discovery site"),
        ("h_size",      "H mag (size)"),
        ("year_disc",   "Decade"),
        ("arc_class",   "Arc length"),
        ("q_proximity", "q distance from 1.3"),
    ]

    fig = make_subplots(
        rows=1, cols=len(dims),
        subplot_titles=[label for _, label in dims],
        horizontal_spacing=0.04,
    )

    if df is None or df.empty:
        fig.update_layout(
            height=200,
            paper_bgcolor="rgba(0,0,0,0)",
            plot_bgcolor="rgba(0,0,0,0)",
            margin=dict(l=8, r=8, t=28, b=24),
            annotations=[*fig.layout.annotations, {
                "text": "No matches in current filter.",
                "xref": "paper", "yref": "paper",
                "x": 0.5, "y": 0.5, "showarrow": False,
                "font": {"color": fg_neutral, "size": 12},
            }],
        )
        return fig

    for col_idx, (dim_id, _) in enumerate(dims, start=1):
        cats = _upset_overlay_categories(df, dim_id)
        if cats is None:
            continue
        counts = cats.value_counts()
        order = _UPSET_CATEGORY_ORDER[dim_id]
        palette = _UPSET_PALETTES[dim_id]
        # Keep only categories that actually appear in this view, in
        # the canonical sort order so the bars line up across renders.
        labels = [c for c in order if counts.get(c, 0) > 0]
        values = [int(counts.get(c, 0)) for c in labels]
        colors = [palette.get(c, "#888888") for c in labels]
        fig.add_trace(go.Bar(
            x=labels, y=values,
            text=values,
            textposition="outside",
            textfont=dict(color=fg_neutral, size=9),
            marker=dict(color=colors, line=dict(width=0)),
            hovertext=[f"<b>{c}</b><br>{v:,} NEOs"
                       for c, v in zip(labels, values)],
            hoverinfo="text",
            showlegend=False,
        ), row=1, col=col_idx)
        fig.update_xaxes(tickangle=-30, tickfont=dict(size=9,
                                                     color=fg_neutral),
                         row=1, col=col_idx)
        fig.update_yaxes(showticklabels=False, showgrid=False,
                         zeroline=False, row=1, col=col_idx)

    # Subplot titles inherit color from the figure font.
    for ann in fig.layout.annotations:
        ann.font = dict(color=fg_neutral, size=11)

    fig.update_layout(
        height=220,
        paper_bgcolor="rgba(0,0,0,0)",
        plot_bgcolor="rgba(0,0,0,0)",
        margin=dict(l=8, r=8, t=28, b=60),
        showlegend=False,
        bargap=0.18,
    )
    return fig


def _build_pattern_heatmap_figure(df, theme="dark",
                                  top_patterns=12, top_stations=10):
    """Heatmap of disc_by × source-membership pattern for the current
    filtered df.  Pairs with the histograms above and the upset above
    them: where the upset's color overlays slice each pattern column
    by overlay dimension, this heatmap slices it by discovery station.

    Rows: top-N stations + Other + (unknown), sorted by total count
          descending (with (unknown) pinned to the bottom).
    Cols: top-N source-membership patterns from v_membership_wide,
          mirroring the upset's bar selection.  Labeled P1..PN; the
          full pattern surfaces on hover.
    Cell: count of NEOs at that (station, pattern) intersection.
    """
    bool_cols = ["in_mpc", "in_mpc_orbits", "in_cneos",
                 "in_neocc", "in_neofixer", "in_lowell"]
    fg_neutral = "rgba(150,150,150,1)"
    src_labels = [_CONSENSUS_SOURCE_LABELS[c[len("in_"):]]
                  for c in bool_cols]

    def _empty(msg):
        return go.Figure(layout={
            "height": 280,
            "paper_bgcolor": "rgba(0,0,0,0)",
            "plot_bgcolor": "rgba(0,0,0,0)",
            "margin": {"l": 8, "r": 8, "t": 8, "b": 8},
            "xaxis": {"visible": False},
            "yaxis": {"visible": False},
            "annotations": [{
                "text": msg, "xref": "paper", "yref": "paper",
                "x": 0.5, "y": 0.5, "showarrow": False,
                "font": {"color": fg_neutral, "size": 12},
            }],
        })

    if (df is None or df.empty
            or "disc_by" not in df.columns):
        return _empty("No matches in current filter.")

    # Top patterns: same selection rule as _build_upset_figure
    # (drop all-six, take top N by count).
    pat_counts = (df.groupby(bool_cols, sort=False).size()
                    .sort_values(ascending=False))
    all_six_key = (True,) * len(bool_cols)
    pat_counts = pat_counts.drop(index=all_six_key, errors="ignore")
    if pat_counts.empty:
        return _empty("No disagreements in current view.")
    pat_keys = list(pat_counts.head(top_patterns).index)

    # Stations: bin disc_by into top-N + Other + (unknown).
    stn_series = df["disc_by"].fillna("(unknown)").astype(str)
    stn_series = stn_series.where(stn_series != "", "(unknown)")
    stn_counts = stn_series.value_counts()
    explicit = [s for s in stn_counts.head(top_stations).index
                if s != "(unknown)"]
    other_total = int(stn_counts.drop(explicit, errors="ignore")
                                 .drop("(unknown)", errors="ignore").sum())
    unknown_total = int(stn_counts.get("(unknown)", 0))
    station_labels = list(explicit)
    if other_total > 0:
        station_labels.append("Other")
    if unknown_total > 0:
        station_labels.append("(unknown)")

    def _map_stn(s):
        if s == "(unknown)":
            return "(unknown)"
        if s in explicit:
            return s
        return "Other"

    df_cat = df.assign(_stn=stn_series.map(_map_stn))

    # One groupby keyed on bools + station so each cell is a dict
    # lookup -- O(rows) once, cells indexed in O(1) below.
    gb = (df_cat.groupby(bool_cols + ["_stn"], sort=False).size())
    gb_dict = {tuple(k): int(v) for k, v in gb.items()}

    # Cross-tab matrix in canonical row / column order.  Plotly's
    # Heatmap renders y top-down with y[0] at the bottom, so we
    # reverse the rows so the busiest station ends up at the top.
    z = []
    hover = []
    for stn in reversed(station_labels):
        z_row = []
        hover_row = []
        for j, pat_key in enumerate(pat_keys):
            cnt = gb_dict.get(tuple(pat_key) + (stn,), 0)
            z_row.append(cnt)
            included = [src_labels[k]
                        for k, inc in enumerate(pat_key) if inc]
            n_in = len(included)
            hover_row.append(
                f"<b>{cnt:,} NEOs</b><br>"
                f"Station: {stn}<br>"
                f"Pattern P{j+1}: in {n_in} source"
                f"{'s' if n_in != 1 else ''}: "
                + (", ".join(included) if included else "(none)")
            )
        z.append(z_row)
        hover.append(hover_row)

    x_labels = [f"P{i+1}" for i in range(len(pat_keys))]
    y_labels = list(reversed(station_labels))

    fig = go.Figure(go.Heatmap(
        z=z, x=x_labels, y=y_labels,
        colorscale="Viridis",
        hoverinfo="text",
        text=hover,
        colorbar=dict(thickness=10, len=0.85,
                      tickfont=dict(color=fg_neutral, size=9)),
    ))
    fig.update_layout(
        height=320,
        margin=dict(l=8, r=8, t=24, b=24),
        paper_bgcolor="rgba(0,0,0,0)",
        plot_bgcolor="rgba(0,0,0,0)",
        xaxis=dict(showgrid=False, zeroline=False,
                   tickfont=dict(color=fg_neutral, size=10),
                   title=dict(text="pattern index "
                                   "(see hover for membership)",
                              font=dict(color=fg_neutral, size=10))),
        yaxis=dict(showgrid=False, zeroline=False, automargin=True,
                   tickfont=dict(color=fg_neutral, size=10)),
    )
    return fig


def _build_upset_figure(df, top_n=15, color_by="pattern",
                        show_mixed=False, show_rare=False, height=280):
    """Render an UpSet plot of source-membership patterns: top
    subplot is intersection sizes (sorted descending, max top_n);
    bottom subplot is the membership matrix with dots indicating
    "this source is part of this pattern" and a vertical line
    connecting them.

    Operates on the already-fetched `df`. With six sources there are
    up to 63 non-empty patterns; capping at top_n keeps the plot
    legible — patterns past the cap roll into a small "+other"
    indicator in the bar chart.

    Returns a Plotly Figure ready to assign to dcc.Graph(...).figure.
    """
    bool_cols = ["in_mpc", "in_mpc_orbits", "in_cneos",
                 "in_neocc", "in_neofixer", "in_lowell"]
    fg_neutral = "rgba(150,150,150,1)"  # works in both light and dark

    if df.empty:
        return go.Figure(layout={
            "height": int(height),
            "margin": {"l": 8, "r": 8, "t": 8, "b": 8},
            "xaxis": {"visible": False},
            "yaxis": {"visible": False},
            "paper_bgcolor": "rgba(0,0,0,0)",
            "plot_bgcolor": "rgba(0,0,0,0)",
            "annotations": [{
                "text": "No matches in current filter.",
                "showarrow": False,
                "x": 0.5, "y": 0.5,
                "xref": "paper", "yref": "paper",
                "font": {"color": fg_neutral, "size": 12},
            }],
        })

    # Group by the boolean tuple and count rows per pattern.
    pat_counts = (df.groupby(bool_cols, sort=False)
                    .size()
                    .sort_values(ascending=False))
    # Drop the all-six-agree pattern: it's reported in the snapshot
    # line above the chart, and including it makes the disagreement
    # patterns visually disappear when the filter set spans both.
    all_six_key = (True,) * len(bool_cols)
    all_six_count = int(pat_counts.get(all_six_key, 0))
    pat_counts = pat_counts.drop(index=all_six_key, errors="ignore")
    if pat_counts.empty:
        return go.Figure(layout={
            "height": int(height),
            "margin": {"l": 8, "r": 8, "t": 8, "b": 8},
            "xaxis": {"visible": False},
            "yaxis": {"visible": False},
            "paper_bgcolor": "rgba(0,0,0,0)",
            "plot_bgcolor": "rgba(0,0,0,0)",
            "annotations": [{
                "text": (f"All {all_six_count:,} matching NEOs are in "
                         "all six sources — no disagreement structure."
                         if all_six_count else
                         "No matches in current filter."),
                "showarrow": False,
                "x": 0.5, "y": 0.5,
                "xref": "paper", "yref": "paper",
                "font": {"color": fg_neutral, "size": 12},
            }],
        })
    n_total = int(pat_counts.sum())
    n_patterns = len(pat_counts)
    top = pat_counts.head(top_n)
    other_total = int(pat_counts.iloc[top_n:].sum())

    n = len(top)
    src_count = len(bool_cols)
    src_labels = [_CONSENSUS_SOURCE_LABELS[c[len("in_"):]]
                  for c in bool_cols]

    # Mixed-bin: when the toggle is on AND the current view has
    # 2-4-source disagreements, an extra column is appended after the
    # top-N patterns aggregating them all.  Informational -- the
    # individual 2-4-source patterns are still in the top-N list (with
    # their own dots in the matrix below).  Mirrors the gray "Mixed
    # (2-4 sources)" segment in plot #1.
    n_src_per_row = df[bool_cols].sum(axis=1)
    mixed_mask = (n_src_per_row >= 2) & (n_src_per_row <= 4)
    mixed_count = int(mixed_mask.sum())
    add_mixed_col = bool(show_mixed) and mixed_count > 0

    # Rare-bin: when the toggle is on, aggregate every pattern that
    # falls beyond the top-N cutoff (the "+K NEOs in M rarer patterns"
    # tail from the subtitle).  Distinct from Mixed: Rare is by RANK
    # (count outside top-N) while Mixed is by source-pattern TYPE
    # (n_src in 2..4).  They overlap heavily but neither subsumes the
    # other -- Rare can include tiny 5/6 or 1/6 patterns; Mixed
    # includes top-N 2-4 patterns.
    rare_count = other_total
    add_rare_col = bool(show_rare) and rare_count > 0
    # Pre-compute the per-row mask for Rare (rows whose pattern is in
    # pat_counts.iloc[top_n:].index) so overlay-mode stacking can split
    # them by category.
    if add_rare_col:
        rare_patterns = set(pat_counts.iloc[top_n:].index)
        rare_mask = df[bool_cols].apply(tuple, axis=1).isin(rare_patterns)
    else:
        rare_mask = None

    extras = (1 if add_mixed_col else 0) + (1 if add_rare_col else 0)
    n_cols = n + extras
    mixed_x = n  # x-position of the Mixed column (right of top-N)
    rare_x = n + (1 if add_mixed_col else 0)  # right of Mixed

    fig = make_subplots(
        rows=2, cols=1,
        row_heights=[0.65, 0.35],
        vertical_spacing=0.06,
        shared_xaxes=True,
    )

    # Top: intersection-size bars.
    pattern_n_src = [sum(p) for p in top.index]
    is_overlay = (color_by in _UPSET_OVERLAY_VALID
                  and color_by != "pattern")

    # Pre-computed once for both paths' hover text.
    included_per_pat = [
        ", ".join(src_labels[j]
                  for j, inc in enumerate(pat) if inc) or "(none)"
        for pat in top.index
    ]

    if not is_overlay:
        # Default "Pattern" overlay: one bar per column, coloured by the
        # consensus gradient (1 source light → 6 sources dark).  Click
        # customdata = the bool tuple of the pattern.
        bar_colors = [
            f"rgba(91, 141, 239, {0.15 + 0.85 * (n_/src_count):.2f})"
            for n_ in pattern_n_src
        ]
        bar_text = [f"{v:,}" for v in top.values]
        bar_hover = [
            f"<b>{cnt:,} NEOs</b><br>"
            f"In {sum(pat)} source{'s' if sum(pat) != 1 else ''}: "
            f"{included_per_pat[i]}"
            for i, (pat, cnt) in enumerate(top.items())
        ]
        bar_customdata = [[bool(v) for v in pat] for pat in top.index]
        bar_x = list(range(n))
        bar_y = list(top.values)

        # Append the Mixed aggregate column (right of the top-N).
        # customdata = bool tuple of all False, which the click handler
        # uses as the "no-op" sentinel (clicking Mixed shouldn't snap
        # the source radios to an empty pattern).
        if add_mixed_col:
            bar_x.append(mixed_x)
            bar_y.append(mixed_count)
            bar_colors.append("#7f7f7f")  # matches plot #1 Mixed gray
            bar_text.append(f"{mixed_count:,}")
            bar_hover.append(
                f"<b>{mixed_count:,} NEOs</b><br>"
                "Mixed (2–4 sources)<br>"
                "Aggregate of all multi-source disagreements; the "
                "individual columns above show the per-pattern breakdown."
            )
            bar_customdata.append([False] * src_count)

        # Append the Rare aggregate column (right of Mixed, if both
        # are on; otherwise immediately right of the top-N).
        # customdata trailing element "rare" distinguishes it from
        # Mixed in the click handler.
        if add_rare_col:
            n_rare_patterns = n_patterns - n
            bar_x.append(rare_x)
            bar_y.append(rare_count)
            bar_colors.append("#5a5a5a")  # slightly darker than Mixed
            bar_text.append(f"{rare_count:,}")
            bar_hover.append(
                f"<b>{rare_count:,} NEOs</b><br>"
                f"Rare patterns (rank &gt; {top_n})<br>"
                f"Aggregate of {n_rare_patterns} pattern"
                f"{'s' if n_rare_patterns != 1 else ''} beyond the "
                f"top-{top_n}; each is too small to surface "
                "individually."
            )
            bar_customdata.append([False] * src_count + ["rare"])

        fig.add_trace(go.Bar(
            x=bar_x,
            y=bar_y,
            text=bar_text,
            textposition="outside",
            textfont=dict(color=fg_neutral, size=10),
            marker=dict(color=bar_colors, line=dict(width=0)),
            hovertext=bar_hover,
            hoverinfo="text",
            customdata=bar_customdata,
            showlegend=False,
        ), row=1, col=1)
    else:
        # Overlay path: same x-axis, but each column is broken into
        # stacked segments by overlay category.  Each segment's
        # customdata keeps the bool tuple in positions 0..5 so the
        # existing click-to-snap handler still works; position 6 carries
        # the category label for the upcoming overlay-aware refinement.
        cats = _upset_overlay_categories(df, color_by)
        df_cat = df.assign(_cat=(cats.values if cats is not None
                                 else "(unknown)"))
        # One groupby keyed on bools + category so each segment is one
        # dict lookup.  Across ~42K NEOs × 9 categories × 15 patterns
        # this stays well under a tenth of a second.
        gb = df_cat.groupby(bool_cols + ["_cat"], sort=False).size()
        gb_dict = {tuple(k): int(v) for k, v in gb.items()}
        col_totals = list(top.values)
        palette = _UPSET_PALETTES[color_by]
        order = _UPSET_CATEGORY_ORDER[color_by]

        # Pre-compute the per-category Mixed + Rare counts so each
        # category-trace loop is one dict lookup per bin.
        mixed_cat_counts = {}
        if add_mixed_col:
            for cat_label, cnt in (
                df_cat[mixed_mask]["_cat"].value_counts().items()
            ):
                mixed_cat_counts[cat_label] = int(cnt)
        rare_cat_counts = {}
        if add_rare_col:
            for cat_label, cnt in (
                df_cat[rare_mask]["_cat"].value_counts().items()
            ):
                rare_cat_counts[cat_label] = int(cnt)

        for cat_label in order:
            y_vals = []
            customdata = []
            hover = []
            for i, pat in enumerate(top.index):
                cnt = gb_dict.get(tuple(pat) + (cat_label,), 0)
                y_vals.append(cnt)
                customdata.append([bool(v) for v in pat] + [cat_label])
                tot = col_totals[i] or 1
                hover.append(
                    f"<b>{cnt:,}</b> NEOs "
                    f"({100.0*cnt/tot:.0f} % of this column)<br>"
                    f"Category: <b>{cat_label}</b><br>"
                    f"Pattern: {included_per_pat[i]}"
                )

            # Append the Mixed cell for this category.  Click sentinel
            # (all-False bool tuple) is consistent with the pattern path.
            if add_mixed_col:
                mc = mixed_cat_counts.get(cat_label, 0)
                y_vals.append(mc)
                customdata.append([False] * src_count + [cat_label])
                pct = (100.0 * mc / mixed_count) if mixed_count else 0
                hover.append(
                    f"<b>{mc:,}</b> NEOs ({pct:.0f} % of Mixed)<br>"
                    f"Category: <b>{cat_label}</b><br>"
                    f"Aggregate of 2–4-source disagreements"
                )

            # Append the Rare cell for this category.  customdata's
            # trailing "rare" element distinguishes it from a regular
            # overlay segment (length 7) in the click handler.
            if add_rare_col:
                rc = rare_cat_counts.get(cat_label, 0)
                y_vals.append(rc)
                customdata.append(
                    [False] * src_count + [cat_label, "rare"])
                pct = (100.0 * rc / rare_count) if rare_count else 0
                hover.append(
                    f"<b>{rc:,}</b> NEOs ({pct:.0f} % of Rare)<br>"
                    f"Category: <b>{cat_label}</b><br>"
                    f"Aggregate of patterns ranked &gt; {top_n}"
                )

            if not any(y_vals):
                continue
            fig.add_trace(go.Bar(
                name=cat_label,
                x=list(range(n_cols)),
                y=y_vals,
                marker=dict(color=palette.get(cat_label, "#888888"),
                            line=dict(width=0)),
                customdata=customdata,
                hovertext=hover,
                hoverinfo="text",
                showlegend=True,
            ), row=1, col=1)

    # Bottom: dot matrix. Filled dots = source is in pattern; empty
    # gray dots = source is not. One Scatter trace for all dots; one
    # Scatter trace (with None separators) for the connecting lines.
    dot_x, dot_y, dot_color = [], [], []
    line_x, line_y = [], []
    for i, pat in enumerate(top.index):
        for j, inc in enumerate(pat):
            dot_x.append(i)
            dot_y.append(j)
            dot_color.append("#5b8def" if inc else "#444")
        filled = [j for j, inc in enumerate(pat) if inc]
        if len(filled) >= 2:
            line_x.extend([i, i, None])
            line_y.extend([min(filled), max(filled), None])

    fig.add_trace(go.Scatter(
        x=line_x, y=line_y,
        mode="lines",
        line=dict(color="#5b8def", width=2),
        hoverinfo="skip",
        showlegend=False,
    ), row=2, col=1)
    fig.add_trace(go.Scatter(
        x=dot_x, y=dot_y,
        mode="markers",
        marker=dict(size=10, color=dot_color,
                    line=dict(width=0)),
        hoverinfo="skip",
        showlegend=False,
    ), row=2, col=1)

    # Subtitle: "showing top N of M patterns; +K NEOs in the rest"
    # "(all-six excluded — see snapshot)" is the standing footnote.
    base_note = "all-six set excluded; see snapshot above"
    if n_patterns > top_n:
        subtitle = (f"Showing top {n} of {n_patterns} disagreement "
                    f"patterns (+{other_total:,} NEOs in "
                    f"{n_patterns - n} rarer patterns; {base_note}). "
                    "Click a bar to filter the table.")
    else:
        subtitle = (f"All {n_patterns} disagreement patterns "
                    f"({base_note}). "
                    "Click a bar to filter the table.")
    if add_mixed_col:
        subtitle += (f" Mixed bin aggregates the "
                     f"{mixed_count:,} multi-source disagreements.")
    if add_rare_col:
        n_rare_patterns = n_patterns - n
        subtitle += (f" Rare bin aggregates {rare_count:,} NEOs across "
                     f"{n_rare_patterns} patterns beyond top-{top_n}.")

    fig.update_xaxes(showticklabels=False, showgrid=False,
                     zeroline=False, range=[-0.6, n_cols - 0.4],
                     row=1, col=1)
    fig.update_xaxes(showticklabels=False, showgrid=False,
                     zeroline=False, range=[-0.6, n_cols - 0.4],
                     row=2, col=1)

    # Label the Mixed / Rare columns on the bottom subplot so the
    # otherwise-dotless columns are identifiable at a glance.
    if add_mixed_col:
        fig.add_annotation(
            x=mixed_x, y=src_count - 0.4,
            xref="x2", yref="y2",
            text="Mixed",
            showarrow=False,
            yshift=12,
            font=dict(size=10, color=fg_neutral),
        )
    if add_rare_col:
        fig.add_annotation(
            x=rare_x, y=src_count - 0.4,
            xref="x2", yref="y2",
            text="Rare",
            showarrow=False,
            yshift=12,
            font=dict(size=10, color=fg_neutral),
        )
    fig.update_yaxes(title_text="NEOs",
                     title_font=dict(color=fg_neutral),
                     tickfont=dict(color=fg_neutral),
                     gridcolor="rgba(150,150,150,0.15)",
                     zeroline=False,
                     row=1, col=1)
    fig.update_yaxes(
        tickmode="array",
        tickvals=list(range(src_count)),
        ticktext=src_labels,
        tickfont=dict(color=fg_neutral, size=11),
        showgrid=False, zeroline=False,
        range=[-0.6, src_count - 0.4],
        row=2, col=1,
    )
    # In overlay mode we need vertical space for both the right-anchored
    # legend and the centered subtitle above the plot area.  Plotly
    # enforces layout.title.y in [0, 1] (paper coordinates inside the
    # plot area), so the trick is to keep the subtitle just below the
    # top edge of the plot area (y=0.98) and push the legend up into
    # the top margin instead.  margin.top grows in overlay mode to make
    # room for the legend; in Pattern mode we keep the original tight
    # 22-px margin.
    margin_top = 70 if is_overlay else 22
    legend_y   = 1.22 if is_overlay else 1.04

    fig.update_layout(
        height=int(height),
        margin=dict(l=8, r=8, t=margin_top, b=8),
        paper_bgcolor="rgba(0,0,0,0)",
        plot_bgcolor="rgba(0,0,0,0)",
        # Show the legend only in overlay mode -- the default "Pattern"
        # path has one trace and no useful legend entries.
        showlegend=is_overlay,
        legend=dict(
            orientation="h",
            yanchor="bottom", y=legend_y,
            xanchor="right",  x=1.0,
            font=dict(size=9, color=fg_neutral),
            bgcolor="rgba(0,0,0,0)",
            itemclick=False, itemdoubleclick=False,
        ),
        # "stack" puts the per-category traces on top of each other so
        # the visible bar geometry matches the Pattern path; "group" is
        # Plotly's default and would render them side-by-side.
        barmode="stack" if is_overlay else "group",
        title=dict(text=subtitle,
                   font=dict(color=fg_neutral, size=11),
                   x=0.5, xanchor="center",
                   y=0.98, yanchor="top"),
    )
    return fig


# Buttons → radios + filter, run entirely in the browser. We tried
# doing this server-side (one callback with the radios as both Input
# AND Output) and observed Dash firing the callback once per Output
# write, with partially-updated radio state. Clientside avoids the
# loop: the browser settles all the props locally in one tick, then
# the server-side update_consensus callback fires once on the new
# Inputs.
#
# Reset → all radios "any", numeric / date inputs cleared, hide_all on.
# Preset → all source radios "include", everything else cleared,
#          hide_all off (so the all-six-agree set surfaces).
#
# Outputs in this order: 6 source radios, 5 class radios, numbered,
# named, 6 numeric ranges × 2, 2 date ranges × 2, hide_all checklist,
# then the 11 additions from commits 2/3/4/6/7/9/10/11/13 (alias,
# disc_by, arc_class, site_class, search, external_target, upset_color,
# upset_mixed, upset_rare, upset_height, overlay_filter Store).
# Total: 30 + 14 = 44 outputs (12 from commits 2-13 + the
# packed-download toggle + the two arc-hr range inputs).
#
# Reset = everything back to defaults including the display radios.
# Preset = the consensus set, with display radios preserved -- the
# user might be exploring the all-six bucket and we shouldn't undo
# their overlay / color / height choices.
app.clientside_callback(
    """
    function(reset_clicks, preset_clicks) {
        const NU = window.dash_clientside.no_update;
        const ctx = window.dash_clientside.callback_context;
        if (!ctx.triggered || ctx.triggered.length === 0) {
            return Array(44).fill(NU);
        }
        const trig = ctx.triggered[0].prop_id.split('.')[0];
        const empty_ranges = Array(16).fill(null);
        if (trig === 'consensus-reset') {
            return [
                'any','any','any','any','any','any',         // 6 source radios
                'any','any','any','any','any',                 // 5 class radios
                'any',                                          // numbered
                'any',                                          // named
                ...empty_ranges,                                // 12 num + 4 date
                ['hide_all'],                                   // consensus-filter
                'any',                                          // alias filter
                '',                                             // disc-by
                'any',                                          // arc-class
                'any',                                          // site-class
                '',                                             // search
                'sbdb',                                         // external target
                'pattern',                                      // upset color
                [],                                             // upset mixed
                [],                                             // upset rare
                '400',                                          // upset height
                null,                                           // overlay store
                [],                                             // packed download toggle
                null, null,                                     // arc-hr min/max
            ];
        }
        if (trig === 'consensus-preset-all') {
            return [
                'include','include','include','include','include','include',
                'any','any','any','any','any',
                'any',
                'any',
                ...empty_ranges,
                [],                                             // consensus-filter
                'any',                                          // alias filter
                '',                                             // disc-by
                'any',                                          // arc-class
                'any',                                          // site-class
                '',                                             // search
                NU, NU, NU, NU, NU,                             // display radios
                null,                                           // overlay store
                NU,                                             // packed download toggle (display choice)
                null, null,                                     // arc-hr min/max
            ];
        }
        return Array(41).fill(NU);
    }
    """,
    Output("consensus-radio-mpc", "value"),
    Output("consensus-radio-mpc_orbits", "value"),
    Output("consensus-radio-cneos", "value"),
    Output("consensus-radio-neocc", "value"),
    Output("consensus-radio-neofixer", "value"),
    Output("consensus-radio-lowell", "value"),
    Output("consensus-class-0",  "value"),
    Output("consensus-class-1",  "value"),
    Output("consensus-class-2",  "value"),
    Output("consensus-class-3",  "value"),
    Output("consensus-class-10", "value"),
    Output("consensus-numbered", "value"),
    Output("consensus-named", "value"),
    Output("consensus-q-min", "value"),
    Output("consensus-q-max", "value"),
    Output("consensus-e-min", "value"),
    Output("consensus-e-max", "value"),
    Output("consensus-i-min", "value"),
    Output("consensus-i-max", "value"),
    Output("consensus-h-min", "value"),
    Output("consensus-h-max", "value"),
    Output("consensus-u_param-min", "value"),
    Output("consensus-u_param-max", "value"),
    Output("consensus-nopp-min", "value"),
    Output("consensus-nopp-max", "value"),
    Output("consensus-first_obs-min", "value"),
    Output("consensus-first_obs-max", "value"),
    Output("consensus-last_obs-min", "value"),
    Output("consensus-last_obs-max", "value"),
    Output("consensus-filter", "value"),
    Output("consensus-alias-filter", "value"),
    Output("consensus-disc-by", "value"),
    Output("consensus-arc-class", "value"),
    Output("consensus-site-class", "value"),
    Output("consensus-search", "value"),
    Output("consensus-external-target", "value"),
    Output("consensus-upset-color", "value"),
    Output("consensus-upset-mixed", "value"),
    Output("consensus-upset-rare", "value"),
    Output("consensus-upset-height", "value"),
    Output("consensus-overlay-filter", "data", allow_duplicate=True),
    Output("consensus-dl-packed", "value"),
    Output("consensus-arc-hr-min", "value"),
    Output("consensus-arc-hr-max", "value"),
    Input("consensus-reset", "n_clicks"),
    Input("consensus-preset-all", "n_clicks"),
    prevent_initial_call=True,
)


# Snapshot stats numbers are clickable shortcuts:
#   * any-six   → clear source radios + hide-all off (full population)
#   * all-six   → all sources Include + hide-all off (the consensus set)
#   * disagrmts → clear source radios + hide-all on  (the Reset state)
# Numeric / class / range filters are NOT cleared here — the user
# might be drilling down (e.g. "show me the disagreement Apollos")
# and we don't want to undo that. For a full reset, the Reset button
# still does its job.
app.clientside_callback(
    """
    function(any_n, all_n, dis_n) {
        const ctx = window.dash_clientside.callback_context;
        if (!ctx.triggered || ctx.triggered.length === 0) {
            return Array(7).fill(window.dash_clientside.no_update);
        }
        const trig = ctx.triggered[0].prop_id.split('.')[0];
        if (trig === 'consensus-snap-any') {
            return ['any','any','any','any','any','any', []];
        }
        if (trig === 'consensus-snap-all') {
            return ['include','include','include','include',
                    'include','include', []];
        }
        if (trig === 'consensus-snap-dis') {
            return ['any','any','any','any','any','any',
                    ['hide_all']];
        }
        return Array(7).fill(window.dash_clientside.no_update);
    }
    """,
    Output("consensus-radio-mpc",        "value", allow_duplicate=True),
    Output("consensus-radio-mpc_orbits", "value", allow_duplicate=True),
    Output("consensus-radio-cneos",      "value", allow_duplicate=True),
    Output("consensus-radio-neocc",      "value", allow_duplicate=True),
    Output("consensus-radio-neofixer",   "value", allow_duplicate=True),
    Output("consensus-radio-lowell",     "value", allow_duplicate=True),
    Output("consensus-filter",           "value", allow_duplicate=True),
    Input("consensus-snap-any", "n_clicks"),
    Input("consensus-snap-all", "n_clicks"),
    Input("consensus-snap-dis", "n_clicks"),
    prevent_initial_call=True,
)


# Click an UpSet bar → snap the source radios to that bar's
# membership pattern. customdata on each bar carries the boolean
# tuple [in_mpc, in_mpc_orbits, in_cneos, in_neocc, in_neofixer,
# in_lowell] so we can map a click straight to filter state without
# re-querying or re-deriving the pattern from x-index.
#
# Also turns hide-all-six off, since the user's intent is "show me
# this exact pattern" and a hide-all filter would just narrow it
# further. allow_duplicate=True because the source radios + filter
# are also written by the buttons clientside_callback.
app.clientside_callback(
    """
    function(clickData, colorBy) {
        const NU = window.dash_clientside.no_update;
        if (!clickData || !clickData.points || !clickData.points[0]) {
            return Array(8).fill(NU);
        }
        const cd = clickData.points[0].customdata;
        // Overlay-mode segments carry [bool_tuple..., category] (length 7);
        // pattern-mode bars carry the bare bool tuple (length 6).
        if (!cd || cd.length < 6) {
            return Array(8).fill(NU);
        }
        const allFalse = cd.slice(0, 6).every(b => !b);
        const lastEl = cd[cd.length - 1];
        const isRare  = allFalse && lastEl === 'rare';
        const isMixed = allFalse && !isRare;
        // The category, when present, sits at cd[6] for both kinds of
        // overlay-mode special-bin click (Mixed length 7, Rare length 8
        // with the "rare" marker trailing).  In Pattern mode Mixed is
        // length 6 and Rare is length 7 with the marker -- no category
        // in either.
        const hasCategoryRare  = isRare  && cd.length === 8;
        const hasCategoryMixed = isMixed && cd.length === 7;
        const hasCategory      = !allFalse && cd.length >= 7 && cd[6];

        // Special-bin click: bool tuple is all-False sentinel.  Don't
        // snap the source radios (that would filter to "in zero
        // sources" = empty table); instead write a mixed_only or
        // rare_only filter to the store, plus the overlay category if
        // the user clicked one of the colored stack segments.
        if (allFalse) {
            const store = isRare ? {rare_only: true} : {mixed_only: true};
            if (hasCategoryRare || hasCategoryMixed) {
                store.category = cd[6];
                store.color_by = colorBy || 'pattern';
            }
            return [NU, NU, NU, NU, NU, NU, NU, store];
        }

        // Pattern bar or overlay segment click: snap source radios to
        // the pattern.  In overlay mode, also write the segment's
        // category to the store so the table-side filter can use it.
        const radios = cd.slice(0, 6).map(b => b ? 'include' : 'exclude');
        const store = hasCategory
            ? {category: cd[6], color_by: colorBy || 'pattern'}
            : null;
        return [...radios, [], store];
    }
    """,
    Output("consensus-radio-mpc",          "value", allow_duplicate=True),
    Output("consensus-radio-mpc_orbits",   "value", allow_duplicate=True),
    Output("consensus-radio-cneos",        "value", allow_duplicate=True),
    Output("consensus-radio-neocc",        "value", allow_duplicate=True),
    Output("consensus-radio-neofixer",     "value", allow_duplicate=True),
    Output("consensus-radio-lowell",       "value", allow_duplicate=True),
    Output("consensus-filter",             "value", allow_duplicate=True),
    Output("consensus-overlay-filter",     "data",  allow_duplicate=True),
    Input("consensus-upset",        "clickData"),
    State("consensus-upset-color",  "value"),
    prevent_initial_call=True,
)


# Clear the overlay filter when the user switches color overlay
# (categories from one overlay don't translate to another) or hits the
# Clear button on the chip.  Both write nulls to the Store.
app.clientside_callback(
    "function(_cb) { return null; }",
    Output("consensus-overlay-filter", "data", allow_duplicate=True),
    Input("consensus-upset-color", "value"),
    prevent_initial_call=True,
)
app.clientside_callback(
    "function(_n) { return null; }",
    Output("consensus-overlay-filter", "data", allow_duplicate=True),
    Input("consensus-overlay-clear", "n_clicks"),
    prevent_initial_call=True,
)


# Chip rendering: when the store is non-null, surface a human-readable
# summary and show the Clear button.  Pure clientside so there's no
# server round-trip per click.
app.clientside_callback(
    """
    function(data) {
        if (!data) return ['', {display: 'none'}];
        const labels = {
            'pattern':     'Pattern',
            'disc_site':   'Discovery site',
            'h_size':      'H mag (size)',
            'year_disc':   'Discovery decade',
            'arc_class':   'Arc length',
            'q_proximity': 'q distance from 1.3',
        };
        const parts = [];
        if (data.mixed_only) parts.push('Mixed (2–4 sources)');
        if (data.rare_only)  parts.push('Rare (rank > 15)');
        if (data.category && data.color_by) {
            const dim = labels[data.color_by] || data.color_by;
            parts.push(dim + ' = ' + data.category);
        }
        const txt = 'Plot filter: ' + parts.join(' ∩ ');
        const show = {display: 'flex', alignItems: 'center',
                      gap: '8px', fontSize: '12px',
                      marginBottom: '8px', minHeight: '20px'};
        return [txt, show];
    }
    """,
    Output("consensus-overlay-chip-text", "children"),
    Output("consensus-overlay-chip",      "style"),
    Input("consensus-overlay-filter",     "data"),
)


# Class radio "Only" → auto-flip the other four classes to "Exc".
# Self-loop is safe here because we only act when the trigger value is
# 'include' (user picked Only). If the trigger comes from one of our
# own writes ('exclude' or 'any'), we return no_update and the chain
# stops. allow_duplicate=True is needed because the same five outputs
# are written by the buttons clientside_callback above.
app.clientside_callback(
    """
    function(v0, v1, v2, v3, v10) {
        const ctx = window.dash_clientside.callback_context;
        if (!ctx.triggered || ctx.triggered.length === 0) {
            return Array(5).fill(window.dash_clientside.no_update);
        }
        if (ctx.triggered[0].value !== 'include') {
            return Array(5).fill(window.dash_clientside.no_update);
        }
        const trig = ctx.triggered[0].prop_id.split('.')[0];
        // Set the picked one to 'include' (no-op echo) and every other
        // class radio to 'exclude'.
        const ids = ['consensus-class-0','consensus-class-1',
                     'consensus-class-2','consensus-class-3',
                     'consensus-class-10'];
        return ids.map(id => id === trig ? 'include' : 'exclude');
    }
    """,
    Output("consensus-class-0",  "value", allow_duplicate=True),
    Output("consensus-class-1",  "value", allow_duplicate=True),
    Output("consensus-class-2",  "value", allow_duplicate=True),
    Output("consensus-class-3",  "value", allow_duplicate=True),
    Output("consensus-class-10", "value", allow_duplicate=True),
    Input("consensus-class-0",  "value"),
    Input("consensus-class-1",  "value"),
    Input("consensus-class-2",  "value"),
    Input("consensus-class-3",  "value"),
    Input("consensus-class-10", "value"),
    prevent_initial_call=True,
)


@app.callback(
    Output("consensus-count", "children"),
    Output("consensus-table", "data"),
    Output("consensus-table", "page_current"),
    Output("consensus-breakdown", "figure"),
    Output("consensus-upset", "figure"),
    Output("consensus-histograms", "figure"),
    Output("consensus-pattern-heatmap", "figure"),
    Input("consensus-radio-mpc", "value"),
    Input("consensus-radio-mpc_orbits", "value"),
    Input("consensus-radio-cneos", "value"),
    Input("consensus-radio-neocc", "value"),
    Input("consensus-radio-neofixer", "value"),
    Input("consensus-radio-lowell", "value"),
    Input("consensus-class-0", "value"),
    Input("consensus-class-1", "value"),
    Input("consensus-class-2", "value"),
    Input("consensus-class-3", "value"),
    Input("consensus-class-10", "value"),
    Input("consensus-numbered", "value"),
    Input("consensus-named", "value"),
    Input("consensus-q-min", "value"),
    Input("consensus-q-max", "value"),
    Input("consensus-e-min", "value"),
    Input("consensus-e-max", "value"),
    Input("consensus-i-min", "value"),
    Input("consensus-i-max", "value"),
    Input("consensus-h-min", "value"),
    Input("consensus-h-max", "value"),
    Input("consensus-u_param-min", "value"),
    Input("consensus-u_param-max", "value"),
    Input("consensus-nopp-min", "value"),
    Input("consensus-nopp-max", "value"),
    Input("consensus-first_obs-min", "value"),
    Input("consensus-first_obs-max", "value"),
    Input("consensus-last_obs-min", "value"),
    Input("consensus-last_obs-max", "value"),
    Input("consensus-filter", "value"),
    Input("consensus-alias-filter", "value"),
    Input("consensus-disc-by", "value"),
    Input("consensus-arc-class", "value"),
    Input("consensus-arc-hr-min", "value"),
    Input("consensus-arc-hr-max", "value"),
    Input("consensus-site-class", "value"),
    Input("consensus-search", "value"),
    Input("consensus-external-target", "value"),
    Input("consensus-upset-color", "value"),
    Input("consensus-upset-mixed", "value"),
    Input("consensus-upset-rare", "value"),
    Input("consensus-upset-height", "value"),
    Input("consensus-overlay-filter", "data"),
)
def update_consensus(r_mpc, r_mpc_orbits, r_cneos, r_neocc, r_neofixer,
                     r_lowell,
                     c_atira, c_aten, c_apollo, c_amor, c_marsx,
                     numbered, named,
                     q_min, q_max, e_min, e_max, i_min, i_max,
                     h_min, h_max, u_min, u_max, nopp_min, nopp_max,
                     first_min, first_max, last_min, last_max,
                     filter_value, alias_filter,
                     disc_by_val, arc_class_val,
                     arc_hr_min_val, arc_hr_max_val,
                     site_class_val,
                     search_term, external_target,
                     upset_color, upset_mixed, upset_rare,
                     upset_height, overlay_filter):
    sources = {
        "mpc": r_mpc, "mpc_orbits": r_mpc_orbits, "cneos": r_cneos,
        "neocc": r_neocc, "neofixer": r_neofixer, "lowell": r_lowell,
    }
    include = [s for s, v in sources.items() if v == "include"]
    exclude = [s for s, v in sources.items() if v == "exclude"]
    classes = {0: c_atira, 1: c_aten, 2: c_apollo, 3: c_amor,
               10: c_marsx}
    class_includes = [c for c, v in classes.items() if v == "include"]
    class_excludes = [c for c, v in classes.items() if v == "exclude"]
    hide_all_agree = "hide_all" in (filter_value or [])
    num_ranges = {
        "q":       (q_min, q_max),
        "e":       (e_min, e_max),
        "i":       (i_min, i_max),
        "h":       (h_min, h_max),
        "u_param": (u_min, u_max),
        "nopp":    (nopp_min, nopp_max),
    }
    date_ranges = {
        "first_obs": (first_min, first_max),
        "last_obs":  (last_min, last_max),
    }

    show_mixed = "show" in (upset_mixed or [])
    show_rare = "show" in (upset_rare or [])
    try:
        upset_height_px = int(upset_height) if upset_height else 400
    except (TypeError, ValueError):
        upset_height_px = 400
    # Whitelist guard so a bad cookie / hand-edited URL can't blow
    # up the figure with absurd values.
    if not 120 <= upset_height_px <= 1200:
        upset_height_px = 400

    print(f"[consensus] inc={include!r} exc={exclude!r} "
          f"cinc={class_includes!r} cexc={class_excludes!r} "
          f"num={numbered!r} named={named!r} "
          f"hide_all={hide_all_agree} upset_color={upset_color!r} "
          f"show_mixed={show_mixed} trig={ctx.triggered_id}",
          flush=True)

    # Whitelist-validate the alias value so a bad cookie can't
    # interpolate arbitrary text into the SQL.
    alias_val = alias_filter if alias_filter in ("is", "has") else "any"
    arc_class_safe = (arc_class_val
                      if arc_class_val in ("lt3h", "3to6h", "6to12h",
                                           "12hto1d", "1to30d",
                                           "30dto1y", "ge1y")
                      else "any")
    site_class_safe = (site_class_val
                       if site_class_val in ("single", "multi")
                       else "any")

    try:
        df, n_total = _consensus_query(
            include, exclude,
            hide_all_agree=hide_all_agree,
            class_includes=class_includes,
            class_excludes=class_excludes,
            numbered=numbered,
            named=named,
            num_ranges=num_ranges,
            date_ranges=date_ranges,
            alias=alias_val,
            search=search_term,
            disc_by=disc_by_val,
            arc_class=arc_class_safe,
            arc_hr_min=arc_hr_min_val,
            arc_hr_max=arc_hr_max_val,
            site_class=site_class_safe,
        )
    except Exception as e:
        empty = pd.DataFrame()
        return (f"Query failed: {type(e).__name__}: {e}", [], 0,
                _build_breakdown_figure(empty),
                _build_upset_figure(empty, color_by=upset_color,
                                    show_mixed=show_mixed,
                                    show_rare=show_rare,
                                    height=upset_height_px),
                _build_histograms_figure(empty),
                _build_pattern_heatmap_figure(empty))
    print(f"[consensus] -> n_total={n_total} returned_rows={len(df)}",
          flush=True)

    # Apply the click-derived overlay filter to the table df (the
    # plots stay as context — only the table narrows).  Two
    # dimensions, either or both can be active:
    #   mixed_only: keep only rows in 2-4 sources (n_src ∈ {2,3,4})
    #   category:   keep only rows whose overlay-category equals
    #               filter_category, using the SAME color_by that
    #               was active when the user clicked (stored in the
    #               click handler so a later color_by change doesn't
    #               misinterpret the stored category — though we
    #               clear the store on color_by change anyway).
    of = overlay_filter or {}
    filter_mixed = bool(of.get("mixed_only"))
    filter_rare = bool(of.get("rare_only"))
    filter_cat = of.get("category")
    filter_cb = of.get("color_by")
    if (filter_mixed or filter_rare or filter_cat) and not df.empty:
        bool_cols = ["in_mpc", "in_mpc_orbits", "in_cneos",
                     "in_neocc", "in_neofixer", "in_lowell"]
        keep = pd.Series(True, index=df.index)
        if filter_mixed:
            n_src = df[bool_cols].sum(axis=1)
            keep &= (n_src >= 2) & (n_src <= 4)
        if filter_rare:
            # Rare = rows whose source pattern is NOT in the top-15 of
            # the current disagreement view AND not all-six.  Replicate
            # the same pat_counts / top_n selection the figure builder
            # uses so the two stay in lockstep.
            pat_counts = (df.groupby(bool_cols, sort=False)
                            .size()
                            .sort_values(ascending=False))
            pat_counts = pat_counts.drop(
                index=(True,) * len(bool_cols),
                errors="ignore")
            top_patterns = set(pat_counts.head(15).index)
            row_tuples = df[bool_cols].apply(tuple, axis=1)
            keep &= ~row_tuples.isin(top_patterns)
            # Drop the all-six rows too (Rare is a disagreement-set
            # concept; all-six is reported in the snapshot line).
            keep &= row_tuples != (True,) * len(bool_cols)
        if filter_cat and filter_cb:
            cats = _upset_overlay_categories(df, filter_cb)
            if cats is not None:
                keep &= (cats == filter_cat)
        df = df[keep]
        # Recompute the total so the count text reflects the
        # post-filter set instead of the pre-filter SQL count.
        n_total = len(df)
        print(f"[consensus] overlay filter applied: "
              f"mixed={filter_mixed} rare={filter_rare} "
              f"cat={filter_cat!r} cb={filter_cb!r} -> {n_total} rows",
              flush=True)

    if n_total == 0:
        count_text = "No NEOs match the selection."
    elif n_total <= len(df):
        count_text = f"{n_total:,} matching NEOs"
    else:
        count_text = (f"{n_total:,} matching NEOs "
                      f"(showing first {len(df):,}; "
                      f"narrow the selection to see them all)")
    if hide_all_agree:
        count_text += ("  (only showing objects that do not appear in "
                       "all lists)")

    return (count_text,
            _format_table_rows(df, external_target=external_target),
            0,
            _build_breakdown_figure(df),
            _build_upset_figure(df, color_by=upset_color,
                                show_mixed=show_mixed,
                                show_rare=show_rare,
                                height=upset_height_px),
            _build_histograms_figure(df),
            _build_pattern_heatmap_figure(df))


def _load_nea_txt_lookup():
    """Load NEA.txt and build {unpacked_or_permid → original_line}.

    Loaded once at app startup. NEA.txt updates daily; the rnd Dash
    process restarts daily after the 06:00 MST refresh, so this
    snapshot is fresh enough for the download path. Returns {} if
    NEA.txt isn't present (graceful: download buttons emit a stub).
    """
    path = os.path.join(_APP_DIR, ".nea_raw.txt")
    if not os.path.exists(path):
        return {}
    try:
        from mpc_designation import unpack as _unpack
    except ImportError:
        return {}
    cache = {}
    with open(path) as f:
        for line in f:
            packed = line[0:7].rstrip()
            if not packed:
                continue
            try:
                key = _unpack(packed)
            except Exception:
                continue
            cache[key] = line.rstrip("\n")
    return cache


_NEA_TXT_LOOKUP = _load_nea_txt_lookup() if _RND else {}


def _nea_txt_line(primary_desig, permid):
    """Look up the NEA.txt line for a row, by permid first (numbered)
    then by primary_desig (unnumbered). Returns None if not in NEA.txt."""
    if permid and permid in _NEA_TXT_LOOKUP:
        return _NEA_TXT_LOOKUP[permid]
    return _NEA_TXT_LOOKUP.get(primary_desig)


@app.callback(
    Output("consensus-download", "data", allow_duplicate=True),
    Input("consensus-btn-download-desigs", "n_clicks"),
    State("consensus-table", "data"),
    State("consensus-dl-packed", "value"),
    prevent_initial_call=True,
)
def download_consensus_designations(_n, rows, packed_choice):
    if not rows:
        raise PreventUpdate
    packed = bool(packed_choice) and "packed" in packed_choice
    if not packed:
        text = "\n".join(r.get("primary_desig", "") for r in rows) + "\n"
        filename = "neo_consensus_designations.txt"
    else:
        # Packed form: packed-permanent for numbered NEOs, packed-
        # provisional for unnumbered.  permid in the table data is
        # already a string ("99942") or ""; pack_designation handles
        # the encoding (zero-pad up to 99999, base62-style for
        # 100000-619999, tilde-encoded for >= 620000).  Fall back to
        # the row's packed_desig when no permid is present.
        from lib.mpc_convert import pack_designation
        out_lines = []
        for r in rows:
            permid = (r.get("permid") or "").strip()
            if permid:
                out_lines.append(pack_designation(permid))
            else:
                # Unnumbered -> packed provisional from the cached row.
                out_lines.append((r.get("packed_desig") or "").strip())
        text = "\n".join(out_lines) + "\n"
        filename = "neo_consensus_designations_packed.txt"
    return dict(content=text, filename=filename)


@app.callback(
    Output("consensus-download", "data", allow_duplicate=True),
    Input("consensus-btn-download-nea", "n_clicks"),
    State("consensus-table", "data"),
    prevent_initial_call=True,
)
def download_consensus_nea(_n, rows):
    if not rows:
        raise PreventUpdate
    if not _NEA_TXT_LOOKUP:
        return dict(content="# NEA.txt cache not loaded "
                            "(.nea_raw.txt missing)\n",
                    filename="neo_consensus_nea_subset.txt")

    lines = []
    n_skipped = 0
    for r in rows:
        line = _nea_txt_line(r.get("primary_desig"), r.get("permid") or None)
        if line:
            lines.append(line)
        else:
            n_skipped += 1
    body = "\n".join(lines)
    if body:
        body += "\n"
    if n_skipped:
        header = (f"# {n_skipped} of {len(rows):,} displayed rows were "
                  f"not in MPC's NEA.txt and were skipped. The remaining "
                  f"{len(lines):,} rows below are verbatim NEA.txt lines."
                  f"\n# (Skipped rows include A/-prefix asteroids, "
                  f"non-MPC objects, and recent objects MPC has not yet "
                  f"published in NEA.txt.)\n")
        body = header + body
    return dict(content=body, filename="neo_consensus_nea_subset.txt")


# ---------------------------------------------------------------------------
# Station Report tab — query, render, downloads
# ---------------------------------------------------------------------------
# In-memory cache of the most-recently-fetched station report so the
# download callbacks don't re-query.  The disk cache in
# lib.station_report handles cross-session persistence; this dict
# avoids a re-load even within the same session.
_station_last_result = {"site": None, "df": None}


def _build_station_table(df, table_id_suffix):
    """Render a per-(year × class) breakdown DataFrame as a DataTable."""
    if df is None or df.empty:
        return html.Div("(no rows)", className="subtext",
                        style={"fontSize": "13px",
                               "fontStyle": "italic"})
    columns = [
        {"name": "Year",         "id": "obs_year"},
        {"name": "Orbit class",  "id": "orbit_class"},
        {"name": "Obs",          "id": "obs_count",
         "type": "numeric",
         "format": {"specifier": ","}},
        {"name": "Tracklets",    "id": "tracklet_count",
         "type": "numeric",
         "format": {"specifier": ","}},
        {"name": "Objects",      "id": "object_count",
         "type": "numeric",
         "format": {"specifier": ","}},
        {"name": "Discovery obs", "id": "discovery_obs",
         "type": "numeric",
         "format": {"specifier": ","}},
        {"name": "Discovered objects", "id": "discovery_objects",
         "type": "numeric",
         "format": {"specifier": ","}},
    ]
    return dash_table.DataTable(
        id=f"station-table-{table_id_suffix}",
        data=df.to_dict("records"),
        columns=columns,
        page_size=50,
        sort_action="native",
        filter_action="native",
        style_table={"overflowX": "auto"},
        style_cell={
            "fontFamily": "sans-serif",
            "fontSize": "12px",
            "padding": "4px 8px",
            "textAlign": "left",
            "backgroundColor": "transparent",
            "color": "inherit",
            "borderColor": "var(--hr-color, #ccc)",
        },
        style_cell_conditional=[
            {"if": {"column_id": c}, "textAlign": "right"}
            for c in ["obs_count", "tracklet_count", "object_count",
                      "discovery_obs", "discovery_objects"]
        ],
        style_header={
            "fontWeight": "600",
            "backgroundColor": "var(--paper-bg, #f5f5f5)",
            "color": "inherit",
            "borderBottom": "2px solid var(--hr-color, #999)",
        },
        style_filter={
            "backgroundColor": "transparent",
            "color": "inherit",
        },
    )


@app.callback(
    Output("station-summary", "children"),
    Output("station-neo-table", "children"),
    Output("station-non-neo-table", "children"),
    Input("station-run-btn", "n_clicks"),
    State("station-site", "value"),
    State("station-date-start", "value"),
    State("station-date-end", "value"),
    prevent_initial_call=True,
)
def _run_station_report(_n_clicks, site, date_start, date_end):
    if not site or not site.strip():
        return ("Please enter a site code (e.g. V00).", "", "")
    site = site.strip().upper()
    try:
        df = fetch_station_report(
            site,
            date_start or None,
            date_end or None,
        )
    except Exception as exc:
        return (f"Query failed: {exc}", "", "")

    _station_last_result["site"] = site
    _station_last_result["df"] = df

    if df.empty:
        return (f"No observations found for site {site}.", "", "")

    neo_df, non_neo_df = _split_station_neo(df)
    total = _summarize_station(df)
    neo = _summarize_station(neo_df)
    non_neo = _summarize_station(non_neo_df)

    summary = (
        f"Site {site} — {total['obs_count']:,} obs, "
        f"NEO obs {neo['obs_count']:,} "
        f"({neo['discovery_obs']:,} discovery), "
        f"non-NEO obs {non_neo['obs_count']:,} "
        f"({non_neo['discovery_obs']:,} discovery). "
        f"Span {total['year_min']}–{total['year_max']}."
    )
    return (summary,
            _build_station_table(neo_df, "neo"),
            _build_station_table(non_neo_df, "non-neo"))


@app.callback(
    Output("station-neo-dl", "data"),
    Input("station-neo-dl-btn", "n_clicks"),
    prevent_initial_call=True,
)
def _station_neo_dl(_n):
    if _station_last_result["df"] is None:
        raise PreventUpdate
    neo_df, _ = _split_station_neo(_station_last_result["df"])
    site = _station_last_result["site"]
    return send_data_frame(
        neo_df.to_csv, f"station_report_{site}_neo.csv", index=False)


@app.callback(
    Output("station-non-neo-dl", "data"),
    Input("station-non-neo-dl-btn", "n_clicks"),
    prevent_initial_call=True,
)
def _station_non_neo_dl(_n):
    if _station_last_result["df"] is None:
        raise PreventUpdate
    _, non_neo_df = _split_station_neo(_station_last_result["df"])
    site = _station_last_result["site"]
    return send_data_frame(
        non_neo_df.to_csv,
        f"station_report_{site}_non_neo.csv", index=False)


# ---------------------------------------------------------------------------
# Follow-up Comparison callbacks (Phase 1)
# ---------------------------------------------------------------------------

# Cache the per-site follow-up NEO counts keyed by (year-range, window,
# precovery flag) so the map, bar chart, dropdown, and download don't
# all recompute. Tiny DataFrame; not worth invalidating.
_FUC_COUNT_CACHE = {}

_FUC_TYPE_COLOR = {
    "optical":     "#1f77b4",
    "satellite":   "#d62728",
    "radar":       "#9467bd",
    "occultation": "#2ca02c",
    "roving":      "#ff7f0e",
}

_FUC_NEO_ACTIVE_SET = None

_FUC_METRIC_LABEL = {
    "neos":         "NEOs",
    "tracklets":    "tracklets",
    "observations": "observations",
}


def _fuc_metric_column(window_days, precovery_mode, metric):
    """Map (window, mode, metric) → APPARITION_SQL pre-aggregated
    column name. Used for metric in (tracklets, observations);
    NEOs is computed separately from row counts."""
    suffix = "post" if precovery_mode == "post_only" else "any"
    prefix = "n_trk" if metric == "tracklets" else "n_obs"
    return f"{prefix}_{suffix}_{int(window_days)}"


def _fuc_neo_active_codes():
    """Set of station codes that ever submitted NEO astrometry within
    a discovery apparition (i.e. appear in df_apparition). Cached
    once — df_apparition is loaded once at startup and stable."""
    global _FUC_NEO_ACTIVE_SET
    if _FUC_NEO_ACTIVE_SET is None:
        if df_apparition is None:
            return set()
        _FUC_NEO_ACTIVE_SET = set(
            df_apparition["station_code"].dropna().unique())
    return _FUC_NEO_ACTIVE_SET


def _fuc_apply_sites_filter(obs_df, sites_filter):
    """Restrict obscodes to NEO-active stations if requested."""
    if sites_filter == "neo_active":
        active = _fuc_neo_active_codes()
        if active:
            return obs_df[obs_df["obscode"].isin(active)]
    return obs_df


_FUC_DEPTH_COL = {
    "mean_sigma":  "limit_mean_plus_sigma",
    "median_mad":  "limit_median_plus_mad",
    "pct95":       "pct95_v_mag",
}


def _fuc_apply_depth_filter(obs_df, depth_stat, depth_range):
    """Restrict obscodes to those whose depth statistic falls inside
    the slider range. Sites without published mag stats (insufficient
    obs, all bands unknown, etc.) are kept by default — "unknown"
    isn't the same as "shallow"."""
    if not depth_range or depth_stat not in _FUC_DEPTH_COL:
        return obs_df
    lo, hi = float(depth_range[0]), float(depth_range[1])
    # If the slider is at the full extent, no filtering is needed.
    if lo <= 14.001 and hi >= 23.999:
        return obs_df
    if df_site_mag_stats is None or df_site_mag_stats.empty:
        return obs_df
    col = _FUC_DEPTH_COL[depth_stat]
    stats = df_site_mag_stats[["station_code", col]].dropna()
    keep_codes = set(stats[stats[col].between(lo, hi)]["station_code"])
    no_data_codes = (set(obs_df["obscode"])
                     - set(df_site_mag_stats["station_code"]))
    return obs_df[obs_df["obscode"].isin(keep_codes | no_data_codes)]


def _fuc_merge_view_state(prev, relayout):
    """Merge new relayoutData keys into the cumulative view state.
    Plotly fires partial updates — modebar zoom-in sends only
    geo.projection.scale, pan sends only geo.center.{lon,lat},
    drag-zoom sends both axis ranges. We accumulate so a partial
    update combines with whatever was already known.

    Important: when scale or center changes WITHOUT new axis
    ranges in the same event, the cached lon/lat ranges are
    stale (they describe the prior viewport, not the new one).
    Invalidate them so bbox derivation falls back to center +
    scale — approximate but at least current. Otherwise a
    drag-zoom followed by a modebar zoom-out would keep filtering
    against the old tight rectangle and drop sites that are now
    well inside the visible area."""
    state = dict(prev or {})
    if not isinstance(relayout, dict):
        return state

    new_lon_range = relayout.get("geo.lonaxis.range")
    new_lat_range = relayout.get("geo.lataxis.range")
    has_new_ranges = bool(
        new_lon_range and len(new_lon_range) == 2
        and new_lat_range and len(new_lat_range) == 2)
    has_scale_or_center = (
        "geo.projection.scale" in relayout
        or "geo.center.lon" in relayout
        or "geo.center.lat" in relayout)

    if has_scale_or_center and not has_new_ranges:
        state.pop("lon_range", None)
        state.pop("lat_range", None)

    if new_lon_range and len(new_lon_range) == 2:
        state["lon_range"] = [float(new_lon_range[0]),
                              float(new_lon_range[1])]
    if new_lat_range and len(new_lat_range) == 2:
        state["lat_range"] = [float(new_lat_range[0]),
                              float(new_lat_range[1])]
    if "geo.center.lon" in relayout:
        state["center_lon"] = float(relayout["geo.center.lon"])
    if "geo.center.lat" in relayout:
        state["center_lat"] = float(relayout["geo.center.lat"])
    if "geo.projection.scale" in relayout:
        state["scale"] = float(relayout["geo.projection.scale"])
    return state


def _fuc_bbox_from_state(state):
    """Best-effort viewport bbox from cumulative view state.
    Returns (lon_min, lon_max, lat_min, lat_max) or None.
    Lon/lat ranges (when present from equirectangular / mercator /
    miller) are exact; otherwise we project center + scale linearly
    to a rectangle (approximate for non-rectangular projections).

    Plotly's projection.scale=1 means the entire data range fits, so
    half-widths at scale=s are 180/s in lon and 90/s in lat. Earlier
    versions used half of that (90/s and 45/s), which under-sized the
    bbox by 4× in area — sites well inside the actual visible map
    (notably I52 when the center had drifted) silently fell out of
    the top-N. We also normalize for antimeridian wrap so the lon
    mask in _fuc_apply_bbox can use its OR branch when the visible
    area straddles ±180°."""
    if not state or not isinstance(state, dict):
        return None
    lon_range = state.get("lon_range")
    lat_range = state.get("lat_range")
    if lon_range and lat_range:
        return (lon_range[0], lon_range[1],
                lat_range[0], lat_range[1])
    lon_c = state.get("center_lon")
    lat_c = state.get("center_lat")
    scale = state.get("scale")
    if (lon_c is None or lat_c is None
            or not scale or scale <= 1.0):
        # At scale ≤ 1 the whole world is visible; no bbox filter
        # is needed (and the wrap math below stops being well-
        # defined).
        return None
    lon_w = 180.0 / scale
    lat_w = 90.0 / scale
    lat_min = max(-90.0, lat_c - lat_w)
    lat_max = min(90.0, lat_c + lat_w)
    lon_min = lon_c - lon_w
    lon_max = lon_c + lon_w
    # Encode antimeridian wrap as lon_min > lon_max so the OR branch
    # in _fuc_apply_bbox kicks in.
    if lon_min < -180:
        lon_min += 360
    elif lon_max > 180:
        lon_max -= 360
    return (lon_min, lon_max, lat_min, lat_max)


def _fuc_apply_bbox(obs_df, bbox):
    """Filter obscodes to those whose lat/lon fall within bbox."""
    if bbox is None:
        return obs_df
    lon_min, lon_max, lat_min, lat_max = bbox
    # Longitude wraps; handle both straightforward and crossed-180
    # cases. (Most projections give us a non-wrapping range.)
    if lon_min <= lon_max:
        lon_mask = obs_df["longitude_180"].between(lon_min, lon_max)
    else:
        lon_mask = ((obs_df["longitude_180"] >= lon_min)
                    | (obs_df["longitude_180"] <= lon_max))
    lat_mask = obs_df["latitude"].between(lat_min, lat_max)
    return obs_df[lon_mask & lat_mask]


def _fuc_followup_counts(year_range, window_days, precovery_mode,
                         metric="neos", time_scope="apparition"):
    """Per-site follow-up activity at the chosen metric and time scope.

    time_scope:
      "apparition" — only obs within ±200 d of discovery (uses
        apparition_cache; obeys window_days + precovery_mode).
      "all_time"   — all-time per-(NEO × station) totals (uses
        lifetime_cache; window/precovery ignored).
      "recovery"   — lifetime totals minus the apparition window;
        only stations with last_obs > disc + 200 d qualify.

    metric:
      "neos"         → distinct NEO designations
      "tracklets"    → sum of tracklet counts
      "observations" → sum of obs counts

    Always: site != discovery site, NEO discovered in `year_range`."""
    metric = metric or "neos"
    time_scope = time_scope or "apparition"
    key = (tuple(year_range), int(window_days), str(precovery_mode),
           str(metric), str(time_scope))
    cached = _FUC_COUNT_CACHE.get(key)
    if cached is not None:
        return cached
    if df is None:
        return pd.DataFrame(columns=["station_code", "n_followup"])

    if time_scope == "apparition":
        result = _fuc_counts_apparition(
            year_range, window_days, precovery_mode, metric)
    elif time_scope == "all_time":
        result = _fuc_counts_lifetime(year_range, metric,
                                      recovery_only=False)
    else:  # "recovery"
        result = _fuc_counts_lifetime(year_range, metric,
                                      recovery_only=True)
    _FUC_COUNT_CACHE[key] = result
    return result


def _fuc_counts_apparition(year_range, window_days, precovery_mode,
                           metric):
    """Discovery-apparition counts from the apparition cache."""
    if df_apparition is None:
        return pd.DataFrame(columns=["station_code", "n_followup"])
    y0, y1 = year_range
    eligible = df[(df["disc_year"] >= y0) & (df["disc_year"] <= y1)]
    disc_station = eligible.set_index("designation")["station_code"]
    app = df_apparition[
        df_apparition["designation"].isin(disc_station.index)].copy()
    app["disc_station"] = app["designation"].map(disc_station)
    fu = app[app["station_code"] != app["disc_station"]]

    if metric in ("tracklets", "observations"):
        col = _fuc_metric_column(window_days, precovery_mode, metric)
        if col in fu.columns:
            counts = (fu.groupby("station_code")[col].sum()
                      .reset_index(name="n_followup"))
            return counts[counts["n_followup"] > 0]

    w = int(window_days)
    if precovery_mode == "include":
        fu = fu[
            fu["days_from_disc"].between(-w, w)
            | fu["post_disc_days"].between(0, w)
        ]
    else:
        fu = fu[fu["post_disc_days"].between(0, w)]

    return (fu.groupby("station_code")["designation"].nunique()
            .reset_index(name="n_followup"))


def _fuc_counts_lifetime(year_range, metric, recovery_only):
    """All-time (or recovery-only) counts from the lifetime cache.

    For tracklets/observations in recovery-only mode, we subtract the
    apparition cache's n_trk_any_200 / n_obs_any_200 from the lifetime
    totals so the result is "tracklets/obs occurring outside ±200d of
    discovery". For NEOs, we just filter to (NEO × station) rows where
    last_obs > disc + 200d."""
    if df_lifetime is None:
        return pd.DataFrame(columns=["station_code", "n_followup"])
    y0, y1 = year_range
    eligible = df[(df["disc_year"] >= y0) & (df["disc_year"] <= y1)]
    disc_station = eligible.set_index("designation")["station_code"]
    life = df_lifetime[
        df_lifetime["designation"].isin(disc_station.index)].copy()
    life["disc_station"] = life["designation"].map(disc_station)
    fu = life[life["station_code"] != life["disc_station"]]

    if recovery_only:
        fu = fu[fu["days_to_last_obs"] > 200.0]
        if fu.empty:
            return pd.DataFrame(columns=["station_code", "n_followup"])
        if metric in ("tracklets", "observations"):
            # Subtract apparition contributions so we get tracklets/obs
            # that occurred OUTSIDE the apparition window.
            ap_col = ("n_trk_any_200" if metric == "tracklets"
                      else "n_obs_any_200")
            tot_col = ("n_tracklets_total" if metric == "tracklets"
                       else "n_obs_total")
            if (df_apparition is not None
                    and ap_col in df_apparition.columns):
                ap = df_apparition[["designation", "station_code",
                                    ap_col]]
                fu = fu.merge(ap, on=["designation", "station_code"],
                              how="left")
                fu[ap_col] = fu[ap_col].fillna(0)
                fu["recovery_metric"] = fu[tot_col] - fu[ap_col]
                fu = fu[fu["recovery_metric"] > 0]
                counts = (fu.groupby("station_code")["recovery_metric"]
                          .sum().reset_index(name="n_followup"))
                return counts
            # Fallback: use total (over-counts apparition contributions)
            counts = (fu.groupby("station_code")[tot_col]
                      .sum().reset_index(name="n_followup"))
            return counts
        # NEOs in recovery-only: distinct designations per station
        return (fu.groupby("station_code")["designation"].nunique()
                .reset_index(name="n_followup"))

    # All time
    if metric == "tracklets":
        return (fu.groupby("station_code")["n_tracklets_total"]
                .sum().reset_index(name="n_followup"))
    if metric == "observations":
        return (fu.groupby("station_code")["n_obs_total"]
                .sum().reset_index(name="n_followup"))
    return (fu.groupby("station_code")["designation"].nunique()
            .reset_index(name="n_followup"))


@app.callback(
    Output("fuc-site-select", "options"),
    Input("fuc-year-range", "value"),
    Input("fuc-window", "value"),
    Input("fuc-precovery", "value"),
    Input("fuc-metric", "value"),
    Input("fuc-time-scope", "value"),
    Input("fuc-depth-stat", "value"),
    Input("fuc-depth-range", "value"),
)
def _fuc_site_options(year_range, window_days, precovery_mode, metric,
                      time_scope, depth_stat, depth_range):
    counts = _fuc_followup_counts(
        year_range, window_days, precovery_mode, metric, time_scope)
    obs = load_obscodes()
    obs = _fuc_apply_depth_filter(obs, depth_stat, depth_range)
    merged = counts.merge(
        obs[["obscode", "name"]], left_on="station_code",
        right_on="obscode", how="inner")
    merged = merged.sort_values("n_followup", ascending=False)
    unit = _FUC_METRIC_LABEL.get(metric or "neos", "NEOs")
    return [
        {"label": f"{row.station_code} — {row.name or '(unnamed)'} "
                  f"({int(row.n_followup):,} {unit})",
         "value": row.station_code}
        for row in merged.itertuples()
    ]


def _window_label(window_days):
    return {1: "1 d", 7: "1 wk", 29: "1 lunation",
            100: "100 d", 200: "200 d"}.get(int(window_days),
                                            f"{window_days} d")


def _fuc_axis(which, show_grid, clamp, grid_color):
    """Build a Scattergeo lataxis/lonaxis dict honoring the
    Graticule control. `clamp` lets the existing ±65/+80 latitude
    cap stay in place for projections that benefit from it."""
    out = {}
    if which == "lat" and clamp:
        out["range"] = [-65, 80]
    if show_grid:
        out["showgrid"] = True
        out["gridcolor"] = grid_color
        out["gridwidth"] = 0.5
        out["dtick"] = 30
    return out


@app.callback(
    Output("fuc-world-map", "figure"),
    Input("fuc-year-range", "value"),
    Input("fuc-window", "value"),
    Input("fuc-precovery", "value"),
    Input("fuc-metric", "value"),
    Input("fuc-site-type", "value"),
    Input("fuc-sites-filter", "value"),
    Input("fuc-projection", "value"),
    Input("fuc-graticule", "value"),
    Input("fuc-cscale", "value"),
    Input("fuc-colormap", "value"),
    Input("fuc-time-scope", "value"),
    Input("fuc-depth-stat", "value"),
    Input("fuc-depth-range", "value"),
    Input("theme-toggle", "value"),
    Input("plot-height", "value"),
)
def _fuc_render_map(year_range, window_days, precovery_mode, metric,
                    site_type, sites_filter, projection, graticule,
                    cscale, colormap, time_scope,
                    depth_stat, depth_range, theme_name, ph):
    t = theme(theme_name or "light")
    height = max(int(ph), 400) if ph else 900
    obs = load_obscodes()
    if obs is None or obs.empty:
        return _empty_figure("Obscodes not loaded", t, height)
    if site_type and site_type != "all":
        obs = obs[obs["observations_type"] == site_type]
    obs = _fuc_apply_sites_filter(obs, sites_filter)
    obs = _fuc_apply_depth_filter(obs, depth_stat, depth_range)
    counts = _fuc_followup_counts(
        year_range, window_days, precovery_mode, metric, time_scope)
    merged = obs.merge(
        counts, left_on="obscode", right_on="station_code", how="left")
    merged["n_followup"] = merged["n_followup"].fillna(0).astype(int)
    metric_label = _FUC_METRIC_LABEL.get(metric or "neos", "NEOs")
    scope_title = {
        "apparition": f"window {_window_label(window_days)}",
        "all_time":   "all time",
        "recovery":   "recovery (>200 d post-discovery)",
    }.get(time_scope or "apparition",
          f"window {_window_label(window_days)}")

    bg = t["plot"]
    land = "#2a2a2a" if theme_name == "dark" else "#f0f0f0"
    coast = "#666" if theme_name == "dark" else "#999"

    fig = go.Figure()

    inactive = merged[merged["n_followup"] == 0]
    if not inactive.empty:
        fig.add_trace(go.Scattergeo(
            lon=inactive["longitude_180"],
            lat=inactive["latitude"],
            text=inactive.apply(
                lambda r: f"<b>{r['obscode']}</b> — "
                          f"{r['name'] or '(unnamed)'}<br>"
                          f"Type: {r['observations_type']}<br>"
                          f"No follow-up {metric_label} in window",
                axis=1),
            hovertemplate="%{text}<extra></extra>",
            mode="markers",
            name=f"no follow-up ({len(inactive):,})",
            marker=dict(
                size=4,
                color=("rgba(180,180,180,0.5)" if theme_name == "dark"
                       else "rgba(120,120,120,0.45)"),
                line=dict(width=0),
            ),
            showlegend=True,
        ))

    # Sites with ≥1 follow-up — colored by NEO count with a single
    # colorbar. Uniform marker size so small contributors aren't
    # buried under the giants. Both cmin and cmax track the data
    # so the colorscale uses its full range whatever the filter is.
    # Sort ASCENDING by n_followup so Plotly draws the most
    # productive sites last → on top → never occluded by smaller
    # neighbors.
    active = merged[merged["n_followup"] > 0].sort_values("n_followup")
    if not active.empty:
        n = active["n_followup"].astype(float)
        if cscale == "log":
            vals = np.log10(n)
            cmin = float(vals.min())
            cmax = float(vals.max())
            # Decade ticks within [cmin, cmax], plus the endpoints
            # if they don't coincide with a decade.
            lo = int(np.floor(cmin))
            hi = int(np.ceil(cmax))
            decades = [d for d in range(lo, hi + 1)
                       if cmin - 1e-9 <= d <= cmax + 1e-9]
            tickvals = decades or [cmin, cmax]
            ticktext = [f"{10**d:,.0f}" for d in tickvals]
            cbar_title = f"{metric_label}<br>(log)"
        else:
            vals = n
            cmin = float(vals.min())
            cmax = float(vals.max())
            tickvals = None
            ticktext = None
            cbar_title = metric_label
        marker_kwargs = dict(
            size=8,
            color=vals,
            colorscale=colormap or "Viridis",
            cmin=cmin,
            cmax=cmax if cmax > cmin else cmin + 1,
            opacity=0.9,
            line=dict(width=0.4, color="#222"),
            colorbar=dict(
                title=cbar_title,
                thickness=14,
                len=0.7,
                yanchor="middle", y=0.5,
            ),
        )
        if tickvals is not None:
            marker_kwargs["colorbar"]["tickvals"] = tickvals
            marker_kwargs["colorbar"]["ticktext"] = ticktext
        fig.add_trace(go.Scattergeo(
            lon=active["longitude_180"],
            lat=active["latitude"],
            text=active.apply(
                lambda r: f"<b>{r['obscode']}</b> — "
                          f"{r['name'] or '(unnamed)'}<br>"
                          f"Type: {r['observations_type']}<br>"
                          f"Follow-up {metric_label}: "
                          f"{int(r['n_followup']):,}",
                axis=1),
            hovertemplate="%{text}<extra></extra>",
            mode="markers",
            name=f"with follow-up ({len(active):,})",
            marker=marker_kwargs,
            showlegend=True,
        ))

    pmode_label = ("post-discovery" if precovery_mode == "post_only"
                   else "post + precoveries")
    fig.update_layout(
        template=t["template"],
        paper_bgcolor=t["paper"], plot_bgcolor=bg,
        height=height,
        # uirevision tied to projection only — changing year/window/
        # precovery/type/scale preserves zoom & pan; changing
        # projection swaps geometry, so reset is appropriate.
        uirevision=f"fuc-map-{projection or 'default'}",
        transition=dict(duration=350, easing="cubic-in-out"),
        title=(f"MPC observatory sites — follow-up {metric_label} "
               f"{year_range[0]}–{year_range[1]}, "
               + (f"{scope_title} ({pmode_label})"
                  if (time_scope or "apparition") == "apparition"
                  else scope_title)),
        # Right margin reserved for the colorbar + its widest plausible
        # tick label so the plot area doesn't shift when log↔linear
        # toggling changes label width.
        margin=dict(l=10, r=90, t=50, b=10),
        legend=dict(yanchor="bottom", y=0.02, xanchor="left", x=0.02,
                    bgcolor="rgba(0,0,0,0)"),
        geo=dict(
            projection_type=projection or "natural earth",
            showland=True, landcolor=land,
            showocean=True, oceancolor=bg,
            showcountries=True, countrycolor=coast,
            coastlinecolor=coast,
            lataxis=_fuc_axis(
                "lat",
                graticule == "on",
                clamp=(projection or "") in
                    ("equirectangular", "mercator", "miller"),
                grid_color=coast),
            lonaxis=_fuc_axis(
                "lon",
                graticule == "on",
                clamp=False,
                grid_color=coast),
            bgcolor=bg,
        ),
    )
    return fig


# Persist viewport bbox across relayoutData events that don't carry
# viewport info (clicks, autosize, …). The Store carries [lon_min,
# lon_max, lat_min, lat_max] or None.
@app.callback(
    Output("fuc-viewport", "data"),
    Input("fuc-world-map", "relayoutData"),
    Input("fuc-projection", "value"),
    State("fuc-viewport", "data"),
)
def _fuc_track_viewport(relayout, _projection, prev_state):
    # On projection change, Plotly resets the view; clear state.
    if ctx.triggered_id == "fuc-projection":
        return None
    if not relayout or not isinstance(relayout, dict):
        raise PreventUpdate

    # Reset detection — clear state so bars and stats go global.
    # Modebar reset / double-click reset usually fires autorange
    # flags rather than concrete axis ranges.
    if (relayout.get("geo.lonaxis.autorange") is True
            or relayout.get("geo.lataxis.autorange") is True):
        return None

    # Default-view reset: scale ≈ 1 centered on origin. Same effect
    # as autorange — the bbox would cover the entire globe.
    scale = relayout.get("geo.projection.scale")
    lon_c = relayout.get("geo.center.lon")
    lat_c = relayout.get("geo.center.lat")
    if (scale is not None
            and abs(float(scale) - 1.0) < 0.01
            and lon_c is not None and abs(float(lon_c)) < 0.5
            and lat_c is not None and abs(float(lat_c)) < 0.5):
        return None

    # Otherwise: merge new keys into the previous state. A modebar
    # zoom-in fires only scale, pan fires only center, drag-zoom
    # fires both axis ranges — accumulating means each event
    # refines the bbox rather than replacing it wholesale (which
    # is what made scale-only events fall to PreventUpdate).
    new_state = _fuc_merge_view_state(prev_state, relayout)
    if not new_state or new_state == (prev_state or {}):
        raise PreventUpdate
    return new_state


# Stats card — responsive to year/window/type/sites-filter AND the
# persisted viewport bbox.
@app.callback(
    Output("fuc-stats", "children"),
    Input("fuc-year-range", "value"),
    Input("fuc-window", "value"),
    Input("fuc-precovery", "value"),
    Input("fuc-metric", "value"),
    Input("fuc-site-type", "value"),
    Input("fuc-sites-filter", "value"),
    Input("fuc-viewport", "data"),
    Input("fuc-time-scope", "value"),
    Input("fuc-depth-stat", "value"),
    Input("fuc-depth-range", "value"),
    Input("theme-toggle", "value"),
)
def _fuc_render_stats(year_range, window_days, precovery_mode, metric,
                      site_type, sites_filter, viewport, time_scope,
                      depth_stat, depth_range, theme_name):
    obs = load_obscodes()
    if obs is None or obs.empty or df is None or df_apparition is None:
        return html.Span("Loading…",
                         style={"color":
                                "var(--subtext-color, #888)"})
    type_obs = (obs if site_type == "all"
                else obs[obs["observations_type"] == site_type])
    type_obs = _fuc_apply_sites_filter(type_obs, sites_filter)
    type_obs = _fuc_apply_depth_filter(type_obs, depth_stat, depth_range)
    bbox = _fuc_bbox_from_state(viewport)
    viewport_obs = _fuc_apply_bbox(type_obs, bbox)
    bbox_active = bbox is not None and len(viewport_obs) < len(type_obs)

    counts = _fuc_followup_counts(
        year_range, window_days, precovery_mode, metric, time_scope)
    counts_typed = counts.merge(
        viewport_obs[["obscode"]], left_on="station_code",
        right_on="obscode", how="inner")
    y0, y1 = year_range
    eligible = df[(df["disc_year"] >= y0) & (df["disc_year"] <= y1)]
    n_neos = int(len(eligible))

    if not counts_typed.empty:
        disc_station = eligible.set_index("designation")["station_code"]
        active_stations = set(counts_typed["station_code"])
        if time_scope in ("all_time", "recovery"):
            src = (df_lifetime
                   if df_lifetime is not None
                   else df_apparition)
        else:
            src = df_apparition
        app = src[
            src["designation"].isin(disc_station.index)
            & src["station_code"].isin(active_stations)
        ].copy()
        app["disc_station"] = app["designation"].map(disc_station)
        app = app[app["station_code"] != app["disc_station"]]
        if time_scope == "apparition":
            w = int(window_days)
            if precovery_mode == "include":
                app = app[
                    app["days_from_disc"].between(-w, w)
                    | app["post_disc_days"].between(0, w)
                ]
            else:
                app = app[app["post_disc_days"].between(0, w)]
        elif time_scope == "recovery" and "days_to_last_obs" in app.columns:
            app = app[app["days_to_last_obs"] > 200.0]
        followed_neos = app["designation"].nunique()
        per_neo = (app.groupby("designation")["station_code"]
                   .nunique())
        med_sites = float(per_neo.median()) if len(per_neo) else 0.0
    else:
        followed_neos = 0
        med_sites = 0.0

    pct = (100.0 * followed_neos / n_neos) if n_neos else 0.0
    pmode_label = ("post-discovery"
                   if precovery_mode == "post_only"
                   else "incl. precoveries")
    sites_filter_label = ("NEO-active" if sites_filter == "neo_active"
                          else "all MPC")
    metric_label = _FUC_METRIC_LABEL.get(metric or "neos", "NEOs")
    metric_label_cap = metric_label[:1].upper() + metric_label[1:]
    if metric in ("tracklets", "observations"):
        total_metric = int(counts_typed["n_followup"].sum())
        contrib_label = f"Total {metric_label} contributed"
        contrib_value = f"{total_metric:,}"
    else:
        contrib_label = "NEOs with any follow-up here"
        contrib_value = f"{followed_neos:,} ({pct:.1f} %)"
    if bbox_active:
        scope_label = (
            f"viewport: lon {bbox[0]:.0f}…{bbox[1]:.0f}, "
            f"lat {bbox[2]:.0f}…{bbox[3]:.0f}"
        )
    else:
        scope_label = "scope: global (pan/zoom the map to filter)"

    def tile(label, value):
        return html.Div(
            style={"display": "flex", "flexDirection": "column",
                   "minWidth": "140px"},
            children=[
                html.Div(value,
                         style={"fontSize": "20px",
                                "fontWeight": "600",
                                "lineHeight": "1.1"}),
                html.Div(label,
                         className="subtext",
                         style={"fontSize": "11px",
                                "color":
                                    "var(--subtext-color, #888)"}),
            ])

    badge_color = ("#1f77b4" if bbox_active
                   else "var(--subtext-color, #888)")

    return html.Div(children=[
        html.Div(
            style={"display": "flex", "flexWrap": "wrap",
                   "gap": "20px 32px", "alignItems": "center"},
            children=[
                tile(f"{site_type} sites ({sites_filter_label})",
                     f"{len(viewport_obs):,}"),
                tile(f"with {metric_label} "
                     + ({"apparition":
                            f"in window "
                            f"({_window_label(window_days)}, "
                            f"{pmode_label})",
                         "all_time": "all time",
                         "recovery": "in recovery "
                                     "(>200 d post-disc)"}
                        .get(time_scope or "apparition",
                             "in window")),
                     f"{len(counts_typed):,}"),
                tile(f"NEOs discovered {y0}–{y1}",
                     f"{n_neos:,}"),
                tile(contrib_label, contrib_value),
                tile("Median follow-up sites per NEO",
                     f"{med_sites:.1f}"),
            ]),
        html.Div(
            scope_label,
            style={"marginTop": "8px",
                   "fontSize": "11px",
                   "fontStyle": "italic",
                   "color": badge_color}),
    ])


# When the user navigates to this tab, default the global Plot-height
# control to "Tall" — the world map needs the room. They can still
# pick Normal/Short and the map shrinks accordingly. Switching tabs
# and back resets to Tall (acceptable per-tab default semantics).
@app.callback(
    Output("plot-height", "value"),
    Input("tabs", "value"),
    prevent_initial_call=True,
)
def _fuc_default_plot_height(active_tab):
    if active_tab == "tab-followup-compare":
        return "900"
    raise PreventUpdate


# Disable Window + Precovery controls when Time scope ≠ apparition —
# those modes are derived from the lifetime cache which has no
# per-window aggregation. Visual cue only; the scope itself drives
# the actual data path.
@app.callback(
    Output("fuc-window", "disabled"),
    Output("fuc-precovery", "options"),
    Input("fuc-time-scope", "value"),
)
def _fuc_scope_gates(time_scope):
    is_apparition = (time_scope or "apparition") == "apparition"
    pre_opts = [
        {"label": " Post-discovery", "value": "post_only",
         "disabled": not is_apparition},
        {"label": " Include precoveries", "value": "include",
         "disabled": not is_apparition},
    ]
    return (not is_apparition), pre_opts


# Paste-codes input: parse a free-form list of obscodes (comma /
# semicolon / whitespace separated), filter to codes that exist in
# the obscodes catalog, append to the dropdown's current value, and
# clear the input on success. Case-insensitive — obscodes are
# canonical mixed-case (e.g. "I52", "G96"); we normalize with the
# catalog's canonical form rather than uppercasing.
@app.callback(
    Output("fuc-site-select", "value"),
    Output("fuc-paste-codes", "value"),
    Input("fuc-paste-codes", "value"),
    State("fuc-site-select", "value"),
    prevent_initial_call=True,
)
def _fuc_paste_codes(text, current):
    if not text:
        raise PreventUpdate
    raw = [t for t in re.split(r"[\s,;]+", text.strip()) if t]
    if not raw:
        raise PreventUpdate
    obs = load_obscodes()
    if obs is None or obs.empty:
        raise PreventUpdate
    canonical = {c.lower(): c for c in obs["obscode"].dropna().astype(str)}
    matched = []
    for r in raw:
        c = canonical.get(r.lower())
        if c and c not in (current or []) and c not in matched:
            matched.append(c)
    if not matched:
        # Nothing valid — leave the input contents alone so the user
        # can correct typos rather than silently lose what they
        # typed.
        raise PreventUpdate
    return list(current or []) + matched, ""


@app.callback(
    Output("fuc-bar", "figure"),
    Input("fuc-year-range", "value"),
    Input("fuc-window", "value"),
    Input("fuc-precovery", "value"),
    Input("fuc-metric", "value"),
    Input("fuc-site-select", "value"),
    Input("fuc-site-type", "value"),
    Input("fuc-sites-filter", "value"),
    Input("fuc-cscale", "value"),
    Input("fuc-colormap", "value"),
    Input("fuc-max-bars", "value"),
    Input("fuc-viewport", "data"),
    Input("fuc-time-scope", "value"),
    Input("fuc-depth-stat", "value"),
    Input("fuc-depth-range", "value"),
    Input("theme-toggle", "value"),
    Input("plot-height", "value"),
)
def _fuc_render_bar(year_range, window_days, precovery_mode, metric,
                    sites, site_type, sites_filter, cscale, colormap,
                    max_bars, viewport, time_scope,
                    depth_stat, depth_range, theme_name, ph):
    t = theme(theme_name or "light")
    # Bar chart height scales with the bar count rather than the
    # banner Plot-height. ~33 px per bar plus 80 px overhead for
    # title and axis.
    n_bars_target = int(max_bars) if max_bars else 10
    height = max(280, n_bars_target * 33 + 80)
    counts = _fuc_followup_counts(
        year_range, window_days, precovery_mode, metric, time_scope)
    if counts.empty:
        return _empty_figure(
            "No follow-up data in selected scope", t, height)
    metric_label = _FUC_METRIC_LABEL.get(metric or "neos", "NEOs")
    scope_label = {
        "apparition": _window_label(window_days),
        "all_time":   "all time",
        "recovery":   "recovery",
    }.get(time_scope or "apparition", _window_label(window_days))
    obs = load_obscodes()
    obs = _fuc_apply_sites_filter(obs, sites_filter)
    obs = _fuc_apply_depth_filter(obs, depth_stat, depth_range)
    merged = counts.merge(
        obs[["obscode", "name", "observations_type",
             "longitude_180", "latitude"]],
        left_on="station_code", right_on="obscode", how="inner")
    if site_type and site_type != "all":
        merged = merged[merged["observations_type"] == site_type]

    # Color domain comes from the FULL post-type+sites-filter set
    # (pre-viewport, pre-top-N) so the same site is always the same
    # color as on the map. Otherwise top-N restriction would clip
    # the lower end of the scale and shift colors.
    if not merged.empty:
        n_full = merged["n_followup"].astype(float)
        if cscale == "log":
            v_full = np.log10(n_full)
        else:
            v_full = n_full
        cmin = float(v_full.min())
        cmax = float(v_full.max())
        if cmax <= cmin:
            cmax = cmin + 1
    else:
        cmin, cmax = 0.0, 1.0

    bbox = _fuc_bbox_from_state(viewport)
    merged = _fuc_apply_bbox(merged, bbox)
    bbox_active = bbox is not None

    if sites:
        merged = merged[merged["station_code"].isin(sites)]
        title_suffix = f" ({len(sites)} selected)"
    else:
        n = int(max_bars) if max_bars else 10
        merged = merged.nlargest(n, "n_followup")
        title_suffix = (f" (top {n} by follow-up volume"
                        + (", viewport" if bbox_active else "")
                        + ")")
    merged = merged.sort_values("n_followup")

    if merged.empty:
        return _empty_figure("No sites in current viewport", t, height)

    n_show = merged["n_followup"].astype(float)
    if cscale == "log":
        v_show = np.log10(n_show)
    else:
        v_show = n_show

    # Truncate long observatory names so labels don't crowd the
    # bars. Full name is preserved in the hover tooltip below.
    def _label(code, name):
        if not name:
            return code
        n = name if len(name) <= 32 else name[:31] + "…"
        return f"{code} — {n}"
    labels = [_label(c, n) for c, n in
              zip(merged["station_code"], merged["name"])]
    full_hover = [
        f"<b>{c}</b> — {n or '(unnamed)'}<br>{int(v):,} {metric_label}"
        for c, n, v in
        zip(merged["station_code"], merged["name"],
            merged["n_followup"])
    ]
    pmode_label = ("post-disc" if precovery_mode == "post_only"
                   else "post+pre")
    fig = go.Figure(go.Bar(
        x=merged["n_followup"], y=labels, orientation="h",
        marker=dict(
            color=v_show,
            colorscale=colormap or "Viridis",
            cmin=cmin,
            cmax=cmax,
            showscale=False,
        ),
        text=full_hover,
        hovertemplate="%{text}<extra></extra>",
    ))
    fig.update_layout(
        template=t["template"],
        paper_bgcolor=t["paper"], plot_bgcolor=t["plot"],
        height=height,
        # Generous left margin minimum for ~32-char labels; right
        # margin matches the map's so the two charts visually align
        # even though only the map carries the colorbar.
        margin=dict(l=280, r=90, t=60, b=60),
        title=(f"Follow-up {metric_label} per site, "
               f"{year_range[0]}–{year_range[1]}, "
               f"{scope_label}"
               + (f" {pmode_label}"
                  if (time_scope or "apparition") == "apparition"
                  else "")
               + f"{title_suffix}"),
        xaxis=dict(title=("Distinct NEOs followed up"
                          if metric in (None, "neos")
                          else metric_label.capitalize())),
        yaxis=dict(title="", automargin=True,
                   tickfont=dict(size=11)),
        transition=dict(duration=350, easing="cubic-in-out"),
    )
    return fig


@app.callback(
    Output("dl-fuc", "data"),
    Input("btn-download-fuc", "n_clicks"),
    State("fuc-year-range", "value"),
    State("fuc-window", "value"),
    State("fuc-precovery", "value"),
    State("fuc-metric", "value"),
    State("fuc-site-type", "value"),
    State("fuc-sites-filter", "value"),
    State("fuc-site-select", "value"),
    State("fuc-time-scope", "value"),
    State("fuc-depth-stat", "value"),
    State("fuc-depth-range", "value"),
    prevent_initial_call=True,
)
def _fuc_download(_n, year_range, window_days, precovery_mode, metric,
                  site_type, sites_filter, sites, time_scope,
                  depth_stat, depth_range):
    counts = _fuc_followup_counts(
        year_range, window_days, precovery_mode, metric, time_scope)
    obs = load_obscodes()
    obs = _fuc_apply_sites_filter(obs, sites_filter)
    obs = _fuc_apply_depth_filter(obs, depth_stat, depth_range)
    merged = counts.merge(
        obs[["obscode", "name", "observations_type",
             "latitude", "longitude_180"]],
        left_on="station_code", right_on="obscode", how="inner")
    if site_type and site_type != "all":
        merged = merged[merged["observations_type"] == site_type]
    if sites:
        merged = merged[merged["station_code"].isin(sites)]
    merged = merged.sort_values("n_followup", ascending=False)
    scope_tag = (time_scope or "apparition").replace("_", "")
    fname = (f"followup_comparison_{year_range[0]}_{year_range[1]}_"
             f"{scope_tag}_{int(window_days)}d_{precovery_mode}_"
             f"{sites_filter}_{metric or 'neos'}.csv")
    return send_data_frame(merged.to_csv, fname, index=False)


# ---------------------------------------------------------------------------
# Run
# ---------------------------------------------------------------------------

if __name__ == "__main__":
    server_label = "waitress" if _WAITRESS else "Flask dev server"
    print(f"\nStarting Dash ({server_label}) at http://{_HOST}:{_PORT}/"
          + ("   (--rnd: R&D surfaces enabled)" if _RND else ""))
    print("Data loading in background..." if not _data_ready.is_set()
          else "Data ready.")
    if _WAITRESS:
        # Production WSGI. server is the Flask app underlying the Dash
        # instance (exposed at module top via `server = app.server`).
        # Multi-threaded so a slow callback doesn't block other users.
        from waitress import serve
        serve(server, host=_HOST, port=_PORT,
              threads=_WAITRESS_THREADS,
              ident="css-mpc-toolkit-dashboard")
    else:
        app.run(host=_HOST, port=_PORT, debug=_DEBUG, use_reloader=False)
