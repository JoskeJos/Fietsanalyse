import streamlit as st
import numpy as np
import html
import json
import os
import requests
from pathlib import Path
from datetime import date
from daganalyse import (toon_rit_analyse,
    normalised_power,
    beste_gemiddelde_vermogen,
    zone_kleur_voor_watt,
    format_duur,)


def _wis_rit_uit_lokale_cache(rit_id):
    cache_bestand = Path(__file__).parent / "ritten_cache.json"
    if not cache_bestand.exists():
        return None

    try:
        inhoud = json.loads(cache_bestand.read_text(encoding="utf-8"))
        if isinstance(inhoud, list):
            nieuwe_inhoud = [rit for rit in inhoud if rit.get("id") != rit_id]
        elif isinstance(inhoud, dict) and isinstance(inhoud.get("trips"), list):
            nieuwe_inhoud = {
                **inhoud,
                "trips": [rit for rit in inhoud["trips"] if rit.get("id") != rit_id],
            }
        else:
            return "De lokale ritcache heeft een onbekend formaat."
        cache_bestand.write_text(
            json.dumps(nieuwe_inhoud, ensure_ascii=False),
            encoding="utf-8",
        )
    except (OSError, ValueError, TypeError) as exc:
        return f"De rit is verwijderd, maar de lokale cache kon niet worden bijgewerkt: {exc}"

    return None


def wis_rwgps_rit(rit_id):
    api_key = os.environ.get("RWGPS_API_KEY", "")
    auth_token = os.environ.get("RWGPS_AUTH_TOKEN", "")
    try:
        response = requests.delete(
            f"https://ridewithgps.com/api/v1/trips/{rit_id}.json",
            headers={
                "x-rwgps-api-key": api_key,
                "x-rwgps-auth-token": auth_token,
                "Accept": "application/json",
            },
            timeout=30,
        )
    except requests.RequestException as exc:
        return f"De rit kon niet worden verwijderd: {exc}"

    if response.status_code != 404 and not 200 <= response.status_code < 300:
        return f"De rit kon niet worden verwijderd (HTTP {response.status_code})."

    gecachte_ritten = st.session_state.get("gecachete_ritten_lijst")
    if isinstance(gecachete_ritten, list):
        st.session_state["gecachete_ritten_lijst"] = [
            rit for rit in gecachte_ritten if rit.get("id") != rit_id
        ]

    return _wis_rit_uit_lokale_cache(rit_id)


def hoogte_meters_uit_metadata(rit):
    for sleutel in ("elevation_gain_meters", "elevation_gain", "gain"):
        waarde = rit.get(sleutel)
        if isinstance(waarde, (int, float)) and waarde > 0:
            return waarde
    return None


def format_duur_kort(seconden):
    if not seconden:
        return "0m"
    uren = int(seconden // 3600)
    minuten = int((seconden % 3600) // 60)
    if uren > 0:
        return f"{uren}u{minuten:02d}m"
    return f"{minuten}m"


def bereken_periode_totalen(ritten_lijst):
    tot_km = sum((r.get("distance") or 0) / 1000 for r in ritten_lijst)
    tot_sec = sum(r.get("duration") or 0 for r in ritten_lijst)
    tot_hm = sum(hoogte_meters_uit_metadata(r) or 0 for r in ritten_lijst)
    tot_kj = 0
    for r in ritten_lijst:
        avg_w = r.get("avg_watts") or r.get("average_watts")
        dur = r.get("duration") or 0
        if avg_w and dur:
            tot_kj += (avg_w * dur) / 1000
    return {
        "aantal": len(ritten_lijst),
        "km": tot_km,
        "duur": format_duur(tot_sec),
        "hm": tot_hm,
        "kj": tot_kj,
    }


def bouw_mini_power_svg(power_reeks, ftp, aantal_balken=34):
    geldig = power_reeks.dropna().values
    if len(geldig) < 5:
        return ""
    delen = np.array_split(geldig, min(aantal_balken, len(geldig)))
    gemiddelden = [float(np.mean(d)) for d in delen if len(d) > 0]
    if not gemiddelden:
        return ""

    max_w = max(max(gemiddelden), ftp * 1.15 if ftp > 0 else 250, 1)
    breedte, hoogte = 170, 26
    stap = breedte / len(gemiddelden)
    balk_b = max(stap - 0.8, 1.5)

    rechthoeken = []
    for idx, w in enumerate(gemiddelden):
        h = max(2.0, min(hoogte, (w / max_w) * hoogte))
        x = idx * stap
        y = hoogte - h
        kleur = zone_kleur_voor_watt(w, ftp)
        rechthoeken.append(
            f'<rect x="{x:.1f}" y="{y:.1f}" width="{balk_b:.1f}" height="{h:.1f}" rx="0.8" fill="{kleur}" />'
        )
    return f'<svg width="100%" height="{hoogte}" viewBox="0 0 {breedte} {hoogte}" preserveAspectRatio="none">{"".join(rechthoeken)}</svg>'


def haal_rit_kaart_info(rit, inst, laad_rit_data_fn):
    if "rit_kaart_cache" not in st.session_state:
        st.session_state["rit_kaart_cache"] = {}

    rit_id = rit.get("id")
    ftp = inst.get("ftp", 250)
    cache_sleutel = f"{rit_id}_{ftp}"

    if cache_sleutel in st.session_state["rit_kaart_cache"]:
        return st.session_state["rit_kaart_cache"][cache_sleutel]

    df = laad_rit_data_fn(rit_id)
    avg_hr, avg_w, tss, nieuwe_ftp, svg_bars = None, None, None, None, ""

    if not df.empty:
        if "heart_rate" in df.columns and df["heart_rate"].notna().any():
            hr_pos = df["heart_rate"][df["heart_rate"] > 30]
            if not hr_pos.empty:
                avg_hr = round(float(hr_pos.mean()))

        if "power" in df.columns and df["power"].notna().any():
            p_pos = df["power"][df["power"] > 0]
            if not p_pos.empty:
                avg_w = round(float(p_pos.mean()))
            np_w = normalised_power(df["power"])
            if np_w and ftp > 0:
                if_val = np_w / ftp
                tss = round((len(df) / 3600) * (if_val ** 2) * 100)
            b20 = beste_gemiddelde_vermogen(df, 1200)
            if b20 and (b20 * 0.95) > ftp:
                nieuwe_ftp = round(b20 * 0.95)
            svg_bars = bouw_mini_power_svg(df["power"], ftp)
    else:
        raw_hr = rit.get("avg_hr") or rit.get("average_heartrate")
        raw_w = rit.get("avg_watts") or rit.get("average_watts")
        if raw_hr:
            avg_hr = round(float(raw_hr))
        if raw_w:
            avg_w = round(float(raw_w))

    info = {
        "avg_hr": avg_hr,
        "avg_w": avg_w,
        "tss": tss,
        "nieuwe_ftp": nieuwe_ftp,
        "svg_bars": svg_bars,
    }
    st.session_state["rit_kaart_cache"][cache_sleutel] = info
    return info


def injecteer_agenda_kaart_css():
    st.markdown(
        """
        <style>
        .iv-kaart {
            background: #f8fafc;
            border: 1.5px solid #cbd5e1;
            border-radius: 7px;
            overflow: hidden;
            box-shadow: 0 2px 5px rgba(0, 0, 0, 0.30);
            font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", Roboto, sans-serif;
            margin-bottom: 0px;
            transition: transform 0.22s cubic-bezier(0.22, 1, 0.36, 1),
                        border-color 0.22s ease,
                        box-shadow 0.22s ease;
        }
        .iv-balk {
            background: #3b82f6;
            color: #ffffff;
            padding: 4px 7px;
            font-size: 0.76rem;
            font-weight: 700;
            display: flex;
            align-items: center;
            justify-content: space-between;
            letter-spacing: -0.01em;
            transition: background 0.22s ease;
        }
        .iv-balk-links {
            display: flex;
            align-items: center;
            gap: 4px;
        }
        .iv-body {
            padding: 5px 7px 6px 7px;
            background: #ffffff;
            color: #0f172a;
            transition: background 0.22s ease;
        }
        .iv-stats-rij {
            display: flex;
            align-items: baseline;
            justify-content: space-between;
            gap: 4px;
            margin-bottom: 2px;
        }
        .iv-hr-watt {
            color: #dc2626;
            font-weight: 700;
            font-size: 0.77rem;
            white-space: nowrap;
        }
        .iv-load {
            color: #475569;
            font-weight: 600;
            font-size: 0.73rem;
            white-space: nowrap;
        }
        .iv-grafiek {
            margin: 3px 0 4px 0;
            line-height: 0;
            min-height: 8px;
        }
        .iv-ftp-badge {
            color: #dc2626;
            font-weight: 700;
            font-size: 0.72rem;
            margin-bottom: 1px;
            display: flex;
            align-items: center;
            gap: 3px;
        }
        .iv-titel {
            color: #1e293b;
            font-size: 0.75rem;
            font-weight: 600;
            line-height: 1.25;
            word-break: break-word;
            transition: color 0.22s ease;
        }
        div[data-testid="stVerticalBlock"]:has(> div > div > .iv-kaart-wrapper),
        div[data-testid="stVerticalBlock"]:has(> .stElementContainer .iv-kaart-wrapper) {
            position: relative !important;
        }
        div[data-testid="stVerticalBlock"]:has(> .stElementContainer .iv-kaart-wrapper):hover .iv-kaart {
            border-color: #ef4444 !important;
            transform: translateY(-4px) scale(1.025) !important;
            box-shadow: 0 10px 22px rgba(239, 68, 68, 0.35), 0 0 0 1px rgba(239, 68, 68, 0.4) !important;
        }
        div[data-testid="stVerticalBlock"]:has(> .stElementContainer .iv-kaart-wrapper):hover .iv-balk {
            background: linear-gradient(90deg, #2563eb 0%, #ef4444 100%) !important;
        }
        div[data-testid="stVerticalBlock"]:has(> .stElementContainer .iv-kaart-wrapper):hover .iv-body {
            background: #fffafa !important;
        }
        div[data-testid="stVerticalBlock"]:has(> .stElementContainer .iv-kaart-wrapper):hover .iv-titel {
            color: #b91c1c !important;
        }
        div[data-testid="stVerticalBlock"]:has(> .stElementContainer .iv-kaart-wrapper) > .stElementContainer:has(button) {
            position: absolute !important;
            inset: 0 !important;
            z-index: 20 !important;
            margin: 0 !important;
            padding: 0 !important;
        }
        div[data-testid="stVerticalBlock"]:has(> .stElementContainer .iv-kaart-wrapper) > .stElementContainer:has(button) div[data-testid="stButton"],
        div[data-testid="stVerticalBlock"]:has(> .stElementContainer .iv-kaart-wrapper) > .stElementContainer:has(button) button {
            width: 100% !important;
            height: 100% !important;
            min-height: 100% !important;
            opacity: 0 !important;
            cursor: pointer !important;
            border: none !important;
            background: transparent !important;
            padding: 0 !important;
            margin: 0 !important;
        }
        </style>
        """,
        unsafe_allow_html=True,
    )


def render_rit_kaart_html(rit, kaart_info):
    duur_str = html.escape(format_duur_kort(rit.get("duration")))
    afstand_km = (rit.get("distance") or 0) / 1000
    afstand_str = f"{afstand_km:.1f}km".replace(".", ",")

    hr_watt_delen = []
    if kaart_info.get("avg_hr"):
        hr_watt_delen.append(f"{kaart_info['avg_hr']}bpm")
    if kaart_info.get("avg_w"):
        hr_watt_delen.append(f"{kaart_info['avg_w']}w")
    hr_watt_tekst = html.escape(" ".join(hr_watt_delen)) if hr_watt_delen else "Rit"

    tss_val = kaart_info.get("tss")
    load_tekst = f"Load {tss_val}" if tss_val else ""

    nieuwe_ftp = kaart_info.get("nieuwe_ftp")
    ftp_html = f'<div class="iv-ftp-badge">&#10026; FTP {nieuwe_ftp}w</div>' if nieuwe_ftp else ""

    svg_bars = kaart_info.get("svg_bars") or ""
    grafiek_html = f'<div class="iv-grafiek">{svg_bars}</div>' if svg_bars else ""
    naam = html.escape(rit.get("name") or "Ride with GPS Rit")

    return (
        f'<div class="iv-kaart-wrapper">'
        f'<div class="iv-kaart">'
        f'<div class="iv-balk">'
        f'<div class="iv-balk-links"><span>&#128692;</span><span>{duur_str}</span></div>'
        f'<span>{afstand_str}</span>'
        f'</div>'
        f'<div class="iv-body">'
        f'<div class="iv-stats-rij">'
        f'<span class="iv-hr-watt">{hr_watt_tekst}</span>'
        f'<span class="iv-load">{load_tekst}</span>'
        f'</div>'
        f'{grafiek_html}'
        f'{ftp_html}'
        f'<div class="iv-titel">{naam}</div>'
        f'</div>'
        f'</div>'
        f'</div>'
    )


def toon_agenda_met_totalen(ritten, inst, laad_rit_data_fn):
    injecteer_agenda_kaart_css()

    if "maand_offset" not in st.session_state:
        st.session_state["maand_offset"] = 0
    if "periode_modus" not in st.session_state:
        st.session_state["periode_modus"] = "maand"

    vandaag = date.today()
    jaar = vandaag.year + (vandaag.month - 1 + st.session_state["maand_offset"]) // 12
    maand = (vandaag.month - 1 + st.session_state["maand_offset"]) % 12 + 1
    eerste_dag = date(jaar, maand, 1)
    volgende_maand = date(jaar + 1, 1, 1) if maand == 12 else date(jaar, maand + 1, 1)
    aantal_dagen = (volgende_maand - eerste_dag).days

    ma_namen = [
        "Januari", "Februari", "Maart", "April", "Mei", "Juni",
        "Juli", "Augustus", "September", "Oktober", "November", "December",
    ]

    ritten_maand = []
    ritten_jaar = []
    for rit in ritten:
        datum_str = (rit.get("departed_at") or "")[:10]
        try:
            dag = date.fromisoformat(datum_str)
        except ValueError:
            continue
        if dag.year == jaar:
            ritten_jaar.append(rit)
            if dag.month == maand:
                ritten_maand.append((dag, rit))

    st.markdown('<div class="sectie-titel">OVERZICHT TOTALEN (DATA VANAF 01/01/2024)</div>', unsafe_allow_html=True)

    modus = st.session_state["periode_modus"]
    t1, t2, t3, t4, _ = st.columns([1.4, 1.1, 1.7, 1.1, 1.7])
    with t1:
        if st.button(f"📅 Maand ({ma_namen[maand - 1]} {jaar})", type="primary" if modus == "maand" else "secondary", width="stretch"):
            st.session_state["periode_modus"] = "maand"
            st.rerun()
    with t2:
        if st.button(f"📆 Jaar ({jaar})", type="primary" if modus == "jaar" else "secondary", width="stretch"):
            st.session_state["periode_modus"] = "jaar"
            st.rerun()
    with t3:
        if st.button("🏆 Carrière (Totaal sinds 2024)", type="primary" if modus == "carriere" else "secondary", width="stretch"):
            st.session_state["periode_modus"] = "carriere"
            st.rerun()
    with t4:
        if st.button("📍 Vandaag", width="stretch"):
            st.session_state["maand_offset"] = 0
            st.session_state["periode_modus"] = "maand"
            st.rerun()

    if modus == "maand":
        actieve_lijst = [r for _, r in ritten_maand]
    elif modus == "jaar":
        actieve_lijst = ritten_jaar
    else:
        actieve_lijst = ritten

    tot = bereken_periode_totalen(actieve_lijst)
    c1, c2, c3, c4, c5 = st.columns(5)
    c1.metric("ACTIVITEITEN", f"{tot['aantal']} ritten")
    c2.metric("AFSTAND", f"{tot['km']:,.0f} km".replace(",", "."))
    c3.metric("TIJD", tot["duur"])
    c4.metric("HOOGTEMETERS", f"{tot['hm']:,.0f} m".replace(",", "."))
    c5.metric("ARBEID (SCHATTING)", f"{tot['kj']:,.0f} kJ".replace(",", ".") if tot["kj"] > 0 else "-")

    st.markdown("")

    kol_terug, kol_titel, kol_verder = st.columns([1.3, 3.4, 1.3])
    if modus == "jaar":
        with kol_terug:
            if st.button("‹ Vorig jaar", width="stretch"):
                st.session_state["maand_offset"] -= 12
                st.rerun()
        with kol_titel:
            st.markdown(f'<div class="maand-kop">{jaar}</div>', unsafe_allow_html=True)
        with kol_verder:
            if st.button("Volgend jaar ›", width="stretch"):
                st.session_state["maand_offset"] += 12
                st.rerun()
    else:
        with kol_terug:
            if st.button("‹ Vorige maand", width="stretch"):
                st.session_state["maand_offset"] -= 1
                st.rerun()
        with kol_titel:
            st.markdown(f'<div class="maand-kop">{ma_namen[maand - 1]} {jaar}</div>', unsafe_allow_html=True)
        with kol_verder:
            if st.button("Volgende maand ›", width="stretch"):
                st.session_state["maand_offset"] += 1
                st.rerun()

    st.markdown("")

    kop_rij = st.columns(7)
    for i, kol in enumerate(kop_rij):
        kol.markdown(f'<div class="dag-kop">{["Ma","Di","Wo","Do","Vr","Za","Zo"][i]}</div>', unsafe_allow_html=True)

    start_weekdag = eerste_dag.weekday()
    rijen = (start_weekdag + aantal_dagen + 6) // 7

    per_dag = {}
    for dag, rit in ritten_maand:
        per_dag.setdefault(dag, []).append(rit)

    for r in range(rijen):
        kolommen = st.columns(7)
        for c in range(7):
            dag_nr = r * 7 + c - start_weekdag + 1
            with kolommen[c]:
                if dag_nr < 1 or dag_nr > aantal_dagen:
                    st.markdown('<div style="min-height:95px;"></div>', unsafe_allow_html=True)
                    continue

                dag = date(jaar, maand, dag_nr)
                klasse = "dag-nummer vandaag" if dag == vandaag else "dag-nummer"
                st.markdown(f'<div class="{klasse}">{dag_nr}</div>', unsafe_allow_html=True)

                ritten_dag = per_dag.get(dag, [])
                if ritten_dag:
                    for rit in ritten_dag:
                        kaart_info = haal_rit_kaart_info(rit, inst, laad_rit_data_fn)
                        kaart_html = render_rit_kaart_html(rit, kaart_info)
                        with st.container():
                            st.markdown(kaart_html, unsafe_allow_html=True)
                            if st.button("Open", key=f"rit_{rit['id']}_m{jaar}_{maand}", width="stretch"):
                                st.session_state["actieve_rit_id"] = rit["id"]
                                st.rerun()
                else:
                    st.markdown('<div class="dag-leeg">rust</div>', unsafe_allow_html=True)


def toon_agenda_pagina(ritten, inst, laad_rit_data_fn):
    actieve_rit_id = st.session_state.get("actieve_rit_id")

    if actieve_rit_id:
        rit_meta = next((r for r in ritten if r.get("id") == actieve_rit_id), None)
        if st.button("← Terug naar agenda", key="terug_knop"):
            st.session_state.pop("actieve_rit_id", None)
            st.rerun()

        if rit_meta:
            toon_rit_analyse(
                rit_meta,
                rit_meta.get("name", "Ride with GPS Rit"),
                inst,
                laad_rit_data_fn,
                alle_ritten=ritten,
                wis_rit_fn=wis_rwgps_rit,
            )
        else:
            st.error("Rit niet gevonden.")
    elif ritten:
        toon_agenda_met_totalen(ritten, inst, laad_rit_data_fn)
    else:
        st.info("Geen ritten gevonden vanaf 01/01/2024. Controleer je API-sleutel of internetverbinding.")