"""Row schema. Every value carries where it came from, so any row can be audited."""
from __future__ import annotations

from dataclasses import dataclass, field, asdict
from datetime import datetime, timezone


def now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


@dataclass
class Sourced:
    """A value plus its provenance."""
    value: object = None
    source: str = ""        # URL or data source id, e.g. a Google Maps URL
    method: str = ""        # how it was obtained: places_api, website_fetch, llm_extract, estimate, manual
    evidence: str = ""      # short quote or note supporting the value
    verified: bool = False  # True only when two independent sources agree
    at: str = field(default_factory=now)

    def empty(self) -> bool:
        return self.value in (None, "", [], 0)


@dataclass
class Site:
    place_id: str
    name: str
    address: str
    area: str
    maps_url: str
    phone: str = ""
    website: str = ""
    rating: float | None = None
    reviews: int = 0
    lat: float | None = None
    lng: float | None = None
    query: str = ""


@dataclass
class Company:
    key: str                              # normalised brand key used to group sites
    name: Sourced
    sub_type: str
    city: str
    sites: list[Site] = field(default_factory=list)
    website: Sourced = field(default_factory=Sourced)
    workers: Sourced = field(default_factory=Sourced)
    tasks: Sourced = field(default_factory=Sourced)
    why: str = ""
    contact: Sourced = field(default_factory=Sourced)        # {"name","title","email","linkedin"}
    backup_contact: Sourced = field(default_factory=Sourced)
    first_channel: str = ""
    opening_message: str = ""
    score: float = 0.0
    score_parts: dict = field(default_factory=dict)
    priority: str = ""
    status: str = "discovered"            # discovered, enriched, verified, unverified, excluded
    status_reason: str = ""
    checked_by_human: bool = False
    edited_by_hand: str = ""

    @property
    def n_sites(self) -> int:
        return len(self.sites)

    def to_dict(self) -> dict:
        return asdict(self)

    @classmethod
    def from_dict(cls, d: dict) -> "Company":
        d = dict(d)
        for k in ("name", "website", "workers", "tasks", "contact", "backup_contact"):
            d[k] = Sourced(**d[k]) if isinstance(d.get(k), dict) else Sourced()
        d["sites"] = [Site(**s) for s in d.get("sites", [])]
        return cls(**d)


# Columns of the output sheet, in the order the brief lists them, plus audit columns.
SHEET_COLUMNS = [
    "Rank", "Company name", "Website / Maps link", "Type of business", "City", "Number of sites",
    "Approx. hands-on workers", "How workers were estimated", "Hands-on work we could record",
    "Why this company", "Person to contact", "Backup contact", "Source", "First channel",
    "Opening email / DM", "Priority", "Checked by you", "Edited by hand",
    "Verification status", "Verification note", "Score",
]
