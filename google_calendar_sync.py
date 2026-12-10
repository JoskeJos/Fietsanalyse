import json
import os
from datetime import date, datetime, time, timedelta
from pathlib import Path


SCOPES = [
    "https://www.googleapis.com/auth/calendar.events",
    "https://www.googleapis.com/auth/calendar.calendarlist.readonly",
]

CALENDAR_NAME = "Trainingsplan"
APP_MARKER_KEY = "apexvelodata"
APP_MARKER_VALUE = "1"

CONFIG_MAP = (
    Path.home()
    / ".config"
    / "apexvelodata"
)


def _clientbestand():
    ingesteld_pad = os.environ.get("APEXVELO_GOOGLE_CLIENT_FILE")

    if ingesteld_pad:
        return Path(insteld_pad)

    return CONFIG_MAP / "google_oauth_client.json"


def _tokenbestand():
    return CONFIG_MAP / "google_calendar_token.json"


def _datum_sessie(datumwaarde):
    if isinstance(datumwaarde, datetime):
        return datumwaarde.date()

    if isinstance(datumwaarde, date):
        return datumwaarde

    try:
        return date.fromisoformat(str(datumwaarde)[:10])
    except (TypeError, ValueError):
        return None


def _laad_plan():
    planbestand = Path(__file__).parent / "coach_plan_snapshot.json"

    try:
        data = json.loads(
            planbestand.read_text(encoding="utf-8")
        )
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError, TypeError):
        return {}


def _google_service():
    """
    Maak een Google Calendar-service.

    Als Google een verlopen of ingetrokken refresh-token afwijst,
    wordt het lokale token verwijderd en start opnieuw de OAuth-login.
    """
    try:
        from google.auth.exceptions import RefreshError
        from google.auth.transport.requests import Request
        from google.oauth2.credentials import Credentials
        from google_auth_oauthlib.flow import InstalledAppFlow
        from googleapiclient.discovery import build
    except ImportError as exc:
        raise RuntimeError(
            "Google Calendar-pakketten ontbreken. Installeer ze met: "
            "pip install google-api-python-client "
            "google-auth-httplib2 google-auth-oauthlib"
        ) from exc

    clientbestand = _clientbestand()
    tokenbestand = _tokenbestand()

    if not clientbestand.is_file():
        raise FileNotFoundError(
            f"OAuth-clientbestand niet gevonden: {clientbestand}"
        )

    tokenbestand.parent.mkdir(
        parents=True,
        exist_ok=True,
    )

    def verwijder_token():
        try:
            tokenbestand.unlink(missing_ok=True)
        except OSError as exc:
            raise RuntimeError(
                "Het verlopen Google-token kon niet worden verwijderd: "
                f"{exc}"
            ) from exc

    credentials = None

    if tokenbestand.is_file():
        try:
            credentials = Credentials.from_authorized_user_file(
                str(tokenbestand),
                SCOPES,
            )
        except (OSError, ValueError, TypeError, json.JSONDecodeError):
            # Beschadigde, verlopen of ongeldig opgeslagen tokens
            # kunnen niet worden hergebruikt.
            verwijder_token()
            credentials = None

    if credentials and not credentials.has_scopes(SCOPES):
        # Het token heeft niet alle benodigde Calendar-rechten.
        # Nieuwe toestemming via de browser is dan nodig.
        verwijder_token()
        credentials = None

    if credentials and credentials.expired:
        if credentials.refresh_token:
            try:
                credentials.refresh(Request())
            except RefreshError as exc:
                fouttekst = str(exc).casefold()

                # invalid_grant betekent meestal dat het refresh-token
                # verlopen, ingetrokken of geweigerd is.
                if "invalid_grant" not in fouttekst:
                    raise

                verwijder_token()
                credentials = None
        else:
            # Geen refresh-token betekent dat opnieuw aanmelden nodig is.
            verwijder_token()
            credentials = None

    if not credentials or not credentials.valid:
        flow = InstalledAppFlow.from_client_secrets_file(
            str(clientbestand),
            SCOPES,
        )

        credentials = flow.run_local_server(
            host="localhost",
            port=8765,
            open_browser=True,
            prompt="consent",
            access_type="offline",
            authorization_prompt_message=(
                "Open deze URL in je browser om Google Agenda "
                "toegang te geven: {url}"
            ),
        )

    tokenbestand.write_text(
        credentials.to_json(),
        encoding="utf-8",
    )

    return build(
        "calendar",
        "v3",
        credentials=credentials,
        cache_discovery=False,
    )


def _vind_agenda(service):
    """
    Zoek de bestaande agenda met de naam Trainingsplan.
    De agenda wordt bewust niet automatisch aangemaakt.
    """
    token = None

    while True:
        resultaat = service.calendarList().list(
            pageToken=token,
            maxResults=250,
        ).execute()

        for agenda in resultaat.get("items", []):
            if agenda.get("summary", "").strip().casefold() == (
                CALENDAR_NAME.casefold()
            ):
                return agenda["id"]

        token = resultaat.get("nextPageToken")
        if not token:
            break

    raise LookupError(
        f'Google Agenda "{CALENDAR_NAME}" is niet gevonden. '
        "Maak deze agenda aan in Google Agenda of controleer de naam."
    )


def _plan_afspraken():
    """
    Zet toekomstige sessies uit coach_plan_snapshot.json om naar
    alle-dag-afspraken in Google Calendar.
    """
    plan = _laad_plan()
    vandaag = date.today()
    afspraken = {}

    for datum_iso, sessie in plan.items():
        if not isinstance(sessie, dict):
            continue

        sessie_datum = _datum_sessie(
            sessie.get("datum") or datum_iso
        )
        if sessie_datum is None or sessie_datum < vandaag:
            continue

        sessie_type = str(
            sessie.get("type") or ""
        ).lower()

        if sessie_type not in {"workout", "rit"}:
            continue

        titel = str(
            sessie.get("titel") or "Training"
        ).strip()
        duur_min = float(
            sessie.get("duur_min") or 0
        )
        tss = float(
            sessie.get("tss") or 0
        )
        afstand_km = float(
            sessie.get("km") or 0
        )

        details = [
            "ApexVeloData trainingsplan",
            f"Type: {sessie_type}",
        ]

        if duur_min:
            details.append(
                f"Geplande duur: {duur_min:.0f} min"
            )

        if tss:
            details.append(
                f"Geplande belasting: {tss:.0f} TSS"
            )

        if afstand_km:
            details.append(
                f"Geplande afstand: {afstand_km:.0f} km"
            )

        afspraken[sessie_datum.isoformat()] = {
            "summary": titel,
            "description": "\n".join(details),
            "start": {
                "date": sessie_datum.isoformat(),
            },
            "end": {
                "date": (
                    sessie_datum + timedelta(days=1)
                ).isoformat(),
            },
            "transparency": "transparent",
            "extendedProperties": {
                "private": {
                    APP_MARKER_KEY: APP_MARKER_VALUE,
                    "session_date": sessie_datum.isoformat(),
                }
            },
        }

    return afspraken


def _bestaande_app_afspraken(service, calendar_id):
    """
    Haal alleen toekomstige afspraken op die door ApexVeloData
    zijn aangemaakt en gemarkeerd zijn.
    """
    nu = datetime.combine(
        date.today(),
        time.min,
    ).astimezone().isoformat()

    afspraken = []
    token = None

    while True:
        resultaat = (
            service.events()
            .list(
                calendarId=calendar_id,
                privateExtendedProperty=[
                    f"{APP_MARKER_KEY}={APP_MARKER_VALUE}"
                ],
                timeMin=nu,
                singleEvents=True,
                showDeleted=False,
                maxResults=2500,
                pageToken=token,
            )
            .execute()
        )

        afspraken.extend(
            resultaat.get("items", [])
        )
        token = resultaat.get("nextPageToken")

        if not token:
            break

    return afspraken


def synchroniseer_plan_met_google_agenda():
    """
    Synchroniseer het toekomstige trainingsplan naar de bestaande
    Google-agenda 'Trainingsplan'.

    Alleen afspraken met de private app-markering worden:
    - aangemaakt
    - bijgewerkt
    - verwijderd

    Andere afspraken in Google Agenda blijven ongemoeid.
    """
    try:
        service = _google_service()
        calendar_id = _vind_agenda(service)
        gewenste_afspraken = _plan_afspraken()
        bestaande_afspraken = _bestaande_app_afspraken(
            service,
            calendar_id,
        )

        # Indexeer bestaande app-afspraken op geplande datum.
        bestaand_per_datum = {}

        for afspraak in bestaande_afspraken:
            private_data = (
                afspraak
                .get("extendedProperties", {})
                .get("private", {})
            )

            sessie_datum = private_data.get("session_date")

            if not sessie_datum:
                start = afspraak.get("start", {})
                sessie_datum = start.get("date")

            if not sessie_datum:
                continue

            bestaand_per_datum.setdefault(
                sessie_datum,
                [],
            ).append(afspraak)

        aangemaakt = 0
        bijgewerkt = 0
        verwijderd = 0

        for sessie_datum, afspraak_data in gewenste_afspraken.items():
            bestaande = bestaand_per_datum.pop(
                sessie_datum,
                [],
            )

            if bestaande:
                hoofdafspraak = bestaande.pop(0)

                service.events().update(
                    calendarId=calendar_id,
                    eventId=hoofdafspraak["id"],
                    body=afspraak_data,
                ).execute()

                bijgewerkt += 1

                # Verwijder dubbele app-afspraken op dezelfde datum.
                for dubbel in bestaande:
                    service.events().delete(
                        calendarId=calendar_id,
                        eventId=dubbel["id"],
                    ).execute()

                    verwijderd += 1
            else:
                service.events().insert(
                    calendarId=calendar_id,
                    body=afspraak_data,
                ).execute()

                aangemaakt += 1

        # Verwijder app-afspraken die niet meer in het plan staan.
        for afspraken_op_datum in bestaand_per_datum.values():
            for afspraak in afspraken_op_datum:
                service.events().delete(
                    calendarId=calendar_id,
                    eventId=afspraak["id"],
                ).execute()

                verwijderd += 1

        return {
            "ok": True,
            "aangemaakt": aangemaakt,
            "bijgewerkt": bijgewerkt,
            "verwijderd": verwijderd,
            "agenda": CALENDAR_NAME,
        }

    except Exception as exc:
        return {
            "ok": False,
            "fout": str(exc),
        }