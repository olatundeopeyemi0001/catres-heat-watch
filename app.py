"""
CATRES Airport Heat Watch — live WBGT alert dashboard.
========================================================

WHAT THIS APP DOES
------------------
For every selected US primary airport, the app:
  1. Downloads the latest METAR weather observation from the airport's
     on-field AWOS/ASOS station (Aviation Weather Center API — free, no key).
  2. Converts air temperature + dewpoint into an estimated Wet Bulb Globe
     Temperature (WBGT), the standard occupational heat-stress metric.
  3. Compares each airport's WBGT to the ISO 7243 work/rest thresholds and
     flags airports above the chosen alert level, on a map and in a table.

WBGT CONVERSION CHAIN (same as NASA ARSET 2022 / UHE-Daily methodology)
-----------------------------------------------------------------------
  temp + dewpoint  --Magnus formula-->  relative humidity
  temp + RH        --NWS Rothfusz-->    heat index
  heat index       --Bernard & Iheanacho (2015)-->  WBGT (deg C)

HOW TO RUN
----------
  Locally:      pip install -r requirements.txt && streamlit run app.py
  Deploy free:  push this folder to GitHub -> share.streamlit.io -> New app

FILES EXPECTED NEXT TO THIS SCRIPT
----------------------------------
  CATRES_Primary_Airports_390_Geocoded.csv
      The 390 NPIAS primary airports with ICAO codes, lat/lon and hub class.
"""
import math

import altair as alt          # charts (bundled with Streamlit)
import pandas as pd           # tabular data handling
import pydeck as pdk          # WebGL map layer (bundled with Streamlit)
import requests               # HTTP calls to the METAR API
import streamlit as st        # the dashboard framework

# ---------------------------------------------------------------------------
# PAGE + CONSTANTS
# ---------------------------------------------------------------------------

# Must be the first Streamlit call in the script.
st.set_page_config(page_title="CATRES Airport Heat Watch",
                   page_icon="🌡️", layout="wide")

# Airport master list (produced from the NPIAS "primary" subset + FAA NASR
# geocodes). Columns used here: LOC_ID, ICAO, AIRPORT_NAME, STATE, HUB_FY25,
# LAT, LON.
AIRPORTS_CSV = "CATRES_Primary_Airports_390_Geocoded.csv"

# NOAA Aviation Weather Center Data API. Returns current (or recent) METARs
# as JSON. Accepts comma-separated station lists and an optional `hours`
# look-back parameter. No API key required.
API = "https://aviationweather.gov/api/data/metar"

# ISO 7243 reference WBGT limits (deg C) for ACCLIMATIZED workers, by work
# intensity. Shown in the sidebar so users can interpret the numbers.
ISO_LIMITS = {
    "Heavy work": 26.0,      # e.g., baggage handling, pushing equipment
    "Moderate work": 28.0,   # e.g., sustained walking/lifting on the ramp
    "Light work": 30.0,      # e.g., standing tasks, light tool use
    "Rest only": 33.0,       # above this, even resting is unsafe
}

# Color bands used on the map and in the status column.
# Each tuple: (exclusive upper bound in deg C, human label, RGB color).
# A WBGT value falls in the FIRST band whose upper bound it is below.
BANDS = [
    (26.0, "Safe", (46, 139, 87)),                      # sea green
    (28.0, "Caution (heavy work limit)", (218, 165, 32)),   # goldenrod
    (30.0, "Alert (moderate work limit)", (255, 140, 0)),   # dark orange
    (33.0, "Danger (light work limit)", (220, 20, 60)),     # crimson
    (999.0, "Extreme (rest only)", (128, 0, 128)),          # purple
]


# ---------------------------------------------------------------------------
# SCIENCE HELPERS — temperature/dewpoint -> WBGT
# ---------------------------------------------------------------------------

def rel_humidity(t_c: float, td_c: float) -> float:
    """Relative humidity (%) from air temperature and dewpoint (both deg C).

    Uses the Magnus approximation for saturation vapor pressure:
        e(T) = exp(17.625*T / (243.04 + T))
    RH is the ratio of vapor pressure at the dewpoint to vapor pressure
    at the air temperature, expressed as a percentage.
    """
    e = lambda t: math.exp(17.625 * t / (243.04 + t))
    return 100.0 * e(td_c) / e(t_c)


def heat_index_f(t_f: float, rh: float) -> float:
    """NWS heat index (deg F) from temperature (deg F) and RH (%).

    Implements the official NWS procedure:
      1. Start with the simple Steadman formula, averaged with temperature.
      2. If that average is >= 80 F, switch to the full Rothfusz regression.
      3. Apply the two NWS edge-case adjustments (very dry / very humid air).
    Reference: https://www.wpc.ncep.noaa.gov/html/heatindex_equation.shtml
    """
    # Step 1 — simple formula, valid for cooler conditions.
    hi = 0.5 * (t_f + 61.0 + (t_f - 68.0) * 1.2 + rh * 0.094)
    if (hi + t_f) / 2 < 80:
        return (hi + t_f) / 2

    # Step 2 — full Rothfusz regression (hot conditions).
    hi = (-42.379 + 2.04901523 * t_f + 10.14333127 * rh - 0.22475541 * t_f * rh
          - 0.00683783 * t_f * t_f - 0.05481717 * rh * rh
          + 0.00122874 * t_f * t_f * rh + 0.00085282 * t_f * rh * rh
          - 0.00000199 * t_f * t_f * rh * rh)

    # Step 3 — NWS adjustments at the dry and humid extremes.
    if rh < 13 and 80 <= t_f <= 112:
        hi -= ((13 - rh) / 4) * math.sqrt((17 - abs(t_f - 95)) / 17)
    elif rh > 85 and 80 <= t_f <= 87:
        hi += ((rh - 85) / 10) * ((87 - t_f) / 5)
    return hi


def wbgt_c(t_c: float, td_c: float):
    """Estimate outdoor WBGT (deg C) from temperature and dewpoint (deg C).

    Chain: RH (Magnus) -> heat index (NWS, in deg F) -> WBGT via the
    Bernard & Iheanacho (2015) quadratic:
        WBGT[degC] = -0.0034*HI^2 + 0.96*HI - 34      (HI in deg F)
    This is the same conversion used to build NASA/CIESIN's UHE-Daily
    global heat-exposure dataset. It assumes fixed wind and radiation, so
    treat results as a monitoring estimate, not a safety-grade measurement.

    Returns (wbgt_deg_c, rh_percent).
    """
    rh = rel_humidity(t_c, td_c)
    hi_f = heat_index_f(t_c * 9 / 5 + 32, rh)   # convert C -> F for the HI step
    return -0.0034 * hi_f ** 2 + 0.96 * hi_f - 34.0, rh


def band_of(w: float):
    """Map a WBGT value to its (label, RGB color) display band."""
    for upper, label, rgb in BANDS:
        if w < upper:
            return label, rgb
    return BANDS[-1][1], BANDS[-1][2]   # fallback (should never be reached)


# ---------------------------------------------------------------------------
# DATA ACCESS — cached so we stay polite to the free NOAA API
# ---------------------------------------------------------------------------

@st.cache_data(ttl=3600)   # airport list is static; re-read at most hourly
def load_airports() -> pd.DataFrame:
    """Load the 390-airport master table shipped with the app."""
    return pd.read_csv(AIRPORTS_CSV)


def obs_to_row(o: dict):
    """Convert one raw METAR JSON object into a flat dict for a DataFrame.

    Returns None when the observation lacks temperature or dewpoint
    (some stations occasionally omit them), so callers can filter it out.
    """
    if o.get("temp") is None or o.get("dewp") is None:
        return None
    w, rh = wbgt_c(o["temp"], o["dewp"])
    return {
        "ICAO": o.get("icaoId"),                                # station ID
        "temp_c": o["temp"],                                    # 2 m air temp
        "dewp_c": o["dewp"],                                    # dewpoint
        "rh_pct": round(rh),                                    # derived RH
        "wbgt_c": round(w, 1),                                  # derived WBGT
        "wind_kt": o.get("wspd"),                               # wind speed
        "observed_utc": pd.to_datetime(o["obsTime"], unit="s"), # obs time
    }


@st.cache_data(ttl=300, show_spinner="Fetching live METARs...")
def fetch_current(icaos: tuple) -> pd.DataFrame:
    """Latest observation for every station in `icaos`.

    - Takes a *tuple* (not list) because st.cache_data keys must be hashable.
    - Requests stations in chunks of 50 to keep URLs a reasonable length.
    - Cached for 5 minutes: METARs only update hourly (plus SPECI specials),
      so more frequent polling would waste NOAA's bandwidth and ours.
    """
    rows = []
    for i in range(0, len(icaos), 50):
        r = requests.get(API, params={"ids": ",".join(icaos[i:i + 50]),
                                      "format": "json"}, timeout=30)
        r.raise_for_status()                    # surface HTTP errors clearly
        for o in r.json():
            row = obs_to_row(o)
            if row:                             # skip obs missing temp/dewp
                rows.append(row)
    return pd.DataFrame(rows)


@st.cache_data(ttl=300, show_spinner="Fetching 72 h history...")
def fetch_history(icao: str, hours: int = 72) -> pd.DataFrame:
    """All observations for one station over the past `hours` hours.

    Used by the 'Airport detail' tab to draw the temperature/WBGT
    time-series. Sorted oldest-first for plotting.
    """
    r = requests.get(API, params={"ids": icao, "format": "json",
                                  "hours": hours}, timeout=30)
    r.raise_for_status()
    rows = [x for x in (obs_to_row(o) for o in r.json()) if x]
    return pd.DataFrame(rows).sort_values("observed_utc")


# ---------------------------------------------------------------------------
# UI — header
# ---------------------------------------------------------------------------

st.title("🌡️ CATRES Airport Heat Watch")
st.caption("Live WBGT from on-field AWOS/ASOS stations · ISO 7243 occupational "
           "thresholds · data: aviationweather.gov (METAR)")

air = load_airports()

# ---------------------------------------------------------------------------
# UI — sidebar controls
# ---------------------------------------------------------------------------

with st.sidebar:
    st.header("Filters")

    # Which FAA hub classes to monitor. Large+Medium (64 airports) is a fast
    # default; selecting all four classes monitors all 390 primaries.
    hubs = st.multiselect("Hub size", ["Large", "Medium", "Small", "NonHub"],
                          default=["Large", "Medium"])

    # The WBGT level that counts as an "alert". Defaults to the ISO limit
    # for moderate work (28 C) — the most relevant class for ramp crews.
    threshold = st.slider("Alert threshold — WBGT (°C)", 20.0, 35.0, 28.0, 0.5,
                          help="28 °C = ISO limit for moderate work, acclimatized")

    st.divider()

    # Manual refresh: clearing the caches forces new API calls on rerun.
    if st.button("🔄 Refresh observations"):
        fetch_current.clear()
        fetch_history.clear()
    st.caption("Observations cache for 5 minutes. METARs update hourly "
               "(plus SPECI specials).")

    st.divider()
    # Reference table so users can interpret WBGT values on screen.
    st.caption("ISO 7243 WBGT limits (°C): " +
               " · ".join(f"{k} {v:g}" for k, v in ISO_LIMITS.items()))

# ---------------------------------------------------------------------------
# DATA PIPELINE — filter airports, fetch obs, compute alert set
# ---------------------------------------------------------------------------

# Keep only airports in the chosen hub classes.
sel = air[air["HUB_FY25"].isin(hubs)].reset_index(drop=True)
if sel.empty:
    st.warning("Select at least one hub size.")
    st.stop()   # nothing to show; halt the script cleanly

# Fetch live observations; fail with a readable message if NOAA is down.
try:
    obs = fetch_current(tuple(sel["ICAO"]))
except requests.RequestException as exc:
    st.error(f"Could not reach aviationweather.gov: {exc}")
    st.stop()

# Join airport metadata (name, state, lat/lon) with live observations.
# Inner join drops stations that returned no usable observation.
df = sel.merge(obs, on="ICAO", how="inner")

# Attach the display band (label + color) for each airport's WBGT.
df[["band", "rgb"]] = df["wbgt_c"].apply(lambda w: pd.Series(band_of(w)))

# Hottest first — this ordering drives the table and the "Highest WBGT" card.
df = df.sort_values("wbgt_c", ascending=False)

# Airports currently at/above the user's alert threshold.
alerts = df[df["wbgt_c"] >= threshold]

# ---------------------------------------------------------------------------
# UI — headline metric cards
# ---------------------------------------------------------------------------

c1, c2, c3, c4 = st.columns(4)
c1.metric("Airports reporting", f"{len(df)} / {len(sel)}")
c2.metric(f"Above {threshold:g} °C WBGT", len(alerts),
          delta=None if alerts.empty else "ALERT",   # red badge when nonzero
          delta_color="inverse")
c3.metric("Highest WBGT", f"{df['wbgt_c'].max():.1f} °C" if len(df) else "—",
          df.iloc[0]["LOC_ID"] if len(df) else "")   # which airport it is
c4.metric("Hottest air temp", f"{df['temp_c'].max():.1f} °C" if len(df) else "—")

# ---------------------------------------------------------------------------
# UI — three tabs: map, table, per-airport detail
# ---------------------------------------------------------------------------

tab_map, tab_table, tab_detail = st.tabs(["🗺️ Map", "📋 Table", "📈 Airport detail"])

# ---- Tab 1: national map, dots colored by WBGT band -----------------------
with tab_map:
    mdf = df.dropna(subset=["LAT", "LON"]).copy()

    # pydeck reads colors from flat columns, so split the (r,g,b) tuple.
    mdf["r"] = mdf["rgb"].apply(lambda x: x[0])
    mdf["g"] = mdf["rgb"].apply(lambda x: x[1])
    mdf["b"] = mdf["rgb"].apply(lambda x: x[2])

    layer = pdk.Layer(
        "ScatterplotLayer", data=mdf,
        get_position="[LON, LAT]",          # column expression, not Python
        get_fill_color="[r, g, b, 190]",    # 190 = slight transparency
        get_radius=28000,                   # ~28 km dots, readable at zoom 3
        pickable=True,                      # enables hover tooltips
    )
    # {column} placeholders are filled by pydeck per hovered feature.
    tooltip = {"text": "{LOC_ID} — {AIRPORT_NAME}\nWBGT {wbgt_c} °C ({band})\n"
                       "Air {temp_c} °C · RH {rh_pct}%"}

    st.pydeck_chart(pdk.Deck(
        layers=[layer], tooltip=tooltip,
        # Centered on the CONUS; zoom 3.3 shows the whole lower 48.
        initial_view_state=pdk.ViewState(latitude=39.5, longitude=-98.35, zoom=3.3),
        map_style=None))                    # None = Streamlit's default base map
    st.caption("Green safe · gold ≥26 · orange ≥28 · red ≥30 · purple ≥33 °C WBGT")

# ---- Tab 2: sortable table + CSV download ----------------------------------
with tab_table:
    # Select and rename columns for a clean, readable table.
    show = df[["LOC_ID", "AIRPORT_NAME", "STATE", "HUB_FY25", "wbgt_c", "band",
               "temp_c", "rh_pct", "wind_kt", "observed_utc"]].rename(columns={
        "LOC_ID": "ID", "AIRPORT_NAME": "Airport", "STATE": "State",
        "HUB_FY25": "Hub", "wbgt_c": "WBGT °C", "band": "Status",
        "temp_c": "Air °C", "rh_pct": "RH %", "wind_kt": "Wind kt",
        "observed_utc": "Observed (UTC)"})

    st.dataframe(show, width='stretch', hide_index=True,
                 column_config={"WBGT °C": st.column_config.NumberColumn(
                     format="%.1f")})

    # One-click export of the current snapshot (already sorted hottest-first).
    st.download_button("⬇️ Download snapshot CSV",
                       show.to_csv(index=False).encode(),
                       "catres_wbgt_snapshot.csv", "text/csv")

# ---- Tab 3: 72-hour history for one chosen airport -------------------------
with tab_detail:
    # The selectbox shows "LOC_ID — Name"; split to recover the LOC_ID.
    pick = st.selectbox("Airport", df["LOC_ID"] + " — " + df["AIRPORT_NAME"])
    icao = df.loc[df["LOC_ID"] == pick.split(" — ")[0], "ICAO"].iloc[0]

    hist = fetch_history(icao)
    if hist.empty:
        st.info("No recent observations for this station.")
    else:
        # Reshape wide -> long so Altair can color the two series.
        long = hist.melt(id_vars="observed_utc",
                         value_vars=["temp_c", "wbgt_c"],
                         var_name="series", value_name="deg_c")

        # Blue = air temperature, red = WBGT.
        chart = (alt.Chart(long).mark_line(point=True).encode(
            x=alt.X("observed_utc:T", title="Time (UTC)"),
            y=alt.Y("deg_c:Q", title="°C"),
            color=alt.Color("series:N", title="",
                            scale=alt.Scale(domain=["temp_c", "wbgt_c"],
                                            range=["#1f77b4", "#d62728"])))
            .properties(height=340))

        # Dashed horizontal rule marking the user's alert threshold.
        rule = alt.Chart(pd.DataFrame({"y": [threshold]})).mark_rule(
            color="red", strokeDash=[6, 4]).encode(y="y:Q")

        st.altair_chart(chart + rule, width='stretch')
        st.caption(f"{icao}: air temperature vs WBGT, last 72 h. "
                   f"Dashed line = alert threshold ({threshold:g} °C).")

# ---------------------------------------------------------------------------
# Footer — methodology disclaimer
# ---------------------------------------------------------------------------

st.divider()
st.caption("CATRES — Center for Air Transportation Resiliency · WBGT estimated "
           "from 2 m air temperature & dewpoint (fixed wind/radiation "
           "assumption, Bernard & Iheanacho 2015); on-site WBGT meters remain "
           "authoritative for safety decisions.")
