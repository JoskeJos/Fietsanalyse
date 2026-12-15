"""
intervals_icu.py — lokaal opgeslagen brug naar Intervals.icu voor ApexVeloData.

Vervangt je huidige intervals_icu.py. Haalt in één synchronisatie op en bewaart
die DAARNA in een lokaal cache-bestand (intervals_cache.json, naast app.py),
zodat je app nooit traag wordt door API-verzoeken tijdens het klikken:

  Per rit (activities):
    - RPE (perceived_exertion) + sRPE-belasting (RPE x minuten)
    - links/rechts-balans (indien Intervals die als activity-veld meegeeft)
    - icu_training_load (TSS volgens Intervals, als controlemeting)

  Per dag (wellness):
    - alleen de velden die je handmatig invult (slaapduur, vermoeidheid,
      pijn, gemoed, motivatie, ...); lege dagen worden overgeslagen.

Verversen doe je expliciet (bv. één keer per dag of na een sync-knop):
    python intervals_icu.py                     (los van Streamlit)
of vanuit code/UI:
    ververs_intervallen()                       (haalt alleen nieuwe/verouderde rijen)
    ververs_intervallen(forceer=True)           (ververs ook recente rijen, bv. na
                                                  het invullen van een RPE)

De sleutels komen uit omgevingsvariabelen (nooit uit de code):
    INTERVALS_API_KEY
    INTERVALS_ATHLETE_ID
Heeten jouw variabelen anders? Pas dan SLEUTEL_NAMEN hieronder aan, of vul
API_KEY_WAARDE / ATHLETE_ID_WAARDE hieronder direct in.
"""

import json
import math
import os
import time
from datetime import date, datetime, timedelta
from pathlib import Path

import requests

try:
    import streamlit as st
except ImportError:
    st = None

try:
    from streamlit.errors import StreamlitSecretNotFoundError
except ImportError:
    class StreamlitSecretNotFoundError(Exception):
        pass

# ====================================================================================
# CONFIG — pas hier zo nodig iets aan; verder hoef je niets te wijzigen.
# ====================================================================================
SLEUTEL_NAMEN = {
    "api_key": ["INTERVALS_API_KEY"],
    "athlete_id": ["INTERVALS_ATHLETE_ID"],
}

# Liever rechtstreeks in de code? Vul dan hier de waardes in (laat leeg "" om
# de omgevingsvariabelen te gebruiken).
API_KEY_WAARDE = ""
ATHLETE_ID_WAARDE = ""

BASIS_URL = "https://intervals.icu/api/v1"
TIMEOUT_SEC = 30

# Leeftijd van de cache in uren waarna een rit/dag bij de volgende synchronisatie
# opnieuw mag worden opgehaald.
CACHE_VERSENSELINGS_UREN = 24

# Maximale aantal datums dat per synchronisatie wordt verversd (houdt het snel en
# voorkomt rate limiting).
MAX_NIEUWE_PER_RUN = 60

# Map en bestandsnaam van de lokale cache (zelfde map als app.py).
CACHE_MAP = Path(__file__).parent
CACHE_BESTAND = CACHE_MAP / "intervals_cache.json"

# Welke wellness-velden worden bewaard (de rest wordt genegeerd).
WELLNESS_VELDEN = (
    "sleepSecs", "sleepScore", "restingHR", "hrv", "weight",
    "fatigue", "soreness", "stress", "mood", "motivation", "comments",
)

# Kernvelden die per rit worden opgehaald.
ACTIVITY_VELDEN_BASIS = (
    "id", "name", "start_date_local", "perceived_exertion",
    "icu_training_load", "moving_time", "distance",
)

# Kandidaatvelden voor de links/rechts-balans. De eerste die Intervals.icu
# ondersteunt wordt gebruikt; bestaat er geen van, dan blijft de balans leeg
# (zelfde gedrag als "niet gemeten").
ACTIVITY_LR_KANDIDATEN = (
    "left_right_balance",
    "icu_left_right_balance",
    "lr_balance",
)


# ====================================================================================
# Sleutels
# ====================================================================================
def _waarde(soort):
    if soort == "api_key" and API_KEY_WAARDE:
        return API_KEY_WAARDE.strip()
    if soort == "athlete_id" and ATHLETE_ID_WAARDE:
        return ATHLETE_ID_WAARDE.strip()
    for naam in SLEUTEL_NAMEN.get(soort, []):
        waarde = (os.environ.get(naam) or "").strip()
        if waarde:
            return waarde
        if st is not None:
            try:
                waarde = (st.secrets.get(naam) or "").strip()
            except (
                StreamlitSecretNotFoundError,
                AttributeError,
                KeyError,
                TypeError,
            ):
                continue
            if waarde:
                return waarde
    return ""


def _geconfigureerd():
    return bool(_waarde("api_key") and _waarde("athlete_id"))


def _auth():
    return ("API_KEY", _waarde("api_key"))


# ====================================================================================
# Lokale cache op disk (intervals_cache.json)
# Structuur:
#   {"ritten": {datum: [rit, ...]}, "dagen": {datum: {...}}, "bewaard_op": ...}
# Meerdere ritten op dezelfde dag staan in een lijst; bij het opvragen wordt de
# rit gekozen waarvan de duur het dichtst bij de RideWithGPS-rit ligt.
# ====================================================================================
def _lees_cache():
    """Geeft (ritten, dagen): dicts die ALTIJD bestaan, ook bij een leeg/kapot bestand."""
    ritten, dagen = {}, {}
    try:
        inhoud = json.loads(CACHE_BESTAND.read_text(encoding="utf-8"))
        if isinstance(inhoud, dict):
            ritten = inhoud.get("ritten") or {}
            dagen = inhoud.get("dagen") or {}
    except (OSError, ValueError, TypeError):
        pass
    return ritten, dagen


def _schrijf_cache(ritten, dagen):
    CACHE_MAP.mkdir(parents=True, exist_ok=True)
    CACHE_BESTAND.write_text(
        json.dumps(
            {
                "ritten": ritten,
                "dagen": dagen,
                "bewaard_op": datetime.now().isoformat(timespec="seconds"),
            },
            ensure_ascii=False,
            indent=1,
        ),
        encoding="utf-8",
    )


def cache_statistiek():
    """(aantal ritten, aantal dagen, bewaard_op als tekst) — voor gebruik in de UI."""
    ritten, dagen = _lees_cache()
    try:
        bewaard = json.loads(CACHE_BESTAND.read_text(encoding="utf-8")).get("bewaard_op", "?")
    except (OSError, ValueError):
        bewaard = "?"
    n_ritten = sum(len(v) for v in ritten.values() if isinstance(v, list))
    return n_ritten, len(dagen), bewaard


def wis_cache():
    try:
        CACHE_BESTAND.unlink()
    except OSError:
        pass


def _rij_vers(rij):
    return (time.time() - (rij.get("_bewaard_op") or 0)) < CACHE_VERSENSELINGS_UREN * 3600


def _lijst_vers(lijst):
    return bool(lijst) and all(_rij_vers(rij) for rij in lijst)


# ====================================================================================
# Ophalen bij Intervals.icu (alleen aangeroepen tijdens ververs_intervallen)
# ====================================================================================
def _url_activities(velden, oudste):
    return (
        f"{BASIS_URL}/athlete/{_waarde('athlete_id')}/activities"
        f"?oldest={oudste}&fields={velden}"
    )


def _haal_activities(start_datum):
    """Alle activities vanaf start_datum, met de velden die we willen bewaren."""
    alle_velden = ",".join(ACTIVITY_VELDEN_BASIS + ACTIVITY_LR_KANDIDATEN)
    basis_velden = ",".join(ACTIVITY_VELDEN_BASIS)

    eerste = requests.get(
        _url_activities(alle_velden, start_datum.isoformat()),
        auth=_auth(),
        timeout=TIMEOUT_SEC,
    )
    velden = alle_velden
    if eerste.status_code == 400:
        # Een van de l/r-kandidaatvelden bestaat blijkbaar niet: opnieuw zonder.
        eerste = requests.get(
            _url_activities(basis_velden, start_datum.isoformat()),
            auth=_auth(),
            timeout=TIMEOUT_SEC,
        )
        velden = basis_velden
    if eerste.status_code != 200:
        raise RuntimeError(f"Intervals.icu activities: fout {eerste.status_code}")

    batch = eerste.json() or []
    records = list(batch)

    while len(batch) >= 100:  # pagina's van max. 100: volledige pagina = er volgt er nog één
        oudste = (batch[-1].get("start_date_local") or "")[:10]
        if not oudste:
            break
        r = requests.get(_url_activities(velden, oudste), auth=_auth(), timeout=TIMEOUT_SEC)
        if r.status_code != 200:
            break
        batch = r.json() or []
        if not batch:
            break
        records.extend(batch)

    return records


def _vind_lr(rij):
    for k in ACTIVITY_LR_KANDIDATEN:
        if rij.get(k) is not None:
            return rij[k]
    for k, v in rij.items():
        if "balance" in k.lower() and v is not None:
            return v
    return None


def _op_activity(rij):
    """Zet één activity-record om naar ons compacte cache-formaat."""
    duur_min = (rij.get("moving_time") or 0) / 60.0
    rpe = rij.get("perceived_exertion")
    srpe = round(float(rpe) * duur_min) if rpe and duur_min else None
    return {
        "datum": (rij.get("start_date_local") or "")[:10],
        "rpe": rpe,
        "srpe": srpe,
        "lr": _vind_lr(rij),
        "tss": rij.get("icu_training_load"),
        "duur_sec": rij.get("moving_time"),
        "afstand_m": rij.get("distance"),
        "_bewaard_op": time.time(),
    }


def _haal_wellness(start_datum):
    """Wellness-log vanaf start_datum; alleen de velden uit WELLNESS_VELDEN."""
    url = (
        f"{BASIS_URL}/athlete/{_waarde('athlete_id')}/wellness"
        f"?oldest={start_datum.isoformat()}&fields={','.join(WELLNESS_VELDEN)}"
    )
    r = requests.get(url, auth=_auth(), timeout=TIMEOUT_SEC)
    if r.status_code != 200:
        raise RuntimeError(f"Intervals.icu wellness: fout {r.status_code}")
    return r.json() or []


def _op_wellness(rij):
    """Zet één wellness-record om; dagen zonder enige inhoud worden NIET bewaard."""
    dag = {"_bewaard_op": time.time()}
    for veld in WELLNESS_VELDEN:
        waarde = rij.get(veld)
        if waarde is None:
            continue
        dag[veld] = waarde
    if len(dag) <= 1:
        return None
    return rij.get("id"), dag


# ====================================================================================
# Publieke functies — deze gebruik je in analyse.py / daganalyse.py / ai_coach.py
# ====================================================================================
def _datum_voor_rit(rit_meta):
    """Geeft de lokale YYYY-MM-DD uit departed_at/start_date_local."""
    if not isinstance(rit_meta, dict):
        return None
    for sleutel in ("departed_at", "start_date_local", "datum"):
        tekst = str(rit_meta.get(sleutel) or "").strip()
        if not tekst:
            continue
        try:
            return date.fromisoformat(tekst[:10]).isoformat()
        except ValueError:
            continue
    return None


def _getal(waarde):
    try:
        getal = float(waarde)
    except (TypeError, ValueError):
        return None
    return getal if math.isfinite(getal) and getal > 0 else None


def _dichtstbijzijnde_rit(lijst, afstand, duur):
    """Kiest op afstand, of anders op duur; geeft None als geen metriek bruikbaar is."""
    if afstand is not None:
        kandidaten = [
            (rij, _getal(rij.get("afstand_m")))
            for rij in lijst
            if _getal(rij.get("afstand_m")) is not None
        ]
        if kandidaten:
            def afstand_sleutel(item):
                rij, cache_afstand = item
                cache_duur = _getal(rij.get("duur_sec"))
                duur_verschil = abs(cache_duur - duur) if cache_duur is not None and duur is not None else 0
                return abs(cache_afstand - afstand), duur_verschil

            return min(kandidaten, key=afstand_sleutel)[0]

    if duur is not None:
        kandidaten = [
            (rij, _getal(rij.get("duur_sec")))
            for rij in lijst
            if _getal(rij.get("duur_sec")) is not None
        ]
        if kandidaten:
            return min(kandidaten, key=lambda item: abs(item[1] - duur))[0]
    return None


def ververs_intervallen(forceer=False, start_datum=None, voortgang_cb=None):
    """Vult de lokale cache aan met nieuwe ritten/dagen van Intervals.icu.

    - Alleen datums die niet (of te oud) in de cache zitten worden opgehaald.
    - forceer=True ververs ook recente rijen (bv. na het invullen van een RPE).
    - start_datum: hoe ver terug; standaard 365 dagen.
    - voortgang_cb: optioneel callback(tekst) voor een statusbalk in Streamlit.
    Geeft terug: (aantal verversde rittendata, aantal wellnessdagen, foutmelding of None).
    """
    if not _geconfigureerd():
        return 0, 0, (
            "Geen Intervals.icu-sleutels gevonden. Zet de omgevingsvariabelen "
            "INTERVALS_API_KEY en INTERVALS_ATHLETE_ID (of vul ze in in intervals_icu.py)."
        )

    ritten, dagen = _lees_cache()
    start = start_datum or (date.today() - timedelta(days=365))

    # ------------------------------------------------------------------ activities
    if voortgang_cb:
        voortgang_cb("Ritten ophalen bij Intervals.icu...")
    nieuwe_ritten = 0
    try:
        groepen = {}
        for rij in _haal_activities(start):
            op = _op_activity(rij)
            if op["datum"]:
                groepen.setdefault(op["datum"], []).append(op)

        for datum, lijst in groepen.items():
            if MAX_NIEUWE_PER_RUN and nieuwe_ritten >= MAX_NIEUWE_PER_RUN:
                break
            bestaande = ritten.get(datum) or []
            if bestaande and not forceer and _lijst_vers(bestaande):
                continue  # nog vers genoeg: geen nieuw verzoek
            ritten[datum] = lijst
            nieuwe_ritten += 1
    except (RuntimeError, requests.RequestException, ValueError) as e:
        return nieuwe_ritten, 0, f"Ritten ophalen mislukt: {e}"

    # ------------------------------------------------------------------ wellness
    if voortgang_cb:
        voortgang_cb("Wellness-gegevens ophalen...")
    nieuwe_dagen = 0
    try:
        for rij in _haal_wellness(start) or []:
            op = _op_wellness(rij)
            if op is None:
                continue
            if MAX_NIEUWE_PER_RUN and nieuwe_dagen >= MAX_NIEUWE_PER_RUN:
                break
            sleutel, waardes = op
            bestaande = dagen.get(sleutel)
            if bestaande is None or forceer or not _rij_vers(bestaande):
                dagen[sleutel] = waardes
                nieuwe_dagen += 1
    except (RuntimeError, requests.RequestException, ValueError) as e:
        return nieuwe_ritten, nieuwe_dagen, f"Wellness ophalen mislukt: {e}"

    _schrijf_cache(ritten, dagen)
    return nieuwe_ritten, nieuwe_dagen, None


def haal_gegevens_voor_rit(rit_meta):
    """RPE / sRPE / l-r-balans / TSS voor één rit, UIT DE CACHE (geen API-verzoek).

    rit_meta: dict zoals je ritten uit RideWithGPS: met 'departed_at' of
    'start_date_local', en liefst 'distance' of 'duration'.
    Bij meerdere ritten op dezelfde dag wordt eerst op afstand gematcht, daarna
    op duur. De datum is de lokale YYYY-MM-DD in het tijdstempel (zonder UTC-conversie).
    Geeft {} terug als de datum niet in de cache zit.
    """
    ritten, _ = _lees_cache()
    datum = _datum_voor_rit(rit_meta)
    if datum is None:
        return {}
    lijst = ritten.get(datum) or []
    if not lijst:
        return {}

    if len(lijst) == 1:
        beste = lijst[0]
    else:
        afstand = _getal(rit_meta.get("distance"))
        duur = _getal(rit_meta.get("duration"))
        beste = _dichtstbijzijnde_rit(lijst, afstand, duur)
        if beste is None:
            return {}

    return {k: v for k, v in beste.items() if not k.startswith("_")}


def haal_lr_balans(rit_meta):
    """Compatibel met daganalyse.py: (links %, rechts %) of None, uit de cache.

    De waarde wordt opgevat als het % van het RECHTERbeen (zoals in FIT-bestanden);
    een fractie (0-1) wordt eerst naar procenten omgezet.
    """
    op = haal_gegevens_voor_rit(rit_meta)
    waarde = op.get("lr")
    if waarde is None:
        return None
    try:
        waarde = float(waarde)
    except (TypeError, ValueError):
        return None
    if 0 < waarde < 1:
        waarde *= 100
    if not 0 < waarde < 100:
        return None
    return round(100 - waarde, 1), round(waarde, 1)


def haal_wellness_voor_dag(dagDatum):
    """Wellness-waardes voor één dag (YYYY-MM-DD of een date-object), uit de cache."""
    _, dagen = _lees_cache()
    sleutel = dagDatum.isoformat() if hasattr(dagDatum, "isoformat") else str(dagDatum)[:10]
    return {k: v for k, v in (dagen.get(sleutel) or {}).items() if not k.startswith("_")}


def haal_rit_en_wellness_overzicht(dagen_terug=90):
    """Bulkweergave: (dict datum -> lijst ritten, dict datum -> wellness) beperkt
    tot de laatste dagen_terug dagen. Leest enkel de cache; geen API-verzoeken."""
    ritten, dagen = _lees_cache()
    grens = (date.today() - timedelta(days=dagen_terug)).isoformat()
    return (
        {k: v for k, v in ritten.items() if k >= grens},
        {k: v for k, v in dagen.items() if k >= grens},
    )


def srpe_vs_tss_overzicht(dagen_terug=90):
    """Lijst (datum, rpe, srpe, tss_intervalls) — alleen ritten mét RPE, oudste eerst.
    Gebruik dit om sRPE naast TSS te leggen in de analyse of de AI-coach."""
    ritten, _ = _lees_cache()
    grens = (date.today() - timedelta(days=dagen_terug)).isoformat()
    uit = []
    for datum, lijst in sorted(ritten.items()):
        if datum < grens:
            continue
        for rij in lijst:
            if rij.get("rpe") is not None:
                uit.append((datum, rij.get("rpe"), rij.get("srpe"), rij.get("tss")))
    return uit


# ====================================================================================
# Zelfstandig draaien:  python intervals_icu.py
# ====================================================================================
if __name__ == "__main__":
    print("Intervals.icu-cache vullen...")
    if not _geconfigureerd():
        print("Geen sleutels gevonden — zie de uitleg bovenin dit bestand.")
    else:
        n_datums, n_dagen, fout = ververs_intervallen()
        if fout:
            print(f"  Fout: {fout}")
        else:
            print(f"  {n_datums} ritdata en {n_dagen} wellnessdagen opgehaald/ververst.")
        tot_r, tot_d, bewaard = cache_statistiek()
        print(f"  Cache bevat nu {tot_r} ritten en {tot_d} dagen (bewaard op {bewaard}).")
