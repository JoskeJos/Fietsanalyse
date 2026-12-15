import json
from pathlib import Path
from datetime import date, timedelta

import streamlit as st
import pandas as pd
import numpy as np
import altair as alt

from rit_samenvatting import lees_cache, ontbrekende_ritten, verwerk_ritten
from analyse_secties import (
    injecteer_css_secties,
    toon_advies,
    toon_weekoverzicht,
    toon_prestatie,
    toon_training,
    toon_trainingsanalyse,
)


def _html(tekst):
    return "\n".join(
        regel.lstrip()
        for regel in tekst.strip().splitlines()
    )


def bereken_rit_belasting(rit, ftp, samenvatting=None):
    if (
        samenvatting
        and samenvatting.get("np")
        and samenvatting.get("dur")
        and ftp > 0
    ):
        return (
            samenvatting["dur"] / 3600
        ) * (
            samenvatting["np"] / ftp
        ) ** 2 * 100

    duur_sec = rit.get("duration") or 0
    avg_w = rit.get("avg_watts") or rit.get("average_watts") or 0

    if duur_sec > 0 and avg_w > 0 and ftp > 0:
        intensity = avg_w / ftp
        return (
            duur_sec / 3600
        ) * (intensity ** 2) * 100

    return (duur_sec / 3600) * 50


def lees_gepland_plan():
    bestand = Path(__file__).parent / "coach_plan_snapshot.json"

    try:
        data = json.loads(
            bestand.read_text(encoding="utf-8")
        )
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError, TypeError):
        return {}


def bouw_geplande_ctl_dataframe(huidige_ctl, vandaag=None, historie_df=None):
    if vandaag is None:
        vandaag = date.today()

    geplande_tss = {}
    plan_datums = []

    for datum_iso, sessie in lees_gepland_plan().items():
        if not isinstance(sessie, dict):
            continue

        try:
            geplande_datum = date.fromisoformat(
                str(sessie.get("datum") or datum_iso)[:10]
            )
        except (TypeError, ValueError):
            continue

        try:
            tss = float(sessie.get("tss") or 0)
        except (TypeError, ValueError):
            tss = 0.0

        geplande_tss[geplande_datum] = (
            geplande_tss.get(geplande_datum, 0.0) + tss
        )
        plan_datums.append(geplande_datum)

    if not plan_datums:
        return pd.DataFrame()

    start_datum = min(plan_datums) - timedelta(days=5)
    eind_datum = vandaag + timedelta(days=10)

    if start_datum > eind_datum:
        return pd.DataFrame()

    ctl = float(huidige_ctl)

    if historie_df is not None and not historie_df.empty:
        historie = historie_df.copy()
        historie["Datum"] = pd.to_datetime(historie["Datum"])
        historie["Fitness"] = pd.to_numeric(
            historie["Fitness"],
            errors="coerce",
        )

        eerdere_waarden = historie[
            historie["Datum"].dt.date <= start_datum
        ].dropna(subset=["Fitness"])

        if not eerdere_waarden.empty:
            ctl = float(eerdere_waarden.iloc[-1]["Fitness"])
        else:
            oudere_waarden = historie.dropna(subset=["Fitness"])
            if not oudere_waarden.empty:
                ctl = float(oudere_waarden.iloc[0]["Fitness"])

    rijen = []
    datum = start_datum

    while datum <= eind_datum:
        tss = geplande_tss.get(datum, 0.0)
        ctl += (tss - ctl) / 42.0

        rijen.append({
            "Datum": pd.Timestamp(datum),
            "GeplandeCTL": ctl,
            "GeplandeTSS": tss,
            "DatumStr": datum.strftime("%d %b %Y"),
        })

        datum += timedelta(days=1)

    return pd.DataFrame(rijen)


def bouw_pmc_dataframe(
    ritten,
    ftp,
    dagen_terug=90,
    samenvattingen=None,
):
    if samenvattingen is None:
        samenvattingen = lees_cache()

    vandaag = date.today()
    start_simulatie = vandaag - timedelta(
        days=dagen_terug + 120
    )

    dag_tss = {}

    for rit in ritten:
        datum_str = (rit.get("departed_at") or "")[:10]

        try:
            d = date.fromisoformat(datum_str)
            if d >= start_simulatie:
                dag_tss[d] = (
                    dag_tss.get(d, 0.0)
                    + bereken_rit_belasting(
                        rit,
                        ftp,
                        samenvattingen.get(
                            str(rit.get("id"))
                        ),
                    )
                )
        except ValueError:
            continue

    rijen = []
    ctl = 0.0
    atl = 0.0
    totaal_dagen = (
        vandaag - start_simulatie
    ).days

    for i in range(totaal_dagen + 1):
        d = start_simulatie + timedelta(days=i)
        tss = dag_tss.get(d, 0.0)

        ctl = ctl + (tss - ctl) / 42.0
        atl = atl + (tss - atl) / 7.0
        tsb = ctl - atl

        rijen.append({
            "Datum": pd.Timestamp(d),
            "DatumKort": d.strftime("%d %b"),
            "DatumStr": d.strftime("%d %b %Y"),
            "TSS": round(tss, 1),
            "Fitness": round(ctl, 1),
            "Strain": round(atl, 1),
            "Freshness": round(tsb, 1),
        })

    df = pd.DataFrame(rijen)
    start_venster = pd.Timestamp(
        vandaag - timedelta(days=dagen_terug - 1)
    )
    return df, start_venster


def vorm_status_label(tsb):
    if tsb > 10:
        return "Zeer fris / Uitgerust", "#38bdf8"
    if tsb >= -5:
        return "Fris / Wedstrijdklaar", "#22c55e"
    if tsb >= -20:
        return "Optimale trainingszone", "#eab300"
    return "Hoge vermoeidheid", "#ef4444"


def bouw_rittabel(ritten, ftp, samenvattingen):
    sleutels = (
        "np",
        "gem",
        "hr",
        "cad",
        "ef",
        "drift",
        "pk5",
        "pk60",
        "pk300",
        "pk1200",
        "pk3600",
        "pmax",
    )

    rijen = []

    for rit in ritten:
        try:
            d = date.fromisoformat(
                (rit.get("departed_at") or "")[:10]
            )
        except ValueError:
            continue

        sm = samenvattingen.get(str(rit.get("id"))) or {}

        if sm.get("leeg"):
            sm = {}

        rij = {
            "id": str(rit.get("id")),
            "datum": pd.Timestamp(d),
            "naam": rit.get("name") or "Rit",
            "km": (rit.get("distance") or 0) / 1000,
            "uren": (rit.get("duration") or 0) / 3600,
            "tss": bereken_rit_belasting(rit, ftp, sm),
            "hist": sm.get("hist"),
        }

        for k in sleutels:
            rij[k] = sm.get(k)

        rijen.append(rij)

    kolommen = [
        "id",
        "datum",
        "naam",
        "km",
        "uren",
        "tss",
        "hist",
        "vi",
    ] + list(sleutels)

    df = (
        pd.DataFrame(ritten, columns=kolommen)
        if False
        else pd.DataFrame(rijen, columns=kolommen)
    ) if rijen else pd.DataFrame(columns=kolommen)

    for k in ("km", "uren", "tss") + sleutels:
        df[k] = pd.to_numeric(
            df[k],
            errors="coerce",
        )

    df["vi"] = np.where(
        df["gem"] > 0,
        df["np"] / df["gem"],
        np.nan,
    )
    return df


def _delta_html(nu, vorig):
    if vorig is None or vorig <= 0:
        return ""

    pct = 100 * (nu - vorig) / vorig

    if abs(pct) < 1:
        return '<span style="color:#94a3b8;">≈ gelijk</span>'

    if pct > 0:
        return (
            f'<span style="color:#22c55e; '
            f'font-weight:700;">▲ {pct:+.0f}%</span>'
        )

    return (
        f'<span style="color:#f97316; '
        f'font-weight:700;">▼ {pct:+.0f}%</span>'
    )


BATCH_RITTEN = 20


def _zorg_voor_samenvattingen(ritten, laad_fn):
    if laad_fn is None:
        return lees_cache()

    open_ = ontbrekende_ritten(
        ritten,
        365
        if st.session_state.get("historie_laden")
        else 210,
    )

    if open_:
        n = min(len(open_), BATCH_RITTEN)

        balk = st.progress(
            0.0,
            text=(
                "Ritten doorrekenen voor de analyse: "
                f"nog {len(open_)} te gaan (eenmalig)..."
            ),
        )

        for i, rit in enumerate(open_[:n]):
            verwerk_ritten([rit], laad_fn, 1)
            balk.progress(
                (i + 1) / n,
                text=(
                    "Ritten doorrekenen voor de analyse: "
                    f"nog {len(open_) - i - 1} te gaan "
                    "(eenmalig)..."
                ),
            )

        if len(open_) > n:
            st.rerun()

        balk.empty()

    return lees_cache()


def bereken_huidige_vorm(ritten, ftp):
    df_volledig, _ = bouw_pmc_dataframe(
        ritten,
        ftp,
        dagen_terug=90,
    )
    laatste = df_volledig.iloc[-1]

    return (
        float(laatste["Fitness"]),
        float(laatste["Strain"]),
        float(laatste["Freshness"]),
    )


CSS_ANALYSE = """
<style>
.coach-kicker {
    color: #94a3b8;
    font-size: 0.72rem;
    font-weight: 700;
    letter-spacing: 0.14em;
    text-transform: uppercase;
    margin-bottom: 0.15rem;
}
.coach-titel {
    color: #ffffff;
    font-size: 2.05rem;
    font-weight: 800;
    letter-spacing: -0.02em;
    line-height: 1.15;
    margin-bottom: 1rem;
}
.kpi-kaart {
    background: linear-gradient(180deg, #131c2e 0%, #0f1624 100%);
    border: 1px solid #1e293b;
    border-radius: 12px;
    padding: 0.9rem 1rem;
    height: 100%;
}
.kpi-label {
    color: #94a3b8;
    font-size: 0.75rem;
    font-weight: 600;
    margin-bottom: 0.35rem;
    display: flex;
    align-items: center;
    gap: 0.35rem;
}
.kpi-waarde {
    color: #f8fafc;
    font-size: 1.45rem;
    font-weight: 800;
    line-height: 1.15;
}
.kpi-sub {
    color: #64748b;
    font-size: 0.75rem;
    margin-top: 0.25rem;
}
.uitleg-balk {
    background: #111827;
    border: 1px solid #1e293b;
    border-left: 3px solid #3b82f6;
    border-radius: 8px;
    padding: 0.65rem 1rem;
    margin: 0.9rem 0 0.85rem 0;
    color: #cbd5e1;
    font-size: 0.85rem;
    display: flex;
    justify-content: space-between;
    align-items: center;
    flex-wrap: wrap;
    gap: 0.5rem;
}
.chart-header-container {
    background: #111827;
    border: 1px solid #1e293b;
    border-bottom: none;
    border-radius: 12px 12px 0 0;
    padding: 1rem 1.2rem 0.65rem 1.2rem;
    display: flex;
    justify-content: space-between;
    align-items: flex-start;
    flex-wrap: wrap;
    gap: 0.75rem;
}
.chart-titel {
    color: #f8fafc;
    font-size: 0.82rem;
    font-weight: 800;
    letter-spacing: 0.08em;
    text-transform: uppercase;
}
.chart-subtitel {
    color: #64748b;
    font-size: 0.78rem;
    margin-top: 0.15rem;
}
.legende-rij {
    display: flex;
    align-items: center;
    gap: 0.5rem;
    flex-wrap: wrap;
}
.legende-pill {
    position: relative;
    background: #161e2e;
    border: 1px solid #28354d;
    border-radius: 999px;
    padding: 0.3rem 0.75rem;
    font-size: 0.76rem;
    font-weight: 600;
    color: #e2e8f0;
    display: inline-flex;
    align-items: center;
    gap: 0.45rem;
    cursor: help;
    transition: border-color 0.15s ease, background 0.15s ease;
}
.legende-pill:hover {
    border-color: #60a5fa;
    background: #1e293b;
}
.legende-pill .tooltip-box {
    visibility: hidden;
    opacity: 0;
    width: 245px;
    background: #0b0f17;
    color: #f8fafc;
    border: 1px solid #334155;
    box-shadow: 0 10px 25px rgba(0, 0, 0, 0.55);
    border-radius: 8px;
    padding: 0.6rem 0.75rem;
    font-size: 0.75rem;
    font-weight: 400;
    line-height: 1.4;
    position: absolute;
    z-index: 999;
    top: calc(100% + 8px);
    right: 0;
    transition: opacity 0.15s ease;
    pointer-events: none;
}
.legende-pill:hover .tooltip-box {
    visibility: visible;
    opacity: 1;
}
.lijn-fitness {
    width: 14px;
    height: 3px;
    background: #3b82f6;
    border-radius: 2px;
    display: inline-block;
}
.lijn-plan {
    width: 14px;
    height: 3px;
    border-top: 2.5px dashed #22c55e;
    display: inline-block;
}
.vlak-boven-plan {
    width: 12px;
    height: 12px;
    background: rgba(34, 197, 94, 0.28);
    border: 1px solid #22c55e;
    border-radius: 2px;
    display: inline-block;
}
.vlak-onder-plan {
    width: 12px;
    height: 12px;
    background: rgba(249, 115, 22, 0.28);
    border: 1px solid #f97316;
    border-radius: 2px;
    display: inline-block;
}
.lijn-strain {
    width: 14px;
    height: 3px;
    background: #f43f5e;
    border-radius: 2px;
    display: inline-block;
}
.lijn-freshness {
    width: 14px;
    height: 0;
    border-top: 2px dashed #eab308;
    display: inline-block;
}
.icoon-tss {
    width: 9px;
    height: 12px;
    background: #64748b;
    border-radius: 2px;
    display: inline-block;
}
</style>
"""


def injecteer_analyse_css():
    st.markdown(
        _html(CSS_ANALYSE),
        unsafe_allow_html=True,
    )


def toon_analyse_pagina(
    ritten,
    atleet_gegevens,
    laad_rit_data_fn=None,
):
    injecteer_analyse_css()
    injecteer_css_secties()

    if not ritten:
        st.info("Geen ritten beschikbaar om te analyseren.")
        return

    samenvattingen = _zorg_voor_samenvattingen(
        ritten,
        laad_rit_data_fn,
    )

    if "coach_periode" not in st.session_state:
        st.session_state["coach_periode"] = "90 Dagen"

    kop_links, kop_rechts = st.columns([3.2, 1.3])

    with kop_links:
        st.markdown(
            '<div class="coach-kicker">PROGRESSIE</div>',
            unsafe_allow_html=True,
        )
        st.markdown(
            '<div class="coach-titel">'
            'Word ik fitter — en ben ik klaar voor vandaag?'
            '</div>',
            unsafe_allow_html=True,
        )

    with kop_rechts:
        st.markdown(
            "<div style='height: 0.6rem;'></div>",
            unsafe_allow_html=True,
        )

        p_col1, p_col2, p_col3 = st.columns(3)
        periodes = [
            ("Week", 7),
            ("Maand", 30),
            ("90 Dagen", 90),
        ]

        for col, (label, _) in zip(
            [p_col1, p_col2, p_col3],
            periodes,
        ):
            with col:
                is_actief = (
                    st.session_state["coach_periode"] == label
                )

                if st.button(
                    label,
                    key=f"btn_periode_{label}",
                    type="primary" if is_actief else "secondary",
                    width="stretch",
                ):
                    st.session_state["coach_periode"] = label
                    st.rerun()

    gekozen_label = st.session_state["coach_periode"]
    dagen_map = {
        "Week": 7,
        "Maand": 30,
        "90 Dagen": 90,
    }
    dagen_terug = dagen_map[gekozen_label]

    ftp = atleet_gegevens.get("ftp", 250)
    gewicht = atleet_gegevens.get("gewicht", 75)

    df_volledig, start_venster = bouw_pmc_dataframe(
        ritten,
        ftp,
        dagen_terug=dagen_terug,
        samenvattingen=samenvattingen,
    )

    df_venster = df_volledig[
        df_volledig["Datum"] >= start_venster
    ].copy()

    huidig = df_venster.iloc[-1]
    vorige_week = (
        df_volledig.iloc[-8]
        if len(df_volledig) >= 8
        else df_venster.iloc[0]
    )

    ramp_rate = huidig["Fitness"] - vorige_week["Fitness"]
    status_tekst, status_kleur = vorm_status_label(
        huidig["Freshness"]
    )

    totaal_tss_periode = df_venster["TSS"].sum()
    vandaag = date.today()
    start_d = vandaag - timedelta(
        days=dagen_terug - 1
    )

    ritten_in_periode = [
        rit
        for rit in ritten
        if (rit.get("departed_at") or "")[:10]
        >= start_d.isoformat()
    ]

    totaal_km = sum(
        (rit.get("distance") or 0) / 1000
        for rit in ritten_in_periode
    )
    totaal_uren = sum(
        (rit.get("duration") or 0) / 3600
        for rit in ritten_in_periode
    )

    rittabel = bouw_rittabel(
        ritten,
        ftp,
        samenvattingen,
    )

    vorige_start = start_d - timedelta(
        days=dagen_terug
    )
    vorige_ritten = [
        rit
        for rit in ritten
        if vorige_start.isoformat()
        <= (rit.get("departed_at") or "")[:10]
        < start_d.isoformat()
    ]

    vorig_km = sum(
        (rit.get("distance") or 0) / 1000
        for rit in vorige_ritten
    )

    vorig_tss = df_volledig[
        (
            df_volledig["Datum"]
            >= pd.Timestamp(vorige_start)
        )
        & (
            df_volledig["Datum"]
            < pd.Timestamp(start_d)
        )
    ]["TSS"].sum()

    delta_km = _delta_html(totaal_km, vorig_km)
    delta_tss = _delta_html(
        totaal_tss_periode,
        vorig_tss,
    )
    vergelijk_tekst = (
        f"vs vorige {dagen_terug} d"
    )

    toon_advies(df_volledig, rittabel)

    k1, k2, k3, k4, k5 = st.columns(5)

    with k1:
        teken = "+" if huidig["Freshness"] > 0 else ""

        st.markdown(
            _html(
                f"""
                <div class="kpi-kaart">
                    <div class="kpi-label">⚡ Vorm (TSB)</div>
                    <div class="kpi-waarde"
                         style="color:{status_kleur};">
                        {teken}{huidig['Freshness']:.1f}
                    </div>
                    <div class="kpi-sub">
                        {status_tekst}
                    </div>
                </div>
                """
            ),
            unsafe_allow_html=True,
        )

    with k2:
        ramp_teken = "+" if ramp_rate >= 0 else ""
        ramp_kleur = (
            "#22c55e"
            if ramp_rate >= 0
            else "#f97316"
        )

        st.markdown(
            _html(
                f"""
                <div class="kpi-kaart">
                    <div class="kpi-label">
                        📈 Conditie &amp; Belasting
                    </div>
                    <div class="kpi-waarde">
                        {huidig['Fitness']:.1f}
                    </div>
                    <div class="kpi-sub">
                        opbouw
                        <span style="color:{ramp_kleur};
                                     font-weight:700;">
                            {ramp_teken}{ramp_rate:.1f}
                        </span>
                        / wk
                    </div>
                </div>
                """
            ),
            unsafe_allow_html=True,
        )

    with k3:
        st.markdown(
            _html(
                f"""
                <div class="kpi-kaart">
                    <div class="kpi-label">
                        🔥 Vermoeidheid (ATL)
                    </div>
                    <div class="kpi-waarde">
                        {huidig['Strain']:.1f}
                    </div>
                    <div class="kpi-sub">
                        acute belasting (7d)
                    </div>
                </div>
                """
            ),
            unsafe_allow_html=True,
        )

    with k4:
        w_per_kg = (
            ftp / gewicht
            if gewicht > 0
            else 0
        )

        st.markdown(
            _html(
                f"""
                <div class="kpi-kaart">
                    <div class="kpi-label">🚴 FTP</div>
                    <div class="kpi-waarde">
                        {ftp} W
                    </div>
                    <div class="kpi-sub">
                        {w_per_kg:.2f} W/kg
                    </div>
                </div>
                """
            ),
            unsafe_allow_html=True,
        )

    with k5:
        st.markdown(
            _html(
                f"""
                <div class="kpi-kaart">
                    <div class="kpi-label">
                        🗓️ Volume ({gekozen_label})
                    </div>
                    <div class="kpi-waarde">
                        {totaal_km:.0f} km
                    </div>
                    <div class="kpi-sub">
                        {totaal_uren:.1f} uur ·
                        {len(ritten_in_periode)} ritten
                        <br>
                        {delta_km}
                        <span style="color:#64748b;">
                            {vergelijk_tekst}
                        </span>
                    </div>
                </div>
                """
            ),
            unsafe_allow_html=True,
        )

    st.markdown(
        _html(
            f"""
            <div class="uitleg-balk">
                <div>
                    <strong style="color:#60a5fa;">
                        CONDITIE &amp; BELASTING
                    </strong>
                    &nbsp;—&nbsp;
                    Bouwt je training conditie op en
                    hoe zwaar was elke periode?
                </div>
                <div style="color:#94a3b8;
                            font-size:0.8rem;">
                    Totale belasting
                    ({gekozen_label.lower()}):
                    <strong style="color:#f8fafc;">
                        {totaal_tss_periode:.0f} TSS
                    </strong>
                    {delta_tss}
                    <span style="color:#64748b;">
                        {vergelijk_tekst}
                    </span>
                </div>
            </div>
            """
        ),
        unsafe_allow_html=True,
    )

    st.markdown(
        _html(
            """
            <div class="uitleg-balk">
                <div>
                    <strong style="color:#f43f5e;">
                        VERMOEIDHEID (ATL)
                    </strong>
                    &nbsp;—&nbsp;
                    Een 7-dagen voortschrijdend gemiddelde van de
                    dagelijkse trainingsbelasting (TSS).
                </div>
                <div style="color:#94a3b8; font-size:0.8rem;">
                    Na elke dag wordt de nieuwe vermoeidheid berekend
                    door de voorafgaande waarde bij te stellen met
                    <strong style="color:#f8fafc;">1/7</strong>
                    van het verschil tussen de dagelijkse TSS en die
                    waarde. Vermoeidheid neemt toe na zware trainingen
                    en neemt af tijdens rust.
                </div>
            </div>
            """
        ),
        unsafe_allow_html=True,
    )

    st.markdown(
        _html(
            """
            <div class="chart-header-container">
                <div>
                    <div class="chart-titel">
                        PRESTATIE &amp; BELASTINGSGRAFIEK
                    </div>
                    <div class="chart-subtitel">
                        Conditie, vermoeidheid en frisheid
                        door de tijd heen
                    </div>
                </div>
                <div class="legende-rij">
                    <div class="legende-pill">
                        <span class="lijn-fitness"></span>
                        Conditie (CTL)
                        <div class="tooltip-box">
                            <strong style="color:#60a5fa;">
                                Conditie (CTL — 42 dagen)
                            </strong><br>
                            Je opgebouwde basisconditie over
                            de laatste 6 weken.
                        </div>
                    </div>
                    <div class="legende-pill">
                        <span class="lijn-plan"></span>
                        Gepland CTL
                        <div class="tooltip-box">
                            <strong style="color:#22c55e;">
                                Verwachte conditie
                            </strong><br>
                            Prognose 5 dagen voor het plan
                            en 10 dagen na vandaag.
                        </div>
                    </div>
                    <div class="legende-pill">
                        <span class="vlak-boven-plan"></span>
                        <span style="color:#22c55e;">Boven plan</span>
                        <div class="tooltip-box">
                            <strong style="color:#22c55e;">
                                Boven plan
                            </strong><br>
                            Je werkelijke CTL ligt boven
                            de geplande conditie.
                        </div>
                    </div>
                    <div class="legende-pill">
                        <span class="vlak-onder-plan"></span>
                        <span style="color:#f97316;">Onder plan</span>
                        <div class="tooltip-box">
                            <strong style="color:#f97316;">
                                Onder plan
                            </strong><br>
                            Je werkelijke CTL ligt onder
                            de geplande conditie.
                        </div>
                    </div>
                    <div class="legende-pill">
                        <span class="lijn-strain"></span>
                        Vermoeidheid (ATL)
                        <div class="tooltip-box">
                            <strong style="color:#fb7185;">
                                Vermoeidheid (ATL — 7 dagen)
                            </strong><br>
                            Je acute trainingsbelasting van
                            de afgelopen week.
                        </div>
                    </div>
                    <div class="legende-pill">
                        <span class="lijn-freshness"></span>
                        Frisheid (TSB)
                        <div class="tooltip-box">
                            <strong style="color:#facc15;">
                                Frisheid / Vorm (TSB)
                            </strong><br>
                            Het verschil tussen Conditie
                            en Vermoeidheid: CTL − ATL.
                        </div>
                    </div>
                    <div class="legende-pill">
                        <span class="icoon-tss"></span>
                        Dagbelasting (TSS)
                        <div class="tooltip-box">
                            <strong style="color:#cbd5e1;">
                                Dagelijkse belasting (TSS)
                            </strong><br>
                            Totale trainingsstress per dag,
                            berekend ten opzichte van je FTP.
                        </div>
                    </div>
                </div>
            </div>
            """
        ),
        unsafe_allow_html=True,
    )

    df_plot = df_venster.copy()
    df_plot["Datum"] = pd.to_datetime(
        df_plot["Datum"]
    )

    geplande_ctl_df = bouw_geplande_ctl_dataframe(
        huidige_ctl=float(huidig["Fitness"]),
        vandaag=vandaag,
        historie_df=df_volledig,
    )

    balk_breedte = {
        7: 34,
        30: 14,
        90: 6,
    }[dagen_terug]

    tick_count = {
        7: 7,
        30: 8,
        90: 9,
    }[dagen_terug]

    basis = alt.Chart(df_plot).encode(
        x=alt.X(
            "Datum:T",
            title=None,
            axis=alt.Axis(
                format="%d %b",
                tickCount=tick_count,
                labelAngle=0,
                labelColor="#64748b",
                tickColor="#1e293b",
                gridColor="#162032",
                domainColor="#1e293b",
            ),
        )
    )

    nul_lijn = (
        alt.Chart(
            pd.DataFrame({"y": [0]})
        )
        .mark_rule(
            color="#ef4444",
            opacity=0.35,
            strokeWidth=1,
        )
        .encode(y="y:Q")
    )

    tss_balken = basis.mark_bar(
        color="#64748b",
        opacity=0.40,
        size=balk_breedte,
        cornerRadiusTopLeft=2,
        cornerRadiusTopRight=2,
    ).encode(
        y=alt.Y(
            "TSS:Q",
            title="Belasting (TSS / dag)",
            axis=alt.Axis(
                titleColor="#64748b",
                labelColor="#64748b",
                tickColor="#1e293b",
                gridColor="#162032",
                domainColor="#1e293b",
            ),
        ),
        tooltip=[
            alt.Tooltip(
                "Datum:T",
                title="Datum",
                format="%d %b %Y",
            ),
            alt.Tooltip(
                "TSS:Q",
                title="Dagbelasting (TSS)",
                format=".1f",
            ),
        ],
    )

    fitness_lijn = basis.mark_line(
        color="#3b82f6",
        strokeWidth=2.6,
    ).encode(
        y=alt.Y("Fitness:Q"),
        tooltip=[
            alt.Tooltip(
                "Datum:T",
                title="Datum",
                format="%d %b %Y",
            ),
            alt.Tooltip(
                "Fitness:Q",
                title="Conditie (CTL)",
                format=".1f",
            ),
        ],
    )

    strain_lijn = basis.mark_line(
        color="#f43f5e",
        strokeWidth=2.0,
    ).encode(
        y=alt.Y("Strain:Q"),
        tooltip=[
            alt.Tooltip(
                "Datum:T",
                title="Datum",
                format="%d %b %Y",
            ),
            alt.Tooltip(
                "Strain:Q",
                title="Vermoeidheid (ATL)",
                format=".1f",
            ),
        ],
    )

    freshness_lijn = basis.mark_line(
        color="#eab308",
        strokeWidth=2.0,
        strokeDash=[5, 4],
    ).encode(
        y=alt.Y("Freshness:Q"),
        tooltip=[
            alt.Tooltip(
                "Datum:T",
                title="Datum",
                format="%d %b %Y",
            ),
            alt.Tooltip(
                "Freshness:Q",
                title="Frisheid (TSB)",
                format=".1f",
            ),
        ],
    )

    hover = alt.selection_point(
        fields=["Datum"],
        nearest=True,
        on="pointerover",
        empty=False,
    )

    hover_lijn = (
        basis.mark_rule(
            color="#94a3b8",
            strokeWidth=1,
            strokeDash=[3, 3],
        )
        .encode(
            opacity=alt.condition(
                hover,
                alt.value(0.7),
                alt.value(0),
            ),
            tooltip=[
                alt.Tooltip(
                    "Datum:T",
                    title="Datum",
                    format="%d %b %Y",
                ),
                alt.Tooltip(
                    "TSS:Q",
                    title="Dagbelasting (TSS)",
                    format=".1f",
                ),
                alt.Tooltip(
                    "Fitness:Q",
                    title="Conditie (CTL)",
                    format=".1f",
                ),
                alt.Tooltip(
                    "Strain:Q",
                    title="Vermoeidheid (ATL)",
                    format=".1f",
                ),
                alt.Tooltip(
                    "Freshness:Q",
                    title="Frisheid (TSB)",
                    format=".1f",
                ),
            ],
        )
        .add_params(hover)
    )

    lagen = [
        nul_lijn,
        tss_balken,
    ]

    verschil_vlak_groen = None
    verschil_vlak_oranje = None
    geplande_lijn = None

    if not geplande_ctl_df.empty:
        verschil_df = (
            df_plot[["Datum", "Fitness"]]
            .merge(
                geplande_ctl_df[
                    ["Datum", "GeplandeCTL", "GeplandeTSS"]
                ],
                on="Datum",
                how="inner",
            )
            .sort_values("Datum")
        )

        if not verschil_df.empty:
            verschil_vlak_groen = (
                alt.Chart(verschil_df)
                .transform_filter(
                    alt.datum.Fitness >= alt.datum.GeplandeCTL
                )
                .mark_area(
                    opacity=0.25,
                    color="#22c55e",
                )
                .encode(
                    x=alt.X("Datum:T"),
                    y=alt.Y("Fitness:Q"),
                    y2=alt.Y2("GeplandeCTL:Q"),
                    tooltip=[
                        alt.Tooltip(
                            "Datum:T",
                            title="Datum",
                            format="%d %b %Y",
                        ),
                        alt.Tooltip(
                            "Fitness:Q",
                            title="Werkelijke CTL",
                            format=".1f",
                        ),
                        alt.Tooltip(
                            "GeplandeCTL:Q",
                            title="Prognose CTL",
                            format=".1f",
                        ),
                    ],
                )
            )

            verschil_vlak_oranje = (
                alt.Chart(verschil_df)
                .transform_filter(
                    alt.datum.Fitness < alt.datum.GeplandeCTL
                )
                .mark_area(
                    opacity=0.28,
                    color="#f97316",
                )
                .encode(
                    x=alt.X("Datum:T"),
                    y=alt.Y("Fitness:Q"),
                    y2=alt.Y2("GeplandeCTL:Q"),
                    tooltip=[
                        alt.Tooltip(
                            "Datum:T",
                            title="Datum",
                            format="%d %b %Y",
                        ),
                        alt.Tooltip(
                            "Fitness:Q",
                            title="Werkelijke CTL",
                            format=".1f",
                        ),
                        alt.Tooltip(
                            "GeplandeCTL:Q",
                            title="Prognose CTL",
                            format=".1f",
                        ),
                    ],
                )
            )

        prognose_basis = alt.Chart(
            geplande_ctl_df
        ).encode(
            x=alt.X(
                "Datum:T",
                title=None,
                axis=alt.Axis(
                    format="%d %b",
                    tickCount=tick_count,
                    labelAngle=0,
                    labelColor="#64748b",
                    tickColor="#1e293b",
                    gridColor="#162032",
                    domainColor="#1e293b",
                ),
            )
        )

        geplande_lijn = prognose_basis.mark_line(
            color="#22c55e",
            strokeWidth=2.6,
            strokeDash=[7, 5],
            interpolate="monotone",
        ).encode(
            y=alt.Y("GeplandeCTL:Q"),
            tooltip=[
                alt.Tooltip(
                    "Datum:T",
                    title="Datum",
                    format="%d %b %Y",
                ),
                alt.Tooltip(
                    "GeplandeCTL:Q",
                    title="Gepland CTL",
                    format=".1f",
                ),
                alt.Tooltip(
                    "GeplandeTSS:Q",
                    title="Geplande TSS",
                    format=".1f",
                ),
            ],
        )

    if verschil_vlak_groen is not None:
        lagen.append(verschil_vlak_groen)

    if verschil_vlak_oranje is not None:
        lagen.append(verschil_vlak_oranje)

    lagen.extend([
        fitness_lijn,
        strain_lijn,
        freshness_lijn,
    ])

    if geplande_lijn is not None:
        lagen.append(geplande_lijn)

    lagen.append(hover_lijn)

    grafiek = (
        alt.layer(*lagen)
        .resolve_scale(
            x="shared",
            y="shared",
        )
        .properties(height=330)
        .configure(background="#111827")
        .configure_view(
            stroke="#1e293b",
            strokeWidth=1,
        )
        .interactive(bind_y=False)
    )

    st.altair_chart(
        grafiek,
        width="stretch",
    )

    toon_trainingsanalyse(
        df_volledig,
        rittabel,
        ftp,
        start_d,
        dagen_terug,
        gewicht,
    )
    toon_weekoverzicht(
        df_volledig,
        rittabel,
    )
    toon_prestatie(
        rittabel,
        ftp,
        start_d,
        dagen_terug,
        ritten,
    )
    toon_training(
        rittabel,
        ritten,
        ftp,
        start_d,
        dagen_terug,
        gekozen_label,
    )