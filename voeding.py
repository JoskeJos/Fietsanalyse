"""Voedingsproducten beheren en productinname koppelen aan ritten."""

import json
import re
import uuid
from pathlib import Path

import pandas as pd
import streamlit as st


BASE_DIR = Path(__file__).parent
BESTAND = BASE_DIR / "voeding_producten.json"
VOEDING_RITTEN_BESTAND = BASE_DIR / "voeding_ritten.json"

MIN_KOOLHYDRATEN_PER_UUR = 90.0
MAX_KOOLHYDRATEN_PER_UUR = 120.0

VOEDINGSVELDEN = {
    "energie_kcal": "Energie (kcal)",
    "koolhydraten_g": "Koolhydraten (g)",
    "suikers_g": "waarvan suikers (g)",
    "eiwitten_g": "Eiwitten (g)",
    "vetten_g": "Vetten (g)",
    "zout_g": "Zout (g)",
}

ALIASES = {
    "energie_kcal": ("energie", "energy", "calories", "kcal"),
    "koolhydraten_g": ("koolhydraten", "carbohydrate", "carbohydrates", "carbs"),
    "suikers_g": ("waarvan suikers", "suikers", "sugars", "of which sugars"),
    "eiwitten_g": ("eiwitten", "proteine", "protein", "proteins"),
    "vetten_g": ("vetten", "vet", "fat", "fats"),
    "zout_g": ("zout", "salt"),
}


def _schrijf_json(path, inhoud):
    tijdelijk = path.with_suffix(".json.tmp")
    try:
        tijdelijk.write_text(
            json.dumps(inhoud, ensure_ascii=False, indent=2),
            encoding="utf-8",
        )
        tijdelijk.replace(path)
        return True
    except OSError as fout:
        st.error(f"Opslaan is niet gelukt: {fout}")
        return False


def _lees_producten():
    try:
        inhoud = json.loads(BESTAND.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return []
    except (OSError, json.JSONDecodeError):
        st.error("Het bestand voeding_producten.json kon niet goed worden gelezen.")
        return []

    if isinstance(inhoud, dict):
        inhoud = inhoud.get("producten", [])

    if not isinstance(inhoud, list):
        return []

    return [product for product in inhoud if isinstance(product, dict)]


def _bewaar_producten(producten):
    return _schrijf_json(
        BESTAND,
        {"versie": 1, "producten": producten},
    )


def _lees_voeding_ritten():
    try:
        inhoud = json.loads(VOEDING_RITTEN_BESTAND.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return {}
    except (OSError, json.JSONDecodeError):
        st.error("Het bestand voeding_ritten.json kon niet goed worden gelezen.")
        return {}

    ritten = inhoud.get("ritten", {}) if isinstance(inhoud, dict) else {}
    return ritten if isinstance(ritten, dict) else {}


def _bewaar_voeding_ritten(ritten):
    return _schrijf_json(
        VOEDING_RITTEN_BESTAND,
        {"versie": 1, "ritten": ritten},
    )


def _getal(waarde, standaard=0.0):
    try:
        return float(waarde or 0)
    except (TypeError, ValueError):
        return float(standaard)


def _getal_of_geheel(waarde, standaard=0):
    try:
        getal = int(waarde)
        if getal != float(waarde):
            return int(standaard)
        return getal
    except (TypeError, ValueError):
        return int(standaard)


def _haal_ocr_tekst_op(fotodata):
    """Leest tekst uit de afbeelding. Vereist Pillow, pytesseract en Tesseract OCR."""
    try:
        from PIL import Image
        import pytesseract
    except ImportError:
        return None, (
            "OCR is nog niet geïnstalleerd. Installeer Pillow en pytesseract "
            "en installeer daarnaast Tesseract OCR."
        )

    try:
        from io import BytesIO

        afbeelding = Image.open(BytesIO(fotodata)).convert("RGB")
        tekst = pytesseract.image_to_string(afbeelding, lang="nld+eng")
        return tekst, None
    except Exception as fout:
        return None, (
            "De foto kon niet met OCR worden gelezen. Controleer of Tesseract "
            f"OCR is geïnstalleerd en beschikbaar is. Details: {fout}"
        )


def _lees_voedingswaarden(tekst):
    """Probeert waarden uit OCR-tekst te halen; controleer de resultaten altijd."""
    gevonden = {}
    regels = [regel.strip().lower() for regel in tekst.splitlines() if regel.strip()]

    for veld, labels in ALIASES.items():
        for regel in regels:
            label = next((label for label in labels if label in regel), None)
            if not label:
                continue

            rest = regel.split(label, 1)[1]
            match = re.search(r"(-?\d+(?:[.,]\d+)?)", rest)
            if not match:
                continue

            waarde = float(match.group(1).replace(",", "."))

            if veld == "energie_kcal" and "kj" in rest and "kcal" not in rest:
                waarde = waarde / 4.184

            gevonden[veld] = round(max(0.0, waarde), 2)
            break

    return gevonden


def _initialiseer_formulierwaarden():
    if st.session_state.pop("_voeding_form_reset", False):
        for sleutel in (
            "voeding_nieuw_naam",
            "voeding_nieuw_categorie",
            "voeding_nieuw_eenheid",
            "voeding_nieuw_verpakking",
            *[f"voeding_nieuw_{veld}" for veld in VOEDINGSVELDEN],
        ):
            st.session_state.pop(sleutel, None)

    standaardwaarden = {
        "voeding_nieuw_verpakking": 1.0,
        **{f"voeding_nieuw_{veld}": 0.0 for veld in VOEDINGSVELDEN},
    }
    for sleutel, waarde in standaardwaarden.items():
        st.session_state.setdefault(sleutel, waarde)


def _productrij(product):
    eenheid = product.get("eenheid", "g")
    verpakking = _getal(product.get("verpakking"), 1)
    factor = verpakking / 100 if verpakking > 0 else 0

    rij = {
        "Product": product.get("naam", ""),
        "Categorie": product.get("categorie", ""),
        "Verpakking": f"{verpakking:g} {eenheid}",
    }

    for veld, label in VOEDINGSVELDEN.items():
        per_100 = _getal(product.get(veld))
        rij[f"{label} per 100"] = round(per_100, 2)
        rij[f"{label} per verpakking"] = round(per_100 * factor, 2)

    return rij


def bereken_koolhydraten_per_uur(totaal_g, rit_duur_seconden):
    if rit_duur_seconden <= 0:
        return None
    return totaal_g * 3600 / rit_duur_seconden


def voedingsstatus(koolhydraten_per_uur):
    if koolhydraten_per_uur is None:
        return "Ritduur onbekend"
    if koolhydraten_per_uur < MIN_KOOLHYDRATEN_PER_UUR:
        return "Onder het doel"
    if koolhydraten_per_uur > MAX_KOOLHYDRATEN_PER_UUR:
        return "Boven het doel"
    return "Binnen het doel"


def _maak_ritlabel(rit):
    naam = rit.get("name") or rit.get("title") or "Rit"
    datum = str(rit.get("departed_at") or "")[:10]
    return f"{datum} · {naam} · ID {rit.get('id')}"


def _toon_producttoevoegen(producten):
    with st.expander("➕ Product toevoegen", expanded=not producten):
        foto = st.file_uploader(
            "Foto van de voedingswaardetabel (optioneel)",
            type=["jpg", "jpeg", "png", "webp"],
            key="voeding_foto",
            help="De foto wordt alleen gebruikt voor OCR en niet opgeslagen.",
        )

        if st.button(
            "🔎 Lees voedingswaarden van foto",
            disabled=foto is None,
            key="voeding_ocr_knop",
        ):
            tekst, foutmelding = _haal_ocr_tekst_op(foto.getvalue())
            if foutmelding:
                st.warning(foutmelding)
            else:
                waarden = _lees_voedingswaarden(tekst)
                if waarden:
                    for veld, waarde in waarden.items():
                        st.session_state[f"voeding_nieuw_{veld}"] = waarde
                    st.success(
                        f"{len(waarden)} waarde(n) herkend. "
                        "Controleer en verbeter ze hieronder."
                    )
                else:
                    st.warning(
                        "Geen waarden herkend. Vul ze handmatig in en controleer "
                        "of de foto scherp en goed belicht is."
                    )

        with st.form("voeding_nieuw_product"):
            naam = st.text_input(
                "Productnaam",
                key="voeding_nieuw_naam",
                placeholder="Bijvoorbeeld energiereep aardbei",
            )

            c1, c2 = st.columns(2)
            with c1:
                categorie = st.selectbox(
                    "Categorie",
                    ["Gel", "Bar", "Sportdrank"],
                    key="voeding_nieuw_categorie",
                )
            with c2:
                eenheid = st.selectbox(
                    "Eenheid van de verpakking",
                    ["g", "ml"],
                    key="voeding_nieuw_eenheid",
                    help="Bij poeder kies je g; bij kant-en-klare drank kies je ml.",
                )

            verpakking = st.number_input(
                f"Hoeveelheid in de verpakking ({eenheid})",
                min_value=0.1,
                step=1.0,
                key="voeding_nieuw_verpakking",
            )

            st.caption(
                f"Voer de waarden van het etiket in per 100 {eenheid}. "
                "Controleer OCR-resultaten voordat je opslaat."
            )

            c1, c2, c3 = st.columns(3)
            kolommen = [c1, c2, c3]

            for index, (veld, label) in enumerate(VOEDINGSVELDEN.items()):
                with kolommen[index % 3]:
                    st.number_input(
                        label,
                        min_value=0.0,
                        step=0.5,
                        key=f"voeding_nieuw_{veld}",
                    )

            opslaan = st.form_submit_button("Product opslaan")

        if opslaan:
            if not naam.strip():
                st.error("Vul eerst een productnaam in.")
                return

            nieuw_product = {
                "id": uuid.uuid4().hex,
                "naam": naam.strip(),
                "categorie": categorie,
                "eenheid": eenheid,
                "verpakking": float(verpakking),
            }
            for veld in VOEDINGSVELDEN:
                nieuw_product[veld] = _getal(
                    st.session_state.get(f"voeding_nieuw_{veld}")
                )

            if nieuw_product["suikers_g"] > nieuw_product["koolhydraten_g"]:
                st.error(
                    "Suikers kunnen niet hoger zijn dan de totale "
                    "hoeveelheid koolhydraten."
                )
                return

            producten.append(nieuw_product)
            if _bewaar_producten(producten):
                st.session_state["_voeding_form_reset"] = True
                st.success(f"{nieuw_product['naam']} is opgeslagen.")
                st.rerun()


def _toon_producttabel(producten):
    with st.expander("Producten", expanded=False):
        if not producten:
            st.info("Je hebt nog geen voedingsproducten toegevoegd.")
            return

        zoekterm = st.text_input(
            "Zoeken op product of categorie",
            key="voeding_zoekterm",
        ).strip().casefold()

        zichtbaar = [
            product
            for product in producten
            if zoekterm
            in f"{product.get('naam', '')} {product.get('categorie', '')}".casefold()
        ]

        if not zichtbaar:
            st.info("Geen producten gevonden.")
            return

        tabel = pd.DataFrame([_productrij(product) for product in zichtbaar])
        st.dataframe(tabel, hide_index=True, width="stretch")

        st.caption(
            "De kolommen ‘per verpakking’ zijn berekend op basis van de opgegeven "
            "hoeveelheid. OCR kan fouten maken; controleer de waarden aan de hand "
            "van het etiket."
        )

def _toon_ritvoeding(ritten, producten, geselecteerde_rit=None):
    with st.expander(
        "Kies je producten",
        expanded=bool(geselecteerde_rit),
    ):
        geldige_ritten = [
            rit for rit in (ritten or [])
            if isinstance(rit, dict) and rit.get("id") is not None
        ]

        if not geldige_ritten:
            st.info(
                "Er zijn geen ritten beschikbaar. Controleer de rittenlijst "
                "of synchroniseer je ritten."
            )
            return

        labels = [_maak_ritlabel(rit) for rit in geldige_ritten]
        rit_per_label = dict(zip(labels, geldige_ritten))

        standaard_index = 0
        if geselecteerde_rit and geselecteerde_rit.get("id") is not None:
            geselecteerde_id = str(geselecteerde_rit["id"])
            for index, rit in enumerate(geldige_ritten):
                if str(rit.get("id")) == geselecteerde_id:
                    standaard_index = index
                    break
        else:
            bewaarde_id = st.session_state.get("voeding_geselecteerde_rit_id")
            for index, rit in enumerate(geldige_ritten):
                if str(rit.get("id")) == str(bewaarde_id):
                    standaard_index = index
                    break

        gekozen_label = st.selectbox(
            "Kies een rit",
            labels,
            index=standaard_index,
            key="voeding_geselecteerde_rit",
        )
        gekozen_rit = rit_per_label[gekozen_label]
        rit_id = str(gekozen_rit["id"])
        st.session_state["voeding_geselecteerde_rit_id"] = rit_id

        ritduur = int(_getal(gekozen_rit.get("duration"), 0))
        ritinvoer = _lees_voeding_ritten()
        bestaande = ritinvoer.get(rit_id, {})
        bestaande_producten = {
            str(item.get("id")): item
            for item in bestaande.get("producten", [])
            if isinstance(item, dict)
        }

        # Lees binnengekomen Garmin Edge voeding uit
        edge_log_bestand = BASE_DIR / "edge_voeding_log.json"
        edge_aantallen = {}
        if edge_log_bestand.exists():
            try:
                logs = json.loads(edge_log_bestand.read_text(encoding="utf-8"))
                for item in logs:
                    pid = str(item.get("product_id", ""))
                    edge_aantallen[pid] = edge_aantallen.get(pid, 0) + int(item.get("aantal", 0))
            except Exception:
                pass

        if not producten:
            st.info("Voeg eerst voedingsproducten toe.")
            return

        gekozen_producten = []

        st.caption(
            "Vink de producten aan die je tijdens deze rit hebt gegeten of "
            "gedronken. Vul het aantal ingenomen volledige verpakkingen in."
        )

        for product in producten:
            product_id = str(product.get("id") or "")
            if not product_id:
                continue

            product_label = (
                f"{product.get('naam', 'Naamloos product')} "
                f"({product.get('categorie', 'Overig')})"
            )
            eerder_opgegeven = bestaande_producten.get(product_id, {})
            edge_aantal = edge_aantallen.get(product_id, 0)
            checkbox_key = f"voeding_rit_{rit_id}_{product_id}"

            if checkbox_key not in st.session_state:
                st.session_state[checkbox_key] = bool(eerder_opgegeven) or (edge_aantal > 0)

            actief = st.checkbox(
                product_label,
                key=checkbox_key,
            )

            if not actief:
                continue

            eenheid = product.get("eenheid", "g")
            verpakking = _getal(product.get("verpakking"), 1)

            standaard_verpakkingen = (
                edge_aantal if edge_aantal > 0
                else _getal_of_geheel(eerder_opgegeven.get("aantal_verpakkingen"), 1)
            )
            aantal_key = f"voeding_aantal_verpakkingen_{rit_id}_{product_id}"

            if aantal_key not in st.session_state:
                st.session_state[aantal_key] = standaard_verpakkingen

            aantal_verpakkingen = st.number_input(
                f"Aantal ingenomen verpakkingen — "
                f"{product.get('naam', 'product')} "
                f"(1 verpakking = {verpakking:g} {eenheid})",
                min_value=0,
                step=1,
                key=aantal_key,
            )

            ingenomen_hoeveelheid = _getal(aantal_verpakkingen) * verpakking
            koolhydraten_per_100 = _getal(product.get("koolhydraten_g"))
            koolhydraten_g = koolhydraten_per_100 * ingenomen_hoeveelheid / 100

            gekozen_producten.append(
                {
                    "id": product_id,
                    "naam": product.get("naam", ""),
                    "aantal_verpakkingen": int(aantal_verpakkingen),
                    "verpakkingsgrootte": round(verpakking, 2),
                    "eenheid": eenheid,
                    "hoeveelheid": round(ingenomen_hoeveelheid, 2),
                    "koolhydraten_g": round(koolhydraten_g, 2),
                }
            )

        totaal = sum(item["koolhydraten_g"] for item in gekozen_producten)
        per_uur = bereken_koolhydraten_per_uur(totaal, ritduur)
        status = voedingsstatus(per_uur)

        c1, c2, c3 = st.columns(3)
        c1.metric("Totaal koolhydraten", f"{totaal:.1f} g")
        c2.metric(
            "Koolhydraten per uur",
            f"{per_uur:.1f} g/u" if per_uur is not None else "-",
        )
        c3.metric("Doel", "90–120 g/u", status)

        if ritduur > 0:
            uren, rest = divmod(ritduur, 3600)
            minuten = rest // 60
            st.caption(f"Ritduur: {uren}:{minuten:02d} uur")
        else:
            st.warning("De duur van deze rit is niet beschikbaar.")

        if st.button(
            "Voeding van deze rit opslaan",
            key=f"voeding_opslaan_{rit_id}",
        ):
            ritinvoer[rit_id] = {
                "datum": str(gekozen_rit.get("departed_at") or "")[:10],
                "rit_id": rit_id,
                "ritnaam": gekozen_rit.get("name") or gekozen_rit.get("title") or "Rit",
                "ritduur_seconden": ritduur,
                "totaal_koolhydraten_g": round(totaal, 2),
                "koolhydraten_per_uur": (
                    round(per_uur, 2) if per_uur is not None else None
                ),
                "status": status,
                "producten": gekozen_producten,
            }
            if _bewaar_voeding_ritten(ritinvoer):
                if edge_log_bestand.exists():
                    edge_log_bestand.unlink()
                st.success("Voeding van deze rit is opgeslagen.")

def _toon_product_verwijderen(producten):
    with st.expander("Product verwijderen"):
        if not producten:
            st.info("Er zijn geen producten om te verwijderen.")
            return

        productkeuzes = {
            (
                f"{product.get('naam', 'Naamloos product')} "
                f"({product.get('categorie', 'Overig')}) · {product.get('id', '')}"
            ): str(product.get("id", ""))
            for product in producten
        }

        gekozen_naam = st.selectbox(
            "Kies een product",
            list(productkeuzes),
            key="voeding_verwijder_keuze",
        )

        if st.button("🗑️ Verwijder gekozen product", key="voeding_verwijder_knop"):
            gekozen_id = productkeuzes[gekozen_naam]
            bijgewerkt = [
                product
                for product in producten
                if str(product.get("id", "")) != gekozen_id
            ]
            if _bewaar_producten(bijgewerkt):
                st.success("Product verwijderd.")
                st.rerun()


def toon_voeding_pagina(ritten=None, geselecteerde_rit=None):
    """Toont productbeheer en maakt voedingsinvoer per rit mogelijk."""
    st.markdown(
        '<div class="sectie-titel">VOEDING</div>',
        unsafe_allow_html=True,
    )
    st.title("Voedingsproducten")
    st.caption(
        "Upload een foto van het etiket. De waarden worden per 100 g of 100 ml "
        "ingevoerd en omgerekend naar de volledige verpakking."
    )

    _initialiseer_formulierwaarden()
    producten = _lees_producten()

    _toon_producttoevoegen(producten)

    st.markdown("---")
    _toon_ritvoeding(ritten, producten, geselecteerde_rit)

    st.markdown("---")
    _toon_producttabel(producten)
    _toon_product_verwijderen(producten)


def lees_voeding_voor_rit(rit_id):
    """Geeft de opgeslagen voedingsgegevens voor een rit terug."""
    return _lees_voeding_ritten().get(str(rit_id), {})