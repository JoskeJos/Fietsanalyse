"""
Gestructureerde workouts (opbouw uit blokken) en export naar het Zwift-formaat (.zwo).

Segmenten (vermogens als fractie van je FTP, tijden in seconden):
  ("warmup",   sec, p_laag, p_hoog)
  ("steady",   sec, p, cadans|None, tekst)
  ("intervals", herhalingen, on_sec, off_sec, on_p, off_p, cadans_on|None, tekst)
  ("cooldown", sec, p_hoog, p_laag)
"""
import io
import re
import unicodedata
import zipfile
from xml.sax.saxutils import escape, quoteattr

NIVEAU = {"Basisopbouw": 0, "Specifieke Opbouw": 1, "Piekfase": 2}


def _past(rest_min, blok, rust, min_reps=2, max_reps=4):
    reps = max(min_reps, min(max_reps, int(rest_min // (blok + rust))))
    if reps * (blok + rust) > rest_min:
        blok = max(5, int(rest_min / reps - rust))
    return reps, blok


def _duur_sec(segmenten):
    totaal = 0
    for s in segmenten:
        if s[0] in ("warmup", "steady", "cooldown"):
            totaal += s[1]
        else:
            totaal += s[1] * (s[2] + s[3])
    return int(totaal)


def _reeks(segmenten):
    uit = []

    for s in segmenten:
        if s[0] in ("warmup", "cooldown"):
            _, sec, a, b = s
            stappen = 6
            for i in range(stappen):
                uit.append((sec / stappen, a + (b - a) * (i + 0.5) / stappen))
        elif s[0] == "steady":
            uit.append((s[1], s[2]))
        else:
            _, reps, on, off, p_on, p_off = s[:6]
            uit += [(on, p_on), (off, p_off)] * reps

    return uit


def intensiteit_en_tss(segmenten):
    reeks = _reeks(segmenten)
    totaal = sum(t for t, _ in reeks) or 1.0
    if_waarde = (
        sum(t * p ** 4 for t, p in reeks) / totaal
    ) ** 0.25
    return (
        round(if_waarde, 2),
        round(totaal / 3600 * if_waarde ** 2 * 100),
    )


def _w(ftp, p, marge=0.03):
    return (
        f"{int(round(ftp * p * (1 - marge)))}-"
        f"{int(round(ftp * p * (1 + marge)))} W"
    )


def beschrijf(segmenten, ftp):
    delen = []

    for s in segmenten:
        if s[0] == "warmup":
            delen.append(f"{s[1] // 60}' warm")
        elif s[0] == "cooldown":
            delen.append(f"{s[1] // 60}' uit")
        elif s[0] == "steady":
            cad = f", {s[3]} rpm" if s[3] else ""
            delen.append(
                f"{round(s[1] / 60)}' @ "
                f"{_w(ftp, s[2])}{cad}"
            )
        else:
            _, reps, on, off, p_on, p_off, cad = s[:7]
            cad_t = f", {cad} rpm" if cad else ""
            delen.append(
                f"{reps}×{round(on / 60, 1):g}' @ "
                f"{_w(ftp, p_on)}{cad_t} "
                f"(rust {round(off / 60, 1):g}')"
            )

    return " · ".join(delen)


def bouw_workout(sleutel, duur_min, fase, ftp):
    duur_min = max(30, int(duur_min))
    wu = 10 if duur_min >= 50 else 6
    cd = 5 if duur_min >= 40 else 3
    rest = duur_min - wu - cd
    niveau = NIVEAU.get(fase, 0)

    seg = [("warmup", wu * 60, 0.40, 0.65)]
    kern = []
    naam = "Training"
    steady_p = 0.62

    if sleutel == "herstel":
        naam = "Actief herstel"
        seg = [("warmup", 300, 0.40, 0.50)]
        kern = [
            (
                "steady",
                (duur_min - 8) * 60,
                0.50,
                None,
                "Rustig draaien, zonder druk",
            )
        ]
        cd = 3
        steady_p = 0.50

    elif sleutel == "duur":
        naam = "Duurtraining Z2"
        kern = [
            (
                "steady",
                rest * 60,
                0.68,
                None,
                "Constant Z2: je kunt nog praten",
            )
        ]
        steady_p = 0.68

    elif sleutel == "duur_cadans":
        naam = "Cadanswerk Z2"
        n = 4
        voor = max(0, rest - n * 5)
        if voor:
            kern.append(
                (
                    "steady",
                    voor * 60,
                    0.68,
                    None,
                    "Constant Z2",
                )
            )
        kern.append(
            (
                "intervals",
                n,
                120,
                180,
                0.70,
                0.62,
                100,
                "Snelle benen: 100 rpm of meer",
            )
        )

    elif sleutel == "sweetspot":
        blok = (10, 15, 20)[niveau]
        reps, blok = _past(rest, blok, 5, 2, 4)
        naam = f"Sweet Spot {reps}×{blok}'"
        kern = [
            (
                "intervals",
                reps,
                blok * 60,
                300,
                0.91,
                0.55,
                None,
                "Sweet Spot: stevig maar beheerst",
            )
        ]

    elif sleutel == "drempel":
        blok = (8, 10, 12)[niveau]
        reps, blok = _past(rest, blok, 5, 2, 4)
        naam = f"Drempel {reps}×{blok}'"
        kern = [
            (
                "intervals",
                reps,
                blok * 60,
                300,
                1.00,
                0.55,
                None,
                "Op FTP: gelijkmatig vermogen",
            )
        ]

    elif sleutel == "overunder":
        nb = max(2, min(3, rest // 17))
        naam = f"Over/Under {nb}×12'"
        for i in range(nb):
            kern.append(
                (
                    "intervals",
                    4,
                    120,
                    60,
                    0.95,
                    1.05,
                    None,
                    "2' net onder FTP, 1' net erboven",
                )
            )
            if i < nb - 1:
                kern.append(
                    (
                        "steady",
                        300,
                        0.55,
                        None,
                        "Rustig uitrijden",
                    )
                )

    elif sleutel == "vo2":
        reps = max(4, min(6, rest // 6))
        naam = f"VO2max {reps}×3'"
        kern = [
            (
                "intervals",
                reps,
                180,
                180,
                (1.10, 1.15, 1.18)[niveau],
                0.50,
                None,
                "Hard maar controleerbaar: 3 minuten vol",
            )
        ]

    elif sleutel == "klimkracht":
        blok = (6, 8, 8)[niveau]
        reps, blok = _past(rest, blok, 4, 3, 4)
        naam = f"Klimkracht {reps}×{blok}' (60 rpm)"
        kern = [
            (
                "intervals",
                reps,
                blok * 60,
                240,
                0.88,
                0.55,
                60,
                "Zware versnelling, lage cadans",
            )
        ]

    elif sleutel == "tempo":
        blok = (15, 20, 25)[niveau]
        reps, blok = _past(rest, blok, 5, 2, 3)
        naam = f"Tempo {reps}×{blok}'"
        kern = [
            (
                "intervals",
                reps,
                blok * 60,
                300,
                0.80,
                0.55,
                None,
                "Strak tempo, jezelf sparen",
            )
        ]

    elif sleutel == "taper":
        naam = "Scherpte-prikkels 3×2'"
        voor = max(0, rest - 15)
        if voor:
            kern.append(
                (
                    "steady",
                    voor * 60,
                    0.65,
                    None,
                    "Rustig Z2",
                )
            )
        kern.append(
            (
                "intervals",
                3,
                120,
                180,
                1.00,
                0.55,
                None,
                "Kort en scherp op FTP",
            )
        )
        steady_p = 0.60

    else:
        naam = "Opener 2×3'"
        voor = max(0, rest - 12)
        if voor:
            kern.append(
                (
                    "steady",
                    voor * 60,
                    0.62,
                    None,
                    "Rustig Z2",
                )
            )
        kern.append(
            (
                "intervals",
                2,
                180,
                180,
                0.95,
                0.55,
                None,
                "Benen wakker maken, niet vermoeien",
            )
        )
        steady_p = 0.60

    seg += kern
    verschil = (
        duur_min * 60
        - (_duur_sec(seg) + cd * 60)
    )

    if verschil >= 120:
        seg.append(
            (
                "steady",
                int(round(verschil / 60)) * 60,
                steady_p,
                None,
                "Rustig uitrijden in Z2",
            )
        )

    seg.append(
        ("cooldown", cd * 60, 0.60, 0.40)
    )

    if_waarde, tss = intensiteit_en_tss(seg)

    return {
        "sleutel": sleutel,
        "naam": naam,
        "segmenten": seg,
        "duur_min": round(_duur_sec(seg) / 60),
        "if": if_waarde,
        "tss": tss,
        "omschrijving": beschrijf(seg, ftp),
    }


def naar_zwo(workout, naam=None, beschrijving=None, tags=("ApexVeloData",)):
    naam = naam or workout["naam"]
    r = [
        "<workout_file>",
        "  <author>ApexVeloData</author>",
        f"  <name>{escape(naam)}</name>",
        f"  <description>{escape(beschrijving or workout['omschrijving'])}</description>",
        "  <sportType>bike</sportType>",
        "  <tags>"
        + "".join(
            f"<tag name={quoteattr(t)}/>"
            for t in tags
        )
        + "</tags>",
        "  <workout>",
    ]

    def tekst(msg):
        return (
            f'<textevent timeoffset="0" '
            f'message={quoteattr(msg)}/>'
            if msg
            else ""
        )

    for s in workout["segmenten"]:
        if s[0] == "warmup":
            r.append(
                f'    <Warmup Duration="{int(s[1])}" '
                f'PowerLow="{s[2]:.2f}" '
                f'PowerHigh="{s[3]:.2f}"/>'
            )
        elif s[0] == "cooldown":
            r.append(
                f'    <Cooldown Duration="{int(s[1])}" '
                f'PowerLow="{s[2]:.2f}" '
                f'PowerHigh="{s[3]:.2f}"/>'
            )
        elif s[0] == "steady":
            cad = f' Cadence="{s[3]}"' if s[3] else ""
            t = tekst(s[4])
            if t:
                r.append(
                    f'    <SteadyState Duration="{int(s[1])}" '
                    f'Power="{s[2]:.2f}"{cad}>{t}</SteadyState>'
                )
            else:
                r.append(
                    f'    <SteadyState Duration="{int(s[1])}" '
                    f'Power="{s[2]:.2f}"{cad}/>'
                )
        else:
            _, reps, on, off, p_on, p_off, cad, msg = s[:8]
            cad_attr = (
                f' Cadence="{cad}" CadenceResting="85"'
                if cad
                else ""
            )
            t = tekst(msg)
            kop = (
                f'    <IntervalsT Repeat="{reps}" '
                f'OnDuration="{int(on)}" '
                f'OffDuration="{int(off)}" '
                f'OnPower="{p_on:.2f}" '
                f'OffPower="{p_off:.2f}"'
                f'{cad_attr}'
            )
            r.append(
                kop + (f">{t}</IntervalsT>" if t else "/>")
            )

    r += ["  </workout>", "</workout_file>"]
    return "\n".join(r) + "\n"


def veilige_bestandsnaam(datum, naam, extensie="zwo"):
    ascii_naam = (
        unicodedata.normalize("NFKD", naam)
        .encode("ascii", "ignore")
        .decode()
    )
    slug = re.sub(
        r"[^A-Za-z0-9]+",
        "_",
        ascii_naam,
    ).strip("_")[:40] or "workout"
    return f"{datum:%Y-%m-%d}_{slug}.{extensie}"


def maak_zip(bestanden):
    buf = io.BytesIO()

    with zipfile.ZipFile(
        buf,
        "w",
        zipfile.ZIP_DEFLATED,
    ) as z:
        for naam, inhoud in bestanden:
            z.writestr(naam, inhoud)

    return buf.getvalue()