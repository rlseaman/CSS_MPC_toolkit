# Code 290 (Mt. Graham VATT) commissioning: data review of the first two nights

**Date:** 2026-12-10 · **From:** Rob · **Shared copy:** [Claude artifact](https://claude.ai/artifact/G8Kj2u5Wu4k9H94WGqFCsH)

Snapshot of the team write-up as of 22:45 MST on 2026-12-10. The artifact
is the editable shared copy; this file is the record of what it said then.

## Summary

Code 290 has delivered two nights of CSS NEO follow-up. The night of
Dec 9–10 produced 104 observations in 25 tracklets, and Dec 10–11 produced
72 in 17 tracklets through 05:38 UTC. Six objects also went to the NEOCP.
Astrometry is good: scatter within a tracklet is typically 0.05–0.1 arcsec,
and every object with a short-arc orbit falls inside JPL's ephemeris
uncertainty. SNR and photometric errors improved sharply between 06:24 and
07:18 UTC on Dec 10, most likely when the R filter came out.

Action items:

- [ ] Confirm from the observing log when the R filter came out. The data point to 06:24–07:18 UTC on Dec 10 (23:24–00:18 MST).
- [ ] Fill rmsRA, rmsDec, mag, rmsMag and logSNR on every frame. 14 of 176 frames have them blank.
- [ ] Find out why rmsDec has been 1.3–1.6 times rmsRA (median) since the filter came out, and up to 3 times in some tracklets.
- [ ] Check the +0.18 arcsec Dec offset on (12184) 1975 SB2, whose orbit is known to about 0.01 arcsec.
- [ ] Report `exp` and `seeing`.

## Data by night

All targets are NEOs. Counts are as of 22:45 MST on 2026-12-10, while the
Dec 10–11 night was still in progress.

| Night (MST) | UTC span | Observations | Tracklets | Blank frames | G range | NEOCP objects |
| --- | --- | --- | --- | --- | --- | --- |
| Dec 10–11 | 02:31–05:38 | 72 | 17 | 3 | 21–23 | 5: C1JUDL5, C1JVA45, CF6REH2, XAcykXA, CF6T4V2 |
| Dec 9–10 | 03:40–09:12 | 104 | 25 | 11 | 16.6–22 | 1: XAcwmXA |

- **Dec 9–10 targets:** (489337) 2006 UM, (246138) 2007 OG3, (12184) 1975 SB2, 2013 AF4, 2019 AG2, and 20 objects with 2026 designations (2026 SQ7 to 2026 XV4).
- **Dec 10–11 targets:** 17 objects, all with 2026 designations, from 2026 VE4 to 2026 XZ4. None has a well-determined orbit.
- **Latency:** batches reach the Sibyl replica 4–55 minutes after their last frame.
- **Format:** ADES 2022 (`A22`), program code 09, Gaia DR2 for both astrometry and photometry, band G, and note code `m`. Frames are about 25–70 s apart, and some tracklets are spaced about 5 minutes apart.
- **History:** code 290 has about 30,000 earlier observations from 2000 to April 2026 by other programs, all obs80 with program codes 01–06. The only earlier code 09 data is one tracklet on 2026-11-25 (Sar3016, now 2026 WQ2).

## Astrometry

Positions are good on both nights. The Dec 10–11 residuals are a fully
independent test. The first 12 Dec 9–10 tracklets were tested before JPL
refit their orbits. JPL has since folded in the 290 data: the 2026 WC4
offset dropped from 2.7 to 0.2 arcsec, and 2026 XY's from 10.6 to under
0.1. Later Dec 9–10 residuals are therefore near zero by construction.

| Test | Tracklets | Median scatter within tracklet, RA / Dec (arcsec) | Result |
| --- | --- | --- | --- |
| Dec 10–11, 02:31–05:38 UTC | 16 | 0.10 / 0.09 | All within JPL 3σ; the largest is 0.58 of 3σ (2026 WA4) |
| Dec 9–10, 03:40–07:41 UTC, before the JPL refit | 12 | 0.12 / 0.09 | All within JPL 3σ |

Per-tracklet values are in the last section. 2026 XB5 (Dec 10–11) is not
yet in JPL's database, so it was not tested.

Three numbered objects have orbits precise enough to test absolute
accuracy. All were observed on Dec 9–10.

| Object | UTC | Filter | Mean O−C, RA / Dec (arcsec) | JPL 3σ, RA / Dec (arcsec) |
| --- | --- | --- | --- | --- |
| (246138) 2007 OG3 | 04:45–05:00 | R | +0.03 / −0.01 | 0.06 / 0.06 |
| (489337) 2006 UM | 03:40–03:43 | R | −0.01 / +0.13 | 0.08 / 0.15 |
| (12184) 1975 SB2 | 08:07–08:52 | None | −0.03 / +0.18 | 0.01 / 0.005 |

- **(12184) Dec offset:** the +0.18 arcsec offset is far outside the orbit uncertainty, and the scatter is only 0.02 arcsec. The object moves mainly in RA, so a clock error would shift RA, not Dec. One possibility is differential chromatic refraction in unfiltered light. It pushes targets bluer than the reference stars toward the zenith, which is north at this declination, and stretches images vertically. A single object cannot settle this. Dec offsets on numbered objects should be watched over the next few nights.
- **Unequal RA and Dec uncertainties:** median rmsRA / rmsDec was 0.082 / 0.083 arcsec before 06:00 UTC on Dec 10. It was 0.064 / 0.102 from 06:22 to 09:12, and 0.092 / 0.120 on Dec 10–11. Most of the change came with the filter removal, which fits the same refraction explanation. If that is the cause, the asymmetry should grow with airmass.
- **2019 AG2:** the RA residual drifts by 0.7 arcsec within one 2-minute tracklet (scatter 0.31 arcsec). This is most likely a measurement problem on a faint target observed through the filter.

## Photometry and the R filter

Magnitudes are reported as Gaia G (`band = G`, `photCat = Gaia2`) on both
nights. The R filter was in for the 2026-11-25 data and the start of
Dec 9–10. A step in the data marks its removal between 06:24 and 07:18 UTC
on Dec 10. At the same brightness (G about 19.8–20.1), 2026 XE4 at 06:22
had logSNR 0.53–0.83 and rmsMag 0.30–0.39. 2026 XM3 at 07:18 had logSNR
1.08–1.28 and rmsMag 0.17–0.20. That is about 3 times the SNR, which fits
removing an R filter.

| Period (UTC) | Frames | Median logSNR | Median rmsMag | Median G |
| --- | --- | --- | --- | --- |
| Dec 10, 03:40–05:09 (R filter) | 31 | 0.60 | 0.41 | 19.7 |
| Dec 10, 06:22–09:12 (filter out from about 07:18) | 73 | 1.00 | 0.16 | 21.0 |
| Dec 11, 02:31–05:38 | 72 | 0.77 | 0.21 | 22.0 |

- **Data labeled G but taken through R:** the zero point was fit to Gaia G stars, so these values are on the G scale to within about 0.05 mag. They do not need to be resubmitted.
- **The earlier logSNR and rmsMag concerns came from the filter.** Without it, logSNR fits the astrometric scatter. rmsMag still has a floor of about 0.13 mag at high SNR: (12184) at logSNR 2.6, or SNR about 380. That floor is probably a zero-point term.
- **Scatter within tracklets** is still large on faint targets: 1.0 mag for 2026 WA4 at G 22.5, and 0.9 mag for 2026 XY4 at G 21.9.
- **If a filter is used again,** fill the ADES `fltr` field so the record shows it.

## ADES field issues

Positions were present on every frame. Two field problems remain.

| Field | What was seen | Frames affected |
| --- | --- | --- |
| rmsRA, rmsDec, rmsCorr, mag, rmsMag, band, logSNR | Blank on single frames within otherwise complete tracklets | 14 of 176 (11 on Dec 9–10, 3 on Dec 10–11) |
| exp, seeing | Not reported | All |

The note code `m` is sent on every frame. Confirm it means what is
intended: in the MPC note table it is believed to mean the image was
tracked on the object's motion.

## Method

- **Data:** `obs_sbn` (where `stn = '290'`), `neocp_obs` and `neocp_obs_archive` on the CSS Sibyl replica of `mpc_sbn`. Pulled at 23:29 MST on Dec 9, and at 00:55 and 22:45 MST on Dec 10. The replica was current to within minutes each time. Orbit classes come from `mpc_orbits`.
- **O−C:** JPL Horizons API with observer `290@399`, evaluated at each exact observation time. It used quantity 1 (astrometric ICRF RA/Dec), quantity 9 (predicted V) and quantity 36 (3σ RA/Dec ephemeris uncertainty). dRA includes the cos(Dec) factor. The Dec 9–10 tests ran at 23:30 MST on Dec 9 and 01:00 MST on Dec 10. The Dec 10–11 test ran at 21:45 MST on Dec 10.
- **Reproduce:** `scripts/site_oc_horizons.py`, for example `./venv/bin/python scripts/site_oc_horizons.py --stn 290 --start '2026-12-11 00:00' --end '2026-12-11 12:00'`. Run it the same night: once JPL refits with the site's data, short-arc residuals are no longer independent.

## Per-tracklet residuals

These are mean O−C and scatter within each tracklet, in arcsec, next to
JPL's 3σ ephemeris uncertainty. The tracklets are listed in time order.

**Dec 10–11 (independent test)**

| Object | UTC | Frames | Mean O−C, RA / Dec | Scatter, RA / Dec | JPL 3σ, RA / Dec |
| --- | --- | --- | --- | --- | --- |
| 2026 WG3 | 02:31 | 4 | −0.47 / −7.51 | 0.06 / 0.05 | 172 / 58 |
| 2026 VT11 | 02:36 | 4 | −3.88 / +1.61 | 0.03 / 0.14 | 15.7 / 16.2 |
| 2026 XW1 | 02:39 | 4 | −0.66 / −0.50 | 0.03 / 0.08 | 4.7 / 5.1 |
| 2026 VE13 | 02:45 | 6 | +4.62 / −0.88 | 0.15 / 0.08 | 20.1 / 6.0 |
| 2026 WU2 | 02:54 | 4 | +13.46 / −4.01 | 0.06 / 0.16 | 24.6 / 8.5 |
| 2026 XZ4 | 03:07 | 4 | +0.04 / 0.00 | 0.03 / 0.18 | 0.8 / 0.8 |
| 2026 XL3 | 03:15 | 4 | +0.53 / +0.57 | 0.08 / 0.09 | 2.2 / 1.3 |
| 2026 XY4 | 03:25 | 6 | +0.08 / +0.13 | 0.15 / 0.05 | 1.1 / 1.1 |
| 2026 WM4 | 03:34 | 4 | +0.10 / +0.85 | 0.11 / 0.10 | 7.3 / 9.7 |
| 2026 WH5 | 03:54 | 3 | −0.07 / −1.63 | 0.11 / 0.72 | 4.4 / 5.9 |
| 2026 XF4 | 04:06 | 4 | +12.01 / +3.94 | 0.10 / 0.04 | 27.5 / 8.6 |
| 2026 XA3 | 04:19 | 4 | −0.56 / +0.12 | 0.10 / 0.03 | 3.1 / 1.4 |
| 2026 XO | 04:20 | 5 | −4.83 / −0.95 | 0.21 / 0.14 | 101 / 17 |
| 2026 WA4 | 04:55 | 3 | −5.12 / +9.77 | 0.19 / 0.14 | 15.7 / 17.0 |
| 2026 XG4 | 05:02 | 3 | +3.47 / +0.62 | 0.06 / 0.04 | 26.1 / 3.5 |
| 2026 VE4 | 05:31 | 4 | +171.8 / +60.8 | 0.09 / 0.07 | 2288 / 322 |

**Dec 9–10 (tested before the JPL refit)**

| Object | UTC | Frames | Mean O−C, RA / Dec | Scatter, RA / Dec | JPL 3σ, RA / Dec |
| --- | --- | --- | --- | --- | --- |
| (489337) 2006 UM | 03:40 | 4 | −0.01 / +0.13 | 0.02 / 0.01 | 0.08 / 0.15 |
| 2026 VR2 | 04:05 | 4 | +0.41 / −0.19 | 0.15 / 0.06 | 1.6 / 1.0 |
| 2026 WC4 | 04:19 | 4 | −2.75 / −2.46 | 0.05 / 0.06 | 2.7 / 2.2 |
| 2019 AG2 | 04:42 | 4 | −0.48 / +0.40 | 0.31 / 0.12 | 0.8 / 0.9 |
| (246138) 2007 OG3 | 04:45 | 4 | +0.03 / −0.01 | 0.05 / 0.07 | 0.06 / 0.06 |
| 2026 WM3 | 04:51 | 3 | 0.00 / +0.10 | 0.28 / 0.17 | 1.6 / 1.6 |
| 2026 WE1 | 05:00 | 4 | +0.27 / −0.24 | 0.18 / 0.09 | 2.5 / 2.6 |
| 2026 XE4 | 06:22 | 4 | −0.30 / +0.02 | 0.15 / 0.09 | 3.6 / 2.9 |
| 2026 XM3 | 07:17 | 4 | +0.87 / −2.52 | 0.08 / 0.08 | 3.6 / 11.6 |
| 2026 WA2 | 07:23 | 3 | −2.23 / −1.65 | 0.24 / 0.13 | 6.4 / 11.9 |
| 2026 XY | 07:25 | 6 | +1.06 / −10.65 | 0.04 / 0.05 | 5.5 / 46 |
| 2026 WW5 | 07:38 | 6 | +0.56 / +2.11 | 0.03 / 0.13 | 5.2 / 9.1 |
