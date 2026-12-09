from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional


@dataclass
class Offer:
    id: str
    title: str
    city: str
    housing_type: str
    surface: Optional[float]
    rent: Optional[float]
    url: str
    raw: Dict[str, Any] = field(default_factory=dict, repr=False, compare=False)

    def matches(self, cfg) -> bool:
        if cfg.min_surface is not None and self.surface is not None and self.surface < cfg.min_surface:
            return False
        if cfg.max_rent is not None and self.rent is not None and self.rent > cfg.max_rent:
            return False
        return True


def _get(d: Any, *path: str) -> Any:
    for key in path:
        if not isinstance(d, dict):
            return None
        d = d.get(key)
    return d


def _num(value: Any) -> Optional[float]:
    if value is None or value == "":
        return None
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def offer_from_api(item: Dict[str, Any], url_template: str) -> Optional[Offer]:
    """Build an Offer from an item of the `offers-overview` API."""
    if not isinstance(item, dict):
        return None
    guid = item.get("guid") or item.get("id")
    if not guid:
        return None
    guid = str(guid)

    lodging = item.get("lodging") or {}
    category = _get(lodging, "lodgingCategory", "label") or ""
    typology = (_get(lodging, "lodgingTypology", "commercialLabel")
                or _get(lodging, "lodgingTypology", "label") or "")
    residency_type = _get(item, "residency", "type", "label") or ""
    housing_type = " ".join(p for p in (category, typology) if p) or "N/C"
    if residency_type:
        housing_type += f" ({residency_type})"

    city_name = _get(lodging, "municipality", "name") or ""
    postcode = _get(lodging, "municipality", "postcode") or ""
    city = f"{city_name} ({postcode})" if city_name and postcode else (city_name or postcode or "N/C")

    residency_name = (_get(item, "residency", "name") or "").strip()
    base = " ".join(p for p in (category, typology) if p) or "Logement"
    title = f"{base} - {city_name}" if city_name else base
    if residency_name:
        title += f" · {residency_name.title()}"

    rent = _num(item.get("totalRentAmountBaseBound"))
    if rent is None:
        rent = _num(item.get("totalProgressiveRentAmount"))

    return Offer(
        id=guid,
        title=title,
        city=city,
        housing_type=housing_type,
        surface=_num(lodging.get("area")),
        rent=rent,
        url=url_template.format(id=guid),
        raw=item,
    )


def offers_from_payload(payload: Any, url_template: str) -> List[Offer]:
    data = payload.get("data") if isinstance(payload, dict) else payload
    if not isinstance(data, list):
        return []
    return [o for o in (offer_from_api(i, url_template) for i in data) if o]
