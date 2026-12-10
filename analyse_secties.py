"""Extra onderdelen van de analysepagina: advies, weekoverzicht, prestatie-ontwikkeling en trainingsstijl."""
import html
from datetime import date, timedelta

import altair as alt
import numpy as np
import pandas as pd
import streamlit as st

from daganalyse import POWER_ZONES
from analyse_tekst import lees_doel, schrijf_analyse
import ai_coach
from rit_samenvatting import ontbrekende_ritten

try:
    import intervals_icu
except ImportError:
    intervals_icu = None

CSS_SECTIES = """
<style>
[data-testid="stElementToolbar"] { display:none !important; }
.advies-kaart { background:#111827; border:1px solid #1e293b; border-left:4px solid var(--k); border-radius:10px; padding:0.9rem 1.1rem; margin:0.2rem 0 1rem 0; }
.advies-label { color:#94a3b8; font-size:0.7rem; font-weight:700; letter-spacing:0.12em; text-transform:uppercase; }
.advies-kop { color:var(--k); font-size:1.2rem; font-weight:800; margin:0.15rem 0 0.2rem 0; }
.advies-tekst { color:#cbd5e1; font-size:0.88rem; line-height:1.45; }
.advies-voet { color:#64748b; font-size:0.7rem; margin-top:0.5rem; }
.chip { display:inline-block; background:#161e2e; border:1px solid #28354d; border-radius:999px; padding:0.15rem 0.65rem; font-size:0.74rem; color:#cbd5e1; margin:0.5rem 0.4rem 0 0; }
.zone-rij { display:flex; align-items:center; gap:0.7rem; margin:0.32rem 0; font-size:0.8rem; color:#cbd5e1; }
.zone-naam { width:140px; flex:none; }
.zone-balk { flex:1; background:#0f1624; border-radius:4px; height:12px; overflow:hidden; }
.zone-vul { height:100%; border-radius:4px; }
.zone-pct { width:120px; flex:none; text-align:right; color:#94a3b8; }
.sectie-noot { color:#94a3b8; font-size:0.78rem; line-height:1.5; margin:0.4rem 0 0.8rem 0; }
#vg-tooltip-element, .vg-tooltip { background:#0b0f17 !important; border:1px solid #334155 !important; color:#f8fafc !important; box-shadow:0 8px 22px rgba(0,0,0,0.55) !important; }
#vg-tooltip-element td.key, .vg-tooltip td.key { color:#94a3b8 !important; }
#vg-tooltip-element td.value, .vg-tooltip td.value { color:#f8fafc !important; }
/* Belastingsgrafiek (tooltip met precies 5 rijen): beschrijving in dezelfde kleur als de legende */
#vg-tooltip-element tr:first-child:nth-last-child(5) + tr td.key, .vg-tooltip tr:first-child:nth-last-child(5) + tr td.key { color:#94a3b8 !important; }
#vg-tooltip-element tr:first-child:nth-last-child(5) + tr + tr td.key, .vg-tooltip tr:first-child:nth-last-child(5) + tr + tr td.key { color:#3b82f6 !important; }
#vg-tooltip-element tr:first-child:nth-last-child(5) + tr + tr + tr td.key, .vg-tooltip tr:first-child:nth-last-child(5) + tr + tr + tr td.key { color:#f43f5e !important; }
#vg-tooltip-element tr:first-child:nth-last-child(5) + tr + tr + tr + tr td.key, .vg-tooltip tr:first-child:nth-last-child(5) + tr + tr + tr + tr td.key { color:#eab308 !important; }
.ftp-legende { display:flex; flex-wrap:wrap; gap:1.1rem; color:#cbd5e1; font-size:0.78rem; margin:0.3rem 0 0.2rem 0; align-items:center; }
.ftp-legende span.p { display:inline-block; vertical-align:middle; margin-right:0.35rem; }
.analyse-regel { display:flex; gap:0.7rem; align-items:flex-start; padding:0.55rem 0.2rem; border-bottom:1px solid #1a2436; }
.analyse-regel:last-child { border-bottom:none; }
.analyse-stip { width:10px; height:10px; border-radius:50%; margin-top:0.38rem; flex:none; }
.analyse-titel { color:#f8fafc; font-weight:800; font-size:0.84rem; width:92px; flex:none; }
.analyse-tekst { color:#cbd5e1; font-size:0.85rem; line-height:1.5; }
</style>
"""

GROEN, ORANJE = "#22c55e", "#f97316"


def injecteer_css_secties():
    st.markdown(CSS_SECTIES, unsafe_allow_html=True)


def _kop(titel, vraag):
    st.markdown(
        f'<div class="uitleg-balk"><div><strong style="color:#60a5fa;">{html.escape(titel)}</strong>'
        f'&nbsp;—&nbsp; {html.escape(vraag)}</div></div>',
        unsafe_allow_html=True,
    )


def _u(uren):
    minuten = int(round(uren * 60))
    return f"{minuten // 60}u{minuten % 60:02d}"


def _kaart(label, waarde, sub="", kleur=None):
    stijl = f' style="color:{kleur};"' if kleur else ""
    return (f'<div class="kpi-kaart"><div class="kpi-label">{label}</div>'
            f'<div class="kpi-waarde"{stijl}>{waarde}</div><div class="kpi-sub">{sub}</div></div>')


def _verschil_w(nu, vorig):
    if pd.isna(nu) or pd.isna(vorig):
        return "geen vergelijking"
    d = nu - vorig
    if abs(d) < 0.5:
        return "= gelijk aan vorige periode"
    kleur, pijl = (GROEN, "▲") if d > 0 else (ORANJE, "▼")
    return f'<span style="color:{kleur}; font-weight:700;">{pijl} {d:+.0f} W</span> t.o.v. vorige periode'


def _stijl(chart, hoogte):
    return (
        chart.properties(height=hoogte)
        .configure(background="#111827",
                   axis=alt.AxisConfig(labelColor="#64748b", titleColor="#64748b", tickColor="#1e293b",
                                       gridColor="#162032", domainColor="#1e293b"),
                   legend=alt.LegendConfig(labelColor="#cbd5e1"),
                   view=alt.ViewConfig(stroke="#1e293b"))
    )


# ------------------------------------------------------------------ 1. Klaar voor vandaag?
def toon_advies(df_volledig, rittabel):
    huidig = df_volledig.iloc[-1]
    tsb, ctl = float(huidig["Freshness"]), float(huidig["Fitness"])
    ramp = ctl - float(df_volledig.iloc[-8]["Fitness"]) if len(df_volledig) >= 8 else 0.0
    tss_vandaag = float(huidig["TSS"])
    gisteren = float(df_volledig.iloc[-2]["TSS"]) if len(df_volledig) >= 2 else 0.0
    laatste3 = float(df_volledig["TSS"].tail(3).sum())
    dagen_sinds = None
    if not rittabel.empty:
        dagen_sinds = (pd.Timestamp(date.today()) - rittabel["datum"].max()).days

    if tsb > 10:
        kleur, titel = "#38bdf8", "Uitgerust: klaar voor een zware dag"
        tekst = "Je bent fris. Een lange rit of een stevige training met intervallen past goed."
    elif tsb >= -5:
        kleur, titel = "#22c55e", "Fris: klaar voor kwaliteit"
        tekst = "Een goed moment voor intervallen of een rit op drempelniveau."
    elif tsb >= -20:
        kleur, titel = "#eab308", "In de trainingszone: kies je zwaarte bewust"
        tekst = ("Je draagt wat vermoeidheid mee. Een gematigde training of duurrit past goed; "
                 "een zware training kan, maar plan er daarna herstel bij.")
    else:
        kleur, titel = "#ef4444", "Vermoeid: herstel eerst"
        tekst = "Je vermoeidheid is hoog. Kies rust of een zeer lichte rit en laat de belasting de komende dagen zakken."

    if tss_vandaag > 0:
        titel = "Vandaag al getraind"
        tekst = f"Je hebt vandaag al {tss_vandaag:.0f} TSS gereden. Zorg voor voeding en slaap; morgen ziet het er weer anders uit."
    elif gisteren >= 100 and tsb < 10:
        kleur = "#ef4444" if tsb < -20 else "#f97316"
        titel = "Gisteren was zwaar: kies een rustige dag"
        tekst = f"Gisteren {gisteren:.0f} TSS. Een herstelrit of rust helpt je benen om de volgende kwaliteitsdag goed aan te pakken."

    if ramp > 8:
        tekst += f" Let op: je conditie stijgt snel (+{ramp:.1f} per week). Meer dan ongeveer 8 per week geeft een grotere kans op overbelasting."
    elif ramp < -3:
        tekst += f" Je conditie daalt ({ramp:.1f} per week). Een extra training per week zou helpen."
    if dagen_sinds is not None and dagen_sinds >= 5:
        tekst += f" Je hebt {dagen_sinds} dagen niet gefietst: begin rustig."

    chips = [f"Laatste 3 dagen: {laatste3:.0f} TSS", f"Gisteren: {gisteren:.0f} TSS",
             f"Opbouw: {ramp:+.1f} conditie/week"]
    if dagen_sinds is not None:
        chips.insert(2, "Laatste rit: vandaag" if dagen_sinds == 0 else f"Laatste rit: {dagen_sinds} d geleden")
    chip_html = "".join(f'<span class="chip">{html.escape(c)}</span>' for c in chips)
    st.markdown(
        f'<div class="advies-kaart" style="--k:{kleur};"><div class="advies-label">Klaar voor vandaag?</div>'
        f'<div class="advies-kop">{html.escape(titel)}</div><div class="advies-tekst">{html.escape(tekst)}</div>'
        f'<div>{chip_html}</div>'
        f'<div class="advies-voet">Indicatie op basis van je belasting (TSS, conditie en vermoeidheid), geen medisch advies.</div></div>',
        unsafe_allow_html=True,
    )


# ------------------------------------------------------------------ 2. Per week
def toon_weekoverzicht(df_volledig, rittabel):
    _kop("PER WEEK", "Bouw je gelijkmatig op? Uren, kilometers en belasting per week, met je conditie als lijn")
    d = df_volledig[["Datum", "TSS", "Fitness"]].copy()
    d["Week"] = d["Datum"] - pd.to_timedelta(d["Datum"].dt.weekday, unit="D")
    w = d.groupby("Week").agg(TSS=("TSS", "sum"), CTL=("Fitness", "last")).reset_index()
    if not rittabel.empty:
        r = rittabel.copy()
        r["Week"] = r["datum"] - pd.to_timedelta(r["datum"].dt.weekday, unit="D")
        w = w.merge(r.groupby("Week").agg(Uren=("uren", "sum"), Km=("km", "sum")).reset_index(), on="Week", how="left")
    for k in ("Uren", "Km"):
        if k not in w.columns:
            w[k] = 0.0
    w[["Uren", "Km"]] = w[["Uren", "Km"]].fillna(0.0)
    w["dCTL"] = w["CTL"].diff()
    w = w.tail(13).copy()
    huidige_week = pd.Timestamp(date.today()) - pd.Timedelta(days=date.today().weekday())
    w["Label"] = w["Week"].dt.strftime("%d %b")
    w["Status"] = np.where(w["Week"] == huidige_week, "lopende week", "afgerond")
    w["Uren"], w["Km"], w["TSS"] = w["Uren"].round(1), w["Km"].round(0), w["TSS"].round(0)
    w["CTL"], w["dCTL"] = w["CTL"].round(1), w["dCTL"].round(1)

    volgorde = w["Label"].tolist()
    basis = alt.Chart(w).encode(x=alt.X("Label:O", sort=volgorde, title=None, axis=alt.Axis(labelAngle=0)))
    tips = [alt.Tooltip("Label:N", title="Week vanaf"), alt.Tooltip("Status:N", title=" "),
            alt.Tooltip("TSS:Q", title="Belasting (TSS)"), alt.Tooltip("Uren:Q", title="Uren"),
            alt.Tooltip("Km:Q", title="Kilometers"), alt.Tooltip("CTL:Q", title="Conditie (CTL)"),
            alt.Tooltip("dCTL:Q", title="Verandering conditie")]
    balken = basis.mark_bar(size=24, cornerRadiusTopLeft=3, cornerRadiusTopRight=3).encode(
        y=alt.Y("TSS:Q", title="Belasting per week (TSS)"),
        color=alt.condition("datum.dCTL > 8", alt.value("#f97316"), alt.value("#3b82f6")),
        tooltip=tips,
    )
    lijn = basis.mark_line(color="#eab308", strokeWidth=2.4, point=alt.OverlayMarkDef(color="#eab308", size=45)).encode(
        y=alt.Y("CTL:Q", title="Conditie (CTL)", axis=alt.Axis(orient="right", titleColor="#eab308")),
        tooltip=tips,
    )
    st.altair_chart(_stijl(alt.layer(balken, lijn).resolve_scale(y="independent"), 260), width="stretch")
    vol = w[w["Status"] == "afgerond"].tail(4)
    if not vol.empty:
        st.markdown(
            f'<div class="sectie-noot">Gemiddeld per afgeronde week (laatste {len(vol)}): <strong style="color:#f8fafc;">'
            f'{_u(vol["Uren"].mean())}</strong> · <strong style="color:#f8fafc;">{vol["Km"].mean():.0f} km</strong> · '
            f'<strong style="color:#f8fafc;">{vol["TSS"].mean():.0f} TSS</strong>. '
            f'Een <span style="color:#f97316; font-weight:700;">oranje balk</span> betekent dat je conditie die week '
            f'meer dan 8 punten steeg: een snelle opbouw. De gele lijn is je conditie.</div>',
            unsafe_allow_html=True,
        )


# ------------------------------------------------------------------ 3. Prestatie
def toon_prestatie(rt, ftp, start_d, dagen_terug, ritten=None):
    _kop("PRESTATIE", "Word je sterker? Je beste vermogens, je geschatte FTP en de records van deze periode")
    start = pd.Timestamp(start_d)
    vorige_start = start - pd.Timedelta(days=dagen_terug)
    nu = rt[rt["datum"] >= start]
    vorig = rt[(rt["datum"] >= vorige_start) & (rt["datum"] < start)]

    kolommen = st.columns(4)
    for kol, (label, sleutel) in zip(kolommen, [("Beste 5 s", "pk5"), ("Beste 1 min", "pk60"),
                                                ("Beste 5 min", "pk300"), ("Beste 20 min", "pk1200")]):
        w_nu = nu[sleutel].max() if not nu.empty else np.nan
        w_vorig = vorig[sleutel].max() if not vorig.empty else np.nan
        with kol:
            st.markdown(_kaart(label, f"{w_nu:.0f} W" if pd.notna(w_nu) else "-", _verschil_w(w_nu, w_vorig)),
                        unsafe_allow_html=True)

    toon_ftp_geschiedenis(rt, ftp, ritten or [])

    # records van de gekozen periode
    st.markdown('<div class="sectie-noot" style="margin-bottom:0.3rem;"><strong style="color:#f8fafc;">Records van deze periode</strong></div>',
                unsafe_allow_html=True)

    def beste(df, kol, groot=True, filter_=None):
        d = df if filter_ is None else df[filter_(df)]
        d = d[d[kol].notna()]
        return None if d.empty else d.loc[d[kol].idxmax() if groot else d[kol].idxmin()]

    def regel(label, rij, tekst):
        if rij is None:
            return _kaart(label, "-", "geen gegevens")
        naam = html.escape(str(rij["naam"]))[:30]
        return _kaart(label, tekst(rij), f'{rij["datum"]:%d/%m/%Y} · {naam}')

    kaarten = [
        regel("Langste rit", beste(nu, "uren"), lambda r: f'{_u(r["uren"])} · {r["km"]:.0f} km'),
        regel("Zwaarste rit", beste(nu, "tss"), lambda r: f'{r["tss"]:.0f} TSS'),
        regel("Hoogste normaal vermogen", beste(nu, "np"), lambda r: f'{r["np"]:.0f} W'),
        regel("Beste 5 minuten", beste(nu, "pk300"), lambda r: f'{r["pk300"]:.0f} W'),
        regel("Beste 20 minuten", beste(nu, "pk1200"), lambda r: f'{r["pk1200"]:.0f} W'),
        regel("Beste efficiëntie (EF)", beste(nu, "ef", filter_=lambda d: d["uren"] >= 0.75), lambda r: f'{r["ef"]:.2f}'),
    ]
    for rij in (kaarten[:3], kaarten[3:]):
        cols = st.columns(3)
        for c, k in zip(cols, rij):
            with c:
                st.markdown(k, unsafe_allow_html=True)


# ------------------------------------------------------------------ 4. Hoe je traint
def _zonetijden(rt_deel, ftp):
    tijden = np.zeros(len(POWER_ZONES))
    for h in rt_deel["hist"].dropna():
        for k, v in h.items():
            rel = (int(k) + 5) / ftp
            for i, (_, onder, boven, _) in enumerate(POWER_ZONES):
                if onder <= rel < boven:
                    tijden[i] += v
                    break
    return tijden


def _intensiteitsprofiel(pct_laag, pct_midden, pct_hoog):
    if pct_laag >= 75 and pct_hoog >= pct_midden and pct_hoog >= 8:
        return "Polair: veel rustig, een deel echt zwaar en weinig ertussen. Dat is een beproefde verdeling."
    if pct_midden > pct_hoog and pct_midden >= 25:
        return "Veel tempo/sweetspot (het grijze gebied): effectief, maar zwaar voor het herstel. Overweeg meer rustige duur en af en toe echt zware blokken."
    if pct_laag >= 70 and pct_hoog < 8:
        return "Duurgericht: vooral basisconditie. Wil je sterker worden, voeg dan een of twee zwaardere trainingen per week toe."
    return "Gemengd: een evenwichtige verdeling zonder duidelijk zwaartepunt."


def toon_training(rt, ritten, ftp, start_d, dagen_terug, periode_label):
    _kop("HOE JE TRAINT", "Hoe zwaar rijd je, hoe efficiënt is je lichaam en hoe rijd je rond?")
    start = pd.Timestamp(start_d)
    nu = rt[rt["datum"] >= start]
    vorig = rt[(rt["datum"] >= start - pd.Timedelta(days=dagen_terug)) & (rt["datum"] < start)]

    # --- zones
    tijden = _zonetijden(nu, ftp)
    totaal = tijden.sum()
    st.markdown(f'<div class="sectie-noot" style="margin-bottom:0.2rem;"><strong style="color:#f8fafc;">Tijd in vermogenszones</strong> ({html.escape(periode_label.lower())}, op basis van je FTP van {ftp} W)</div>',
                unsafe_allow_html=True)
    if totaal > 0:
        rijen = ""
        for (naam, _, _, kleur), t in zip(POWER_ZONES, tijden):
            pct = 100 * t / totaal
            rijen += (f'<div class="zone-rij"><div class="zone-naam">{html.escape(naam)}</div>'
                      f'<div class="zone-balk"><div class="zone-vul" style="width:{pct:.1f}%; background:{kleur};"></div></div>'
                      f'<div class="zone-pct">{pct:.0f}% · {_u(t / 3600)}</div></div>')
        st.markdown(rijen, unsafe_allow_html=True)
        laag, midden = 100 * tijden[:2].sum() / totaal, 100 * tijden[2] / totaal
        hoog = 100 * tijden[3:].sum() / totaal
        st.markdown(f'<div class="sectie-noot"><strong style="color:#f8fafc;">Verdeling: {laag:.0f}% rustig · {midden:.0f}% tempo · {hoog:.0f}% zwaar.</strong> '
                    f'{_intensiteitsprofiel(laag, midden, hoog)}</div>', unsafe_allow_html=True)
    else:
        st.info("Geen vermogensdata in deze periode.")

    # --- efficiëntie en drift
    c1, c2 = st.columns([2.2, 1])
    ef_ritten = rt[(rt["ef"].notna()) & (rt["uren"] >= 0.75)].sort_values("datum").copy()
    with c1:
        st.markdown('<div class="sectie-noot" style="margin-bottom:0.2rem;"><strong style="color:#f8fafc;">Efficiëntie (EF) per rit</strong> '
                    '(watt per hartslag bij gelijkmatig tempo; een stijgende lijn betekent een groeiende duurconditie)</div>', unsafe_allow_html=True)
        if len(ef_ritten) >= 3:
            ef_ritten["Trend"] = ef_ritten["ef"].rolling(5, min_periods=3).mean()
            ef_ritten["Rit"] = ef_ritten["naam"].astype(str).str[:30]
            basis = alt.Chart(ef_ritten).encode(x=alt.X("datum:T", title=None, axis=alt.Axis(format="%d %b", labelAngle=0)))
            punten = basis.mark_circle(color="#64748b", size=55, opacity=0.8).encode(
                y=alt.Y("ef:Q", title="EF (W/bpm)", scale=alt.Scale(zero=False)),
                tooltip=[alt.Tooltip("datum:T", title="Datum", format="%d/%m/%Y"), alt.Tooltip("Rit:N", title="Rit"),
                         alt.Tooltip("ef:Q", title="EF", format=".2f")])
            trend = basis.mark_line(color="#22c55e", strokeWidth=2.6).encode(y="Trend:Q")
            st.altair_chart(_stijl(alt.layer(punten, trend), 230), width="stretch")
        else:
            st.info("Te weinig ritten met vermogen en hartslag (minstens 45 minuten) voor een trend.")
    with c2:
        ef_nu = nu[(nu["ef"].notna()) & (nu["uren"] >= 0.75)]["ef"].mean() if not nu.empty else np.nan
        ef_vorig = vorig[(vorig["ef"].notna()) & (vorig["uren"] >= 0.75)]["ef"].mean() if not vorig.empty else np.nan
        if pd.notna(ef_nu) and pd.notna(ef_vorig) and ef_vorig > 0:
            dp = 100 * (ef_nu - ef_vorig) / ef_vorig
            sub = f'<span style="color:{GROEN if dp >= 0 else ORANJE}; font-weight:700;">{"▲" if dp >= 0 else "▼"} {dp:+.1f}%</span> t.o.v. vorige periode'
        else:
            sub = "geen vergelijking"
        st.markdown(_kaart("Gem. efficiëntie (EF)", f"{ef_nu:.2f}" if pd.notna(ef_nu) else "-", sub), unsafe_allow_html=True)
        st.markdown("<div style='height:0.6rem;'></div>", unsafe_allow_html=True)
        steady = nu[(nu["drift"].notna()) & (nu["uren"] >= 1.0) & (nu["vi"] <= 1.15)]
        if not steady.empty:
            d_gem = steady["drift"].mean()
            kleur = GROEN if d_gem < 5 else ("#eab308" if d_gem < 8 else ORANJE)
            st.markdown(_kaart("Aerobe drift", f"{d_gem:.1f}%", f"{len(steady)} gelijkmatige duurritten · onder 5% = sterke duurbasis", kleur),
                        unsafe_allow_html=True)
        else:
            st.markdown(_kaart("Aerobe drift", "-", "geen gelijkmatige duurrit van 1 uur of meer"), unsafe_allow_html=True)

    # --- cadans en L/R-balans
    k1, k2 = st.columns(2)
    with k1:
        st.markdown('<div class="sectie-noot" style="margin-bottom:0.2rem;"><strong style="color:#f8fafc;">Gemiddelde cadans per week</strong> '
                    '(een dalende cadans kan op vermoeidheid wijzen)</div>', unsafe_allow_html=True)
        cad = rt[rt["cad"].notna()].copy()
        if len(cad) >= 3:
            cad["Week"] = cad["datum"] - pd.to_timedelta(cad["datum"].dt.weekday, unit="D")
            wk = cad.groupby("Week")["cad"].mean().reset_index().tail(20)
            wk["cad"] = wk["cad"].round(1)
            lijn = alt.Chart(wk).mark_line(color="#a855f7", strokeWidth=2.4, point=alt.OverlayMarkDef(color="#a855f7", size=45)).encode(
                x=alt.X("Week:T", title=None, axis=alt.Axis(format="%d %b", labelAngle=0)),
                y=alt.Y("cad:Q", title="rpm", scale=alt.Scale(zero=False)),
                tooltip=[alt.Tooltip("Week:T", title="Week vanaf", format="%d/%m/%Y"), alt.Tooltip("cad:Q", title="Gem. cadans (rpm)")])
            st.altair_chart(_stijl(lijn, 210), width="stretch")
        else:
            st.info("Te weinig cadansdata.")
    with k2:
        st.markdown('<div class="sectie-noot" style="margin-bottom:0.2rem;"><strong style="color:#f8fafc;">Links/rechts-balans per rit</strong> '
                    '(% rechts; de groene band is 48 tot 52%)</div>', unsafe_allow_html=True)
        _toon_lr(ritten, start)


def _toon_lr(ritten, start):
    if intervals_icu is None:
        st.info("De module intervals_icu.py ontbreekt, dus de balans kan niet worden opgehaald.")
        return
    lr = intervals_icu._lees_cache()
    datums = {str(r.get("id")): pd.to_datetime((r.get("departed_at") or "")[:10], errors="coerce") for r in ritten}
    rijen = [{"datum": datums[k], "rechts": v["rechts"], "links": v["links"]}
             for k, v in lr.items() if isinstance(v, dict) and "rechts" in v and pd.notna(datums.get(k))]
    if len(rijen) >= 2:
        df = pd.DataFrame(rijen).sort_values("datum").tail(40)
        band = alt.Chart(pd.DataFrame({"a": [48], "b": [52]})).mark_rect(color="#22c55e", opacity=0.12).encode(y="a:Q", y2="b:Q")
        lijn = alt.Chart(df).mark_line(color="#f43f5e", strokeWidth=2.2, point=alt.OverlayMarkDef(color="#f43f5e", size=50)).encode(
            x=alt.X("datum:T", title=None, axis=alt.Axis(format="%d %b", labelAngle=0)),
            y=alt.Y("rechts:Q", title="% rechts", scale=alt.Scale(domain=[44, 56])),
            tooltip=[alt.Tooltip("datum:T", title="Datum", format="%d/%m/%Y"),
                     alt.Tooltip("links:Q", title="Links %"), alt.Tooltip("rechts:Q", title="Rechts %")])
        st.altair_chart(_stijl(alt.layer(band, lijn), 210), width="stretch")
    else:
        st.info("Nog te weinig ritten met een gemeten balans.")

    in_venster = [r for r in ritten if pd.notna(datums.get(str(r.get("id")))) and datums[str(r.get("id"))] >= start]
    ontbreekt = [r for r in in_venster if str(r.get("id")) not in lr]
    if ontbreekt:
        if not intervals_icu._sleutel():
            st.caption("Stel de omgevingsvariabele INTERVALS_ICU_API_KEY in om de balans van deze ritten op te halen.")
        elif st.button(f"L/R-balans ophalen voor {min(len(ontbreekt), 25)} ritten uit deze periode", key="lr_ophalen"):
            balk = st.progress(0.0, text="Balans ophalen uit Intervals.icu...")
            batch = ontbreekt[:25]
            for i, r in enumerate(batch):
                intervals_icu.haal_lr_balans(r)
                balk.progress((i + 1) / len(batch), text=f"Balans ophalen uit Intervals.icu ({i + 1}/{len(batch)})...")
            st.rerun()


# ------------------------------------------------------------------ FTP-geschiedenis & maandpiek NP
def toon_ftp_geschiedenis(rt, ftp, ritten):
    st.markdown('<div class="sectie-noot" style="margin:0.9rem 0 0.1rem 0;"><strong style="color:#f8fafc; letter-spacing:0.06em;">FTP-GESCHIEDENIS &amp; MAANDPIEK NP</strong><br>'
                'Je FTP en je zwaarste rit per maand</div>', unsafe_allow_html=True)
    eind = pd.Timestamp(date.today()).to_period("M")
    maanden = [eind - i for i in range(11, -1, -1)]
    rijen = []
    for m in maanden:
        d = rt[(rt["datum"].dt.to_period("M") == m) & (rt["uren"] >= 0.33)]
        piek = d["np"].max() if not d.empty else np.nan
        k20 = d["pk1200"].max() if not d.empty else np.nan
        k60 = d["pk3600"].max() if (not d.empty and "pk3600" in d) else np.nan
        bewezen = np.nanmax([0.95 * k20 if pd.notna(k20) else np.nan, k60 if pd.notna(k60) else np.nan]) if (pd.notna(k20) or pd.notna(k60)) else np.nan
        rijen.append({"Maand": m.strftime("%b %y"), "Piek NP": round(piek) if pd.notna(piek) else np.nan,
                      "Bewezen": round(bewezen) if pd.notna(bewezen) and bewezen >= 0.95 * ftp else np.nan,
                      "FTP": ftp, "Heeft": pd.notna(piek)})
    df = pd.DataFrame(rijen)
    if not df["Heeft"].any():
        st.info("Nog geen ritgegevens voor deze grafiek.")
        return
    volgorde = df["Maand"].tolist()
    st.markdown('<div class="ftp-legende"><span><span class="p" style="color:#22c55e;">▲</span>FTP die je ritten bewezen</span>'
                '<span><span class="p" style="width:11px;height:11px;border-radius:50%;background:#f59e0b;"></span>FTP in gebruik</span>'
                '<span><span class="p" style="width:11px;height:11px;border-radius:50%;background:#6d28d9;"></span>Maandpiek NP</span></div>', unsafe_allow_html=True)
    basis = alt.Chart(df).encode(x=alt.X("Maand:O", sort=volgorde, title=None, axis=alt.Axis(labelAngle=0)))
    balken = basis.mark_bar(size=30, color="#6d28d9", opacity=0.9, cornerRadiusTopLeft=3, cornerRadiusTopRight=3).encode(
        y=alt.Y("Piek NP:Q", title="W", scale=alt.Scale(domain=[0, max(300.0, float(np.nanmax(df["Piek NP"])) * 1.12, ftp * 1.12)])),
        tooltip=[alt.Tooltip("Maand:N", title="Maand"), alt.Tooltip("Piek NP:Q", title="Maandpiek NP (W)"),
                 alt.Tooltip("Bewezen:Q", title="Bewezen FTP (W)"), alt.Tooltip("FTP:Q", title="FTP in gebruik (W)")])
    lijn = basis.mark_line(color="#f59e0b", strokeWidth=2.6).encode(y="FTP:Q")
    driehoek = basis.mark_point(shape="triangle-up", filled=True, color="#22c55e", size=130, opacity=1).encode(
        y="Bewezen:Q", tooltip=[alt.Tooltip("Maand:N", title="Maand"), alt.Tooltip("Bewezen:Q", title="Bewezen FTP (W)"),
                                alt.Tooltip("FTP:Q", title="FTP in gebruik (W)")])
    st.altair_chart(_stijl(alt.layer(balken, lijn, driehoek), 260), width="stretch")
    st.markdown('<div class="sectie-noot">Balken: de rit met het hoogste normaal vermogen (NP) per maand. Gele lijn: je ingestelde FTP '
                '(de huidige waarde, een eerdere FTP wordt niet bewaard). Groene driehoeken: maanden waarin een rit je FTP bijna (binnen 5%) of volledig '
                'bevestigde: het beste van je 20 minuten x 0,95 of je beste 60 minuten.</div>', unsafe_allow_html=True)
    ontbreekt = len(ontbrekende_ritten(ritten, 365)) if ritten else 0
    if ontbreekt and not st.session_state.get("historie_laden"):
        if st.button(f"Historie aanvullen: {ontbreekt} oudere ritten doorrekenen (eenmalig)", key="historie_knop"):
            st.session_state["historie_laden"] = True
            st.rerun()


# ------------------------------------------------------------------ Trainingsanalyse in woorden
def toon_trainingsanalyse(df_volledig, rt, ftp, start_d, dagen_terug, gewicht=None):
    _kop("TRAININGSANALYSE", "In woorden: is je training te zwaar, te licht of in balans, en past dat bij je doel?")
    nu = rt[rt["datum"] >= pd.Timestamp(start_d)]
    tijden = _zonetijden(nu, ftp)
    zone_pct = None
    if tijden.sum() > 0:
        t = 100 * tijden / tijden.sum()
        zone_pct = (float(t[:2].sum()), float(t[2]), float(t[3:].sum()))
    doel = lees_doel()
    regels = schrijf_analyse(df_volledig, rt, ftp, zone_pct, nu, doel)
    kleuren = {"goed": "#22c55e", "info": "#60a5fa", "let_op": "#f59e0b", "slecht": "#ef4444"}
    if doel:
        d = pd.to_datetime(doel["datum"])
        kop = (f'Rekening houdend met je doel: <strong style="color:#f8fafc;">{html.escape(doel["type"])}</strong> '
               f'({doel["afstand_km"]:.0f} km, {doel["hoogtemeters"]:.0f} hm) op {d:%d/%m/%Y}.')
    else:
        kop = 'Je hebt nog geen doel ingesteld. Maak in de Coach-pagina een trainingskalender, dan houdt deze analyse er rekening mee.'
    html_regels = "".join(
        f'<div class="analyse-regel"><div class="analyse-stip" style="background:{kleuren[status]};"></div>'
        f'<div class="analyse-titel">{html.escape(titel)}</div><div class="analyse-tekst">{html.escape(tekst)}</div></div>'
        for status, titel, tekst in regels)
    st.markdown(f'<div class="kpi-kaart" style="margin-bottom:0.8rem;"><div class="sectie-noot" style="margin:0 0 0.4rem 0;">{kop}</div>{html_regels}'
                f'<div class="advies-voet">Automatisch geschreven op basis van je cijfers (geen AI). '
                f'Groen = goed, blauw = ter info, oranje = let op, rood = actie nodig.</div></div>', unsafe_allow_html=True)
    feiten = ai_coach.bouw_feiten(df_volledig, rt, ftp, gewicht, start_d, dagen_terug, doel, zone_pct, nu, regels)
    toon_ai_coach(feiten, dagen_terug)


# ------------------------------------------------------------------ AI-coach: Gemini en Groq naast elkaar
def toon_ai_coach(feiten, dagen_terug):
    _kop("AI-COACH", "Vraag Gemini en Groq wat zij van je training vinden en vergelijk hun antwoorden")
    if "ai_resultaten" not in st.session_state:
        st.session_state["ai_resultaten"] = {}
    resultaten = st.session_state["ai_resultaten"]

    vraag = st.text_input("Eigen vraag (optioneel)", key="ai_vraag",
                          placeholder="Bijvoorbeeld: moet ik deze week rustiger aan doen met het oog op mijn doel?")
    kolommen = st.columns(2)
    for kolom, provider in zip(kolommen, ("gemini", "groq")):
        naam = ai_coach.NAMEN[provider]
        with kolom:
            if st.button(f"Vraag {naam}", key=f"ai_knop_{provider}", type="primary", width="stretch"):
                with st.spinner(f"{naam} analyseert je training..."):
                    tekst, fout = ai_coach.stel_vraag(provider, feiten, vraag)
                resultaten[provider] = {"tekst": tekst, "fout": fout, "model": ai_coach.modelnaam(provider),
                                        "periode": dagen_terug, "vraag": vraag.strip()}
            if ai_coach.heeft_sleutel(provider):
                st.caption(f"Sleutel gevonden · model {ai_coach.modelnaam(provider)}")
            else:
                st.caption(f"Geen sleutel: zet de omgevingsvariabele {ai_coach.sleutel_naam(provider)}")

    if resultaten:
        for kolom, provider in zip(st.columns(2), ("gemini", "groq")):
            with kolom:
                res = resultaten.get(provider)
                if not res:
                    continue
                with st.container(border=True):
                    st.markdown(f"**{ai_coach.NAMEN[provider]}** · {res['model']} · laatste {res['periode']} dagen")
                    if res["fout"]:
                        st.warning(res["fout"])
                    else:
                        st.markdown(res["tekst"])
    with st.expander("Wat wordt er verstuurd?"):
        st.caption("Alleen deze samenvatting met cijfers gaat naar de dienst waarop je klikt: geen ritnamen, routes of persoonlijke gegevens.")
        st.code(feiten, language=None)
    st.markdown('<div class="sectie-noot">AI-antwoorden zijn een second opinion en kunnen fouten bevatten. '
                'Gaan Gemini en Groq dezelfde kant op, dan is dat een sterker signaal dan wanneer ze verschillen. '
                'Gebruik het niet als medisch advies.</div>', unsafe_allow_html=True)
