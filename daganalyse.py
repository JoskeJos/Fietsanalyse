import streamlit as st
import pandas as pd
import numpy as np
import altair as alt
import html
import re
import struct
from collections import deque
from datetime import datetime, timedelta
from cache_hulp import haal_90d_pr_curve_gecached

try:
    import intervals_icu  # optioneel: links/rechts-balans uit Intervals.icu
except ImportError:
    intervals_icu = None

CHART_BG = "#111827"
GLITCH_VLOEREN = {"power": 120, "heart_rate": 25, "cadence": 70, "speed": 30}

POWER_ZONES = [
    ("Z1 Active Recovery", 0.0, 0.55, "#64748b"),
    ("Z2 Endurance", 0.55, 0.75, "#38bdf8"),
    ("Z3 Tempo", 0.75, 0.90, "#22c55e"),
    ("Z4 Threshold", 0.90, 1.05, "#eab308"),
    ("Z5 VO2Max", 1.05, 1.20, "#f97316"),
    ("Z6 Anaerobic", 1.20, float("inf"), "#ef4444"),
]

# Medailles voor de kaders: top 3 van de laatste 90 dagen
MEDAILLE_KLEUREN = {1: "#fbbf24", 2: "#cbd5e1", 3: "#cd7f32"}
MEDAILLE_NAMEN = {1: "Goud", 2: "Zilver", 3: "Brons"}
MEDAILLE_RANG_TEKST = {1: "beste", 2: "tweede beste", 3: "derde beste"}
NEUTRALE_KLEUR = "#334155"
# +1 = hoogste waarde is het best, -1 = laagste waarde is het best
METRIC_RICHTING = {
    "duur": 1, "afstand": 1, "snelheid": 1, "gem": 1, "np": 1, "tss": 1, "if": 1,
    "kj": 1, "hr_gem": 1, "cad_gem": 1, "p_max": 1,
    "pk5": 1, "pk60": 1, "pk300": 1, "pk1200": 1,
    "vi": -1, "ef": 1, "boven_cp": 1, "w_low": -1, "matches": 1, "trimp": 1,
}

# Links/rechts-balans: mogelijke kolomnamen in de ritdata. De waarde is het % van het RECHTERbeen
# (zoals in FIT-bestanden); zet op False als jouw data het % van het linkerbeen geeft.
LR_BALANS_KOLOMMEN = ("left_right_balance", "lr_balance", "left_right_balans", "power_balance", "pedal_balance", "balance")
LR_BALANS_IS_RECHTS = True

HR_ZONES = [
    ("Z1 Recovery", 0.0, 0.60, "#64748b"),
    ("Z2 Aerobic", 0.60, 0.70, "#38bdf8"),
    ("Z3 Tempo", 0.70, 0.80, "#22c55e"),
    ("Z4 Threshold", 0.80, 0.90, "#f97316"),
    ("Z5 Max", 0.90, 10.0, "#ef4444"),
]


def as_stijl():
    return dict(
        labelColor="#94a3b8",
        tickColor="#334155",
        gridColor="#1e293b",
        gridOpacity=0.8,
        domainColor="#334155",
    )


def zone_kleur_voor_watt(watt, ftp):
    if ftp <= 0 or watt <= 0:
        return "#94a3b8"
    rel = watt / ftp
    for _, onder, boven, kleur in POWER_ZONES:
        if onder <= rel < boven:
            return kleur
    return "#ef4444"


def format_duur(seconden):
    if not seconden:
        return "0:00"
    uren = int(seconden // 3600)
    minuten = int((seconden % 3600) // 60)
    return f"{uren}:{minuten:02d} u"


def schoon_serie(serie, vloer):
    s = serie.astype(float).copy()
    if s.notna().sum() < 10:
        return s
    verschil = s.diff().abs().rolling(31, center=True, min_periods=1).median()
    drempel = 3 * verschil.fillna(0) + vloer
    is_piek = (
        ((s - s.shift(1)).abs() > drempel)
        & ((s - s.shift(-1)).abs() > drempel)
        & (((s - s.shift(1)) * (s - s.shift(-1))) > 0)
    )
    s[is_piek] = np.nan
    return s.interpolate(limit=3, limit_area="inside")


def schoon_dataframe_weergave(df):
    kopie = df.copy()
    for kolom, vloer in GLITCH_VLOEREN.items():
        if kolom in kopie.columns:
            kopie[kolom] = schoon_serie(kopie[kolom], vloer)
    return kopie


def normalised_power(power_serie):
    if power_serie.notna().sum() < 30:
        return None
    rollend = power_serie.rolling(window=30, min_periods=30).mean().dropna()
    return float((rollend**4).mean() ** 0.25) if not rollend.empty else None


def beste_gemiddelde_vermogen(df, seconden):
    if "power" not in df.columns or df["power"].notna().sum() < seconden:
        return None
    beste = df["power"].rolling(window=seconden, min_periods=seconden).mean().max()
    # Zit er overal een gat (NaN) in het venster, dan is er geen geldige waarde: geef None terug
    return float(beste) if pd.notna(beste) else None


def bereken_gemiddelde_snelheid(rit_meta, df):
    afstand_m = rit_meta.get("distance") or 0
    duur_sec = rit_meta.get("duration") or 0
    if afstand_m > 0 and duur_sec > 0:
        return (afstand_m / 1000) / (duur_sec / 3600)
    if "speed" in df.columns and df["speed"].notna().any():
        positief = df["speed"][df["speed"] > 0.5]
        if not positief.empty:
            return float(positief.mean())
    return None


def bereken_w_prime_balans(power_reeks, cp, w_prime_kj):
    w_max = float(w_prime_kj) * 1000.0
    vermogen = power_reeks.fillna(0).values
    wbal = np.empty(len(vermogen), dtype=float)
    saldo = w_max
    for i, watt in enumerate(vermogen):
        if watt > cp:
            saldo = max(0.0, saldo - (watt - cp))
        else:
            tau = 546.0 * np.exp(-0.01 * max(0.0, cp - watt)) + 316.0
            saldo = w_max - (w_max - saldo) * np.exp(-1.0 / tau)
        wbal[i] = saldo / 1000.0
    return wbal


def bereken_matches_en_w_stats(df, cp, w_prime_kj):
    res = {
        "work_above_cp_kj": 0.0, "sec_above_cp": 0,
        "w_low_kj": float(w_prime_kj), "w_low_pct": 100.0,
        "w_low_tijd": "-", "matches": 0, "wbal": None,
    }
    if "power" not in df.columns or cp <= 0:
        return res
    p = df["power"].fillna(0)
    boven = p > cp
    res["sec_above_cp"] = int(boven.sum())
    res["work_above_cp_kj"] = float((p[boven] - cp).sum() / 1000.0)
    wbal = bereken_w_prime_balans(p, cp, w_prime_kj)
    res["wbal"] = wbal
    if len(wbal) > 0:
        min_idx = int(np.argmin(wbal))
        res["w_low_kj"] = float(wbal[min_idx])
        res["w_low_pct"] = (res["w_low_kj"] / max(float(w_prime_kj), 0.1)) * 100.0
        mm, ss = divmod(min_idx, 60)
        res["w_low_tijd"] = f"{mm:02d}:{ss:02d}"
        piek, in_dip, matches = wbal[0], False, 0
        for val in wbal:
            if val > piek:
                piek, in_dip = val, False
            elif (piek - val) >= 2.0 and not in_dip:
                matches += 1
                in_dip = True
        res["matches"] = matches
    return res


def bereken_edwards_trimp(df, hr_max):
    if "heart_rate" not in df.columns or hr_max <= 0:
        return None
    hr = df["heart_rate"].dropna()
    if hr.empty:
        return None
    rel = hr / float(hr_max)
    zones = [(0.50, 0.60, 1), (0.60, 0.70, 2), (0.70, 0.80, 3), (0.80, 0.90, 4), (0.90, 2.0, 5)]
    return round(sum(((rel >= o) & (rel < b)).sum() / 60.0 * f for o, b, f in zones))


def hartslag_vermogen_ontkoppeling(df):
    if "power" not in df.columns or "heart_rate" not in df.columns:
        return None
    geldig = df[["power", "heart_rate"]].dropna()
    if len(geldig) < 200:
        return None
    helft = len(geldig) // 2
    p1, h1 = geldig.iloc[:helft]["power"].mean(), geldig.iloc[:helft]["heart_rate"].mean()
    p2, h2 = geldig.iloc[helft:]["power"].mean(), geldig.iloc[helft:]["heart_rate"].mean()
    if p1 <= 0 or h1 <= 0:
        return None
    r1, r2 = h1 / p1, h2 / p2
    return 100 * (r2 - r1) / r1


def haal_prestatie_stats(df, inst):
    cp = float(inst.get("cp") or inst.get("ftp") or 250)
    w_prime_kj = float(inst.get("w_prime_kj") or 11.6)
    stats = {
        "np": None, "if": None, "vi": None, "tss": None, "kj": None,
        "drift": None, "gem": None, "ef": None, "matches": 0,
        "work_above_cp_kj": 0.0, "sec_above_cp": 0, "w_low_kj": w_prime_kj,
        "w_low_pct": 100.0, "w_low_tijd": "-", "wbal": None, "trimp": None,
    }
    if "power" in df.columns and df["power"].notna().any():
        np_w, gem = normalised_power(df["power"]), float(df["power"].mean())
        stats["np"], stats["gem"] = np_w, gem
        if np_w and inst["ftp"] > 0:
            stats["if"] = np_w / inst["ftp"]
            stats["vi"] = np_w / gem if gem > 0 else None
            stats["tss"] = (len(df) / 3600) * (stats["if"] ** 2) * 100
            stats["kj"] = gem * len(df) / 1000
        stats.update(bereken_matches_en_w_stats(df, cp, w_prime_kj))
        if np_w and "heart_rate" in df.columns and df["heart_rate"].mean() > 0:
            stats["ef"] = np_w / float(df["heart_rate"].mean())
    stats["trimp"] = bereken_edwards_trimp(df, inst.get("hr_max", 190))
    stats["drift"] = hartslag_vermogen_ontkoppeling(df)
    return stats
def detecteer_target_kolom(df):
    for kol in ("target_power", "target", "workout_target", "planned_power"):
        if kol in df.columns and df[kol].notna().sum() > 10:
            return kol
    return None


def bereken_uitvoering_en_hrr(df, cp):
    uit = {
        "longest_target_sec": 0, "longest_target_w": None,
        "longest_target_start": "-", "gem_cad": None, "gem_torque": None, "hrr_lijst": [],
    }
    t_kol = detecteer_target_kolom(df)
    if t_kol and "power" in df.columns:
        p, tgt = df["power"].fillna(0).values, df[t_kol].fillna(0).values
        op_doel = (tgt > 20) & (np.abs(p - tgt) <= 0.05 * tgt)
        b_len, h_len, b_st, h_st = 0, 0, 0, 0
        for i, ok in enumerate(op_doel):
            if ok:
                if h_len == 0:
                    h_st = i
                h_len += 1
                if h_len > b_len:
                    b_len, b_st = h_len, h_st
            else:
                h_len = 0
        if b_len > 0:
            uit["longest_target_sec"] = b_len
            uit["longest_target_w"] = round(float(np.mean(tgt[b_st : b_st + b_len])))
            mm, ss = divmod(b_st, 60)
            uit["longest_target_start"] = f"{mm:02d}:{ss:02d}"

    if not t_kol and "power" in df.columns:
        gevonden = zoek_langste_op_doel(df["power"])
        if gevonden:
            st_i, lengte, gem_w = gevonden
            uit["longest_target_sec"] = lengte
            uit["longest_target_w"] = round(gem_w)
            mm, ss = divmod(st_i, 60)
            uit["longest_target_start"] = f"{mm:02d}:{ss:02d}"

    if "cadence" in df.columns and "power" in df.columns:
        mask = (df["cadence"] > 30) & (df["power"] > 20)
        if mask.any():
            gem_c, gem_p = float(df["cadence"][mask].mean()), float(df["power"][mask].mean())
            uit["gem_cad"] = round(gem_c)
            uit["gem_torque"] = round(gem_p * 60.0 / (2.0 * np.pi * gem_c), 1)

    if "heart_rate" in df.columns and cp > 0:
        ref = df[t_kol].fillna(0).values if t_kol else df["power"].rolling(15, min_periods=1).mean().fillna(0).values
        hr = df["heart_rate"].interpolate(limit=5).values
        zwaar = ref >= (0.90 * cp)
        eindes = np.where((zwaar[:-1]) & (~zwaar[1:]))[0]
        hrr = []
        for idx in eindes:
            if idx >= 30 and (idx + 60) < len(hr) and np.all(~zwaar[idx + 1 : idx + 45]):
                if pd.notna(hr[idx]) and pd.notna(hr[idx + 60]):
                    daling = int(round(hr[idx + 60] - hr[idx]))
                    if daling < 0:
                        hrr.append(daling)
        uit["hrr_lijst"] = hrr[:6]
    return uit


def detecteer_intervallen(df, cp):
    if "power" not in df.columns or len(df) < 30:
        return pd.DataFrame(), []
    t_kol = detecteer_target_kolom(df)
    if t_kol:
        doel = df[t_kol].fillna(0).round().values
    else:
        glad = df["power"].rolling(15, center=True, min_periods=1).mean().fillna(0).values
        doel, huidig = np.zeros(len(glad)), glad[0]
        for i, w in enumerate(glad):
            if abs(w - huidig) > 22:
                huidig = w
            doel[i] = round(huidig)

    stappen, start = [], 0
    for i in range(1, len(doel) + 1):
        if i == len(doel) or doel[i] != doel[start]:
            duur = i - start
            if duur >= 10:
                seg = df.iloc[start:i]
                tgt_w = float(np.mean(doel[start:i]))
                avg_w = float(seg["power"].mean()) if seg["power"].notna().any() else 0.0
                exec_pct = max(0.0, min(100.0, 100.0 - abs(avg_w - tgt_w) / max(tgt_w, 1.0) * 100.0)) if tgt_w > 0 else 100.0
                avg_cad = float(seg["cadence"][seg["cadence"] > 20].mean()) if "cadence" in seg.columns and (seg["cadence"] > 20).any() else np.nan
                avg_hr = float(seg["heart_rate"][seg["heart_rate"] > 30].mean()) if "heart_rate" in seg.columns and (seg["heart_rate"] > 30).any() else np.nan
                mm, ss = divmod(duur, 60)
                stappen.append({
                    "#": len(stappen) + 1, "Duration": f"{mm:02d}:{ss:02d}",
                    "Target": round(tgt_w), "Avg Power": round(avg_w), "Execution": round(exec_pct),
                    "Cadence": round(avg_cad) if pd.notna(avg_cad) else None,
                    "Heart Rate": round(avg_hr) if pd.notna(avg_hr) else None,
                })
            start = i

    iv_df, diagnose = pd.DataFrame(stappen), []
    if not iv_df.empty and cp > 0:
        zwaar = iv_df[iv_df["Target"] >= 0.88 * cp]
        if not zwaar.empty:
            b2 = int((zwaar["Execution"] >= 98).sum())
            diagnose.append(f"{b2} van de {len(zwaar)} zware intervallen (>=88% CP) zaten binnen 2% van het doelvermogen.")
            hr_g = zwaar["Heart Rate"].dropna().tolist()
            if len(hr_g) >= 2:
                diagnose.append(f"Hartslag op zware blokken liep op van {int(hr_g[0])} naar {int(hr_g[-1])} bpm.")
    return iv_df, diagnose
def bereken_lr_balans(df):
    """(links %, rechts %) gemiddeld over de rit, of None als de balans niet gemeten is."""
    for kol in LR_BALANS_KOLOMMEN:
        if kol in df.columns:
            s = pd.to_numeric(df[kol], errors="coerce").dropna()
            if not s.empty and s.max() <= 1.0:
                s = s * 100.0
            s = s[(s > 0) & (s < 100)]
            if len(s) >= 10:
                gem = float(s.mean())
                rechts = gem if LR_BALANS_IS_RECHTS else 100.0 - gem
                return 100.0 - rechts, rechts
    return None


def haal_rpe(rit_meta):
    """Geeft (rpe_waarde_of_None, debug_tekst) terug."""
    bronnen = [("rit_meta", rit_meta)]
    debug = [f"departed={rit_meta.get('departed_at')!r}"]
    if intervals_icu is None:
        debug.append("intervals_icu=None")
    else:
        icu_res = intervals_icu.haal_gegevens_voor_rit({
            "departed_at": rit_meta.get("departed_at"),
            "start_date_local": rit_meta.get("start_date_local"),
            "duration": rit_meta.get("duration"),
            "distance": rit_meta.get("distance"),
        })
        bronnen.append(("icu", icu_res))
        debug.append(f"icu={icu_res!r}")
        if hasattr(intervals_icu, "cache_statistiek"):
            try:
                debug.append(f"cache={intervals_icu.cache_statistiek()!r}")
            except Exception as e:
                debug.append(f"cache_err={e}")

    for _, bron in bronnen:
        if isinstance(bron, dict):
            for sleutel in ("rpe", "perceived_exertion"):
                try:
                    rpe = float(bron.get(sleutel))
                except (TypeError, ValueError):
                    continue
                if 1 <= rpe <= 10:
                    return (int(rpe) if rpe.is_integer() else rpe), " | ".join(debug)
    return None, " | ".join(debug)


def format_datum_nl(iso_datum):
    """2026-12-03 -> 03/12/2026"""
    d = pd.to_datetime(str(iso_datum or "")[:10], errors="coerce")
    return d.strftime("%d/%m/%Y") if pd.notna(d) else str(iso_datum or "")


def format_verstreken(seconden):
    s = int(seconden)
    h, rest = divmod(s, 3600)
    m, sec = divmod(rest, 60)
    return f"{h}:{m:02d}:{sec:02d}" if h else f"{m:02d}:{sec:02d}"


def langste_stabiele_periode(waarden, tol=0.05, min_waarde=20.0):
    """Langste aaneengesloten stuk waarin alle waarden binnen +/- tol van één doelwaarde passen.
    Geeft (start_index, lengte) terug. Waarden <= min_waarde of NaN onderbreken een stuk."""
    ratio = (1.0 + tol) / (1.0 - tol)
    maxq, minq = deque(), deque()
    links, beste_len, beste_start = 0, 0, 0
    for rechts in range(len(waarden)):
        v = waarden[rechts]
        if not np.isfinite(v) or v <= min_waarde:
            maxq.clear()
            minq.clear()
            links = rechts + 1
            continue
        while maxq and waarden[maxq[-1]] <= v:
            maxq.pop()
        maxq.append(rechts)
        while minq and waarden[minq[-1]] >= v:
            minq.pop()
        minq.append(rechts)
        while waarden[maxq[0]] > ratio * waarden[minq[0]]:
            links += 1
            if maxq[0] < links:
                maxq.popleft()
            if minq[0] < links:
                minq.popleft()
        if rechts - links + 1 > beste_len:
            beste_len, beste_start = rechts - links + 1, links
    return beste_start, beste_len


def zoek_langste_op_doel(power, tol=0.05, min_sec=30):
    """Zonder target-data: langste stuk met (bijna) constant vermogen (+/- 5%).
    Een 7s-mediaan dempt meetfouten maar houdt de randen van een blok scherp."""
    p = power.astype(float).reset_index(drop=True)
    if p.notna().sum() < min_sec:
        return None
    glad = p.rolling(7, center=True, min_periods=1).median().values
    start, lengte = langste_stabiele_periode(glad, tol=tol)
    if lengte < min_sec:
        return None
    gem = p.iloc[start : start + lengte].mean()
    if not np.isfinite(gem):
        return None
    return start, lengte, float(gem)


def _rit_datum(rit):
    if not isinstance(rit, dict):
        return None
    d = pd.to_datetime(str(rit.get("departed_at") or "")[:10], errors="coerce")
    return d if pd.notna(d) else None


def bereken_rit_metrics(df, rit_meta, inst, stats=None):
    """Alle waarden waarop de kaders een medaille kunnen krijgen (enkel scalars)."""
    stats = stats or haal_prestatie_stats(df, inst)
    p_ok = "power" in df.columns and df["power"].notna().any()
    hr_ok = "heart_rate" in df.columns and df["heart_rate"].notna().any()
    cad_ok = "cadence" in df.columns and df["cadence"].notna().any()
    return {
        "duur": float(rit_meta.get("duration") or len(df)),
        "afstand": float((rit_meta.get("distance") or 0) / 1000),
        "snelheid": bereken_gemiddelde_snelheid(rit_meta, df),
        "gem": stats["gem"], "np": stats["np"], "tss": stats["tss"], "if": stats["if"], "kj": stats["kj"],
        "hr_gem": float(df["heart_rate"].mean()) if hr_ok else None,
        "cad_gem": float(df["cadence"].mean()) if cad_ok else None,
        "p_max": float(df["power"].max()) if p_ok else None,
        "pk5": beste_gemiddelde_vermogen(df, 5), "pk60": beste_gemiddelde_vermogen(df, 60),
        "pk300": beste_gemiddelde_vermogen(df, 300), "pk1200": beste_gemiddelde_vermogen(df, 1200),
        "vi": stats["vi"], "ef": stats["ef"],
        "boven_cp": stats["work_above_cp_kj"] if p_ok else None,
        "w_low": stats["w_low_kj"] if (p_ok and stats["wbal"] is not None) else None,
        "matches": stats["matches"] if p_ok else None,
        "trimp": stats["trimp"],
    }


@st.cache_data(show_spinner=False, ttl=3600)
def _rit_metrics_gecached(rit_id, inst_sleutel, _rit_meta, _laad_fn, _inst):
    df = _laad_fn(rit_id)
    if df is None or df.empty:
        return None
    return bereken_rit_metrics(df, _rit_meta, _inst)


def haal_90d_metrics(rit_meta, alle_ritten, laad_fn, inst):
    """Metrics van alle andere ritten in de 90 dagen voor (en op) de datum van deze rit."""
    ref = _rit_datum(rit_meta)
    if ref is None or not alle_ritten:
        return []
    ondergrens = ref - pd.Timedelta(days=90)
    inst_sleutel = tuple(inst.get(k) for k in ("ftp", "cp", "w_prime_kj", "hr_max", "hr_rest"))
    gezien, resultaat = {rit_meta.get("id")}, []
    for r in alle_ritten:
        if not isinstance(r, dict) or r.get("id") in gezien:
            continue
        d = _rit_datum(r)
        if d is None or not (ondergrens <= d <= ref):
            continue
        gezien.add(r.get("id"))
        try:
            m = _rit_metrics_gecached(r["id"], inst_sleutel, r, laad_fn, inst)
        except Exception:
            m = None
        if m:
            resultaat.append(m)
    return resultaat


def bepaal_medaille(waarde, sleutel, anderen):
    """(rang, aantal ritten) als de waarde in de top 3 van de laatste 90 dagen zit, anders None."""
    if waarde is None or not np.isfinite(waarde):
        return None
    richting = METRIC_RICHTING.get(sleutel, 1)
    if richting > 0 and waarde <= 0:
        return None
    vergelijk = [m[sleutel] for m in anderen if m.get(sleutel) is not None and np.isfinite(m[sleutel])]
    if not vergelijk:
        return None
    rang = 1 + sum(1 for x in vergelijk if (x - waarde) * richting > 1e-6)
    return (rang, len(vergelijk) + 1) if rang <= 3 else None


def _grafiek_stijl(chart, top_padding=5, left_padding=5):
    return chart.configure(
        background="#0f172a",
        axis=alt.AxisConfig(**as_stijl()),
        legend=alt.LegendConfig(labelColor="#cbd5e1"),
        view=alt.ViewConfig(stroke=None),
    )


def mooie_ticks(d0, d1):
    """Een paar ronde tickwaarden binnen [d0, d1] (max. ~4)."""
    stap = 500
    for s in (5, 10, 20, 25, 50, 100, 200, 250, 500):
        if (d1 - d0) / s <= 4.2:
            stap = s
            break
    return [float(v) for v in np.arange(np.ceil(d0 / stap) * stap, d1 + 1e-9, stap)]


def toon_rit_analyse(
    rit_meta,
    rit_naam,
    inst,
    laad_rit_data_fn,
    alle_ritten=None,
    wis_rit_fn=None,
):
    st.markdown("""<style>
        .cx-grid { display: grid; grid-template-columns: repeat(6, 1fr); gap: 10px; margin-bottom: 12px; }
        .cx-grid-4 { display: grid; grid-template-columns: repeat(4, 1fr); gap: 10px; margin-bottom: 12px; }
        .cx-grid-3 { display: grid; grid-template-columns: repeat(3, 1fr); gap: 10px; margin-bottom: 12px; }
        .cx-kaart { position: relative; background: #141d2f; border: 1px solid #263248; border-radius: 10px; padding: 11px 13px; min-height: 88px; }
        .cx-label { color:#94a3b8; font-size:.66rem; font-weight:700; text-transform:uppercase; margin-bottom:3px; }
        .cx-waarde { color:#f8fafc; font-size:1.5rem; font-weight:700; line-height:1.1; }
        .cx-sub { color:#64748b; font-size:.68rem; margin-top:4px; }
        .cx-banner { background: linear-gradient(90deg, rgba(34,197,94,.16) 0%, rgba(20,29,47,.55) 70%); border: 1px solid #1f4d38; border-radius: 12px; padding: 16px 22px 14px 22px; margin-bottom: 14px; }
        .cx-banner-top { display:flex; justify-content:space-between; align-items:center; }
        .cx-banner-tag { color:#4ade80; font-size:.72rem; font-weight:800; text-transform:uppercase; letter-spacing:.04em; }
        .cx-banner-datum { color:#cbd5e1; font-size:.92rem; font-weight:700; }
        .cx-banner-titel { color:#fff; font-size:1.55rem; font-weight:800; margin:4px 0 12px 0; line-height:1.2; }
        .cx-banner-meta { display:flex; justify-content:space-between; flex-wrap:wrap; gap:12px 24px; border-top:1px solid rgba(74,222,128,.18); padding-top:10px; padding-right:150px; }
        div[data-testid="stVerticalBlock"]:has(> .stElementContainer .cx-banner) { position:relative; }
        div[data-testid="stVerticalBlock"]:has(> .stElementContainer .cx-banner) > .stElementContainer:has(button) {
            position:absolute !important;
            right:22px;
            bottom:14px;
            z-index:10;
        }
        div[data-testid="stVerticalBlock"]:has(> .stElementContainer .cx-banner) > .stElementContainer:has(button) button {
            background:#16a34a !important;
            border-color:#22c55e !important;
            color:#ffffff !important;
            font-weight:700 !important;
        }
        .cx-bm { display:flex; flex-direction:column; gap:2px; }
        .cx-bm-l { color:#64748b; font-size:.64rem; font-weight:700; text-transform:uppercase; }
        .cx-bm-w { color:#e2e8f0; font-size:.98rem; font-weight:700; }
        .cx-kop { color:#38bdf8; font-size:.78rem; font-weight:800; text-transform:uppercase; margin:12px 0 8px 0; }
        .cx-kop span { color:#64748b; font-size:.75rem; font-weight:400; text-transform:none; }
        .cx-zone-rij { display:flex; align-items:center; gap:8px; margin-bottom:7px; }
        .cx-zone-dot { width:10px; height:10px; border-radius:2px; }
        .cx-zone-naam { color:#cbd5e1; font-size:.74rem; width:130px; }
        .cx-zone-balk { flex:1; height:9px; background:#1c2740; border-radius:5px; overflow:hidden; }
        .cx-zone-vulling { height:100%; }
        .cx-zone-tijd { color:#e2e8f0; font-size:.72rem; width:88px; text-align:right; }
        .cx-hrr-pill { display:inline-block; background:#3b1622; border:1px solid #881337; color:#fda4af; font-size:.82rem; font-weight:700; padding:2px 8px; border-radius:6px; margin-right:5px; }
        .cx-iv-tabel { width:100%; border-collapse:collapse; background:#141d2f; border:1px solid #263248; font-size:.78rem; margin-bottom:10px; }
        .cx-iv-tabel th { background:#0f172a; color:#94a3b8; font-size:.66rem; padding:9px 12px; text-align:left; }
        .cx-iv-tabel td { color:#e2e8f0; padding:8px 12px; border-bottom:1px solid #1e293b; }
        .cx-tipwrap { cursor: help; }
        .cx-tip { display:none; position:absolute; z-index:60; left:0; right:0; bottom:calc(100% + 8px); background:#0b1220; border:1px solid #38bdf8; border-radius:8px; padding:9px 11px; color:#e2e8f0; font-size:.78rem; font-weight:400; line-height:1.4; text-transform:none; box-shadow:0 6px 18px rgba(0,0,0,.55); }
        .cx-tipwrap:hover .cx-tip { display:block; }
        .cx-tip b { color:#fbbf24; }
        .cx-tipq { color:#38bdf8; font-weight:800; margin-right:4px; }
        [data-testid="stElementToolbar"] { display:none !important; }
        .cx-uitleg { color:#94a3b8; font-size:.78rem; line-height:1.5; margin-top:6px; }
        .cx-iv-tabel tbody tr:last-child td { border-bottom:1px solid #ffffff !important; }
        div[data-testid="stDownloadButton"] button, div[data-testid="stDownloadButton"] button *, div[data-testid="stDownloadButton"] button:hover, div[data-testid="stDownloadButton"] button:hover * { color:#000 !important; }
        div[data-testid="stDownloadButton"] button p { font-weight:600; }
        .cx-diag-box { background:#141d2f; border:1px solid #263248; border-left:3px solid #38bdf8; border-radius:10px; padding:12px 16px; margin-top:8px; }
    </style>""", unsafe_allow_html=True)

    def cx_kaart(label, waarde, sub="", accent=NEUTRALE_KLEUR, extra_html="", medaille=None, tip=""):
        sub_h = f'<div class="cx-sub">{html.escape(sub)}</div>' if sub else ""
        stijl, attr, klasse = "", "", "cx-kaart"
        if medaille:
            rang, n_ritten = medaille
            accent = MEDAILLE_KLEUREN[rang]
            stijl = f"box-shadow:0 0 0 1px {accent}55;"
            medaille_tekst = f"{MEDAILLE_NAMEN[rang]}: {MEDAILLE_RANG_TEKST[rang]} prestatie van de laatste 90 dagen ({n_ritten} ritten)"
            if not tip:
                attr = f' title="{medaille_tekst}"'
        if tip and medaille:
            tip += f'<div style="color:{accent}; font-weight:700; margin-top:6px;">{medaille_tekst}</div>'
        tip_h = f'<div class="cx-tip">{tip}</div>' if tip else ""
        if tip:
            klasse += " cx-tipwrap"
        return f'<div class="{klasse}"{attr} style="border-top:3px solid {accent};{stijl}"><div class="cx-label">{html.escape(label)}</div><div class="cx-waarde">{html.escape(waarde)}</div>{extra_html}{sub_h}{tip_h}</div>'

    rit_datum = (rit_meta.get("departed_at") or "")[:10]
    rit_afstand_km = (rit_meta.get("distance") or 0) / 1000
    rit_duur = format_duur(rit_meta.get("duration"))

    with st.spinner("Ritgegevens analyseren..."):
        df = laad_rit_data_fn(rit_meta["id"])
    if df.empty:
        st.warning("Deze rit bevat geen bruikbare meetgegevens.")
        return

    df_schoon = schoon_dataframe_weergave(df)
    stats = haal_prestatie_stats(df, inst)
    gem_snelheid = bereken_gemiddelde_snelheid(rit_meta, df)
    ftp = float(inst.get("ftp") or 250)
    cp = float(inst.get("cp") or inst.get("ftp") or 250)
    w_prime_kj = float(inst.get("w_prime_kj") or 11.6)
    crank_mm = float(inst.get("crank_length_mm") or 172.5)

    p_heeft = "power" in df.columns and df["power"].notna().any()
    hr_heeft = "heart_rate" in df.columns and df["heart_rate"].notna().any()
    cad_heeft = "cadence" in df.columns and df["cadence"].notna().any()
    alle_duren = [1, 3, 5, 10, 15, 30, 60, 120, 180, 300, 600, 1200, 1800, 3600]
    pr_90d = haal_90d_pr_curve_gecached(rit_meta, alle_ritten or [], laad_rit_data_fn, alle_duren) if p_heeft else {}
    gem_str = f"{stats['gem']:.0f} W" if stats["gem"] else "-"
    kj_str = f"{stats['kj']:.0f} kJ" if stats["kj"] else "-"
    lr_balans = bereken_lr_balans(df)
    if lr_balans is None and intervals_icu is not None:
        lr_balans = intervals_icu.haal_lr_balans(rit_meta)  # uit het originele FIT-bestand in Intervals.icu
    rpe, rpe_debug = haal_rpe(rit_meta)

    huidig_m = bereken_rit_metrics(df, rit_meta, inst, stats)
    with st.spinner("Vergelijken met de laatste 90 dagen..."):
        anderen_m = haal_90d_metrics(rit_meta, alle_ritten, laad_rit_data_fn, inst)

    def med(sleutel):
        return bepaal_medaille(huidig_m.get(sleutel), sleutel, anderen_m)

    rit_titel = str(rit_meta.get("name") or rit_meta.get("title") or rit_naam or "Rit")
    rit_datum_nl = format_datum_nl(rit_datum)
    banner_items = [("Duur", rit_duur), ("Afstand", f"{rit_afstand_km:.1f} km"), ("Gem. vermogen", gem_str), ("Arbeid", kj_str), ("CP", f"{cp:.0f} W")]
    banner_meta = "".join(
        f'<div class="cx-bm"><span class="cx-bm-l">{html.escape(l)}</span><span class="cx-bm-w">{html.escape(w)}</span></div>'
        for l, w in banner_items
    )
    with st.container(key="cx-rit-banner"):
        st.markdown(
            f'<div class="cx-banner"><div class="cx-banner-top"><span class="cx-banner-tag">Workout voltooid</span>'
            f'<span class="cx-banner-datum">{html.escape(rit_datum_nl)}</span></div>'
            f'<div class="cx-banner-titel">{html.escape(rit_titel)}</div>'
            f'<div class="cx-banner-meta">{banner_meta}</div></div>',
            unsafe_allow_html=True,
        )
        if wis_rit_fn is not None:
            if st.button("Wis deze Rit", key=f"wis_rit_{rit_meta['id']}", type="primary"):
                resultaat = wis_rit_fn(rit_meta["id"])
                if resultaat is None or resultaat is True:
                    st.session_state.pop("actieve_rit_id", None)
                    st.rerun()
                else:
                    st.error(
                        resultaat
                        if isinstance(resultaat, str)
                        else "De rit kon niet worden verwijderd."
                    )

    st.markdown(
        '<div class="cx-kop">Hoogtepunten <span><b style="color:#fbbf24;">Goud</b> = beste, <b style="color:#cbd5e1;">Zilver</b> = tweede beste, '
        '<b style="color:#cd7f32;">Brons</b> = derde beste prestatie de laatste 90 dagen</span></div>',
        unsafe_allow_html=True,
    )
    kaarten = [
        cx_kaart("Duur", rit_duur, medaille=med("duur")),
        cx_kaart("Afstand", f"{rit_afstand_km:.1f} km", medaille=med("afstand")),
        cx_kaart("Gem. snelheid", f"{gem_snelheid:.1f} km/u" if gem_snelheid else "-", medaille=med("snelheid")),
        cx_kaart("Gem. vermogen", f"{stats['gem']:.0f} W" if stats["gem"] else "-", medaille=med("gem")),
        cx_kaart("Normaal vermogen (NP)", f"{stats['np']:.0f} W" if stats["np"] else "-", sub="surge-gewogen", medaille=med("np"), tip="<b>NP</b> — &quot;effectief&quot; vermogen: pikt uitvalpartijen eruit, eerlijkere maat voor zwaarte dan het platte gemiddelde."),
        cx_kaart("TSS", f"{stats['tss']:.0f}" if stats["tss"] else "-", sub="trainingsbelasting", medaille=med("tss"), tip="<b>TSS</b> — totale trainingsbelasting in punten; hoe zwaarder de rit, hoe hoger."),
        cx_kaart("Intensiteitsfactor (IF)", f"{stats['if']:.2f}" if stats["if"] else "-", sub="t.o.v. FTP", medaille=med("if"), tip="<b>IF</b> — hoe intensief de rit was vergeleken met je drempel."),
        cx_kaart(
            "RPE",
            f"{rpe:g}" if rpe is not None else "-/-",
            tip="RPE (1–10): Gevoelsmatige inspanning. 1 is zeer licht, 10 is maximale inspanning.",
        ),
        cx_kaart("Links/rechts balans", f"{lr_balans[0]:.0f} / {lr_balans[1]:.0f} %" if lr_balans else "-/-", sub="links / rechts" if lr_balans else "niet gemeten"),
        cx_kaart("Hartslag", f"{df['heart_rate'].mean():.0f} / {df['heart_rate'].max():.0f} bpm" if hr_heeft else "-", sub="gem. / max", medaille=med("hr_gem")),
        cx_kaart("Cadans", f"{df['cadence'].mean():.0f} / {df['cadence'].max():.0f} rpm" if cad_heeft else "-", sub="gem. / max", medaille=med("cad_gem")),
        cx_kaart("Max vermogen", f"{df['power'].max():.0f} W" if p_heeft else "-", medaille=med("p_max")),
    ]
    st.markdown(f'<div class="cx-grid">{"".join(kaarten)}</div>', unsafe_allow_html=True)
    if rpe is None:
        st.caption(f"RPE-diagnose: {rpe_debug}")

    if p_heeft:
        st.markdown(f'<div class="cx-kop">Vermogensanalyse <span>CP {cp:.0f} W · W\' {w_prime_kj:.1f} kJ</span></div>', unsafe_allow_html=True)
        piek_k = []
        for t, s, sleutel in [("Piek 5s sprint", 5, "pk5"), ("Piek 1m anaeroob", 60, "pk60"), ("Piek 5m VO2max", 300, "pk300"), ("Piek 20m drempel", 1200, "pk1200")]:
            w = beste_gemiddelde_vermogen(df, s)
            piek_k.append(cx_kaart(t, f"{w:.0f} W" if w else "-", sub=f"{round(100*w/max(pr_90d.get(s,0),w))}% van 90d PR" if w else "", medaille=med(sleutel)))
        st.markdown(f'<div class="cx-grid-4">{"".join(piek_k)}</div>', unsafe_allow_html=True)

        vi_v, (t_m, t_s) = stats["vi"], divmod(stats["sec_above_cp"], 60)
        pa_k = [
            cx_kaart("Variabiliteit (VI)", f"{vi_v:.2f}" if vi_v else "-", sub="zeer constant" if vi_v and vi_v < 1.05 else "variabel", medaille=med("vi"), tip="<b>VI</b> — hoe gelijkmatig je reed (1,0 = metronoom, hoger = op-en-neer)."),
            cx_kaart("Efficiëntie (EF)", f"{stats['ef']:.2f}" if stats["ef"] else "-", sub=f"W per bpm · NP {stats['np']:.0f}W" if stats["ef"] else "", medaille=med("ef"), tip="<b>EF</b> — watt per hartslag; hoe hoger, hoe zuiniger je lichaam werkt."),
            cx_kaart("Arbeid boven CP", f"{stats['work_above_cp_kj']:.0f} kJ", sub=f"{t_m:02d}:{t_s:02d} boven {cp:.0f} W", medaille=med("boven_cp"), tip="<b>Arbeid boven CP</b> — echt suikers verbranden: alles boven je drempel."),
            cx_kaart("W' diepste punt", f"{stats['w_low_kj']:.1f} kJ", sub=f"{stats['w_low_pct']:.0f}% van {w_prime_kj:.1f} kJ op {stats['w_low_tijd']}", medaille=med("w_low"), tip="<b>W′ diepste punt</b> — hoe diep je je anaerobe batterij op het zwaarste moment aanspreekt; het percentage is wat er nog overblijft."),
            cx_kaart("Matches", str(stats["matches"]), sub="W'-dalingen ≥ 2 kJ", medaille=med("matches"), tip="<b>Matches</b> — aantal keer dat je je anaerobe batterij aanspreekt, echt suikers verbrandt."),
            cx_kaart("TRIMP", str(stats["trimp"]) if stats["trimp"] is not None else "-", sub="Edwards HF-zones", medaille=med("trimp"), tip="<b>TRIMP</b> — belasting volgens hartslagzones; hoger = zwaardere cardio-inspanning."),
        ]
        st.markdown(f'<div class="cx-grid">{"".join(pa_k)}</div>', unsafe_allow_html=True)

        st.markdown('<div class="cx-kop">Ritgrafiek <span>beweeg over de grafiek: de waardes van alle panelen verschijnen boven de grafiek</span></div>', unsafe_allow_html=True)
        n_pts = len(df_schoon)
        t_max = max(n_pts - 1, 1)
        basis = pd.DataFrame({
            "t_sec": np.arange(n_pts),
            "power": df_schoon["power"].fillna(0).values,
            "wbal": stats["wbal"] if stats["wbal"] is not None else np.zeros(n_pts),
            "heart_rate": df_schoon["heart_rate"].values if hr_heeft else np.nan,
            "cadence": df_schoon["cadence"].values if cad_heeft else np.nan,
        })
        ds = max(1, int(np.ceil(n_pts / 4000)))  # lange ritten: gemiddeld per blok om de grafiek licht te houden
        pdf = basis.groupby(basis["t_sec"] // ds).mean().reset_index(drop=True)

        # Alle panelen staan in ÉÉN grafiek (elk in een eigen band), zodat de hover over alle panelen tegelijk werkt.
        panel_def = [("Vermogen", "W", 135, (0.0, max(float(pdf["power"].max()) * 1.18, cp * 1.28)), "#38bdf8", "power"),
                     ("W'", "W' kJ", 85, (0.0, max(w_prime_kj, 1.0)), "#8b5cf6", "wbal")]
        if hr_heeft:
            panel_def.append(("Hartslag", "bpm", 85, (max(40.0, float(pdf["heart_rate"].min()) - 15), float(pdf["heart_rate"].max()) * 1.06), "#ef4444", "heart_rate"))
        if cad_heeft:
            panel_def.append(("Cadans", "rpm", 80, (0.0, max(130.0, float(pdf["cadence"].max()) * 1.15)), "#84cc16", "cadence"))
        gap = 18
        totaal = sum(p[2] for p in panel_def) + gap * (len(panel_def) - 1)
        posities, y_cur = {}, 0
        for naam, _, h, _, _, _ in reversed(panel_def):
            posities[naam] = (y_cur, y_cur + h)
            y_cur += h + gap

        def naar_y(waarde, dom, lo, hi):
            d0, d1 = dom
            d1 = d1 if d1 > d0 else d0 + 1.0
            return lo + (np.clip(waarde, d0, d1) - d0) / (d1 - d0) * (hi - lo)

        lang_delen, tick_rijen, titel_rijen = [], [], []
        for naam, titel, h, dom, kleur, kol in panel_def:
            lo, hi = posities[naam]
            reeks = pdf[["t_sec", kol]].dropna()
            lang_delen.append(pd.DataFrame({"t_sec": reeks["t_sec"].values, "y": np.round(naar_y(reeks[kol].values, dom, lo, hi), 2), "basis": float(lo), "paneel": naam}))
            for tv in mooie_ticks(*dom):
                tick_rijen.append({"y": float(naar_y(tv, dom, lo, hi)), "label": f"{tv:g}"})
            titel_rijen.append({"y": float(hi), "titel": titel})
        lang = pd.concat(lang_delen, ignore_index=True)
        ticks_df, titels_df = pd.DataFrame(tick_rijen), pd.DataFrame(titel_rijen)
        p_lo, p_hi = posities["Vermogen"]
        y_cp = float(naar_y(cp, panel_def[0][3], p_lo, p_hi))

        stap_x = next((s for s in (60, 120, 300, 600, 900, 1200, 1800, 3600) if t_max / s <= 10), 7200)
        label_expr = "format(floor(datum.value / 3600), '02d') + ':' + format(floor(datum.value / 60) % 60, '02d')"
        x_schaal = alt.Scale(domain=[0, t_max], nice=False)
        hud_h = 36  # vrije band bovenin de grafiek voor de live-waardes
        y_schaal = alt.Scale(domain=[0, totaal + hud_h], nice=False)
        y_kanaal = alt.Y("y:Q", scale=y_schaal, axis=None)

        rasters = alt.Chart(ticks_df).mark_rule(color="#334155", opacity=0.6, strokeWidth=1, tooltip=False).encode(y=y_kanaal)
        vlakken = alt.Chart(lang).mark_area(opacity=0.3, line={"size": 1.3}, tooltip=False).encode(
            x=alt.X("t_sec:Q", scale=x_schaal, axis=alt.Axis(values=list(range(0, t_max + 1, stap_x)), labelExpr=label_expr, grid=False, title="Tijd")),
            y=y_kanaal, y2="basis:Q",
            color=alt.Color("paneel:N", scale=alt.Scale(domain=[p[0] for p in panel_def], range=[p[4] for p in panel_def]), legend=None),
        )
        tick_txt = alt.Chart(ticks_df).mark_text(align="right", baseline="middle", color="#94a3b8", fontSize=10, dx=-6, tooltip=False).encode(x=alt.value(0), y=y_kanaal, text="label:N")
        titel_txt = alt.Chart(titels_df).mark_text(align="left", baseline="top", color="#94a3b8", fontSize=11, fontWeight="bold", dx=6, dy=4, tooltip=False).encode(x=alt.value(0), y=y_kanaal, text="titel:N")
        cp_l = alt.Chart(pd.DataFrame({"y": [y_cp]})).mark_rule(color="#eab308", strokeDash=[5, 4], strokeWidth=1.2, tooltip=False).encode(y=y_kanaal)

        # live-waardes (alle panelen) boven de grafiek, in duidelijke gekleurde cijfers
        hud_df = pd.DataFrame({
            "t_sec": pdf["t_sec"].values,
            "h_tijd": [format_verstreken(s) for s in pdf["t_sec"]],
            "h_w": [f"{v:.0f} W" for v in pdf["power"]],
            "h_wb": [f"W' {v:.1f} kJ" for v in pdf["wbal"]],
            "h_hr": [f"{v:.0f} bpm" if pd.notna(v) else "" for v in pdf["heart_rate"]],
            "h_cad": [f"{v:.0f} rpm" if pd.notna(v) else "" for v in pdf["cadence"]],
        })
        hud_items = [("h_tijd", "#f8fafc"), ("h_w", "#38bdf8"), ("h_wb", "#a78bfa")]
        if hr_heeft:
            hud_items.append(("h_hr", "#f87171"))
        if cad_heeft:
            hud_items.append(("h_cad", "#a3e635"))
        hud_df["yh"] = totaal + hud_h / 2.0
        for i in range(len(hud_items)):
            frac = 0.1 + 0.8 * i / (len(hud_items) - 1) if len(hud_items) > 1 else 0.5
            hud_df[f"xh{i}"] = t_max * frac
        hover = alt.selection_point(nearest=True, on="mouseover", fields=["t_sec"], empty=False)
        v1 = alt.Chart(hud_df).mark_rule(color="#cbd5e1", strokeWidth=1, tooltip=False).encode(
            x=alt.X("t_sec:Q", scale=x_schaal, axis=None), opacity=alt.condition(hover, alt.value(0.85), alt.value(0))
        ).add_params(hover)
        hud_lagen = [
            alt.Chart(hud_df).mark_text(align="center", baseline="middle", color=kleur, fontSize=16, fontWeight="bold", tooltip=False).encode(
                x=alt.X(f"xh{i}:Q", scale=x_schaal, axis=None), y=alt.Y("yh:Q", scale=y_schaal, axis=None), text=f"{kol}:N"
            ).transform_filter(hover)
            for i, (kol, kleur) in enumerate(hud_items)
        ]
        # hoogte = totale hoogte incl. as, titel en padding (Streamlit past de grafiek in die hoogte)
        grafiek = alt.layer(rasters, vlakken, tick_txt, titel_txt, cp_l, v1, *hud_lagen).properties(
            height=totaal + hud_h + 80, padding={"top": 6, "left": 40, "right": 10, "bottom": 5}
        )
        st.altair_chart(_grafiek_stijl(grafiek), width="stretch")
    st.markdown('<div class="cx-kop">Tijd in zones</div>', unsafe_allow_html=True)

    def zone_rijen_html(rel_reeks, zones, totaal_sec):
        return "".join(
            f'<div class="cx-zone-rij"><span class="cx-zone-dot" style="background:{k};"></span>'
            f'<span class="cx-zone-naam">{html.escape(n)}</span>'
            f'<div class="cx-zone-balk"><div class="cx-zone-vulling" style="width:{100*int(((rel_reeks>=o)&(rel_reeks<b)).sum())/max(totaal_sec,1):.1f}%; background:{k};"></div></div>'
            f'<span class="cx-zone-tijd">{int(((rel_reeks>=o)&(rel_reeks<b)).sum())//60}:{int(((rel_reeks>=o)&(rel_reeks<b)).sum())%60:02d} · {100*int(((rel_reeks>=o)&(rel_reeks<b)).sum())/max(totaal_sec,1):.0f}%</span></div>'
            for n, o, b, k in zones
        )

    kp, kh = st.columns(2)
    with kp:
        st.markdown("**Vermogen**")
        if p_heeft and ftp > 0:
            st.markdown(zone_rijen_html(df["power"].dropna() / ftp, POWER_ZONES, len(df["power"].dropna())), unsafe_allow_html=True)
    with kh:
        st.markdown("**Hartslag**")
        if hr_heeft and inst["hr_max"] > inst["hr_rest"]:
            st.markdown(zone_rijen_html((df["heart_rate"].dropna() - inst["hr_rest"]).clip(lower=0) / (inst["hr_max"] - inst["hr_rest"]), HR_ZONES, len(df["heart_rate"].dropna())), unsafe_allow_html=True)

    uit_s = bereken_uitvoering_en_hrr(df, cp)
    lt_s = uit_s["longest_target_sec"]
    hrr_pills = "".join(f'<span class="cx-hrr-pill">#{i+1} {v}</span>' for i, v in enumerate(uit_s["hrr_lijst"]))
    f3 = [
        cx_kaart("Langst op doel (±5%)", f"{lt_s//60:02d}:{lt_s%60:02d}" if lt_s > 0 else "-", sub=f"op {uit_s['longest_target_w']} W · vanaf {uit_s['longest_target_start']} in de rit" if lt_s > 0 else "geen target-data", accent="#22c55e"),
        cx_kaart("Cadans & koppel", f"{uit_s['gem_cad']} rpm · {uit_s['gem_torque']} N·m" if uit_s["gem_torque"] else "-", sub="gem. pedaalkoppel tijdens trappen", accent="#a855f7"),
        cx_kaart("Hartslag-herstel · 60 s", "" if hrr_pills else "-", sub="bpm-daling in 60s na zware inspanning", accent="#ef4444", extra_html=f'<div style="margin:4px 0;">{hrr_pills}</div>' if hrr_pills else ""),
    ]
    st.markdown(f'<div class="cx-grid-3" style="margin-top:12px;">{"".join(f3)}</div>', unsafe_allow_html=True)
    st.markdown("---")
    c_curve, c_dist = st.columns(2)
    with c_curve:
        st.markdown('<div class="cx-kop" style="margin:0 0 8px 0;">Vermogenscurve <span>vs. beste 90 dagen &amp; CP-model</span></div>', unsafe_allow_html=True)
        if p_heeft:
            lmap = {1: "1s", 3: "3s", 5: "5s", 10: "10s", 15: "15s", 30: "30s", 60: "1m", 120: "2m", 180: "3m", 300: "5m", 600: "10m", 1200: "20m", 1800: "30m", 3600: "1u"}
            p_max_e = max(float(df["power"].max()), pr_90d.get(1, 0), cp * 2.5)
            rijen_pc = []
            for sec in alle_duren:
                lbl = lmap.get(sec, f"{sec}s")
                w_r = beste_gemiddelde_vermogen(df, sec)
                if w_r:
                    rijen_pc.append({"Seconden": sec, "Duur": lbl, "Watt": round(w_r), "Reeks": "Deze rit"})
                if sec in pr_90d and pr_90d[sec] > 0:
                    rijen_pc.append({"Seconden": sec, "Duur": lbl, "Watt": pr_90d[sec], "Reeks": "Beste 90 dagen"})
                if cp > 0 and p_max_e > cp:
                    tau_p = (w_prime_kj * 1000.0) / (p_max_e - cp)
                    rijen_pc.append({"Seconden": sec, "Duur": lbl, "Watt": round(cp + (w_prime_kj * 1000.0) / (sec + tau_p)), "Reeks": "CP-model"})
            if rijen_pc:
                pc_df = pd.DataFrame(rijen_pc)
                x_log = alt.X("Seconden:Q", scale=alt.Scale(type="log", domain=[1, 3600]), axis=alt.Axis(values=[1, 10, 60, 300, 1200, 3600], labelExpr="datum.value==1?'1s':datum.value==10?'10s':datum.value==60?'1m':datum.value==300?'5m':datum.value==1200?'20m':'1u'", title=None))
                y_lo = float(np.floor(pc_df["Watt"].min() * 0.95 / 50) * 50)
                y_hi = float(np.ceil(pc_df["Watt"].max() / 50) * 50)
                y_band = (y_hi - y_lo) * 0.16  # vrije band bovenin voor de live-waardes
                y_sch = alt.Scale(domain=[y_lo, y_hi + y_band], nice=False)
                lijnen = alt.Chart(pc_df).mark_line(strokeWidth=2.2, tooltip=False).encode(
                    x=x_log,
                    y=alt.Y("Watt:Q", title="W", scale=y_sch, axis=alt.Axis(values=mooie_ticks(y_lo, y_hi))),
                    color=alt.Color("Reeks:N", scale=alt.Scale(domain=["Deze rit", "Beste 90 dagen", "CP-model"], range=["#38bdf8", "#a855f7", "#eab308"]), legend=alt.Legend(orient="bottom", title=None)),
                    strokeDash=alt.StrokeDash("Reeks:N", scale=alt.Scale(domain=["Deze rit", "Beste 90 dagen", "CP-model"], range=[[1, 0], [1, 0], [5, 4]]), legend=None),
                )
                # getallen boven het diagram bij hover
                hud_pc = pc_df.pivot_table(index=["Seconden", "Duur"], columns="Reeks", values="Watt", aggfunc="first").reset_index()
                for rn in ("Deze rit", "Beste 90 dagen", "CP-model"):
                    if rn not in hud_pc.columns:
                        hud_pc[rn] = np.nan
                hud_pc["h_duur"] = hud_pc["Duur"]
                hud_pc["h_rit"] = ["Deze rit " + (f"{v:.0f} W" if pd.notna(v) else "-") for v in hud_pc["Deze rit"]]
                hud_pc["h_pr"] = ["Beste 90d " + (f"{v:.0f} W" if pd.notna(v) else "-") for v in hud_pc["Beste 90 dagen"]]
                hud_pc["h_cp"] = ["CP-model " + (f"{v:.0f} W" if pd.notna(v) else "-") for v in hud_pc["CP-model"]]
                hud_pc = hud_pc[["Seconden", "h_duur", "h_rit", "h_pr", "h_cp"]].copy()
                hud_pc["yh"] = y_hi + y_band / 2.0
                hud_pc_items = (("h_duur", "#f8fafc", 0.10), ("h_rit", "#38bdf8", 0.36), ("h_pr", "#a855f7", 0.63), ("h_cp", "#eab308", 0.89))
                for i, (_, _, fr) in enumerate(hud_pc_items):
                    hud_pc[f"xh{i}"] = 3600.0 ** fr
                hover_pc = alt.selection_point(nearest=True, on="mouseover", fields=["Seconden"], empty=False)
                rule_pc = alt.Chart(hud_pc).mark_rule(color="#cbd5e1", strokeWidth=1, tooltip=False).encode(
                    x=alt.X("Seconden:Q", scale=alt.Scale(type="log", domain=[1, 3600]), axis=None),
                    opacity=alt.condition(hover_pc, alt.value(0.85), alt.value(0)),
                ).add_params(hover_pc)
                hud_pc_lagen = [
                    alt.Chart(hud_pc).mark_text(align="center", baseline="middle", color=kl, fontSize=13, fontWeight="bold", tooltip=False).encode(
                        x=alt.X(f"xh{i}:Q", scale=alt.Scale(type="log", domain=[1, 3600]), axis=None),
                        y=alt.Y("yh:Q", scale=y_sch, axis=None), text=f"{kol}:N",
                    ).transform_filter(hover_pc)
                    for i, (kol, kl, _) in enumerate(hud_pc_items)
                ]
                st.altair_chart(_grafiek_stijl(alt.layer(lijnen, rule_pc, *hud_pc_lagen).properties(height=300)), width="stretch")
                st.markdown(
                    '<div class="cx-uitleg">Dit diagram toont per tijdsduur (van 1 seconde tot 1 uur) het hoogste gemiddelde vermogen dat je hield: '
                    'in deze rit (blauw), in je beste prestatie van de laatste 90 dagen (paars) en volgens het CP-model (geel, gestippeld), '
                    'het theoretische maximum op basis van je CP en W\'. '
                    'Ligt de blauwe lijn tegen of boven de paarse, dan was dat een (bijna) record voor die duur. '
                    'Ligt hij ver onder het CP-model, dan ging je op die duur niet tot het uiterste. '
                    'Beweeg over het diagram om de exacte waardes bovenaan te zien.</div>',
                    unsafe_allow_html=True,
                )

    with c_dist:
        st.markdown('<div class="cx-kop" style="margin:0 0 8px 0;">Vermogensverdeling <span>tijd per 25 W-band</span></div>', unsafe_allow_html=True)
        if p_heeft:
            pg = df["power"].dropna()
            pg = pg[pg > 0]
            if not pg.empty:
                counts, edges = np.histogram(pg, bins=np.arange(0, pg.max() + 50, 25))
                hdf = pd.DataFrame({"Watt": edges[:-1], "Minuten": np.round(counts / 60, 2)})
                hdf = hdf[hdf["Minuten"] > 0]
                hdf["Kleur"] = [zone_kleur_voor_watt(w + 12.5, ftp) for w in hdf["Watt"]]
                st.altair_chart(
                    alt.Chart(hdf).mark_bar(cornerRadiusTopLeft=3, cornerRadiusTopRight=3).encode(
                        x=alt.X("Watt:Q", title="W", bin=alt.Bin(step=25)),
                        y=alt.Y("Minuten:Q", title="min"),
                        color=alt.Color("Kleur:N", scale=None, legend=None),
                        tooltip=["Watt", "Minuten"],
                    ).properties(height=240).configure_axis(**as_stijl()).configure(background="#0f172a").configure_view(stroke=None),
                    width="stretch",
                )

    st.markdown("---")
    if p_heeft and cad_heeft:
        st.markdown(f'<div class="cx-kop">Trappen · kwadrantanalyse <span>CP {cp:.0f} W · crank {crank_mm:.1f} mm</span></div>', unsafe_allow_html=True)
        geldig = df[["power", "cadence"]].dropna()
        geldig = geldig[(geldig["power"] > 20) & (geldig["cadence"] > 30)]
        if len(geldig) >= 30:
            # crank = straal van de pedaalcirkel: omtrek = 2π × cranklengte, dus 1 omwenteling = 2π × 0,1725 m ≈ 1,08 m
            factor = (2.0 * np.pi * (crank_mm / 1000.0)) / 60.0
            ps = geldig["cadence"] * factor
            kracht = geldig["power"] / ps
            v_split = float(geldig["cadence"].mean()) * factor
            f_split = cp / v_split if cp > 0 else 190.0
            qi = ((kracht >= f_split) & (ps >= v_split)).mean() * 100
            qii = ((kracht >= f_split) & (ps < v_split)).mean() * 100
            qiii = ((kracht < f_split) & (ps < v_split)).mean() * 100
            qiv = ((kracht < f_split) & (ps >= v_split)).mean() * 100

            cs, cq = st.columns([1.5, 1])
            with cs:
                sample = pd.DataFrame({"ps": ps, "f": kracht}).iloc[:: max(1, len(geldig) // 3000)]
                y_top = max(360.0, float(sample["f"].quantile(0.995)) * 1.15)
                scat = alt.Chart(sample).mark_circle(size=14, opacity=0.45, color="#22d3ee").encode(
                    x=alt.X("ps:Q", title=f"Pedaalsnelheid (m/s) · 1 m/s ≈ {1.0 / factor:.0f} rpm", scale=alt.Scale(domain=[0.0, 3.0])),
                    y=alt.Y("f:Q", title="Pedaalkracht (N)", scale=alt.Scale(domain=[0.0, y_top])),
                    tooltip=[alt.Tooltip("ps:Q", format=".2f"), alt.Tooltip("f:Q", format=".0f")],
                )
                xs = np.linspace(max(0.4, cp / y_top), 3.0, 70)
                hyp = alt.Chart(pd.DataFrame({"ps": xs, "f": cp / xs})).mark_line(color="#eab308", strokeDash=[6, 4], strokeWidth=1.5).encode(x="ps:Q", y="f:Q")
                vs = alt.Chart(pd.DataFrame({"x": [v_split]})).mark_rule(color="#64748b", strokeDash=[4, 4]).encode(x="x:Q")
                hs = alt.Chart(pd.DataFrame({"y": [f_split]})).mark_rule(color="#64748b", strokeDash=[4, 4]).encode(y="y:Q")
                st.altair_chart((scat + hyp + vs + hs).properties(height=270).configure_axis(**as_stijl()).configure(background="#0f172a").configure_view(stroke=None), width="stretch")
            with cq:
                tip_q = {
                    1: '<span class="cx-tipq">Q1</span> Veel kracht én hoge cadans → explosieve inspanningen: <b>sprints, demarrages</b>',
                    2: '<span class="cx-tipq">Q2</span> Veel kracht met lage cadans → <b>zware versnelling / beklimmingen</b>, duwen op de pedalen',
                    3: '<span class="cx-tipq">Q3</span> Weinig kracht, trage benen → <b>herstel, uitbollen</b>, licht ronddraaien',
                    4: '<span class="cx-tipq">Q4</span> Weinig kracht maar snel draaien → <b>souplese/duurwerk</b>, hoge cadans op licht verzet',
                }
                qk = [
                    cx_kaart("Q2 · hoog F, laag v", f"{qii:.1f}%", sub="zware trap / klim", accent="#f97316", tip=tip_q[2]),
                    cx_kaart("Q1 · hoog F, hoog v", f"{qi:.1f}%", sub="sprints / demarrage", accent="#ef4444", tip=tip_q[1]),
                    cx_kaart("Q3 · laag F, laag v", f"{qiii:.1f}%", sub="herstel / uitbollen", accent="#38bdf8", tip=tip_q[3]),
                    cx_kaart("Q4 · laag F, hoog v", f"{qiv:.1f}%", sub="souplesse / duur", accent="#22c55e", tip=tip_q[4]),
                ]
                st.markdown(f'<div class="cx-grid" style="grid-template-columns:1fr 1fr; gap:10px;">{"".join(qk)}</div>', unsafe_allow_html=True)

                f_lo, f_hi = np.floor(kracht.quantile(0.10) / 10) * 10, np.ceil(kracht.quantile(0.90) / 10) * 10
                c_med, c_lo, c_hi = float(geldig["cadence"].median()), float(geldig["cadence"].quantile(0.10)), float(geldig["cadence"].quantile(0.90))
                spreiding = (c_hi - c_lo) / max(c_med, 1.0)
                if spreiding < 0.20:
                    wolk = "De wolk is vrij geconcentreerd: je hield een vrij constante cadans aan terwijl je op verschillende vermogensniveaus trapte."
                elif spreiding < 0.40:
                    wolk = f"De wolk is matig verspreid: je cadans wisselde redelijk (ongeveer {c_lo:.0f}–{c_hi:.0f} rpm)."
                else:
                    wolk = f"De wolk is sterk verspreid: je cadans en verzetskeuze wisselden veel (ongeveer {c_lo:.0f}–{c_hi:.0f} rpm)."
                analyse = (
                    f"Je trapstijl zit vooral in de band van ca. {f_lo:.0f}–{f_hi:.0f} N bij een pedaalsnelheid rond {c_med * factor:.2f} m/s (≈ {c_med:.0f} rpm). "
                    f"{wolk} Hoe strooier de wolk, hoe wisselvaller de cadans en verzetskeuze tijdens de rit waren. "
                    f"Punten boven de gele curve liggen boven je CP van {cp:.0f} W."
                )
                st.markdown(f'<div class="cx-diag-box"><div style="color:#f8fafc; font-size:.82rem; font-weight:700;">Analyse</div><div class="cx-uitleg" style="margin-top:4px;">{html.escape(analyse)}</div></div>', unsafe_allow_html=True)
        st.markdown("---")

    if p_heeft:
        iv_df, iv_diag = detecteer_intervallen(df, cp)
        if not iv_df.empty and len(iv_df) > 1:
            st.markdown(f'<div class="cx-kop">Intervaluitvoering <span>{len(iv_df)} stappen gedetecteerd</span></div>', unsafe_allow_html=True)
            rijen_h = "".join(
                f"<tr><td>{int(r['#'])}</td><td>{html.escape(r['Duration'])}</td><td>{int(r['Target'])} W</td><td><b>{int(r['Avg Power'])} W</b></td>"
                f"<td><div class='cx-exec-wrap'><div class='cx-exec-bar'><div class='cx-exec-fill' style='width:{int(r['Execution'])}%; background:{'#22c55e' if r['Execution']>=95 else '#eab308'};'></div></div><span>{int(r['Execution'])}%</span></div></td>"
                f"<td>{str(int(r['Cadence'])) + ' rpm' if pd.notna(r['Cadence']) else '-'}</td><td>{str(int(r['Heart Rate'])) + ' bpm' if pd.notna(r['Heart Rate']) else '-'}</td></tr>"
                for _, r in iv_df.iterrows()
            )
            # Tabel uitklapbaar: bij maximaal 20 stappen standaard open, bij meer stappen standaard dicht
            with st.expander(f"Tabel met alle {len(iv_df)} stappen", expanded=len(iv_df) <= 20):
                st.markdown(f'<table class="cx-iv-tabel"><thead><tr><th>#</th><th>Duur</th><th>Doel</th><th>Gem. vermogen</th><th>Uitvoering</th><th>Cadans</th><th>Hartslag</th></tr></thead><tbody>{rijen_h}</tbody></table>', unsafe_allow_html=True)
            if iv_diag:
                st.markdown(f'<div class="cx-diag-box"><div style="color:#f8fafc; font-size:.82rem; font-weight:700;">Intervaldiagnose</div><ul>{"".join(f"<li>{html.escape(x)}</li>" for x in iv_diag)}</ul></div>', unsafe_allow_html=True)
            st.markdown("---")

    st.markdown('<div class="cx-kop">Exporteren</div>', unsafe_allow_html=True)
    bestandsnaam = re.sub(r"[^\w\-]+", "_", rit_titel).strip("_")[:40] or "rit"
    bestandsnaam = f"{bestandsnaam}_{rit_datum}"

    c1, c2, c3, c4 = st.columns(4)
    with c1:
        try:
            st.download_button("⬇ FIT exporteren", data=_bouw_fit_bestand(df, rit_meta), file_name=f"{bestandsnaam}.fit", mime="application/octet-stream", width="stretch")
        except Exception as e:
            st.caption(f"FIT-export niet mogelijk: {e}")
    with c2:
        st.download_button("⬇ TCX exporteren", data=_bouw_tcx_bestand(df, rit_meta), file_name=f"{bestandsnaam}.tcx", mime="application/xml", width="stretch")
    with c3:
        st.download_button("⬇ CSV exporteren", data=df.to_csv(index=True).encode("utf-8"), file_name=f"{bestandsnaam}.csv", mime="text/csv", width="stretch")
    with c4:
        st.download_button("⬇ PDF exporteren", data=_bouw_pdf_rapport(rit_titel, stats, df, inst, rit_datum_nl, rit_afstand_km, rit_duur, gem_snelheid), file_name=f"{bestandsnaam}.pdf", mime="application/pdf", width="stretch")
def _bouw_tcx_bestand(df, rit_meta):
    duur = int(rit_meta.get("duration") or len(df))
    start = datetime.utcnow() - timedelta(seconds=duur)
    regels = [
        '<?xml version="1.0" encoding="UTF-8"?>',
        '<TrainingCenterDatabase xmlns="http://garmin.com">',
        "  <Activities>", '    <Activity Sport="Biking">',
        f"      <Id>{start.strftime('%Y-%m-%dT%H:%M:%S.000Z')}</Id>",
        f'      <Lap StartTime="{start.strftime("%Y-%m-%dT%H:%M:%S.000Z")}">',
        f"        <TotalTimeSeconds>{duur}</TotalTimeSeconds>",
        "        <Intensity>Active</Intensity>", "        <Track>",
    ]
    power = df["power"] if "power" in df.columns else pd.Series([np.nan] * len(df))
    hr = df["heart_rate"] if "heart_rate" in df.columns else pd.Series([np.nan] * len(df))
    cad = df["cadence"] if "cadence" in df.columns else pd.Series([np.nan] * len(df))
    spd = df["speed"] if "speed" in df.columns else pd.Series([np.nan] * len(df))
    dist = df["afstand_km"] if "afstand_km" in df.columns else None

    afstand_cum = 0.0
    for i in range(len(df)):
        t = start + timedelta(seconds=i)
        punten = ["          <Trackpoint>", f"            <Time>{t.strftime('%Y-%m-%dT%H:%M:%S.000Z')}</Time>"]
        if dist is not None and pd.notna(dist.iloc[i]):
            afstand_cum = float(dist.iloc[i]) * 1000
        elif pd.notna(spd.iloc[i]):
            afstand_cum += float(spd.iloc[i]) / 3.6
        if pd.notna(spd.iloc[i]) or dist is not None:
            punten.append(f"            <DistanceMeters>{afstand_cum:.1f}</DistanceMeters>")
        if pd.notna(hr.iloc[i]):
            punten.append(f"            <HeartRateBpm><Value>{int(hr.iloc[i])}</Value></HeartRateBpm>")
        if pd.notna(cad.iloc[i]):
            punten.append(f"            <Cadence>{int(cad.iloc[i])}</Cadence>")
        if pd.notna(power.iloc[i]):
            punten.append(f"            <Watts>{int(power.iloc[i])}</Watts>")
        punten.append("          </Trackpoint>")
        regels.extend(punten)

    regels += ["        </Track>", "      </Lap>", "    </Activity>", "  </Activities>", "</TrainingCenterDatabase>", ""]
    return "\n".join(regels).encode("utf-8")


def _fit_crc(data, crc=0):
    for b in data:
        crc ^= b
        for _ in range(8):
            crc = (crc >> 1) ^ 0x8408 if crc & 1 else crc >> 1
    return crc


def _bouw_fit_bestand(df, rit_meta):
    FIT_EPOCH = 631065600
    duur = int(rit_meta.get("duration") or len(df))
    start_unix = int((datetime.utcnow() - timedelta(seconds=duur)).replace(tzinfo=None).timestamp())

    uit = bytearray()
    uit += bytes([0x40, 0x00, 0x00, 0x00, 0x00, 0x03, 3, 16, 0x10, 1, 2, 0x84, 5, 2, 0x86])
    uit += bytes([0x00]) + b"APX".ljust(16, b"\x00") + struct.pack("<H", 255) + struct.pack("<I", 0xFFFFFFFF)
    uit += bytes([0x41, 0x00, 0x00, 0x14, 0x00, 0x05, 253, 4, 0x86, 6, 2, 0x85, 7, 2, 0x85, 3, 1, 0x02, 4, 1, 0x02])

    power = df["power"] if "power" in df.columns else pd.Series([np.nan] * len(df))
    hr = df["heart_rate"] if "heart_rate" in df.columns else pd.Series([np.nan] * len(df))
    cad = df["cadence"] if "cadence" in df.columns else pd.Series([np.nan] * len(df))
    spd = df["speed"] if "speed" in df.columns else pd.Series([np.nan] * len(df))

    for i in range(len(df)):
        ts = start_unix + i - FIT_EPOCH
        snelheid = int(round(float(spd.iloc[i]) * 277.78)) if pd.notna(spd.iloc[i]) else 0
        watt = int(round(float(power.iloc[i]))) if pd.notna(power.iloc[i]) else 0
        bpm = int(round(float(hr.iloc[i]))) if pd.notna(hr.iloc[i]) else 0
        rpm = int(round(float(cad.iloc[i]))) if pd.notna(cad.iloc[i]) else 0
        uit += bytes([0x01]) + struct.pack("<I", ts) + struct.pack("<H", snelheid) + struct.pack("<H", watt) + bytes([bpm, rpm])

    inhoud = bytes(uit)
    kop = bytearray(14)
    kop[0] = 14
    kop[1] = 0x20
    struct.pack_into("<H", kop, 2, 2131)
    kop[4:8] = b".FIT"
    struct.pack_into("<H", kop, 12, _fit_crc(bytes(kop[:12])))
    return bytes(kop) + inhoud + struct.pack("<H", _fit_crc(inhoud))


def _bouw_pdf_rapport(rit_naam, stats, df, inst, rit_datum, rit_afstand_km, rit_duur, gem_snelheid):
    ftp = inst["ftp"]
    regels = [
        f"Ritanalyse: {rit_naam}", f"Datum: {rit_datum}", "", "HOOGTEPUNTEN",
        f"Duur: {rit_duur}", f"Afstand: {rit_afstand_km:.1f} km",
        f"Gem. snelheid: {gem_snelheid:.1f} km/u" if gem_snelheid else "Gem. snelheid: -",
        f"Gem. vermogen: {stats['gem']:.0f} W" if stats["gem"] else "Gem. vermogen: -",
        f"Normaal vermogen (NP): {stats['np']:.0f} W" if stats["np"] else "Normaal vermogen (NP): -",
        f"TSS: {stats['tss']:.0f}" if stats["tss"] else "TSS: -",
        f"Intensiteitsfactor (IF): {stats['if']:.2f}" if stats["if"] else "Intensiteitsfactor (IF): -",
        f"Arbeid: {stats['kj']:.0f} kJ" if stats["kj"] else "Arbeid: -",
    ]
    if "heart_rate" in df.columns and df["heart_rate"].notna().any():
        regels.append(f"Hartslag: {df['heart_rate'].mean():.0f} / {df['heart_rate'].max():.0f} bpm")
    if "cadence" in df.columns and df["cadence"].notna().any():
        regels.append(f"Cadans: {df['cadence'].mean():.0f} / {df['cadence'].max():.0f} rpm")

    regels += ["", "PIEKEN"]
    for lbl, sec in [("5 s", 5), ("1 min", 60), ("5 min", 300), ("20 min", 1200)]:
        w = beste_gemiddelde_vermogen(df, sec)
        if w:
            regels.append(f"Piek {lbl}: {w:.0f} W")

    if "power" in df.columns and ftp > 0:
        regels += ["", "TIJD IN VERMOGENSZONES"]
        rel = df["power"].dropna() / ftp
        totaal = max(len(rel), 1)
        for naam_z, onder, boven, _ in POWER_ZONES:
            sec = int(((rel >= onder) & (rel < boven)).sum())
            if sec:
                regels.append(f"{naam_z}: {sec // 60}:{sec % 60:02d} ({100 * sec / totaal:.1f}%)")

    while len(regels) > 55:
        regels.pop()

    ontsnapt = [r.replace("\\", r"\\").replace("(", "\\(").replace(")", "\\)") for r in regels]
    inhoud = "BT\n/F1 11 Tf\n15 TL\n1 0 0 1 40 800 Tm\n" + "\n".join(f"({r}) Tj T*" for r in ontsnapt) + "\nET"
    data = inhoud.encode("latin-1", "replace")

    objs = [
        b"<< /Type /Catalog /Pages 2 0 R >>",
        b"<< /Type /Pages /Kids [3 0 R] /Count 1 >>",
        b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 595 842] /Resources << /Font << /F1 4 0 R >> >> /Contents 5 0 R >>",
        b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>",
        b"<< /Length " + str(len(data)).encode() + b" >>\nstream\n" + data + b"\nendstream",
    ]
    uit = bytearray(b"%PDF-1.4\n")
    offsets = []
    for n, obj in enumerate(objs, 1):
        offsets.append(len(uit))
        uit += f"{n} 0 obj\n".encode() + obj + b"\nendobj\n"
    xref_pos = len(uit)
    uit += f"xref\n0 {len(objs) + 1}\n0000000000 65535 f \n".encode()
    for off in offsets:
        uit += f"{off:010d} 00000 n \n".encode()
    uit += f"trailer\n<< /Size {len(objs) + 1} /Root 1 0 R >>\nstartxref\n{xref_pos}\n%%EOF".encode()
    return bytes(uit)
