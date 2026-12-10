"""
Geschreven trainingsanalyse op basis van regels (geen AI): is de training te zwaar, te licht of in balans,
en past dat bij je doel? Het doel komt uit de Coach-pagina (bewaard in doel_instellingen.json).
"""
import json
from datetime import date
from pathlib import Path

import numpy as np
import pandas as pd

DOEL_BESTAND = Path(__file__).parent / "doel_instellingen.json"


def bewaar_doel(doel_type, afstand_km, hoogtemeters, doel_datum, uren_week):
    """Bewaart het doel (door de Coach-pagina) zodat de analysepagina er rekening mee kan houden."""
    nieuw = {"type": str(doel_type), "afstand_km": float(afstand_km), "hoogtemeters": float(hoogtemeters),
             "datum": doel_datum.isoformat(), "uren_week": float(uren_week)}
    try:
        if lees_doel(verlopen_toestaan=True) != nieuw:
            DOEL_BESTAND.write_text(json.dumps(nieuw, ensure_ascii=False), encoding="utf-8")
    except OSError:
        pass


def lees_doel(verlopen_toestaan=False):
    try:
        doel = json.loads(DOEL_BESTAND.read_text(encoding="utf-8"))
        d = date.fromisoformat(doel["datum"])
    except (OSError, ValueError, KeyError, TypeError):
        return None
    if d < date.today() and not verlopen_toestaan:
        return None
    return doel


def intensiteitsprofiel(laag, midden, hoog):
    """(status, tekst) voor de verdeling rustig/tempo/zwaar in procenten."""
    if laag >= 75 and hoog >= midden and hoog >= 8:
        return "goed", "polair: veel rustig, een deel echt zwaar en weinig ertussen, een beproefde verdeling"
    if midden > hoog and midden >= 25:
        return "let_op", "veel tempo/sweetspot (het grijze gebied): effectief maar zwaar voor het herstel"
    if laag >= 70 and hoog < 8:
        return "info", "duurgericht: vooral basisconditie, weinig echt zware inspanningen"
    return "info", "gemengd, zonder duidelijk zwaartepunt"


def schrijf_analyse(df_volledig, rt, ftp, zone_pct, nu, doel=None):
    """Lijst van (status, titel, tekst). status: goed | info | let_op | slecht."""
    regels = []
    vandaag = pd.Timestamp(date.today())
    huidig = df_volledig.iloc[-1]
    ctl, atl = float(huidig["Fitness"]), float(huidig["Strain"])
    weken_tot_doel = None
    if doel:
        weken_tot_doel = max(0, (date.fromisoformat(doel["datum"]) - date.today()).days // 7)

    # 1. Ontwikkeling van je conditie (4 weken)
    if len(df_volledig) > 28:
        ctl_oud = float(df_volledig.iloc[-29]["Fitness"])
        per_week = (ctl - ctl_oud) / 4.0
        if per_week > 8:
            regels.append(("let_op", "Conditie", f"Je conditie steeg van {ctl_oud:.0f} naar {ctl:.0f} in 4 weken (+{per_week:.1f} per week). "
                           "Dat is snel; boven ongeveer 8 per week neemt de kans op overbelasting toe. Neem tussendoor een lichtere week."))
        elif per_week >= 1.0:
            regels.append(("goed", "Conditie", f"Je conditie groeit gezond: van {ctl_oud:.0f} naar {ctl:.0f} in 4 weken (+{per_week:.1f} per week)."))
        elif per_week > -1.0:
            tekst = (f"Je conditie blijft op hetzelfde niveau (rond {ctl:.0f}). Je traint genoeg om te behouden, maar niet om te groeien. "
                     "Wil je sterker worden, verhoog dan geleidelijk (5 tot 10%) je wekelijkse belasting.")
            if weken_tot_doel is not None and weken_tot_doel >= 3:
                tekst += f" Met nog {weken_tot_doel} weken tot je doel is nu het moment om op te bouwen."
            regels.append(("info", "Conditie", tekst))
        else:
            tekst = f"Je conditie daalt: van {ctl_oud:.0f} naar {ctl:.0f} in 4 weken ({per_week:.1f} per week). Je traint minder dan je gewend was."
            if weken_tot_doel is not None and weken_tot_doel >= 2:
                tekst += f" Met nog {weken_tot_doel} weken tot je doel is bijsturen belangrijk."
            regels.append(("let_op", "Conditie", tekst))

    # 2. Te zwaar of te licht? (acute belasting t.o.v. gewoonte)
    if ctl > 5:
        ratio = atl / ctl
        if ratio > 1.5:
            regels.append(("slecht", "Zwaarte", f"De laatste week was veel zwaarder dan je gewend bent (verhouding {ratio:.2f}). "
                           "Dat vergroot de kans op overbelasting of ziekte: plan rustdagen en een lichte week."))
        elif ratio > 1.3:
            regels.append(("let_op", "Zwaarte", f"De laatste week was zwaarder dan gewoonlijk (verhouding {ratio:.2f}). Houd je herstel in de gaten."))
        elif ratio >= 0.8:
            regels.append(("goed", "Zwaarte", f"De laatste week past bij wat je gewend bent (verhouding {ratio:.2f}): niet te zwaar en niet te licht."))
        else:
            regels.append(("info", "Zwaarte", f"De laatste week was lichter dan gewoonlijk (verhouding {ratio:.2f}). Je bent uitgerust en hebt ruimte om meer te doen."))

    # 3. Volume en regelmaat (laatste 28 dagen)
    laatste28 = rt[rt["datum"] > vandaag - pd.Timedelta(days=28)]
    uren_week = laatste28["uren"].sum() / 4.0
    ritten_week = len(laatste28) / 4.0
    tekst = f"Je reed de laatste 4 weken gemiddeld {uren_week:.1f} uur en {ritten_week:.1f} ritten per week."
    status = "info"
    if doel and doel.get("uren_week"):
        plan = float(doel["uren_week"])
        if uren_week < 0.8 * plan:
            status, tekst = "let_op", tekst + f" Je plan gaat uit van {plan:.1f} uur per week: je zit daar duidelijk onder."
        elif uren_week <= 1.15 * plan:
            status, tekst = "goed", tekst + f" Dat past bij de {plan:.1f} uur per week uit je plan."
        else:
            status, tekst = "info", tekst + f" Dat is meer dan de {plan:.1f} uur per week uit je plan; let op voldoende herstel."
    if len(laatste28) >= 2:
        data = sorted(laatste28["datum"].tolist() + [vandaag])
        langste_gat = max((b - a).days for a, b in zip(data, data[1:]))
        if langste_gat >= 6:
            status = "let_op"
            tekst += f" Er zat een pauze van {langste_gat} dagen zonder rit tussen: regelmaat helpt je conditie meer dan af en toe een zware rit."
    regels.append((status, "Volume", tekst))

    # 4. Verdeling van intensiteit
    if zone_pct is not None:
        laag, midden, hoog = zone_pct
        status, omschrijving = intensiteitsprofiel(laag, midden, hoog)
        tekst = f"{laag:.0f}% rustig, {midden:.0f}% tempo en {hoog:.0f}% zwaar: {omschrijving}."
        if doel:
            if doel["type"].startswith("Granfondo") and laag < 60:
                status, tekst = "let_op", tekst + " Voor een lange toertocht is een stevige duurbasis belangrijker: rij meer rustige uren."
            elif (doel["type"].startswith("Klimmen") or doel["type"].startswith("Snelheid")) and hoog < 8:
                status, tekst = "let_op", tekst + " Voor dit doel mis je zwaardere inspanningen: voeg een of twee intervaltrainingen per week toe."
        regels.append((status, "Intensiteit", tekst))

    # 5. Past je langste rit bij het doel?
    if doel and doel.get("afstand_km", 0) > 0:
        recent = rt[rt["datum"] > vandaag - pd.Timedelta(days=42)]
        if not recent.empty:
            langste = float(recent["km"].max())
            aandeel = langste / doel["afstand_km"]
            doel_km = 0.65 * doel["afstand_km"]
            if aandeel < 0.5:
                regels.append(("let_op", "Doel", f"Je langste rit van de laatste 6 weken was {langste:.0f} km, {aandeel * 100:.0f}% van je doelafstand ({doel['afstand_km']:.0f} km). "
                               f"Als vuistregel bouw je toe naar een lange rit van ongeveer 60 tot 70% ({doel_km:.0f} km) in de laatste weken voor je doel."))
            else:
                regels.append(("goed", "Doel", f"Je langste rit van de laatste 6 weken was {langste:.0f} km, {aandeel * 100:.0f}% van je doelafstand ({doel['afstand_km']:.0f} km): een goede basis."))
        if weken_tot_doel is not None and weken_tot_doel <= 2:
            regels.append(("info", "Afbouw", f"Je doel is over ongeveer {weken_tot_doel} weken. Verlaag nu het volume en houd de intensiteit kort en scherp, zodat je fris aan de start staat."))

    # 6. Efficiëntie t.o.v. de periode ervoor
    if not nu.empty:
        ef_nu = nu[(nu["ef"].notna()) & (nu["uren"] >= 0.75)]["ef"]
        ef_oud = rt[(rt["datum"] < nu["datum"].min()) & (rt["ef"].notna()) & (rt["uren"] >= 0.75)]["ef"].tail(max(len(ef_nu), 3))
        if len(ef_nu) >= 3 and len(ef_oud) >= 3 and ef_oud.mean() > 0:
            verschil = 100 * (ef_nu.mean() - ef_oud.mean()) / ef_oud.mean()
            if verschil >= 3:
                regels.append(("goed", "Efficiëntie", f"Je watt per hartslag is {verschil:.0f}% beter dan in de periode ervoor: een teken dat je duurconditie groeit."))
            elif verschil <= -3:
                regels.append(("let_op", "Efficiëntie", f"Je watt per hartslag is {abs(verschil):.0f}% lager dan in de periode ervoor. Dat kan wijzen op vermoeidheid, hitte of een naderende ziekte."))
    return regels
