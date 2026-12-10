"""
AI-coach: stuurt een compacte samenvatting van je training (geen ritten, geen namen) naar Gemini en/of Groq
en geeft het antwoord terug. De sleutels komen uit omgevingsvariabelen (nooit uit de code):

  GEMINI_API_KEY
  GROQ_API_KEY
Heten jouw variabelen anders? Pas dan SLEUTEL_NAMEN hieronder aan.
"""
import os
from datetime import date

import numpy as np
import pandas as pd
import requests

GEMINI_MODEL_STANDAARD = "gemini-3.5-flash-lite"
GROQ_MODEL_STANDAARD = "openai/gpt-oss-120b"
GROQ_RESERVE_MODELLEN = ["openai/gpt-oss-20b", "qwen/qwen3.8-27b", "llama-3.1-8b-instant"]
TIMEOUT_SEC = 90

STANDAARD_VRAAG = ("Analyseer mijn training: is die te zwaar, te licht of in balans? Past dit bij mijn doel (als dat is opgegeven)? "
                   "Wat raad je aan voor de komende 7 dagen?")

SYSTEEM = (
    "Je bent een ervaren, nuchtere wielercoach. Je krijgt een samenvatting van de training van één fietser. "
    "Antwoord in het Nederlands, concreet en in maximaal ongeveer 220 woorden. Gebruik uitsluitend de cijfers uit de samenvatting; "
    "verzin geen gegevens en zeg het als iets ontbreekt of onzeker is. Structuur: eerst een oordeel in 2 tot 3 zinnen "
    "(te zwaar, te licht of in balans, en waarom), daarna 3 concrete aanbevelingen voor de komende 7 dagen. "
    "Houd rekening met het doel als dat is opgegeven. Geef geen medisch advies; verwijs bij klachten naar een arts."
)

NAMEN = {"gemini": "Gemini", "groq": "Groq (GPT-OSS 120B)"}

# ====================================================================================
# HIER zet je de namen van JOUW omgevingsvariabelen. Het programma probeert ze in volgorde.
# Voorbeeld: heet jouw variabele MIJN_GEMINI_SLEUTEL, zet dan "MIJN_GEMINI_SLEUTEL" tussen de haakjes.
# ====================================================================================
SLEUTEL_NAMEN = {
    "gemini": ["GEMINI_API_KEY", "GOOGLE_API_KEY"],
    "groq": ["GROQ_API_KEY"],
}


def _sleutel(provider="gemini"):
    for naam in SLEUTEL_NAMEN.get(provider, []):
        waarde = (os.environ.get(naam) or "").strip()
        if waarde:
            return waarde
    return ""


def sleutel_naam(provider="gemini"):
    return SLEUTEL_NAMEN[provider][0]


def heeft_sleutel(provider="gemini"):
    return bool(_sleutel(provider))


def modelnaam(provider="gemini"):
    if provider == "groq":
        return GROQ_MODEL_STANDAARD
    return GEMINI_MODEL_STANDAARD


def _gebruikersbericht(feiten, vraag):
    return f"GEGEVENS VAN DE FIETSER\n{feiten}\n\nVRAAG\n{(vraag or '').strip() or STANDAARD_VRAAG}"


def _fout_uit_antwoord(r):
    try:
        bericht = r.json().get("error", {})
        bericht = bericht.get("message") if isinstance(bericht, dict) else str(bericht)
    except ValueError:
        bericht = (r.text or "")[:200]
    uitleg = {400: "ongeldige aanvraag", 401: "sleutel ongeldig", 403: "geen toegang met deze sleutel", 404: "model niet gevonden",
              429: "te veel aanvragen of tegoed/limiet op", 500: "storing bij de dienst", 503: "dienst tijdelijk overbelast"}.get(r.status_code, "fout")
    return f"Fout {r.status_code} ({uitleg}): {(bericht or '')[:250]}"


def vraag_gemini(feiten, vraag=""):
    """(tekst, fout). Precies één van de twee is None."""
    sleutel = _sleutel("gemini")
    if not sleutel:
        return None, f"Geen sleutel gevonden. Zet de naam van je variabele in SLEUTEL_NAMEN (ai_coach.py), of gebruik {SLEUTEL_NAMEN['gemini'][0]}."
    try:
        r = requests.post(
            f"https://generativelanguage.googleapis.com/v1beta/models/{modelnaam('gemini')}:generateContent",
            headers={"x-goog-api-key": sleutel, "content-type": "application/json"},
            json={"system_instruction": {"parts": [{"text": SYSTEEM}]},
                  "contents": [{"role": "user", "parts": [{"text": _gebruikersbericht(feiten, vraag)}]}],
                  "generationConfig": {"maxOutputTokens": 2500, "temperature": 0.4}},
            timeout=TIMEOUT_SEC,
        )
    except requests.RequestException as e:
        return None, f"Geen verbinding met Google: {type(e).__name__}"
    if r.status_code != 200:
        fout = _fout_uit_antwoord(r)
        if r.status_code == 404:
            fout += " Stel eventueel de omgevingsvariabele GEMINI_MODEL in op een model dat je sleutel mag gebruiken."
        return None, fout
    data = r.json()
    kandidaten = data.get("candidates") or []
    if not kandidaten:
        return None, f"Geen antwoord ontvangen ({data.get('promptFeedback', {}).get('blockReason', 'onbekende reden')})."
    delen = kandidaten[0].get("content", {}).get("parts", [])
    tekst = "".join(p.get("text", "") for p in delen if not p.get("thought")).strip()
    if not tekst:
        return None, f"Leeg antwoord (reden: {kandidaten[0].get('finishReason', 'onbekend')})."
    return tekst, None


def vraag_groq(feiten, vraag=""):
    """(tekst, fout). Precies één van de twee is None."""
    sleutel = _sleutel("groq")
    if not sleutel:
        return None, f"Geen sleutel gevonden. Zet de naam van je variabele in SLEUTEL_NAMEN (ai_coach.py), of gebruik {SLEUTEL_NAMEN['groq'][0]}."
    kandidaten = [modelnaam("groq")] + GROQ_RESERVE_MODELLEN
    laatste_fout = None
    for model in kandidaten:
        try:
            r = requests.post(
                "https://api.groq.com/openai/v1/chat/completions",
                headers={"Authorization": f"Bearer {sleutel}", "Content-Type": "application/json"},
                json={"model": model,
                      "messages": [{"role": "system", "content": SYSTEEM},
                                   {"role": "user", "content": _gebruikersbericht(feiten, vraag)}],
                      "max_tokens": 1200, "temperature": 0.4},
                timeout=TIMEOUT_SEC,
            )
        except requests.RequestException as e:
            return None, f"Geen verbinding met Groq: {type(e).__name__}"
        if r.status_code == 200:
            data = r.json()
            keuzes = data.get("choices") or []
            if not keuzes:
                return None, "Geen antwoord ontvangen van Groq."
            tekst = (keuzes[0].get("message", {}).get("content") or "").strip()
            if not tekst:
                return None, "Leeg antwoord ontvangen van Groq."
            return tekst, None
        laatste_fout = _fout_uit_antwoord(r)
        if r.status_code not in (400, 404):
            return None, laatste_fout
    return None, laatste_fout


def stel_vraag(provider, feiten, vraag=""):
    if provider == "groq":
        return vraag_groq(feiten, vraag)
    return vraag_gemini(feiten, vraag)


def bouw_feiten(df_volledig, rt, ftp, gewicht, start_d, dagen_terug, doel, zone_pct, nu, regels):
    """Compacte, anonieme samenvatting (alleen cijfers) die naar de AI wordt gestuurd."""
    huidig = df_volledig.iloc[-1]
    ctl, atl, tsb = float(huidig["Fitness"]), float(huidig["Strain"]), float(huidig["Freshness"])
    per_week = (ctl - float(df_volledig.iloc[-29]["Fitness"])) / 4.0 if len(df_volledig) > 28 else None
    start = pd.Timestamp(start_d)
    vorig = rt[(rt["datum"] >= start - pd.Timedelta(days=dagen_terug)) & (rt["datum"] < start)]
    tss_nu = df_volledig[df_volledig["Datum"] >= start]["TSS"].sum()
    tss_vorig = df_volledig[(df_volledig["Datum"] >= start - pd.Timedelta(days=dagen_terug)) & (df_volledig["Datum"] < start)]["TSS"].sum()

    r = [f"Datum van vandaag: {date.today():%d/%m/%Y}. Beschouwde periode: laatste {dagen_terug} dagen.",
         f"Fietser: FTP {ftp} W" + (f", gewicht {gewicht} kg ({ftp / gewicht:.2f} W/kg)." if gewicht else "."),
         f"Vorm nu: conditie (CTL) {ctl:.1f}, vermoeidheid (ATL) {atl:.1f}, frisheid (TSB) {tsb:+.1f}."]
    if per_week is not None:
        r.append(f"Verandering conditie de laatste 4 weken: {per_week:+.1f} per week.")
    r.append(f"Belasting in de periode: {tss_nu:.0f} TSS (vorige periode van gelijke lengte: {tss_vorig:.0f} TSS).")
    r.append(f"Volume in de periode: {nu['uren'].sum():.1f} uur, {nu['km'].sum():.0f} km, {len(nu)} ritten "
             f"(vorige periode: {vorig['uren'].sum():.1f} uur, {vorig['km'].sum():.0f} km, {len(vorig)} ritten).")

    d = df_volledig[["Datum", "TSS", "Fitness"]].copy()
    d["Week"] = d["Datum"] - pd.to_timedelta(d["Datum"].dt.weekday, unit="D")
    w = d.groupby("Week").agg(TSS=("TSS", "sum"), CTL=("Fitness", "last")).reset_index()
    if not rt.empty:
        x = rt.copy()
        x["Week"] = x["datum"] - pd.to_timedelta(x["datum"].dt.weekday, unit="D")
        w = w.merge(x.groupby("Week").agg(Uren=("uren", "sum"), Km=("km", "sum")).reset_index(), on="Week", how="left")
    for k in ("Uren", "Km"):
        if k not in w.columns:
            w[k] = 0.0
    w = w.fillna({"Uren": 0.0, "Km": 0.0}).tail(8)
    r.append("Laatste 8 weken (week vanaf: TSS, uren, km, conditie aan het einde):")
    for _, rij in w.iterrows():
        r.append(f"  {rij['Week']:%d/%m}: {rij['TSS']:.0f} TSS, {rij['Uren']:.1f} u, {rij['Km']:.0f} km, CTL {rij['CTL']:.1f}")

    if zone_pct:
        r.append(f"Intensiteitsverdeling (op basis van FTP): {zone_pct[0]:.0f}% rustig (zone 1 en 2), {zone_pct[1]:.0f}% tempo (zone 3), {zone_pct[2]:.0f}% zwaar (zone 4 en hoger).")
    pieken = []
    for label, kol in (("5 s", "pk5"), ("1 min", "pk60"), ("5 min", "pk300"), ("20 min", "pk1200")):
        a = nu[kol].max() if not nu.empty else np.nan
        b = vorig[kol].max() if not vorig.empty else np.nan
        if pd.notna(a):
            pieken.append(f"{label} {a:.0f} W" + (f" (vorige periode {b:.0f} W)" if pd.notna(b) else ""))
    if pieken:
        r.append("Beste vermogens in de periode: " + ", ".join(pieken) + ".")
    ef = nu[(nu["ef"].notna()) & (nu["uren"] >= 0.75)]["ef"]
    if len(ef):
        r.append(f"Gemiddelde efficiëntie (watt per hartslag): {ef.mean():.2f}.")
    dr = nu[(nu["drift"].notna()) & (nu["uren"] >= 1.0) & (nu["vi"] <= 1.15)]["drift"]
    if len(dr):
        r.append(f"Gemiddelde aerobe drift op gelijkmatige duurritten: {dr.mean():.1f}% ({len(dr)} ritten).")
    if doel:
        weken = max(0, (date.fromisoformat(doel["datum"]) - date.today()).days // 7)
        r.append(f"Doel: {doel['type']}, {doel['afstand_km']:.0f} km, {doel['hoogtemeters']:.0f} hoogtemeters, op {date.fromisoformat(doel['datum']):%d/%m/%Y} "
                 f"(nog ongeveer {weken} weken). Gepland: {doel['uren_week']:.1f} uur per week.")
    else:
        r.append("Doel: geen doel opgegeven.")
    if regels:
        r.append("Bevindingen van de automatische regelanalyse:")
        r += [f"  - {titel}: {tekst}" for _, titel, tekst in regels]
    return "\n".join(r)
