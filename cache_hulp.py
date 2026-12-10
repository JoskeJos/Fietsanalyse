import json
import math
from pathlib import Path
from datetime import date, timedelta
import streamlit as st

BASE_DIR = Path(__file__).parent
PR90_CACHE_BESTAND = BASE_DIR / "pr_90d_cache.json"


def _lees_pr_cache():
    if not PR90_CACHE_BESTAND.exists():
        return {}
    try:
        data = json.loads(PR90_CACHE_BESTAND.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError, TypeError):
        return {}


def _schrijf_pr_cache(cache_dict):
    try:
        PR90_CACHE_BESTAND.write_text(
            json.dumps(cache_dict, ensure_ascii=False, indent=2),
            encoding="utf-8",
        )
    except OSError:
        pass


def beste_vermogen_voor_duur(df, seconden):
    if df.empty or "power" not in df.columns or df["power"].notna().sum() < seconden:
        return None
    return float(df["power"].rolling(window=seconden, min_periods=seconden).mean().max())


def haal_90d_pr_curve_gecached(actieve_rit_meta, alle_ritten, laad_rit_data_fn, intervallen_sec):
    """
    Haalt de beste 90-dagen vermogenswaarden op voor een rit.
    Gebruikt zowel session_state als een permanente JSON-cache op schijf (pr_90d_cache.json),
    zodat ritten nooit meer opnieuw berekend of gedownload hoeven te worden.
    """
    if not alle_ritten:
        return {}

    rit_id = str(actieve_rit_meta.get("id"))
    if f"pr90_{rit_id}" in st.session_state:
        return st.session_state[f"pr90_{rit_id}"]

    try:
        rit_dag = date.fromisoformat((actieve_rit_meta.get("departed_at") or "")[:10])
    except ValueError:
        return {}

    grens = rit_dag - timedelta(days=90)
    kandidaten = []
    for r in alle_ritten:
        if str(r.get("id")) == rit_id:
            continue
        datum_str = (r.get("departed_at") or "")[:10]
        if len(datum_str) < 10:
            continue
        try:
            d = date.fromisoformat(datum_str)
            if grens <= d < rit_dag:
                kandidaten.append(r)
        except ValueError:
            continue

    schijf_cache = _lees_pr_cache()
    cache_gewijzigd = False
    pr_dict = {}

    for r in kandidaten[:25]:
        k_id = str(r.get("id"))
        rit_pieken = schijf_cache.get(k_id)

        if rit_pieken is None:
            r_df = laad_rit_data_fn(r["id"])
            rit_pieken = {}
            if not r_df.empty and "power" in r_df.columns:
                for sec in intervallen_sec:
                    w = beste_vermogen_voor_duur(r_df, sec)
                    if w is not None and not math.isnan(w):
                        rit_pieken[str(sec)] = round(w)
            schijf_cache[k_id] = rit_pieken
            cache_gewijzigd = True

        for sec in intervallen_sec:
            w_val = rit_pieken.get(str(sec))
            if w_val and w_val > pr_dict.get(sec, 0):
                pr_dict[sec] = int(w_val)

    if cache_gewijzigd:
        _schrijf_pr_cache(schijf_cache)

    st.session_state[f"pr90_{rit_id}"] = pr_dict
    return pr_dict
