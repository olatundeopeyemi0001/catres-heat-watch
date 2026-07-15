# CATRES Airport Heat Watch

Live WBGT (Wet Bulb Globe Temperature) alert dashboard for the 390 US primary
airports, powered by on-field AWOS/ASOS observations from the free
aviationweather.gov METAR API.

WBGT chain: relative humidity (Magnus) → NWS heat index → WBGT
(Bernard & Iheanacho 2015, the conversion used by NASA ARSET / UHE-Daily) →
ISO 7243 occupational thresholds.

## Features
- Live map of all reporting airports, color-coded by WBGT band
- Sortable alert table with CSV snapshot download
- Per-airport 72-hour temperature/WBGT history with threshold line
- Hub-size filter and adjustable alert threshold
- 5-minute observation caching (polite to the NOAA API)

## Run locally
```
pip install -r requirements.txt
streamlit run app.py
```

## Deploy free (Streamlit Community Cloud)
1. Create a GitHub repository and push this folder's contents
   (`app.py`, `requirements.txt`, `CATRES_Primary_Airports_390_Geocoded.csv`).
2. Go to https://share.streamlit.io → **New app** → pick the repo,
   branch `main`, file `app.py` → **Deploy**.
3. Share the app URL with the team. The app sleeps after inactivity;
   opening the link wakes it in ~30 s.

## Files
| File | Purpose |
|------|---------|
| `app.py` | The dashboard |
| `CATRES_Primary_Airports_390_Geocoded.csv` | 390 primary airports with ICAO codes + coordinates |
| `requirements.txt` | Dependencies |

*WBGT here is estimated from 2 m air temperature and dewpoint with fixed
wind/radiation assumptions; on-site WBGT meters remain authoritative for
worker-safety decisions.*
