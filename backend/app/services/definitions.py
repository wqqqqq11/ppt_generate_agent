import json

from app.core.settings import APP_ROOT
from app.services.documents import fingerprint


def get_catalog() -> dict:
    catalog = json.loads((APP_ROOT / "definitions" / "catalog.json").read_text("utf-8"))
    catalog["fingerprint"] = fingerprint(catalog)
    return catalog
