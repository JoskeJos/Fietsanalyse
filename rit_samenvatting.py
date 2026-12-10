"""
Eén compacte samenvatting per rit (NP, TSS-basis, pieken, zonetijden, efficiëntie, ...).

De samenvattingen worden bewaard in rit_samenvatting_cache.json. Een rit wordt dus maar één keer
doorgerekend; daarna zijn de analysepagina's snel. De berekeningen gebruiken dezelfde functies als
de ritanalyse (daganalyse.py), zodat alle cijfers overeenkomen.
"""
import json
import time
from datetime import date, timedelta
from pathlib import Path

import numpy as np
import pandas as pd

from daganalyse import normalised_power, beste_gemiddelde_vermogen, hartslag_vermogen_ontkoppeling

BASE_DIR = Path(__file__).parent
CACHE_BESTAND = BASE_DIR / "rit_samenvatting_cache.json"
VENSTER_DAGEN = 210           # 90 dagen + 120 dagen inloop voor CTL/ATL (zelfde als de PMC-grafiek)
HERPROBEER_LEEG_SEC = 6 * 3600
VERSIE = 2

_geheugen = {"mtime": None, "data": {}}


def lees_cache():
    """Alle bewaarde samenvattingen: {rit_id (str): samenvatting}."""
    try:
        mtime = CACHE_BESTAND.stat().st_mtime
    except OSError:
        return {}
    if _geheugen["mtime"] == mtime:
        return _geheugen["data"]
    try:
        data = json.loads(CACHE_BESTAND.read_text(encoding="utf-8")).get("ritten", {})
    except (OSError, ValueError, AttributeError):
        data = {}
    _geheugen["mtime"], _geheugen["data"] = mtime, data
    return data


def _schrijf_cache(data):
    try:
        CACHE_BESTAND.write_text(json.dumps({"versie": VERSIE, "ritten": data}, ensure_ascii=False), encoding="utf-8")
        _geheugen["mtime"] = CACHE_BESTAND.stat().st_mtime
        _geheugen["data"] = data
    except OSError:
        pass


def _f(x, nd=1):
    try:
        x = float(x)
    except (TypeError, ValueError):
        return None
    return round(x, nd) if np.isfinite(x) else None


def bereken_samenvatting(df):
    s = {"v": VERSIE, "dur": int(len(df))}
    if "power" in df.columns and df["power"].notna().any():
        p = df["power"]
        s["np"] = _f(normalised_power(p))
        s["gem"] = _f(p.mean())
        s["pmax"] = _f(p.max())
        for sleutel, sec in (("pk5", 5), ("pk60", 60), ("pk300", 300), ("pk1200", 1200), ("pk3600", 3600)):
            s[sleutel] = _f(beste_gemiddelde_vermogen(df, sec))
        pp = p.dropna()
        pp = pp[pp > 0]
        if not pp.empty:
            bins = (pp // 10 * 10).astype(int).value_counts()
            s["hist"] = {str(int(k)): int(v) for k, v in bins.items()}
    if "heart_rate" in df.columns and df["heart_rate"].notna().any() and df["heart_rate"].mean() > 0:
        s["hr"] = _f(df["heart_rate"].mean())
        if s.get("np"):
            s["ef"] = _f(s["np"] / s["hr"], 3)
    if "cadence" in df.columns:
        c = df["cadence"].dropna()
        c = c[c > 0]
        if len(c) > 30:
            s["cad"] = _f(c.mean())
    s["drift"] = _f(hartslag_vermogen_ontkoppeling(df))
    return s


def _rit_datum(rit):
    try:
        return date.fromisoformat((rit.get("departed_at") or "")[:10])
    except ValueError:
        return None


def ontbrekende_ritten(ritten, dagen=VENSTER_DAGEN):
    """Ritten in het venster waarvan nog geen (bruikbare) samenvatting bestaat, nieuwste eerst."""
    cache = lees_cache()
    grens = date.today() - timedelta(days=dagen)
    nu = time.time()
    open_ = []
    for r in ritten:
        d, rid = _rit_datum(r), r.get("id")
        if d is None or d < grens or rid is None:
            continue
        item = cache.get(str(rid))
        if (item is None or (item.get("leeg") and nu - item.get("ts", 0) > HERPROBEER_LEEG_SEC)
                or (not item.get("leeg") and item.get("v", 0) < VERSIE)):
            open_.append(r)
    open_.sort(key=lambda r: r.get("departed_at") or "", reverse=True)
    return open_


def verwerk_ritten(te_doen, laad_fn, max_aantal=25):
    """Rekent maximaal max_aantal ritten door en bewaart ze. Geeft het aantal verwerkte ritten terug."""
    cache = dict(lees_cache())
    verwerkt = 0
    for r in te_doen[:max_aantal]:
        try:
            df = laad_fn(r["id"])
            if df is None or df.empty:
                cache[str(r["id"])] = {"leeg": True, "ts": time.time()}
            else:
                cache[str(r["id"])] = bereken_samenvatting(df)
        except Exception:
            cache[str(r["id"])] = {"leeg": True, "ts": time.time()}
        verwerkt += 1
        if verwerkt % 5 == 0:
            _schrijf_cache(cache)
    _schrijf_cache(cache)
    return verwerkt
