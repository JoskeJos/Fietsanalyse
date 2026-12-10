"""
Intervals.icu-koppeling voor ApexVeloData.

Bewaart links/rechts-balans en RPE per Ride with GPS-rit in één cache.
"""

import gzip
import json
import os
import struct
import time
from datetime import timedelta
from pathlib import Path
from typing import Any, Dict, Iterable, Optional, Tuple

import pandas as pd
import requests


ATLEET_ID_STANDAARD = "i717162"
BASIS_URL = "https://intervals.icu/api/v1"

BASE_DIR = Path(__file__).parent
CACHE_BESTAND = BASE_DIR / "lr_balans_cache.json"
INSTELLINGEN_BESTAND = BASE_DIR / "apexvelodata_instellingen.json"

NIET_GEVONDEN_GELDIG_SEC = 24 * 3600
HTTP_TIMEOUT_SEC = 30


BASE_TYPES = {
    0x00: ("B", 1, 0xFF),
    0x01: ("b", 1, 0x7F),
    0x02: ("B", 1, 0xFF),
    0x83: ("h", 2, 0x7FFF),
    0x84: ("H", 2, 0xFFFF),
    0x85: ("i", 4, 0x7FFFFFFF),
    0x86: ("I", 4, 0xFFFFFFFF),
    0x07: ("s", 1, None),
    0x88: ("f", 4, None),
    0x89: ("d", 8, None),
    0x0A: ("B", 1, 0x00),
    0x8B: ("H", 2, 0x0000),
    0x8C: ("I", 4, 0x00000000),
    0x0D: ("B", 1, 0xFF),
    0x8E: ("q", 8, 0x7FFFFFFFFFFFFFFF),
    0x8F: ("Q", 8, 0xFFFFFFFFFFFFFFFF),
    0x90: ("Q", 8, 0xFFFFFFFFFFFFFFFF),
}


def lees_fit(pad_of_bytes):
    """Geeft een lijst (mesg_num, {veldnummer: waarde}) terug."""
    if isinstance(pad_of_bytes, (bytes, bytearray)):
        data = bytes(pad_of_bytes)
    else:
        with open(pad_of_bytes, "rb") as bestand:
            data = bestand.read()

    kop = data[0] if data else 0
    pos = kop
    eind = len(data) - 2
    defs = {}
    berichten = []
    laatste_ts = 0

    while pos < eind:
        header = data[pos]
        pos += 1

        if header & 0x80:
            lokaal = (header >> 5) & 0x03
            offset = header & 0x1F
            ts = (laatste_ts & ~0x1F) | offset

            if offset < (laatste_ts & 0x1F):
                ts += 0x20

            laatste_ts = ts

            if lokaal not in defs:
                continue

            definitie = defs[lokaal]
            waarden, pos = _lees_fit_data(data, pos, definitie)
            waarden[253] = ts
            berichten.append((definitie["mesg"], waarden))

        elif header & 0x40:
            lokaal = header & 0x0F
            pos += 1

            if pos + 3 > len(data):
                break

            endianness = "<" if data[pos] == 0 else ">"
            pos += 1
            mesg = struct.unpack_from(endianness + "H", data, pos)[0]
            pos += 2
            aantal_velden = data[pos]
            pos += 1

            velden = []

            for _ in range(aantal_velden):
                if pos + 3 > len(data):
                    break

                veldnummer = data[pos]
                grootte = data[pos + 1]
                base_type = data[pos + 2]
                pos += 3
                velden.append((veldnummer, grootte, base_type))

            defs[lokaal] = {
                "mesg": mesg,
                "end": endianness,
                "velden": velden,
            }

        else:
            lokaal = header & 0x0F

            if lokaal not in defs:
                continue

            definitie = defs[lokaal]
            waarden, pos = _lees_fit_data(data, pos, definitie)

            if 253 in waarden:
                laatste_ts = waarden[253]

            berichten.append((definitie["mesg"], waarden))

    return berichten


def _lees_fit_data(data, pos, definitie):
    waarden = {}

    for veldnummer, grootte, base_type in definitie["velden"]:
        base_info = BASE_TYPES.get(base_type)

        if pos + grootte > len(data):
            return waarden, len(data)

        ruw = data[pos:pos + grootte]
        pos += grootte

        if base_info is None:
            continue

        teken, verwachte_grootte, ongeldig = base_info

        if grootte != verwachte_grootte:
            continue

        waarde = struct.unpack(
            definitie["end"] + teken,
            ruw,
        )[0]

        if ongeldig is not None and waarde == ongeldig:
            continue

        waarden[veldnummer] = waarde

    return waarden, pos


def balans_uit_fit(inhoud):
    """
    Geeft (links %, rechts %) terug uit een FIT-bestand.
    Geeft None terug wanneer er geen bruikbare balansgegevens zijn.
    """
    if inhoud[:2] == b"\x1f\x8b":
        try:
            inhoud = gzip.decompress(inhoud)
        except (gzip.BadGzipFile, EOFError):
            return None

    rechts_waarden = []

    for mesg, waarden in lees_fit(inhoud):
        if mesg != 20 or 30 not in waarden:
            continue

        if 7 in waarden and waarden[7] <= 0:
            continue

        raw_balance = waarden[30]
        pct = raw_balance & 0x7F

        if pct <= 0 or pct >= 100:
            continue

        if raw_balance & 0x80:
            rechts_waarden.append(pct)
        else:
            rechts_waarden.append(100 - pct)

    if len(rechts_waarden) < 30:
        return None

    rechts = sum(rechts_waarden) / len(rechts_waarden)
    links = 100.0 - rechts

    return round(links, 1), round(rechts, 1)


def _sleutel():
    sleutel = os.environ.get("INTERVALS_ICU_API_KEY")

    if sleutel:
        return sleutel.strip()

    try:
        instellingen = json.loads(
            INSTELLINGEN_BESTAND.read_text(encoding="utf-8")
        )
        sleutel = instellingen.get("intervals_icu_api_key")
        return str(sleutel).strip() if sleutel else None
    except (OSError, ValueError, TypeError):
        return None


def _atleet_id():
    return (
        os.environ.get(
            "INTERVALS_ICU_ATHLETE_ID",
            ATLEET_ID_STANDAARD,
        )
        or ATLEET_ID_STANDAARD
    ).strip()


def _get(pad, **params):
    sleutel = _sleutel()

    if not sleutel:
        return None

    try:
        antwoord = requests.get(
            BASIS_URL + pad,
            auth=("API_KEY", sleutel),
            params=params or None,
            timeout=HTTP_TIMEOUT_SEC,
        )
    except requests.RequestException:
        return None

    if antwoord.status_code != 200:
        return None

    return antwoord


def _lees_cache():
    try:
        data = json.loads(
            CACHE_BESTAND.read_text(encoding="utf-8")
        )
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError, TypeError):
        return {}


def _schrijf_cache(cache):
    try:
        CACHE_BESTAND.write_text(
            json.dumps(cache, ensure_ascii=False, indent=2),
            encoding="utf-8",
        )
    except OSError:
        pass


def _tijd(waarde):
    tijd = pd.to_datetime(waarde, utc=True, errors="coerce")
    return tijd if pd.notna(tijd) else None


def _float_waarde(waarde):
    if waarde is None or isinstance(waarde, bool):
        return None

    try:
        resultaat = float(waarde)
        if pd.isna(resultaat):
            return None
        return resultaat
    except (TypeError, ValueError):
        return None


def zoek_passende_activiteit(rit_meta, activiteiten):
    """Kiest de juiste Intervals.icu-activiteit op duur en starttijd."""
    duur = _float_waarde(rit_meta.get("duration")) or 0.0
    start = _tijd(rit_meta.get("departed_at"))

    beste = None
    beste_score = None

    for activiteit in activiteiten:
        if not isinstance(activiteit, dict):
            continue

        activiteit_duur = []

        for sleutel in ("elapsed_time", "moving_time"):
            waarde = _float_waarde(activiteit.get(sleutel))
            if waarde is not None and waarde > 0:
                activiteit_duur.append(waarde)

        if not activiteit_duur:
            continue

        if duur > 0:
            duurverschil = (
                min(
                    abs(waarde - duur)
                    for waarde in activiteit_duur
                )
                / max(duur, 1.0)
            )
        else:
            duurverschil = 0.0

        startverschil = 10 ** 6

        if start is not None:
            for sleutel in ("start_date", "start_date_local"):
                tijd = _tijd(activiteit.get(sleutel))

                if tijd is not None:
                    verschil = (
                        abs((tijd - start).total_seconds()) / 60.0
                    )
                    startverschil = min(startverschil, verschil)

        past_op_duur = (
            duurverschil <= 0.10
            or (
                startverschil <= 15
                and duurverschil <= 0.35
            )
        )

        if not past_op_duur:
            continue

        score = duurverschil + startverschil / 600.0

        if beste_score is None or score < beste_score:
            beste = activiteit
            beste_score = score

    return beste


def _lees_rpe(activiteit):
    """Leest RPE uit rpe, icu_rpe of perceived_exertion."""
    if not isinstance(activiteit, dict):
        return None

    for sleutel in (
        "rpe",
        "icu_rpe",
        "perceived_exertion",
    ):
        waarde = _float_waarde(activiteit.get(sleutel))

        if waarde is not None and 0 <= waarde <= 10:
            return waarde

    return None


def haal_intervals_gegevens(rit_meta):
    """
    Haalt RPE, feel en links/rechts-balans op voor één RWGPS-rit.

    Geeft altijd een dictionary terug en gooit geen fout naar Streamlit.
    """
    leeg = {
        "intervals_id": None,
        "rpe": None,
        "feel": None,
        "links": None,
        "rechts": None,
    }

    try:
        rit_id = str(rit_meta.get("id"))

        if not rit_id or rit_id == "None":
            return leeg

        cache = _lees_cache()
        item = cache.get(rit_id)

        if isinstance(item, dict):
            if "links" in item or "rpe" in item:
                return {**leeg, **item}

            gecontroleerd_op = item.get(
                "rpe_gecontroleerd_op",
                item.get("ts", 0),
            )

            if (
                time.time() - _float_waarde(
                    gecontroleerd_op
                )
                < NIET_GEVONDEN_GELDIG_SEC
            ):
                return {**leeg, **item}

        if not _sleutel():
            return leeg

        start = _tijd(rit_meta.get("departed_at"))

        if start is None:
            return leeg

        antwoord = _get(
            f"/athlete/{_atleet_id()}/activities",
            oldest=(start - timedelta(days=1)).strftime("%Y-%m-%d"),
            newest=(start + timedelta(days=1)).strftime("%Y-%m-%d"),
        )

        if antwoord is None:
            return leeg

        try:
            activiteiten = antwoord.json()
        except (json.JSONDecodeError, ValueError):
            return leeg

        if not isinstance(activiteiten, list):
            return leeg

        activiteit = zoek_passende_activiteit(
            rit_meta,
            activiteiten,
        )

        if activiteit is None:
            cache[rit_id] = {
                "rpe_gecontroleerd_op": time.time(),
                "ts": time.time(),
            }
            _schrijf_cache(cache)
            return leeg

        resultaat = {
            "intervals_id": str(
                activiteit.get("id")
            ) if activiteit.get("id") is not None else None,
            "rpe": _lees_rpe(activiteit),
            "feel": _float_waarde(
                activiteit.get("feel")
            ),
            "links": None,
            "rechts": None,
        }

        # Indien RPE niet in de lijst zit, haal het detail op.
        if (
            activiteit.get("id") is not None
            and resultaat["rpe"] is None
        ):
            detail_antwoord = _get(
                f"/activity/{activiteit['id']}"
            )

            if detail_antwoord is not None:
                try:
                    detail = detail_antwoord.json()
                    resultaat["rpe"] = _lees_rpe(detail)

                    if detail.get("feel") is not None:
                        resultaat["feel"] = _float_waarde(
                            detail["feel"]
                        )
                except (json.JSONDecodeError, ValueError):
                    pass

        # FIT-bestand ophalen voor links/rechts-balans.
        if activiteit.get("id") is not None:
            for pad in (
                f"/activity/{activiteit['id']}/fit-file",
                f"/activity/{activiteit['id']}/file",
            ):
                fit_antwoord = _get(pad)

                if (
                    fit_antwoord is not None
                    and fit_antwoord.content
                ):
                    try:
                        balans = balans_uit_fit(
                            fit_antwoord.content
                        )
                    except Exception:
                        balans = None

                    if balans:
                        resultaat["links"], resultaat["rechts"] = balans
                        break

        resultaat["rpe_gecontroleerd_op"] = time.time()
        resultaat["ts"] = time.time()

        cache[rit_id] = resultaat
        _schrijf_cache(cache)

        return resultaat

    except Exception:
        return leeg


def haal_rpe(rit_meta):
    """Geeft uitsluitend de RPE van één rit terug."""
    return haal_intervals_gegevens(rit_meta).get("rpe")


def haal_lr_balans(rit_meta):
    """Geeft (links %, rechts %) terug of None."""
    gegevens = haal_intervals_gegevens(rit_meta)

    links = gegevens.get("links")
    rechts = gegevens.get("rechts")

    if links is None or rechts is None:
        return None

    return links, rechts


def haal_intervals_activiteiten(start):
    """Optionele hulpfunctie om activiteiten rond een datum op te halen."""
    return _get(
        f"/athlete/{_atleet_id()}/activities",
        oldest=(start - timedelta(days=1)).strftime("%Y-%m-%d"),
        newest=(start + timedelta(days=1)).strftime("%Y-%m-%d"),
    )


def wis_cache(rit_id=None):
    """Verwijdert de volledige cache of één rit-ID."""
    if rit_id is None:
        try:
            CACHE_BESTAND.unlink(missing_ok=True)
        except OSError:
            pass
        return

    cache = _lees_cache()
    cache.pop(str(rit_id), None)
    _schrijf_cache(cache)