from fastapi import FastAPI
from pydantic import BaseModel
import json
from datetime import datetime
from pathlib import Path

app = FastAPI()

BASE_DIR = Path(__file__).parent
PRODUCTEN_BESTAND = BASE_DIR / "voeding_producten.json"
EDGE_LOG_BESTAND = BASE_DIR / "edge_voeding_log.json"


class VoedingInname(BaseModel):
    product_id: str
    naam: str
    aantal: int = 1
    kh_gram: float
    tijdstip: str | None = None


@app.get("/producten")
def get_producten_voor_edge():
    """Stuurt een compacte lijst met producten en KH per verpakking naar de Edge."""
    if not PRODUCTEN_BESTAND.exists():
        return {"producten": []}

    with open(PRODUCTEN_BESTAND, "r", encoding="utf-8") as f:
        data = json.load(f)

    edge_lijst = []
    for p in data.get("producten", []):
        # Bereken KH per verpakking (of neem directe waarde als eenheid 'stuk' is)
        verpakking = float(p.get("verpakking", 100))
        kh_per_100 = float(p.get("koolhydraten_g", 0))
       
        if p.get("eenheid") in ["g", "ml"]:
            kh_portie = round((kh_per_100 * verpakking) / 100.0, 1)
        else:
            kh_portie = round(kh_per_100, 1)

        edge_lijst.append({
            "id": p["id"],
            "naam": p["naam"],
            "kh": kh_portie
        })

    return {"producten": edge_lijst}


@app.post("/log_voeding")
def log_voeding_vanaf_edge(inname: VoedingInname):
    """Ontvangt een gegeten product vanaf de Edge en slaat het op."""
    logs = []
    if EDGE_LOG_BESTAND.exists():
        with open(EDGE_LOG_BESTAND, "r", encoding="utf-8") as f:
            try:
                logs = json.load(f)
            except json.JSONDecodeError:
                logs = []

    item = inname.model_dump()
    if not item["tijdstip"]:
        item["tijdstip"] = datetime.now().isoformat()

    logs.append(item)

    with open(EDGE_LOG_BESTAND, "w", encoding="utf-8") as f:
        json.dump(logs, f, indent=2, ensure_ascii=False)

    return {"status": "ok", "gelogd": item["naam"]}
class RitVoedingInname(BaseModel):
    aantallen: dict[str, int]  # Bijv. {"5e35ed66243a4db5b14b89b6d5aa6b81": 2}
    tijdstip: str | None = None


@app.post("/log_rit_voeding")
def log_rit_voeding_vanaf_edge(inname: RitVoedingInname):
    """Ontvangt aan het einde van de rit alle gegeten aantallen in één keer."""
    logs = []
    if EDGE_LOG_BESTAND.exists():
        with open(EDGE_LOG_BESTAND, "r", encoding="utf-8") as f:
            try:
                logs = json.load(f)
            except json.JSONDecodeError:
                logs = []

    # Koppel de binnengekomen product-ID's aan de namen en KH uit voeding_producten.json
    producten_map = {}
    if PRODUCTEN_BESTAND.exists():
        data = json.loads(PRODUCTEN_BESTAND.read_text(encoding="utf-8"))
        for p in data.get("producten", []):
            verpakking = float(p.get("verpakking", 100))
            kh_per_100 = float(p.get("koolhydraten_g", 0))
            kh_portie = round((kh_per_100 * verpakking) / 100.0, 1) if p.get("eenheid") in ["g", "ml"] else round(kh_per_100, 1)
            producten_map[p["id"]] = {"naam": p["naam"], "kh": kh_portie}

    tijd = inname.tijdstip or datetime.now().isoformat()
    for pid, aantal in inname.aantallen.items():
        if aantal > 0 and pid in producten_map:
            info = producten_map[pid]
            logs.append({
                "product_id": pid,
                "naam": info["naam"],
                "aantal": aantal,
                "kh_gram": round(info["kh"] * aantal, 1),
                "tijdstip": tijd
            })

    with open(EDGE_LOG_BESTAND, "w", encoding="utf-8") as f:
        json.dump(logs, f, indent=2, ensure_ascii=False)

    return {"status": "ok", "aantal_producten": len(inname.aantallen)}
