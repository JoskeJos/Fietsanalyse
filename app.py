import streamlit as st
import pandas as pd
import numpy as np
import requests
import json
import os
from pathlib import Path
from datetime import date

from atleet import initialiseer_atleet_state, toon_atleet_pagina

try:
    from agenda import toon_agenda_pagina
except ImportError:
    toon_agenda_pagina = None

try:
    from voeding import toon_voeding_pagina, lees_voeding_voor_rit
except ImportError:
    toon_voeding_pagina = None
    lees_voeding_voor_rit = None

try:
    from analyse import toon_analyse_pagina
except ImportError:
    toon_analyse_pagina = None

try:
    from coach import toon_coach_pagina
except ImportError:
    toon_coach_pagina = None

try:
    from test import toon_test_pagina
except ImportError:
    toon_test_pagina = None

try:
    import intervals_icu
except ImportError:
    intervals_icu = None


st.set_page_config(
    page_title="ApexVeloData - Trainingsanalyse",
    layout="wide",
    page_icon="🚴",
)

API_KEY = os.environ.get("RWGPS_API_KEY", "")
AUTH_TOKEN = os.environ.get("RWGPS_AUTH_TOKEN", "")
BASIS_URL = "https://ridewithgps.com/api/v1"

BASE_DIR = Path(__file__).parent
RITTEN_CACHE_BESTAND = BASE_DIR / "ritten_cache.json"
RIT_DATA_CACHE_MAP = BASE_DIR / "rit_data_cache"

initialiseer_atleet_state()

if "intervals_icu_auto_sync_done" not in st.session_state:
    st.session_state["intervals_icu_auto_sync_done"] = True
    if intervals_icu is not None:
        _, _, fout = intervals_icu.ververs_intervallen(forceer=False)
        if fout:
            st.warning(f"Intervals.icu automatisch synchroniseren mislukt: {fout}")

st.markdown(
    """
    <style>
    @import url('https://fonts.googleapis.com/css2?family=Inter:wght@400;600;700;800&display=swap');

    html, body, [class*="css"] {
        font-family: 'Inter', sans-serif;
    }

    [data-testid="stCollapseSidebar"],
    [data-testid="stToolbar"],
    [data-testid="stElementToolbar"] {
        display: none;
    }

    header[data-testid="stHeader"] {
        background: transparent;
    }

    .stApp {
        background: #0b0f17;
        color: #e2e8f0;
    }

    .block-container {
        padding-top: 1.5rem;
        max-width: 1400px;
    }

    .top-header {
        display: flex;
        justify-content: space-between;
        align-items: center;
        border-bottom: 1px solid #1e293b;
        padding-bottom: 1.2rem;
        margin-bottom: 1.4rem;
    }

    .hoofd-titel {
        color: #ffffff;
        font-weight: 800;
        font-size: 2.5rem;
        letter-spacing: -0.025em;
        line-height: 1.15;
    }

    .hoofd-titel .accent-rood {
        color: #ef4444;
    }

    .hoofd-subtitel {
        color: #94a3b8;
        font-size: 1.05rem;
        margin-top: 0.25rem;
    }

    .intro-tekst {
        font-family: 'Berlin Sans FB', 'Inter', sans-serif;
        font-size: 18pt;
        color: #e2e8f0;
        line-height: 1.35;
        margin-bottom: 1.2rem;
    }

    .sectie-titel {
        color: #94a3b8;
        font-size: 0.78rem;
        font-weight: 700;
        text-transform: uppercase;
        letter-spacing: 0.08em;
        margin-bottom: 0.8rem;
    }

    div[data-testid="stMetric"] {
        background: #161e2e;
        border: 1px solid #263147;
        border-radius: 10px;
        padding: 0.85rem 1rem;
    }

    div[data-testid="stMetric"] label {
        color: #94a3b8 !important;
        font-size: 0.75rem !important;
        font-weight: 600;
        text-transform: uppercase;
    }

    div[data-testid="stMetric"] div[data-testid="stMetricValue"] {
        color: #f8fafc;
        font-weight: 800;
        font-size: 1.45rem !important;
    }

    .stButton > button {
        background: #161e2e;
        border: 1px solid #28354d;
        border-radius: 8px;
        color: #e2e8f0 !important;
        font-weight: 600;
        padding: 0.5rem 0.65rem;
        text-align: left;
        line-height: 1.3;
        width: 100%;
        font-size: 0.8rem;
        transition: all 0.15s ease;
    }

    .stButton > button:hover {
        border-color: #ef4444;
        background: #1e293b;
        color: #ffffff !important;
    }

    .stButton > button[kind="primary"] {
        background: #1e293b !important;
        border: 1px solid #ef4444 !important;
        color: #ef4444 !important;
        font-weight: 700;
    }

    .dag-kop {
        color: #64748b;
        font-weight: 700;
        font-size: 0.8rem;
        text-align: center;
        padding-bottom: 0.5rem;
        text-transform: uppercase;
    }

    .dag-nummer {
        color: #94a3b8;
        font-weight: 700;
        font-size: 0.8rem;
        margin-bottom: 0.35rem;
    }

    .dag-nummer.vandaag {
        color: #ef4444;
        background: rgba(239, 68, 68, 0.15);
        display: inline-block;
        padding: 1px 6px;
        border-radius: 4px;
    }

    .dag-leeg {
        color: #334155;
        font-size: 0.75rem;
        padding: 0.6rem 0;
        text-align: center;
        border: 1px dashed #1e293b;
        border-radius: 8px;
    }

    .maand-kop {
        color: #ffffff;
        font-weight: 800;
        font-size: 1.4rem;
        text-align: center;
    }

    div[data-testid="stRadio"] > label {
        color: #94a3b8 !important;
        font-weight: 600;
    }

    div[data-testid="stRadio"] div[role="radiogroup"] label {
        color: #e2e8f0 !important;
    }

    div[data-testid="stForm"] {
        background: #111827;
        border: 1px solid #1e293b;
        border-radius: 12px;
        padding: 1.25rem;
    }

    div[data-testid="stTextInput"] label,
    div[data-testid="stNumberInput"] label,
    div[data-testid="stDateInput"] label {
        color: #94a3b8 !important;
        font-weight: 600;
        font-size: 0.85rem;
    }

    div[data-testid="stTextInput"] input,
    div[data-testid="stNumberInput"] input,
    div[data-testid="stDateInput"] input {
        background-color: #161e2e !important;
        color: #f8fafc !important;
        border: 1px solid #28354d !important;
        border-radius: 8px !important;
    }

    div[data-testid="stFormSubmitButton"] > button {
        background: #ef4444 !important;
        border: 1px solid #ef4444 !important;
        color: #ffffff !important;
        font-weight: 700 !important;
        text-align: center !important;
        padding: 0.55rem 1.2rem !important;
    }

    div[data-testid="stFormSubmitButton"] > button:hover {
        background: #dc2626 !important;
        border-color: #dc2626 !important;
    }
    </style>
    """,
    unsafe_allow_html=True,
)


def rwgps_get(url):
    try:
        response = requests.get(
            url,
            headers={
                "x-rwgps-api-key": API_KEY,
                "x-rwgps-auth-token": AUTH_TOKEN,
                "Accept": "application/json",
            },
            timeout=30,
        )
        if response.status_code != 200 or "json" not in response.headers.get("Content-Type", ""):
            return None
        return response.json()
    except requests.RequestException:
        return None


def _lees_lokale_ritten_cache():
    if not RITTEN_CACHE_BESTAND.exists():
        return []
    try:
        inhoud = json.loads(RITTEN_CACHE_BESTAND.read_text(encoding="utf-8"))
        if isinstance(inhoud, list):
            return inhoud
        if isinstance(inhoud, dict) and isinstance(inhoud.get("trips"), list):
            return inhoud["trips"]
    except (OSError, ValueError, TypeError):
        pass
    return []


def _schrijf_lokale_ritten_cache(ritten):
    try:
        RITTEN_CACHE_BESTAND.write_text(
            json.dumps(ritten, ensure_ascii=False),
            encoding="utf-8",
        )
    except OSError:
        pass


def haal_rwgps_ritten_op(forceer_sync=False):
    if not forceer_sync and "gecachete_ritten_lijst" in st.session_state:
        return st.session_state["gecachete_ritten_lijst"]

    bestaande_ritten = _lees_lokale_ritten_cache()
    samengevoegd = {
        rit["id"]: rit
        for rit in bestaande_ritten
        if rit.get("id") is not None
    }

    pagina = 1
    while pagina <= 1000:
        data = rwgps_get(f"{BASIS_URL}/trips.json?page={pagina}&page_size=50")
        if data is None:
            break

        batch = data.get("trips", [])
        if not batch:
            break

        batch_nieuwe_id = False
        for rit in batch:
            datum_str = (rit.get("departed_at") or "")[:10]
            try:
                date.fromisoformat(datum_str)
            except ValueError:
                continue

            rit_id = rit.get("id")
            if rit_id is None:
                continue

            if forceer_sync or rit_id not in samengevoegd:
                batch_nieuwe_id = True
            samengevoegd[rit_id] = rit

        if not forceer_sync and not batch_nieuwe_id:
            break

        paginering = data.get("meta", {}).get("pagination", {})
        if not paginering.get("next_page_url"):
            break
        pagina += 1

    ritten = list(samengevoegd.values())
    ritten.sort(key=lambda rit: rit.get("departed_at") or "", reverse=True)
    _schrijf_lokale_ritten_cache(ritten)
    st.session_state["gecachete_ritten_lijst"] = ritten
    return ritten


def _verwerk_trackpoints_naar_df(track_points):
    if not track_points:
        return pd.DataFrame()

    df = pd.DataFrame(track_points).rename(
        columns={
            "p": "power",
            "h": "heart_rate",
            "c": "cadence",
            "t": "timestamp",
            "e": "elevation",
            "s": "speed",
            "d": "afstand_m",
            "lap": "lap",
        }
    )

    if "speed" in df.columns:
        df["speed"] = pd.to_numeric(df["speed"], errors="coerce") * 3.6

    if "timestamp" in df.columns:
        ts = pd.to_numeric(df["timestamp"], errors="coerce")
        start_ts = ts.dropna().iloc[0] if ts.notna().any() else 0
        elapsed_sec = (ts - start_ts).clip(lower=0)
        df["training_tijd"] = pd.to_datetime(elapsed_sec, unit="s", origin="unix")
    else:
        df["training_tijd"] = pd.to_datetime(
            np.arange(len(df)),
            unit="s",
            origin="unix",
        )

    if "afstand_m" in df.columns:
        df["afstand_km"] = pd.to_numeric(df["afstand_m"], errors="coerce") / 1000

    return df


@st.cache_data(show_spinner=False)
def laad_rwgps_rit_data(trip_id):
    RIT_DATA_CACHE_MAP.mkdir(parents=True, exist_ok=True)
    cache_bestand = RIT_DATA_CACHE_MAP / f"rit_{trip_id}.json.gz"

    if cache_bestand.exists():
        try:
            df = pd.read_json(cache_bestand, compression="gzip")
            if "training_tijd" in df.columns:
                df["training_tijd"] = pd.to_datetime(df["training_tijd"])
            if not df.empty:
                return df
        except Exception:
            pass

    data = rwgps_get(f"{BASIS_URL}/trips/{trip_id}.json")
    if data is None:
        return pd.DataFrame()

    track_points = data.get("trip", {}).get("track_points", [])
    df = _verwerk_trackpoints_naar_df(track_points)

    if not df.empty:
        try:
            df.to_json(cache_bestand, compression="gzip", date_format="iso")
        except Exception:
            pass

    return df


def toon_voeding_ritsamenvatting(rit_id):
    """Toont opgeslagen voedingsinvoer onder de analyse van de geselecteerde rit."""
    if lees_voeding_voor_rit is None:
        return

    invoer = lees_voeding_voor_rit(rit_id)
    if not invoer:
        return

    st.markdown("---")
    st.subheader("Voeding tijdens deze rit")

    totaal = float(invoer.get("totaal_koolhydraten_g") or 0)
    per_uur = invoer.get("koolhydraten_per_uur")
    status = invoer.get("status", "Niet berekend")

    c1, c2, c3 = st.columns(3)
    c1.metric("Totaal koolhydraten", f"{totaal:.1f} g")
    c2.metric(
        "Koolhydraten per uur",
        f"{float(per_uur):.1f} g/u" if per_uur is not None else "-",
    )
    c3.metric("Doel", "90–120 g/u", status)

    producten = invoer.get("producten", [])
    if producten:
        tabel = pd.DataFrame(
            [
                {
                    "Product": item.get("naam", ""),
                    "Hoeveelheid": (
                        f"{item.get('hoeveelheid', 0):g} "
                        f"{item.get('eenheid', '')}"
                    ),
                    "Koolhydraten": (
                        f"{float(item.get('koolhydraten_g') or 0):.1f} g"
                    ),
                }
                for item in producten
            ]
        )
        st.dataframe(tabel, hide_index=True, width="stretch")


if "actieve_pagina" not in st.session_state:
    st.session_state["actieve_pagina"] = "Agenda"

st.markdown(
    """
    <div class="top-header">
        <div>
            <div class="hoofd-titel">🚴 Mijn <span class="accent-rood">Trainingsanalyse</span></div>
            <div class="hoofd-subtitel">Trainingsagenda &amp; diepgaande vermogensanalyse (Ride with GPS)</div>
        </div>
    </div>
    """,
    unsafe_allow_html=True,
)

st.markdown(
    """
    <div class="intro-tekst">
        Jouw trainingen, dag na dag<br>
        Ritten, werklast en recuperatie van je dag, week, maand, jaar of je carriére
    </div>
    """,
    unsafe_allow_html=True,
)

nav_kols = st.columns([1, 1, 1, 1, 1, 1, 0.5, 1.5])
pagina_namen = ["Agenda", "Voeding", "Analyse", "Atleet", "Coach", "Test"]

for idx, p_naam in enumerate(pagina_namen):
    with nav_kols[idx]:
        is_actief = st.session_state["actieve_pagina"] == p_naam
        if st.button(
            p_naam,
            key=f"nav_{p_naam}",
            type="primary" if is_actief else "secondary",
            width="stretch",
        ):
            st.session_state["actieve_pagina"] = p_naam
            if p_naam != "Agenda":
                st.session_state.pop("actieve_rit_id", None)
            st.rerun()


with nav_kols[7]:
    if st.button("🔄 Sync RWGPS", key="sync_rwgps_knop", width="stretch"):
        st.session_state.pop("gecachete_ritten_lijst", None)
        with st.spinner("Alle ritten ophalen..."):
            haal_rwgps_ritten_op(forceer_sync=True)
        st.rerun()

st.markdown("")

actieve_pagina = st.session_state["actieve_pagina"]

if actieve_pagina == "Agenda":
    if toon_agenda_pagina:
        ritten = haal_rwgps_ritten_op()
        toon_agenda_pagina(
            ritten,
            st.session_state["atleet_gegevens"],
            laad_rwgps_rit_data,
        )

        actieve_rit_id = st.session_state.get("actieve_rit_id")
        if actieve_rit_id is not None:
            toon_voeding_ritsamenvatting(actieve_rit_id)
    else:
        st.markdown('<div class="sectie-titel">AGENDA</div>', unsafe_allow_html=True)
        st.info("Plaats het bestand 'agenda.py' in dezelfde map als 'app.py'")

elif actieve_pagina == "Voeding":
    if toon_voeding_pagina:
        ritten = haal_rwgps_ritten_op()
        geselecteerde_rit_id = st.session_state.get("voeding_geselecteerde_rit_id")
        geselecteerde_rit = next(
            (
                rit for rit in ritten
                if str(rit.get("id")) == str(geselecteerde_rit_id)
            ),
            None,
        )
        toon_voeding_pagina(
            ritten=ritten,
            geselecteerde_rit=geselecteerde_rit,
        )
    else:
        st.markdown('<div class="sectie-titel">VOEDING</div>', unsafe_allow_html=True)
        st.error("Plaats het bestand 'voeding.py' in dezelfde map als 'app.py'.")

elif actieve_pagina == "Analyse":
    if toon_analyse_pagina:
        ritten = haal_rwgps_ritten_op()
        toon_analyse_pagina(
            ritten,
            st.session_state["atleet_gegevens"],
            laad_rwgps_rit_data,
        )
    else:
        st.markdown('<div class="sectie-titel">ANALYSE</div>', unsafe_allow_html=True)
        st.info("Plaats het bestand 'analyse.py' in dezelfde map als 'app.py'")

elif actieve_pagina == "Atleet":
    toon_atleet_pagina()

elif actieve_pagina == "Coach":
    if toon_coach_pagina:
        ritten = haal_rwgps_ritten_op()
        toon_coach_pagina(ritten, st.session_state["atleet_gegevens"])
    else:
        st.markdown('<div class="sectie-titel">COACH</div>', unsafe_allow_html=True)
        st.info("Plaats het bestand 'coach.py' in dezelfde map als 'app.py'")

elif actieve_pagina == "Test":
    if toon_test_pagina:
        ritten = haal_rwgps_ritten_op()
        toon_test_pagina(ritten, st.session_state["atleet_gegevens"])
    else:
        st.markdown('<div class="sectie-titel">TEST</div>', unsafe_allow_html=True)
        st.info("Plaats het bestand 'test.py' in dezelfde map als 'app.py'")

with st.sidebar:
    if st.button("🔄 Intervals.icu verversen", key="sync_intervals_icu_knop"):
        if intervals_icu is None:
            st.error("Intervals.icu-module is niet beschikbaar.")
            st.rerun()

        with st.spinner("Intervals.icu verversen..."):
            ritdatums, wellnessdagen, fout = intervals_icu.ververs_intervallen(
                forceer=True
            )
        if fout:
            st.error(fout)
        else:
            st.success(
                f"Intervals.icu bijgewerkt: {ritdatums} ritdatums en "
                f"{wellnessdagen} wellnessdagen."
            )
        st.rerun()
