import json
from datetime import date, datetime, timedelta
from pathlib import Path

import pandas as pd
import streamlit as st


PLAN_BESTAND = Path(__file__).parent / "coach_plan_snapshot.json"
SESSIE_TYPES = {"workout", "rit"}


def _lees_plan():
    try:
        data = json.loads(
            PLAN_BESTAND.read_text(encoding="utf-8")
        )
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError, TypeError):
        return {}


def _schrijf_plan(data):
    tijdelijk = PLAN_BESTAND.with_suffix(".json.tmp")
    tijdelijk.write_text(
        json.dumps(data, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )
    tijdelijk.replace(PLAN_BESTAND)


def _datum_rit(rit):
    waarde = (
        rit.get("departed_at")
        or rit.get("start_date")
        or rit.get("datum")
    )
    if not waarde:
        return None

    try:
        return date.fromisoformat(str(waarde)[:10])
    except (TypeError, ValueError):
        return None


def _datum_sessie(dag):
    waarde = dag.get("datum")

    if isinstance(waarde, datetime):
        return waarde.date()

    if isinstance(waarde, date):
        return waarde

    try:
        return date.fromisoformat(str(waarde)[:10])
    except (TypeError, ValueError):
        return None


def _getal(waarde):
    try:
        resultaat = float(waarde)
        return resultaat if pd.notna(resultaat) else None
    except (TypeError, ValueError):
        return None


def _bewaar_geplande_sessies(weken_data):
    """
    Bewaar de nieuw gegenereerde toekomst, maar behoud sessies van vandaag
    en uit het verleden zodat uitvoering ertegen afgezet kan worden.
    """
    plan = _lees_plan()
    vandaag = date.today()
    morgen_iso = (vandaag + timedelta(days=1)).isoformat()

    # Verwijder oude toekomstige sessies. Die worden hieronder vervangen
    # door het opnieuw gegenereerde plan.
    for datum_iso in list(plan):
        try:
            sessie_datum = date.fromisoformat(str(datum_iso)[:10])
        except (TypeError, ValueError):
            continue

        if sessie_datum > vandaag:
            del plan[datum_iso]

    # Voeg de opnieuw berekende sessies vanaf morgen toe.
    # Vandaag blijft ongewijzigd zodat een al gereden sessie niet wordt
    # overschreven door het nieuwe plan.
    for week in weken_data:
        for dag in week.get("dagen", []):
            if dag.get("type") not in SESSIE_TYPES:
                continue

            sessie_datum = _datum_sessie(dag)
            if sessie_datum is None or sessie_datum.isoformat() < morgen_iso:
                continue

            plan[sessie_datum.isoformat()] = {
                "datum": sessie_datum.isoformat(),
                "type": dag["type"],
                "titel": str(dag.get("titel", "Training")),
                "duur_min": int(dag.get("duur_min") or 0),
                "tss": float(dag.get("tss") or 0),
                "km": float(dag.get("km") or 0),
            }

    try:
        _schrijf_plan(plan)
    except OSError as exc:
        st.warning(
            f"Het trainingsplan kon niet lokaal worden opgeslagen: {exc}"
        )

    return plan


def _ritten_per_dag(ritten, ftp):
    per_dag = {}

    for rit in ritten or []:
        if not isinstance(rit, dict):
            continue

        rit_datum = _datum_rit(rit)
        if rit_datum is None:
            continue

        duur_sec = _getal(
            rit.get("duration") or rit.get("moving_time")
        ) or 0
        afstand_m = _getal(rit.get("distance")) or 0
        vermogen = _getal(
            rit.get("avg_watts") or rit.get("average_watts")
        )

        if duur_sec <= 0 and afstand_m <= 0:
            continue

        item = per_dag.setdefault(
            rit_datum.isoformat(),
            {
                "duur_sec": 0.0,
                "afstand_m": 0.0,
                "watt_sec": 0.0,
                "watt_duur_sec": 0.0,
            },
        )

        item["duur_sec"] += max(0.0, duur_sec)
        item["afstand_m"] += max(0.0, afstand_m)

        if vermogen is not None and vermogen > 0 and duur_sec > 0:
            item["watt_sec"] += vermogen * duur_sec
            item["watt_duur_sec"] += duur_sec

    for item in per_dag.values():
        item["duur_min"] = item["duur_sec"] / 60
        item["km"] = item["afstand_m"] / 1000
        item["avg_watts"] = (
            item["watt_sec"] / item["watt_duur_sec"]
            if item["watt_duur_sec"] > 0
            else None
        )
        item["tss_schatting"] = None

        if ftp and ftp > 0 and item["avg_watts"] is not None:
            intensiteit = item["avg_watts"] / float(ftp)
            item["tss_schatting"] = (
                item["duur_sec"] / 3600
                * intensiteit ** 2
                * 100
            )

    return per_dag


def _bepaal_status(planning, uitvoering):
    if uitvoering is None:
        try:
            sessie_datum = date.fromisoformat(
                str(planning["datum"])[:10]
            )
        except (KeyError, TypeError, ValueError):
            return "Onbekend"

        return "Gemist" if sessie_datum < date.today() else "Nog gepland"

    geplande_min = max(
        float(planning.get("duur_min") or 0),
        1.0,
    )
    duur_ratio = uitvoering["duur_min"] / geplande_min

    geplande_tss = float(planning.get("tss") or 0)
    werkelijk_tss = uitvoering.get("tss_schatting")

    tss_ratio = (
        werkelijk_tss / geplande_tss
        if werkelijk_tss is not None and geplande_tss > 0
        else None
    )

    if duur_ratio >= 1.4 or (
        tss_ratio is not None and tss_ratio >= 1.4
    ):
        return "Te zwaar"

    if duur_ratio < 0.75 or (
        tss_ratio is not None and tss_ratio < 0.70
    ):
        return "Gedeeltelijk"

    return "Uitgevoerd"


def _duur_tekst(minuten):
    minuten = int(round(minuten or 0))
    return f"{minuten // 60}u{minuten % 60:02d}"


def _toon_verleden_in_kalender(weken_data, oud_plan, uitvoering_per_dag, vandaag):
    """
    Vul de verlopen dagen in de huidige kalenderweek met de oorspronkelijke
    geplande sessie. De coach-kalender rendert type='verleden' gedimd.
    """
    for week in weken_data:
        for dag in week.get("dagen", []):
            sessie_datum = _datum_sessie(dag)

            if sessie_datum is None or sessie_datum >= vandaag:
                continue

            datum_iso = sessie_datum.isoformat()
            oorspronkelijke_sessie = oud_plan.get(datum_iso)
            uitvoering = uitvoering_per_dag.get(datum_iso)

            if oorspronkelijke_sessie:
                status = _bepaal_status(
                    oorspronkelijke_sessie,
                    uitvoering,
                )
                titel = oorspronkelijke_sessie.get(
                    "titel",
                    "Geplande training",
                )

                if status == "Gemist":
                    dag["titel"] = f"Gemist · {titel}"
                    dag["omschrijving"] = (
                        "Deze sessie is niet gereden en wordt "
                        "niet ingehaald."
                    )
                elif status == "Uitgevoerd":
                    dag["titel"] = f"Uitgevoerd · {titel}"
                    dag["omschrijving"] = (
                        "Deze geplande sessie is gereden."
                    )
                elif status == "Gedeeltelijk":
                    dag["titel"] = f"Gedeeltelijk · {titel}"
                    dag["omschrijving"] = (
                        "De sessie is korter of lichter uitgevoerd "
                        "dan gepland."
                    )
                elif status == "Te zwaar":
                    dag["titel"] = f"Uitgevoerd · {titel}"
                    dag["omschrijving"] = (
                        "De rit was zwaarder of langer dan gepland."
                    )
                else:
                    dag["titel"] = titel
                    dag["omschrijving"] = ""

                # De bestaande coach-renderer toont type 'verleden'
                # in een gedimde kalenderkaart.
                dag["type"] = "verleden"
                dag["verlopen"] = True
                dag["uitvoering_status"] = status
                dag["duur_min"] = int(
                    oorspronkelijke_sessie.get("duur_min") or 0
                )
                dag["tss"] = float(
                    oorspronkelijke_sessie.get("tss") or 0
                )
                dag["km"] = float(
                    oorspronkelijke_sessie.get("km") or 0
                )
                continue

            # Geen geplande sessie, maar wel een echte rit:
            # toon die als extra rit op de verlopen rustdag.
            if uitvoering is not None:
                tss = uitvoering.get("tss_schatting")
                tss_tekst = (
                    f" · circa {tss:.0f} TSS"
                    if tss is not None
                    else ""
                )

                dag["type"] = "verleden"
                dag["titel"] = (
                    f"Extra rit gereden · "
                    f"{uitvoering['km']:.1f} km"
                )
                dag["omschrijving"] = (
                    f"{_duur_tekst(uitvoering['duur_min'])}"
                    f"{tss_tekst}. Deze rit telt mee in je actuele "
                    "trainingsbelasting."
                )
                dag["duur_min"] = int(
                    round(uitvoering["duur_min"])
                )
                dag["tss"] = float(tss or 0)
                dag["km"] = float(uitvoering["km"])
                dag["uitvoering_status"] = "Extra rit"
                dag["verlopen"] = True


def toon_uitvoeringsoverzicht(weken_data, ritten, ftp):
    # Lees eerst de oude planning in. Die is nodig om te bepalen welke
    # sessies gemist of anders uitgevoerd zijn voordat de toekomst wordt
    # overschreven door het opnieuw gegenereerde plan.
    oud_plan = _lees_plan()
    uitvoering_per_dag = _ritten_per_dag(ritten, ftp)
    vandaag = date.today()

    # Dezelfde weekdata wordt later ook voor de kalender gebruikt.
    # Daardoor verschijnen verlopen sessies gedimd in de agenda.
    _toon_verleden_in_kalender(
        weken_data,
        oud_plan,
        uitvoering_per_dag,
        vandaag,
    )

    # Vervang alleen de toekomstige planning. Eerdere sessies blijven
    # bewaard zodat ze in de vergelijking en kalender zichtbaar blijven.
    plan = _bewaar_geplande_sessies(weken_data)

    grens = vandaag - timedelta(days=42)
    regels = []
    geplande_dagen = set()

    for datum_iso, sessie in sorted(plan.items()):
        try:
            sessie_datum = date.fromisoformat(str(datum_iso)[:10])
        except (TypeError, ValueError):
            continue

        if sessie_datum < grens:
            continue

        uitvoering = uitvoering_per_dag.get(datum_iso)
        geplande_dagen.add(datum_iso)

        geplande_afstand = float(sessie.get("km") or 0)
        werkelijke_afstand = (
            float(uitvoering["km"])
            if uitvoering is not None
            else None
        )

        regels.append({
            "Datum": sessie_datum.strftime("%d-%m-%Y"),
            "Gepland": sessie.get("titel", "Training"),
            "Status": _bepaal_status(sessie, uitvoering),
            "Geplande duur": _duur_tekst(
                sessie.get("duur_min")
            ),
            "Werkelijke duur": (
                _duur_tekst(uitvoering["duur_min"])
                if uitvoering
                else "—"
            ),
            "Geplande afstand (km)": (
                round(geplande_afstand, 1)
                if geplande_afstand > 0
                else None
            ),
            "Werkelijke afstand (km)": (
                round(werkelijke_afstand, 1)
                if werkelijke_afstand is not None
                else None
            ),
            "TSS-vergelijking": (
                f"{sessie.get('tss', 0):.0f} gepland / "
                f"~{uitvoering['tss_schatting']:.0f} werkelijk"
                if uitvoering
                and uitvoering.get("tss_schatting") is not None
                else "Niet beschikbaar"
            ),
        })

    for datum_iso, uitvoering in uitvoering_per_dag.items():
        if datum_iso in geplande_dagen:
            continue

        try:
            rit_datum = date.fromisoformat(datum_iso)
        except ValueError:
            continue

        if grens <= rit_datum <= vandaag:
            regels.append({
                "Datum": rit_datum.strftime("%d-%m-%Y"),
                "Gepland": "Geen sessie",
                "Status": "Extra rit",
                "Geplande duur": "—",
                "Werkelijke duur": _duur_tekst(
                    uitvoering["duur_min"]
                ),
                "Geplande afstand (km)": None,
                "Werkelijke afstand (km)": round(
                    uitvoering["km"],
                    1,
                ),
                "TSS-vergelijking": (
                    f"~{uitvoering['tss_schatting']:.0f} werkelijk"
                    if uitvoering.get("tss_schatting") is not None
                    else "Niet beschikbaar"
                ),
            })

    regels.sort(
        key=lambda regel: datetime.strptime(
            regel["Datum"],
            "%d-%m-%Y",
        )
    )

    st.markdown("#### Gepland tegenover gereden")
    st.caption(
        "De Coach-pagina herberekent het resterende plan op basis van "
        "je actuele ritten en vorm. Gemiste sessies blijven gemist en "
        "worden niet ingehaald. Een extra rit op een rustdag telt wel "
        "mee in je actuele trainingsbelasting. Werkelijke TSS met ~ is "
        "een schatting op basis van gemiddeld vermogen en FTP, niet van "
        "Normalized Power."
    )

    if not regels:
        st.info(
            "Er zijn nog geen opgeslagen sessies binnen de afgelopen zes weken."
        )
        return

    statussen = [regel["Status"] for regel in regels]
    kolommen = st.columns(5)
    kolommen[0].metric(
        "Uitgevoerd",
        statussen.count("Uitgevoerd"),
    )
    kolommen[1].metric(
        "Gedeeltelijk",
        statussen.count("Gedeeltelijk"),
    )
    kolommen[2].metric(
        "Gemist",
        statussen.count("Gemist"),
    )
    kolommen[3].metric(
        "Te zwaar",
        statussen.count("Te zwaar"),
    )
    kolommen[4].metric(
        "Extra ritten",
        statussen.count("Extra rit"),
    )

    with st.expander(
        f"Details bekijken · {len(regels)} dagen",
        expanded=False,
    ):
        tabel = pd.DataFrame(regels)
        st.dataframe(
            tabel,
            hide_index=True,
            width="stretch",
        )