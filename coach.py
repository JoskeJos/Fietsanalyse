import io
import re
import streamlit as st
from datetime import date, datetime, timedelta, timezone

from analyse_tekst import bewaar_doel, lees_doel
from analyse import (
    _html,
    vorm_status_label,
    bereken_huidige_vorm,
    injecteer_analyse_css,
)
from workouts import (
    bouw_workout,
    naar_zwo,
    veilige_bestandsnaam,
    maak_zip,
)
from ritvergelijking import toon_uitvoeringsoverzicht
from google_calendar_sync import synchroniseer_plan_met_google_agenda


DAG_KORT = ["MA", "DI", "WO", "DO", "VR", "ZA", "ZO"]


def formatteer_duur(minuten):
    minuten = int(round(minuten or 0))
    return f"{minuten // 60}u{minuten % 60:02d}"


def trainingspatroon(dagen_per_week, lange_rit_dag="Zaterdag"):
    n = max(2, min(7, int(dagen_per_week)))
    patronen = {
        2: [(2, "kw1"), (5, "lang")],
        3: [(1, "kw1"), (3, "kw2"), (5, "lang")],
        4: [(1, "kw1"), (3, "kw2"), (5, "lang"), (6, "duur_rit")],
        5: [(1, "kw1"), (2, "herstel"), (3, "kw2"), (5, "lang"), (6, "duur_rit")],
        6: [(1, "kw1"), (2, "duur_wo"), (3, "kw2"), (4, "herstel"), (5, "lang"), (6, "duur_rit")],
        7: [(0, "herstel"), (1, "kw1"), (2, "duur_wo"), (3, "kw2"), (4, "herstel"), (5, "lang"), (6, "duur_rit")],
    }
    patroon = patronen[n]

    if lange_rit_dag == "Zondag":
        wissel = {5: 6, 6: 5}
        patroon = sorted(
            (
                wissel.get(d, d) if rol in ("lang", "duur_rit") else d,
                rol,
            )
            for d, rol in patroon
        )
        if n in (2, 3):
            patroon = sorted(
                (6 if rol == "lang" else d, rol)
                for d, rol in patroon
            )

    return patroon


def workout_sleutel(doel_type, fase, rol, klimmen, week_nr):
    if rol == "herstel":
        return "herstel"
    if rol == "opener":
        return "opener"
    if rol == "duur_wo":
        return "duur" if week_nr % 2 == 0 else "duur_cadans"
    if fase == "Herstelweek":
        return {"kw1": "duur", "kw2": "duur_cadans"}[rol]
    if fase == "Taper & Frisheid":
        return {"kw1": "taper", "kw2": "opener"}[rol]

    niveau = {
        "Basisopbouw": 0,
        "Specifieke Opbouw": 1,
    }.get(fase, 2)

    if doel_type == "Granfondo / Lange toertocht":
        tabel = [
            ("sweetspot", "klimkracht" if klimmen else "tempo"),
            ("sweetspot", "drempel"),
            ("drempel", "overunder"),
        ]
    elif doel_type == "Klimmen / Bergtocht":
        tabel = [
            ("klimkracht", "sweetspot"),
            ("klimkracht", "overunder"),
            ("drempel", "klimkracht"),
        ]
    elif doel_type == "Snelheid / Criterium":
        tabel = [
            ("sweetspot", "vo2"),
            ("vo2", "overunder"),
            ("vo2", "drempel"),
        ]
    else:
        tabel = [
            ("sweetspot", "tempo"),
            ("sweetspot", "drempel"),
            ("drempel", "vo2"),
        ]

    return tabel[niveau][0 if rol == "kw1" else 1]


def rit_info(doel_type, fase, rol, ftp, klimmen):
    z1 = f"{int(ftp * 0.50)}-{int(ftp * 0.60)} W"
    z2 = f"{int(ftp * 0.62)}-{int(ftp * 0.75)} W"
    z3 = f"{int(ftp * 0.78)}-{int(ftp * 0.88)} W"
    ss = f"{int(ftp * 0.88)}-{int(ftp * 0.94)} W"

    if rol == "lang":
        if fase == "Herstelweek":
            return (
                "Ontspannen lange rit",
                f"Rustig tempo in Z2 ({z2}), vooral genieten",
                0.62,
                0.6,
            )
        if fase == "Taper & Frisheid":
            return (
                "Korte afwerkrit",
                f"Rustige Z2-rit met 3 korte versnellingen van 1 min ({z2})",
                0.62,
                0.5,
            )
        if doel_type == "Klimmen / Bergtocht":
            titels = {
                "Basisopbouw": (
                    "Lange klimduur",
                    f"Duurrit met lange klimmen op klimtempo ({z3})",
                    0.74,
                ),
                "Specifieke Opbouw": (
                    "Klimsimulatie",
                    f"Lange rit met 3 klimblokken van 15 min op Sweet Spot ({ss})",
                    0.78,
                ),
                "Piekfase": (
                    "Bergtocht-voorbereiding",
                    f"Lange rit met klimmen op doeltempo ({ss})",
                    0.80,
                ),
            }
            titel, omschrijving, intensiteit = titels[fase]
            return titel, omschrijving, intensiteit, 1.35

        if doel_type == "Snelheid / Criterium":
            return (
                "Tempo-duurrit",
                f"Vlotte groepsrit-simulatie met versnellingen ({z3})",
                0.76,
                0.8,
            )

        titels = {
            "Basisopbouw": (
                "Lange duurrit",
                f"Constante Z2 duur, laatste 30 min tempo ({z2})",
                0.70,
            ),
            "Specifieke Opbouw": (
                "Granfondo-simulatie",
                f"Lange rit met 2×20 min Sweet Spot ({ss})",
                0.76,
            ),
            "Piekfase": (
                "Specifieke wedstrijdduur",
                f"Lange rit met blokken rond doeltempo ({ss})",
                0.78,
            ),
        }
        titel, omschrijving, intensiteit = titels.get(
            fase,
            titels["Basisopbouw"],
        )
        return titel, omschrijving, intensiteit, 1.0

    if fase in ("Herstelweek", "Taper & Frisheid"):
        return (
            "Herstelrit",
            f"Ontspannen losfietsen in Z1/Z2 ({z1})",
            0.55,
            0.4,
        )
    if fase == "Basisopbouw":
        return (
            "Aerobe duurrit",
            f"Constante Z2 met hoge trapfrequentie ({z2})",
            0.66,
            0.7,
        )
    if fase == "Specifieke Opbouw":
        return (
            "Tempo-duurrit",
            f"Z2 met 2×15 min tempo ({z3})",
            0.72,
            0.8,
        )
    return (
        "Duurrit met versnellingen",
        f"Z2 met 5×1 min boven drempel ({z2})",
        0.70,
        0.7,
    )


def schat_rijgegevens(ritten):
    snelheid = 25.0
    langste = 0.0

    if not ritten:
        return snelheid, langste

    grens_90 = (
        date.today() - timedelta(days=90)
    ).isoformat()

    grens_42 = (
        date.today() - timedelta(days=42)
    ).isoformat()

    selectie = [
        rit
        for rit in ritten
        if (rit.get("departed_at") or "")[:10] >= grens_90
        and (rit.get("duration") or 0) >= 3600
        and (rit.get("distance") or 0) > 0
    ]

    if selectie:
        uren = sum(
            rit["duration"]
            for rit in selectie
        ) / 3600
        km = sum(
            rit["distance"]
            for rit in selectie
        ) / 1000
        if uren > 0:
            snelheid = float(
                min(36.0, max(18.0, km / uren))
            )

    recent = [
        (rit.get("distance") or 0) / 1000
        for rit in ritten
        if (rit.get("departed_at") or "")[:10] >= grens_42
    ]

    return snelheid, max(recent) if recent else langste


def pas_workout_aan_aan_vorm(dag, tsb, fase, ftp):
    workout = dag.get("workout") or {}
    sleutel = workout.get("sleutel", "")
    zware_sleutels = {
        "sweetspot",
        "drempel",
        "overunder",
        "vo2",
        "klimkracht",
        "tempo",
        "taper",
    }

    if dag.get("type") != "workout" or sleutel not in zware_sleutels:
        return dag

    if tsb < -20:
        vervangende_sleutel = "herstel"
        reden = (
            f"TSB {tsb:+.1f}: zware training vervangen "
            "door actief herstel"
        )
    elif tsb < -10:
        vervangende_sleutel = "duur"
        reden = (
            f"TSB {tsb:+.1f}: zware training vervangen "
            "door rustige duurtraining"
        )
    else:
        return dag

    oorspronkelijk = dag["titel"]
    vervangend = bouw_workout(
        vervangende_sleutel,
        dag["duur_min"],
        fase,
        ftp,
    )

    return {
        **dag,
        "titel": vervangend["naam"],
        "omschrijving": (
            f"{vervangend['omschrijving']} · {reden} "
            f"(oorspronkelijk gepland: {oorspronkelijk})"
        ),
        "duur_min": vervangend["duur_min"],
        "tss": vervangend["tss"],
        "workout": vervangend,
        "vorm_aangepast": True,
        "vorm_reden": reden,
        "oorspronkelijke_titel": oorspronkelijk,
    }


def bouw_volledige_kalender(
    start_datum,
    doel_datum,
    doel_type,
    afstand_km,
    hoogtemeters,
    uren_per_week,
    dagen_per_week,
    lange_rit_dag,
    start_ctl,
    start_atl,
    ftp,
    gem_snelheid=25.0,
    langste_recent_km=0.0,
):
    patroon = trainingspatroon(
        dagen_per_week,
        lange_rit_dag,
    )
    eerste_maandag = start_datum - timedelta(
        days=start_datum.weekday()
    )
    laatste_zondag = doel_datum + timedelta(
        days=6 - doel_datum.weekday()
    )
    totaal_weken = max(
        1,
        ((laatste_zondag - eerste_maandag).days + 1) // 7,
    )
    heeft_klimmen = (
        hoogtemeters >= 1000
        or doel_type == "Klimmen / Bergtocht"
    )

    if afstand_km >= 160 or hoogtemeters >= 2500:
        doel_factor = 1.12
    elif afstand_km >= 110 or hoogtemeters >= 1200:
        doel_factor = 1.05
    else:
        doel_factor = 1.0

    hm_per_km = hoogtemeters / max(afstand_km, 1)
    start_lang = max(
        langste_recent_km,
        0.30 * afstand_km,
    )
    piek_lang = max(start_lang, 0.70 * afstand_km)
    piek_index = max(1, totaal_weken - 3)

    ctl = float(start_ctl)
    atl = float(start_atl)
    weken_data = []

    for week_nr in range(totaal_weken):
        week_maandag = eerste_maandag + timedelta(
            days=week_nr * 7
        )
        week_zondag = week_maandag + timedelta(days=6)
        weken_tot_doel = (
            doel_datum - week_maandag
        ).days // 7

        if week_maandag <= doel_datum <= week_zondag:
            fase = "Taper & Frisheid"
            volume_mult = 0.55
        elif weken_tot_doel == 1:
            fase = "Taper & Frisheid"
            volume_mult = 0.70
        elif weken_tot_doel in (2, 3) and totaal_weken >= 5:
            fase = "Piekfase"
            volume_mult = 1.08 * doel_factor
        elif (week_nr + 1) % 4 == 0 and weken_tot_doel > 2:
            fase = "Herstelweek"
            volume_mult = 0.68
        else:
            progressie = min(
                1.12,
                0.88 + (
                    week_nr / max(1, totaal_weken)
                ) * 0.26,
            )
            fase = (
                "Basisopbouw"
                if week_nr < totaal_weken * 0.45
                else "Specifieke Opbouw"
            )
            volume_mult = progressie * doel_factor

        week_min = uren_per_week * volume_mult * 60
        resterende_dagen = sum(
            1
            for idx, _ in patroon
            if week_maandag + timedelta(days=idx) >= start_datum
        )
        week_min *= resterende_dagen / len(patroon)

        rollen = []
        for idx, rol in patroon:
            dag_datum = week_maandag + timedelta(days=idx)

            if dag_datum < start_datum or dag_datum >= doel_datum:
                continue

            dagen_tot_doel = (
                doel_datum - dag_datum
            ).days

            if dagen_tot_doel == 1:
                rol = "opener"
            elif dagen_tot_doel == 2 and rol in (
                "kw1",
                "kw2",
                "lang",
                "duur_rit",
            ):
                rol = "herstel"

            rollen.append((dag_datum, rol))

        lang_min = 0

        if any(rol == "lang" for _, rol in rollen):
            progress = min(1.0, week_nr / piek_index)
            lang_km = (
                start_lang
                + (piek_lang - start_lang) * progress
            ) * {
                "Herstelweek": 0.6,
                "Taper & Frisheid": 0.5,
            }.get(fase, 1.0)

            lang_min = min(
                lang_km / max(gem_snelheid, 15.0) * 60,
                0.5 * week_min,
                420,
            )
            lang_min = max(
                lang_min,
                min(60, 0.5 * week_min),
            )

        gewichten = {
            "kw1": 1.0,
            "kw2": 1.0,
            "duur_rit": 0.9,
            "duur_wo": 0.8,
            "herstel": 0.5,
            "opener": 0.4,
        }

        grenzen = {
            "kw1": (50, 120),
            "kw2": (50, 120),
            "duur_rit": (60, 240),
            "duur_wo": (45, 120),
            "herstel": (30, 60),
            "opener": (30, 50),
        }

        if fase == "Taper & Frisheid":
            grenzen = {
                "kw1": (40, 60),
                "kw2": (40, 60),
                "duur_rit": (45, 90),
                "duur_wo": (40, 60),
                "herstel": (30, 45),
                "opener": (30, 45),
            }
        elif fase == "Herstelweek":
            grenzen.update({
                "kw1": (45, 90),
                "kw2": (45, 90),
                "duur_rit": (45, 120),
                "duur_wo": (45, 90),
            })

        overig = [
            (d, rol)
            for d, rol in rollen
            if rol != "lang"
        ]
        rest_min = max(
            0.0,
            week_min - lang_min,
        )
        som_gewichten = sum(
            gewichten[rol]
            for _, rol in overig
        ) or 1.0

        minuten = {}

        for d, rol in overig:
            laag, hoog = grenzen[rol]
            waarde = min(
                hoog,
                max(
                    laag,
                    rest_min
                    * gewichten[rol]
                    / som_gewichten,
                ),
            )
            if rol == "duur_rit" and lang_min:
                waarde = min(
                    waarde,
                    0.75 * lang_min,
                )
            minuten[d] = waarde

        totaal_overig = sum(minuten.values())
        if totaal_overig > rest_min * 1.25 and rest_min > 0:
            factor = rest_min * 1.25 / totaal_overig
            minuten = {
                d: max(30, waarde * factor)
                for d, waarde in minuten.items()
            }

        dag_plan = {}

        for d, rol in rollen:
            if rol in ("lang", "duur_rit"):
                m = int(
                    round(
                        (
                            lang_min
                            if rol == "lang"
                            else minuten[d]
                        ) / 5
                    ) * 5
                )
                titel, omschrijving, intensiteit, hm_factor = rit_info(
                    doel_type,
                    fase,
                    rol,
                    ftp,
                    heeft_klimmen,
                )
                km = round(
                    m / 60
                    * gem_snelheid
                    / 5
                ) * 5
                hm = round(
                    km
                    * hm_per_km
                    * hm_factor
                    / 50
                ) * 50

                dag_plan[d] = {
                    "type": "rit",
                    "titel": titel,
                    "omschrijving": omschrijving,
                    "duur_min": m,
                    "tss": round(
                        m / 60
                        * intensiteit ** 2
                        * 100
                    ),
                    "km": km,
                    "hm": hm,
                    "lang": rol == "lang",
                    "workout": None,
                }
            else:
                m = int(
                    round(minuten[d] / 5) * 5
                )
                workout = bouw_workout(
                    workout_sleutel(
                        doel_type,
                        fase,
                        rol,
                        heeft_klimmen,
                        week_nr,
                    ),
                    m,
                    fase,
                    ftp,
                )
                dag_plan[d] = {
                    "type": "workout",
                    "titel": workout["naam"],
                    "omschrijving": workout["omschrijving"],
                    "duur_min": workout["duur_min"],
                    "tss": workout["tss"],
                    "km": 0,
                    "hm": 0,
                    "lang": False,
                    "workout": workout,
                }

        if week_maandag <= doel_datum <= week_zondag:
            doel_uren = max(
                2.0,
                afstand_km
                / max(gem_snelheid * 0.95, 18.0)
                + hoogtemeters / 1500.0,
            )
            dag_plan[doel_datum] = {
                "type": "doel",
                "titel": f"DOELDAG: {doel_type}",
                "omschrijving": (
                    f"{afstand_km} km · "
                    f"{hoogtemeters} hm · "
                    "Focus op voeding & eigen tempo"
                ),
                "duur_min": round(doel_uren * 60),
                "tss": round(
                    doel_uren * 0.76 ** 2 * 100
                ),
                "km": afstand_km,
                "hm": hoogtemeters,
                "lang": False,
                "workout": None,
            }

        dagen_lijst = []
        week_tss = 0
        week_minuten = 0

        for offset in range(7):
            d = (
                week_maandag
                + timedelta(days=offset)
            )

            if d in dag_plan:
                info = dag_plan[d]
                if d >= start_datum:
                    info = pas_workout_aan_aan_vorm(
                        info,
                        ctl - atl,
                        fase,
                        ftp,
                    )
                    dag_plan[d] = info
                dag_tss = info["tss"]
                week_tss += dag_tss
                week_minuten += info["duur_min"]

            elif d < start_datum:
                info = {
                    "type": "verleden",
                    "titel": "Verstreken",
                    "omschrijving": "",
                    "duur_min": 0,
                    "tss": 0,
                    "km": 0,
                    "hm": 0,
                    "lang": False,
                    "workout": None,
                }
                dag_tss = 0

            elif d > doel_datum:
                info = {
                    "type": "na_doel",
                    "titel": "Herstel na doel",
                    "omschrijving": "",
                    "duur_min": 0,
                    "tss": 0,
                    "km": 0,
                    "hm": 0,
                    "lang": False,
                    "workout": None,
                }
                dag_tss = 0

            else:
                info = {
                    "type": "rust",
                    "titel": "Rustdag",
                    "omschrijving": "Volledig herstel",
                    "duur_min": 0,
                    "tss": 0,
                    "km": 0,
                    "hm": 0,
                    "lang": False,
                    "workout": None,
                }
                dag_tss = 0

            tsb = ctl - atl

            if d >= start_datum:
                ctl += (dag_tss - ctl) / 42.0
                atl += (dag_tss - atl) / 7.0

            dagen_lijst.append({
                "datum": d,
                "dag_kort": DAG_KORT[offset],
                "datum_label": d.strftime("%d %b"),
                "is_vandaag": d == start_datum,
                "ctl": round(ctl, 1),
                "tsb": round(tsb, 1),
                **info,
            })

        weken_data.append({
            "week_nr": week_nr + 1,
            "periode": (
                f"{week_maandag.strftime('%d %b')} – "
                f"{week_zondag.strftime('%d %b')}"
            ),
            "fase": fase,
            "week_uren": round(
                week_minuten / 60.0,
                1,
            ),
            "week_tss": week_tss,
            "eind_ctl": round(ctl, 1),
            "eind_tsb": round(ctl - atl, 1),
            "dagen": dagen_lijst,
            "lange_rit_km": max(
                [
                    dag["km"]
                    for dag in dagen_lijst
                    if dag.get("lang")
                ]
                or [0]
            ),
        })

    return weken_data


def plan_controle(
    weken_data,
    doel_datum,
    afstand_km,
    uren_per_week,
    huidig_ctl,
    doel_tsb,
):
    regels = []
    langste = max(
        (
            week["lange_rit_km"]
            for week in weken_data
        ),
        default=0,
    )

    if afstand_km > 0 and langste > 0:
        pct = 100 * langste / afstand_km
        if pct < 55:
            regels.append((
                "let_op",
                f"Met {uren_per_week:.1f} uur per week blijft "
                f"je langste geplande rit rond {langste:.0f} km "
                f"({pct:.0f}% van je doelafstand).",
            ))
        else:
            regels.append((
                "goed",
                f"Je langste geplande rit is {langste:.0f} km "
                f"({pct:.0f}% van je doelafstand): "
                "een goede voorbereiding.",
            ))

    stijgingen = [
        b["eind_ctl"] - a["eind_ctl"]
        for a, b in zip(
            weken_data,
            weken_data[1:],
        )
    ]
    if stijgingen and max(stijgingen) > 8:
        regels.append((
            "let_op",
            "In het plan stijgt je conditie in de "
            f"snelste week met {max(stijgingen):.1f} punten.",
        ))

    if doel_tsb < -5:
        regels.append((
            "let_op",
            f"Je vorm op de doeldag is "
            f"{doel_tsb:+.1f}: je start nog vermoeid.",
        ))
    elif doel_tsb > 15:
        regels.append((
            "info",
            f"Je vorm op de doeldag is "
            f"{doel_tsb:+.1f}: erg fris.",
        ))
    else:
        regels.append((
            "goed",
            f"Je vorm op de doeldag is "
            f"{doel_tsb:+.1f}: "
            "een goede frisheid aan de start.",
        ))

    if len(weken_data) < 6:
        regels.append((
            "let_op",
            f"Het traject is kort "
            f"({len(weken_data)} weken).",
        ))

    return regels


def _download_knop(
    label,
    data,
    bestandsnaam,
    mime,
    key,
):
    for opties in (
        {"width": "stretch", "on_click": "ignore"},
        {"width": "stretch"},
        {},
    ):
        try:
            st.download_button(
                label,
                data=data,
                file_name=bestandsnaam,
                mime=mime,
                key=key,
                **opties,
            )
            return
        except TypeError:
            continue


def _werkout_blok_tekst(segment):
    soort = segment[0]

    if soort == "warmup":
        return (
            "Warming-up",
            f"{round(segment[1] / 60)} min",
            "Warming-up",
        )

    if soort == "cooldown":
        return (
            "Cooling-down",
            f"{round(segment[1] / 60)} min",
            "Cooling-down",
        )

    if soort == "steady":
        percent = round(segment[2] * 100)
        duur = round(segment[1] / 60)
        return (
            f"Z2 · {percent}% FTP",
            f"{duur} min",
            "steady",
        )

    _, reps, on, off, on_p, off_p, cad, _ = segment
    on_min = round(on / 60, 1)
    off_min = round(off / 60, 1)

    return (
        f"{reps}× {on_min:g}/{off_min:g} min",
        f"{round(on_p * 100)}-{round(off_p * 100)}% FTP",
        "interval",
    )


def _workout_kern_html(workout):
    segmenten = workout.get("segmenten") or []
    blokken = []

    for segment in segmenten:
        label, detail, soort = _werkout_blok_tekst(segment)

        if soort == "warmup":
            kleur = "#38bdf8"
        elif soort == "cooldown":
            kleur = "#64748b"
        elif soort == "steady":
            kleur = "#22c55e"
        elif soort == "interval":
            kleur = "#f97316"
        else:
            kleur = "#94a3b8"

        blokken.append(
            f"""
            <div class="workout-blok"
                 style="border-left:3px solid {kleur};">
                <div class="workout-blok-label">{label}</div>
                <div class="workout-blok-detail">{detail}</div>
            </div>
            """
        )

    return (
        '<div class="workout-profile">'
        + "".join(blokken)
        + "</div>"
    )


def _ics_escape(tekst):
    tekst = str(tekst or "")
    tekst = tekst.replace("\\", "\\\\")
    tekst = tekst.replace("\r\n", "\n").replace("\r", "\n")
    tekst = tekst.replace("\n", "\\n")
    tekst = tekst.replace(",", "\\,")
    tekst = tekst.replace(";", "\\;")
    return tekst


def _ics_fold(regel, max_bytes=75):
    gevouwen = []
    huidige_regel = ""
    huidige_bytes = 0

    for teken in regel:
        teken_bytes = len(teken.encode("utf-8"))

        if huidige_regel and huidige_bytes + teken_bytes > max_bytes:
            gevouwen.append(huidige_regel)
            huidige_regel = " " + teken
            huidige_bytes = 1 + teken_bytes
        else:
            huidige_regel += teken
            huidige_bytes += teken_bytes

    if huidige_regel:
        gevouwen.append(huidige_regel)

    return gevouwen


def _ics_datetime(datum):
    return datum.strftime("%Y%m%d")


def _ftp_percentage(fractie):
    return f"{round(float(fractie) * 100)}% FTP"


def _beschrijf_ics_workout(workout):
    regels = []
    segmenten = workout.get("segmenten") or []

    for nummer, segment in enumerate(segmenten, start=1):
        soort = segment[0]

        if soort == "warmup":
            _, seconden, laag, hoog = segment
            regels.append(
                f"{nummer}. Warming-up — {seconden / 60:.0f} min, "
                f"{_ftp_percentage(laag)} naar "
                f"{_ftp_percentage(hoog)}"
            )

        elif soort == "cooldown":
            _, seconden, hoog, laag = segment
            regels.append(
                f"{nummer}. Cooling-down — {seconden / 60:.0f} min, "
                f"{_ftp_percentage(hoog)} naar "
                f"{_ftp_percentage(laag)}"
            )

        elif soort == "steady":
            _, seconden, vermogen, cadans, tekst = segment
            regel = (
                f"{nummer}. Duurblok — {seconden / 60:.0f} min "
                f"op {_ftp_percentage(vermogen)}"
            )
            if cadans:
                regel += f", {cadans} rpm"
            if tekst:
                regel += f" — {tekst}"
            regels.append(regel)

        elif soort == "intervals":
            (
                _,
                herhalingen,
                aan_seconden,
                herstel_seconden,
                aan_vermogen,
                herstel_vermogen,
                cadans,
                tekst,
            ) = segment[:8]

            regel = (
                f"{nummer}. Intervallen — {herhalingen} × "
                f"{aan_seconden / 60:g} min op "
                f"{_ftp_percentage(aan_vermogen)}; "
                f"{herstel_seconden / 60:g} min herstel op "
                f"{_ftp_percentage(herstel_vermogen)}"
            )
            if cadans:
                regel += f"; cadans {cadans} rpm"
            if tekst:
                regel += f" — {tekst}"
            regels.append(regel)

    return regels


def _beschrijving_voor_agenda(dag):
    if dag["type"] == "workout":
        workout = dag.get("workout") or {}
        regels = [
            "TRAINING",
            f"Geschatte totale duur: {dag.get('duur_min', 0)} min",
            f"Geschatte belasting: {dag.get('tss', 0)} TSS",
        ]

        if workout.get("if") is not None:
            regels.append(
                f"Intensiteitsfactor (IF): {workout['if']:.2f}"
            )

        workoutblokken = _beschrijf_ics_workout(workout)
        if workoutblokken:
            regels.extend([
                "",
                "VOLLEDIGE WORKOUTBLOKKEN:",
                *workoutblokken,
            ])

        regels.extend([
            "",
            "Tip: zet je fiets en materiaal klaar en open "
            "de workout voor de geplande trainingsdag.",
        ])

        if dag.get("vorm_aangepast"):
            regels.extend([
                "",
                "Vormaanpassing: "
                f"{dag.get('vorm_reden', 'Training aangepast aan je vorm')}",
            ])

        return "\n".join(regels)

    if dag["type"] == "rit":
        regels = [
            "BUITENRIT",
            f"Geschatte totale duur: {dag.get('duur_min', 0)} min",
            f"Geschatte belasting: {dag.get('tss', 0)} TSS",
            f"Geschatte afstand: {dag.get('km', 0):.0f} km",
        ]

        if dag.get("hm"):
            regels.append(
                f"Geschatte hoogtemeters: {dag['hm']:.0f} hm"
            )

        regels.extend([
            "",
            "Tip: controleer vooraf je route, weer en materiaal "
            "en vertrek op tijd.",
        ])

        return "\n".join(regels)

    if dag["type"] == "doel":
        return "\n".join([
            "DOELDAG",
            dag.get("omschrijving") or "",
            f"Geschatte totale duur: {dag.get('duur_min', 0)} min",
            f"Geschatte belasting: {dag.get('tss', 0)} TSS",
            "",
            "Tip: leg je materiaal klaar en vertrek op tijd.",
        ])

    return dag.get("omschrijving") or ""


def _maak_ics(weken_data):
    regels = [
        "BEGIN:VCALENDAR",
        "VERSION:2.0",
        "PRODID:-//ApexVeloData//Trainingsplan//NL",
        "CALSCALE:GREGORIAN",
        "METHOD:PUBLISH",
        "X-WR-CALNAME:ApexVeloData trainingsplan",
    ]

    uid_counter = 0
    export_timestamp = datetime.now(timezone.utc).strftime(
        "%Y%m%dT%H%M%SZ"
    )

    for week in weken_data:
        for dag in week["dagen"]:
            if dag["type"] not in ("workout", "rit", "doel"):
                continue

            uid_counter += 1
            datum = dag["datum"]
            eind_datum = datum + timedelta(days=1)

            if dag["type"] == "workout":
                prefix = "Workout"
            elif dag["type"] == "rit":
                prefix = "Buitenrit"
            else:
                prefix = "Doel"

            titel = dag["titel"]
            omschrijving = _beschrijving_voor_agenda(dag)

            regels.extend([
                "BEGIN:VEVENT",
                (
                    f"UID:apexvelodata-{datum:%Y%m%d}-"
                    f"{uid_counter}@apexvelodata"
                ),
                f"DTSTAMP:{export_timestamp}",
                f"DTSTART;VALUE=DATE:{_ics_datetime(datum)}",
                f"DTEND;VALUE=DATE:{_ics_datetime(eind_datum)}",
                f"SUMMARY:{_ics_escape(prefix + ': ' + titel)}",
                f"DESCRIPTION:{_ics_escape(omschrijving)}",
                "STATUS:CONFIRMED",
                "TRANSP:TRANSPARENT",
                "END:VEVENT",
            ])

    regels.append("END:VCALENDAR")

    gevouwen_regels = []
    for regel in regels:
        gevouwen_regels.extend(_ics_fold(regel))

    return ("\r\n".join(gevouwen_regels) + "\r\n").encode("utf-8")


def toon_trainingsplan_sectie(
    huidig_ctl,
    huidig_atl,
    ftp,
    ritten=None,
):
    st.markdown(
        _html(
            """
            <div class="uitleg-balk">
                <strong style="color:#60a5fa;">DOEL &amp; AGENDA</strong>
                &nbsp;—&nbsp; Kies je doel, afstand, hoogtemeters en trainingsbeschikbaarheid.
            </div>
            """
        ),
        unsafe_allow_html=True,
    )

    bestaand_doel = lees_doel(verlopen_toestaan=True)

    if "plan_gegenereerd" not in st.session_state:
        st.session_state["plan_gegenereerd"] = (
            bestaand_doel is not None
        )

    doel_opties = [
        "Granfondo / Lange toertocht",
        "Klimmen / Bergtocht",
        "Snelheid / Criterium",
        "Algemene conditieopbouw",
    ]

    st.session_state.setdefault(
        "plan_doel_type",
        bestaand_doel.get("type")
        if bestaand_doel
        else doel_opties[0],
    )
    st.session_state.setdefault(
        "plan_afstand_km",
        int(round(float(bestaand_doel["afstand_km"])))
        if bestaand_doel
        else 150,
    )
    st.session_state.setdefault(
        "plan_hoogtemeters",
        int(round(float(bestaand_doel["hoogtemeters"])))
        if bestaand_doel
        else 2200,
    )
    st.session_state.setdefault(
        "plan_dagen_week",
        4,
    )
    st.session_state.setdefault(
        "plan_lange_rit_dag",
        "Zaterdag",
    )

    if "plan_uren_week" not in st.session_state:
        st.session_state["plan_uren_week"] = (
            float(bestaand_doel["uren_week"])
            if bestaand_doel
            else 7.0
        )

    if "plan_doel_datum" not in st.session_state:
        try:
            opgeslagen_datum = (
                date.fromisoformat(
                    bestaand_doel["datum"]
                )
                if bestaand_doel
                else date.today() + timedelta(days=56)
            )
        except (KeyError, TypeError, ValueError):
            opgeslagen_datum = (
                date.today() + timedelta(days=56)
            )

        st.session_state["plan_doel_datum"] = max(
            opgeslagen_datum,
            date.today() + timedelta(days=7),
        )

    with st.container(border=True):
        c1, c2, c3, c4, c5, c6 = st.columns(
            [1.7, 0.8, 0.9, 1.1, 0.8, 0.8]
        )

        with c1:
            doel_type = st.selectbox(
                "Type doel",
                doel_opties,
                key="plan_doel_type",
            )
        with c2:
            afstand_km = st.number_input(
                "Afstand (km)",
                min_value=20,
                max_value=400,
                step=10,
                key="plan_afstand_km",
            )
        with c3:
            hoogtemeters = st.number_input(
                "Hoogtemeters (hm)",
                min_value=0,
                max_value=6000,
                step=100,
                key="plan_hoogtemeters",
            )
        with c4:
            doel_datum = st.date_input(
                "Doeldatum",
                min_value=date.today() + timedelta(days=7),
                key="plan_doel_datum",
            )
        with c5:
            uren_per_week = st.number_input(
                "Uren / week",
                min_value=3.0,
                max_value=25.0,
                step=0.5,
                key="plan_uren_week",
            )
        with c6:
            dagen_per_week = st.number_input(
                "Dagen / week",
                min_value=2,
                max_value=7,
                step=1,
                key="plan_dagen_week",
            )

        d1, d2, d3 = st.columns([1.1, 3.0, 1.3])

        with d1:
            lange_rit_dag = st.selectbox(
                "Dag van de lange rit",
                ["Zaterdag", "Zondag"],
                key="plan_lange_rit_dag",
            )
        with d2:
            st.caption(
                "Weekdagen zijn workouts "
                "(downloadbaar als .zwo), "
                "weekenddagen zijn buitenritten."
            )
        with d3:
            knoptekst = (
                "Doel bijwerken & agenda genereren"
                if bestaand_doel
                else "Genereer agenda"
            )

            if st.button(
                knoptekst,
                type="primary",
                width="stretch",
            ):
                bewaar_doel(
                    doel_type,
                    afstand_km,
                    hoogtemeters,
                    doel_datum,
                    uren_per_week,
                )
                st.session_state["plan_gegenereerd"] = True
                st.session_state["plan_melding"] = (
                    "Doel opgeslagen. "
                    "De trainingsagenda is gegenereerd."
                )

    if not st.session_state["plan_gegenereerd"]:
        return

    if st.session_state.get("plan_melding"):
        st.success(
            st.session_state.pop("plan_melding")
        )

    gem_snelheid, langste_recent = schat_rijgegevens(
        ritten
    )

    weken_data = bouw_volledige_kalender(
        start_datum=date.today(),
        doel_datum=doel_datum,
        doel_type=doel_type,
        afstand_km=afstand_km,
        hoogtemeters=hoogtemeters,
        uren_per_week=uren_per_week,
        dagen_per_week=dagen_per_week,
        lange_rit_dag=lange_rit_dag,
        start_ctl=huidig_ctl,
        start_atl=huidig_atl,
        ftp=ftp,
        gem_snelheid=gem_snelheid,
        langste_recent_km=langste_recent,
    )

    toon_uitvoeringsoverzicht(
        weken_data,
        ritten or [],
        ftp,
    )

    laatste_week = weken_data[-1]
    doel_dag = next(
        (
            dag
            for dag in laatste_week["dagen"]
            if dag["datum"] == doel_datum
        ),
        None,
    )
    doel_ctl = (
        doel_dag["ctl"]
        if doel_dag
        else laatste_week["eind_ctl"]
    )
    doel_tsb = (
        doel_dag["tsb"]
        if doel_dag
        else laatste_week["eind_tsb"]
    )

    alle_dagen = [
        dag
        for week in weken_data
        for dag in week["dagen"]
    ]
    workouts = [
        dag
        for dag in alle_dagen
        if dag["type"] == "workout"
    ]
    ritten_plan = [
        dag
        for dag in alle_dagen
        if dag["type"] == "rit"
    ]
    langste_plan = max(
        (
            week["lange_rit_km"]
            for week in weken_data
        ),
        default=0,
    )

    st.subheader("Trainingsplan")

    k = st.columns(4)
    k[0].metric(
        "Trajectduur",
        f"{len(weken_data)} weken",
    )
    k[1].metric(
        "Planvolume",
        f"{sum(week['week_uren'] for week in weken_data):.1f} uur",
    )
    k[2].metric(
        "Verwachte CTL",
        f"{doel_ctl:.1f}",
    )
    k[3].metric(
        "Vorm op doeldag",
        f"{doel_tsb:+.1f}",
    )

    k2 = st.columns(4)
    k2[0].metric(
        "Langste geplande rit",
        f"{langste_plan:.0f} km",
    )
    k2[1].metric(
        "Workouts",
        len(workouts),
    )
    k2[2].metric(
        "Buitenritten",
        len(ritten_plan),
    )

    with k2[3]:
        alle_zwo = [
            (
                veilige_bestandsnaam(
                    dag["datum"],
                    dag["titel"],
                ),
                naar_zwo(
                    dag["workout"],
                    beschrijving=(
                        f"{dag['omschrijving']} "
                        f"| {doel_type}"
                    ),
                ),
            )
            for dag in workouts
        ]

        if alle_zwo:
            _download_knop(
                f"⬇ Download alle "
                f"{len(alle_zwo)} workouts (.zip)",
                maak_zip(alle_zwo),
                "apexvelodata_workouts.zip",
                "application/zip",
                "zwo_alles",
            )

        _download_knop(
            "📅 Download agenda (.ics)",
            _maak_ics(weken_data),
            "apexvelodata_trainingsplan.ics",
            "text/calendar",
            "calendar_all",
        )

        if st.button(
            "🔄 Synchroniseer Google Agenda",
            key="sync_google_trainingsplan",
            width="stretch",
        ):
            with st.spinner(
                "Trainingsplan synchroniseren met Google Agenda..."
            ):
                resultaat = synchroniseer_plan_met_google_agenda()

            if resultaat["ok"]:
                st.success(
                    f'{resultaat["aangemaakt"]} nieuw, '
                    f'{resultaat["bijgewerkt"]} bijgewerkt, '
                    f'{resultaat["verwijderd"]} verwijderd.'
                )
            else:
                st.error(
                    "Google Agenda synchroniseren is mislukt: "
                    f'{resultaat["fout"]}'
                )

    regels = plan_controle(
        weken_data,
        doel_datum,
        afstand_km,
        uren_per_week,
        huidig_ctl,
        doel_tsb,
    )
    regels.append((
        "info",
        "Vormsturing: zware workouts worden bij "
        "een voorspelde TSB onder −10 vervangen door "
        "duurtraining en onder −20 door actief herstel.",
    ))

    kleuren = {
        "goed": "🟢",
        "info": "🔵",
        "let_op": "🟠",
    }

    for status, tekst in regels:
        st.markdown(
            f"{kleuren[status]} {tekst}"
        )

    st.markdown(
        """
        <style>
        .kal-week-header {
            background:#111827;
            border:1px solid #1e293b;
            border-left:3px solid #3b82f6;
            border-radius:8px;
            padding:.5rem .9rem;
            margin:.95rem 0 .45rem;
            display:flex;
            justify-content:space-between;
            align-items:center;
            flex-wrap:wrap;
            gap:.5rem;
        }
        .fase-badge {
            font-size:.70rem;
            font-weight:700;
            padding:.15rem .55rem;
            border-radius:999px;
            border:1px solid;
            margin-left:.5rem;
            text-transform:uppercase;
            letter-spacing:.05em;
        }
        .kal-dag {
            background:#0f1624;
            border:1px solid #1e293b;
            border-radius:10px;
            padding:.55rem .65rem;
            min-height:180px;
            display:flex;
            flex-direction:column;
            justify-content:space-between;
            margin-bottom:.35rem;
        }
        .kal-dag.workout {
            background:linear-gradient(180deg,#152238 0%,#10192b 100%);
            border-color:#263a5e;
        }
        .kal-dag.rit {
            background:linear-gradient(180deg,#12261f 0%,#0f1b1a 100%);
            border-color:#1f4a3a;
        }
        .kal-dag.doel {
            background:linear-gradient(180deg,#2a2210 0%,#1a160c 100%);
            border:1px solid #eab308;
        }
        .kal-dag.rust {
            background:#0c121e;
            border-color:#172033;
        }
        .kal-dag.gedimd {
            background:#0a0f18;
            border-color:#131b2b;
            opacity:.55;
        }
        .kal-dag-top {
            display:flex;
            justify-content:space-between;
            align-items:center;
            font-size:.70rem;
            margin-bottom:.3rem;
            gap:.25rem;
        }
        .kal-tss {
            background:#1e293b;
            color:#93c5fd;
            font-size:.65rem;
            font-weight:700;
            padding:.1rem .38rem;
            border-radius:5px;
            white-space:nowrap;
        }
        .kal-titel {
            color:#f8fafc;
            font-size:.77rem;
            font-weight:700;
            line-height:1.25;
            margin-bottom:.25rem;
        }
        .kal-omschr {
            color:#94a3b8;
            font-size:.69rem;
            line-height:1.3;
            flex-grow:1;
        }
        .kal-footer {
            color:#60a5fa;
            font-size:.71rem;
            font-weight:700;
            margin-top:.35rem;
        }
        .workout-profile {
            display:flex;
            gap:.18rem;
            width:100%;
            min-height:35px;
            margin:.35rem 0;
            overflow:hidden;
        }
        .workout-blok {
            flex:1 1 0;
            min-width:0;
            background:#0b1220;
            border-radius:4px;
            padding:.25rem .20rem;
        }
        .workout-blok-label {
            color:#e2e8f0;
            font-size:.55rem;
            line-height:1.15;
            font-weight:700;
            white-space:normal;
        }
        .workout-blok-detail {
            color:#94a3b8;
            font-size:.52rem;
            margin-top:.12rem;
            line-height:1.15;
        }
        .soort-badge {
            font-size:.6rem;
            font-weight:800;
            letter-spacing:.06em;
            border-radius:4px;
            padding:.05rem .35rem;
            display:inline-block;
            margin-bottom:.25rem;
            width:fit-content;
        }
        .soort-badge.w {
            color:#bfdbfe;
            background:#1e3a8a66;
        }
        .soort-badge.r {
            color:#86efac;
            background:#14532d66;
        }
        div[data-testid="stDownloadButton"] button {
            background:#1e293b !important;
            border:1px solid #475569 !important;
            color:#f8fafc !important;
            font-weight:700 !important;
        }
        div[data-testid="stDownloadButton"] button p,
        div[data-testid="stDownloadButton"] button * {
            color:#f8fafc !important;
        }
        div[data-testid="stDownloadButton"] button:hover {
            background:#334155 !important;
            border-color:#60a5fa !important;
        }
        </style>
        """,
        unsafe_allow_html=True,
    )

    fase_filter = st.selectbox(
        "Filter op trainingsfase",
        ["Alle weken"] + list(
            dict.fromkeys(
                week["fase"]
                for week in weken_data
            )
        ),
        key="kalender_fase_filter",
    )

    fase_kleuren = {
        "Basisopbouw": "#38bdf8",
        "Specifieke Opbouw": "#3b82f6",
        "Herstelweek": "#22c55e",
        "Piekfase": "#f97316",
        "Taper & Frisheid": "#eab308",
    }

    for week in weken_data:
        if (
            fase_filter != "Alle weken"
            and week["fase"] != fase_filter
        ):
            continue

        fase_kleur = fase_kleuren.get(
            week["fase"],
            "#60a5fa",
        )

        aantal_workouts = sum(
            dag["type"] == "workout"
            for dag in week["dagen"]
        )
        aantal_ritten = sum(
            dag["type"] == "rit"
            for dag in week["dagen"]
        )

        lang_txt = (
            f" · Lange rit: "
            f"<strong style='color:#f8fafc;'>"
            f"{week['lange_rit_km']:.0f} km"
            f"</strong>"
            if week["lange_rit_km"]
            else ""
        )

        st.markdown(
            _html(
                f"""
                <div class="kal-week-header">
                    <div>
                        <span style="color:#f8fafc;
                                     font-weight:800;
                                     font-size:.9rem;">
                            Week {week['week_nr']} · {week['periode']}
                        </span>
                        <span class="fase-badge"
                              style="color:{fase_kleur};
                                     border-color:{fase_kleur}55;
                                     background:{fase_kleur}18;">
                            {week['fase']}
                        </span>
                    </div>
                    <div style="color:#94a3b8;
                                font-size:.78rem;">
                        {aantal_workouts} workouts ·
                        {aantal_ritten} ritten
                        {lang_txt} ·
                        Volume:
                        <strong style="color:#f8fafc;">
                            {week['week_uren']:.1f} uur
                        </strong>
                        · Belasting:
                        <strong style="color:#f8fafc;">
                            {week['week_tss']} TSS
                        </strong>
                        · Eind-CTL:
                        <strong style="color:#60a5fa;">
                            {week['eind_ctl']:.1f}
                        </strong>
                        · Vorm:
                        <strong style="color:#eab308;">
                            {week['eind_tsb']:+.1f}
                        </strong>
                    </div>
                </div>
                """
            ),
            unsafe_allow_html=True,
        )

        for kolom, dag in zip(
            st.columns(7),
            week["dagen"],
        ):
            with kolom:
                top = (
                    f"{dag['dag_kort']} "
                    f"{dag['datum_label']}"
                )
                if dag["is_vandaag"]:
                    top += " · VANDAAG"

                if dag["type"] == "doel":
                    kaart = f"""
                    <div class="kal-dag doel">
                        <div class="kal-dag-top">
                            <span style="color:#facc15;
                                         font-weight:800;">
                                {top}
                            </span>
                            <span class="kal-tss"
                                  style="background:#eab30833;
                                         color:#fde047;">
                                {dag['tss']} TSS
                            </span>
                        </div>
                        <div class="kal-titel"
                             style="color:#fef08a;">
                            🏆 {dag['titel']}
                        </div>
                        <div class="kal-omschr">
                            {dag['omschrijving']}
                        </div>
                        <div class="kal-footer"
                             style="color:#fde047;">
                            {formatteer_duur(dag['duur_min'])}
                        </div>
                    </div>
                    """

                elif dag["type"] in ("workout", "rit"):
                    is_workout = (
                        dag["type"] == "workout"
                    )

                    badge = (
                        '<span class="soort-badge w">'
                        '🏠 WORKOUT</span>'
                        if is_workout
                        else '<span class="soort-badge r">'
                        '🚴 BUITENRIT</span>'
                    )

                    vorm_badge = (
                        '<span class="soort-badge w">'
                        '⚡ VORMAANPASSING</span>'
                        if dag.get("vorm_aangepast")
                        else ""
                    )

                    workout_profile = ""
                    if is_workout:
                        workout_profile = _workout_kern_html(
                            dag["workout"]
                        )

                    voet = (
                        formatteer_duur(dag["duur_min"])
                        if is_workout
                        else (
                            f"{formatteer_duur(dag['duur_min'])}"
                            f" · {dag['km']:.0f} km"
                            f" · {dag['hm']:.0f} hm"
                        )
                    )

                    kaart = f"""
                    <div class="kal-dag {dag['type']}">
                        <div class="kal-dag-top">
                            <span style="color:#93c5fd;
                                         font-weight:700;">
                                {top}
                            </span>
                            <span class="kal-tss">
                                {dag['tss']} TSS
                            </span>
                        </div>
                        {badge}
                        {vorm_badge}
                        <div class="kal-titel">
                            {dag['titel']}
                        </div>
                        {workout_profile}
                        <div class="kal-omschr">
                            {dag['omschrijving']}
                        </div>
                        <div class="kal-footer">
                            {voet}
                        </div>
                    </div>
                    """

                elif dag["type"] in (
                    "verleden",
                    "na_doel",
                ):
                    kaart = f"""
                    <div class="kal-dag gedimd">
                        <div class="kal-dag-top">
                            <span>{top}</span>
                        </div>
                        <div class="kal-omschr"
                             style="margin-top:.4rem;">
                            {dag['titel']}
                        </div>
                        <div class="kal-footer">
                            {dag.get('omschrijving', '')}
                        </div>
                    </div>
                    """

                else:
                    kaart = f"""
                    <div class="kal-dag rust">
                        <div class="kal-dag-top">
                            <span style="color:#64748b;
                                         font-weight:700;">
                                {top}
                            </span>
                        </div>
                        <div class="kal-titel"
                             style="color:#94a3b8;">
                            {dag['titel']}
                        </div>
                        <div class="kal-omschr">
                            {dag['omschrijving']}
                        </div>
                    </div>
                    """

                st.markdown(
                    _html(kaart),
                    unsafe_allow_html=True,
                )

                if dag["type"] == "workout":
                    zwo = naar_zwo(
                        dag["workout"],
                        beschrijving=(
                            f"{dag['omschrijving']} "
                            f"| {doel_type}"
                        ),
                    )
                    _download_knop(
                        "⬇ Download .zwo",
                        zwo,
                        veilige_bestandsnaam(
                            dag["datum"],
                            dag["titel"],
                        ),
                        "application/xml",
                        f"zwo_{dag['datum']:%Y%m%d}",
                    )

        week_zwo = [
            (
                veilige_bestandsnaam(
                    dag["datum"],
                    dag["titel"],
                ),
                naar_zwo(
                    dag["workout"],
                    beschrijving=(
                        f"{dag['omschrijving']} "
                        f"| {doel_type}"
                    ),
                ),
            )
            for dag in week["dagen"]
            if dag["type"] == "workout"
        ]

        if len(week_zwo) > 1:
            kolom, _ = st.columns([1.3, 3.7])

            with kolom:
                _download_knop(
                    f"⬇ Download "
                    f"{len(week_zwo)} workouts (.zip)",
                    maak_zip(week_zwo),
                    f"week_{week['week_nr']}_workouts.zip",
                    "application/zip",
                    f"zwo_week_{week['week_nr']}",
                )


def toon_coach_pagina(
    ritten,
    atleet_gegevens,
):
    injecteer_analyse_css()

    if not ritten:
        st.info(
            "Geen ritten beschikbaar "
            "om te analyseren."
        )
        return

    st.markdown(
        '<div class="coach-kicker">COACH</div>',
        unsafe_allow_html=True,
    )
    st.markdown(
        '<div class="coach-titel">'
        'Doel &amp; trainingsagenda'
        '</div>',
        unsafe_allow_html=True,
    )

    ftp = atleet_gegevens.get("ftp", 250)
    gewicht = atleet_gegevens.get("gewicht", 75)

    huidig_ctl, huidig_atl, huidig_tsb = (
        bereken_huidige_vorm(ritten, ftp)
    )

    status_tekst, status_kleur = vorm_status_label(
        huidig_tsb
    )
    w_per_kg = (
        ftp / gewicht
        if gewicht > 0
        else 0
    )
    teken = "+" if huidig_tsb > 0 else ""

    k1, k2, k3, k4 = st.columns(4)

    with k1:
        st.markdown(
            _html(
                f"""
                <div class="kpi-kaart">
                    <div class="kpi-label">
                        ⚡ Vorm nu (TSB)
                    </div>
                    <div class="kpi-waarde"
                         style="color:{status_kleur};">
                        {teken}{huidig_tsb:.1f}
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
        st.markdown(
            _html(
                f"""
                <div class="kpi-kaart">
                    <div class="kpi-label">
                        📈 Conditie (CTL)
                    </div>
                    <div class="kpi-waarde">
                        {huidig_ctl:.1f}
                    </div>
                    <div class="kpi-sub">
                        startpunt van je plan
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
                        {huidig_atl:.1f}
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
        st.markdown(
            _html(
                f"""
                <div class="kpi-kaart">
                    <div class="kpi-label">
                        🚴 FTP
                    </div>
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

    toon_trainingsplan_sectie(
        huidig_ctl,
        huidig_atl,
        ftp,
        ritten,
    )