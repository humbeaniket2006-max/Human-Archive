"""Step 1: find businesses with the Google Places API (New) Text Search, then group sites into companies."""
from __future__ import annotations

import math
import os
import re
import time
from collections import Counter
from urllib.parse import urlparse

import requests

from .schema import Company, Site, Sourced

PLACES_URL = "https://places.googleapis.com/v1/places:searchText"
FIELD_MASK = ",".join([
    "places.id", "places.displayName", "places.formattedAddress", "places.googleMapsUri",
    "places.nationalPhoneNumber", "places.websiteUri", "places.rating", "places.userRatingCount",
    "places.location", "places.businessStatus", "nextPageToken",
])

# Domains that say nothing about who owns a business; never group by these.
GENERIC_DOMAINS = {
    "facebook.com", "instagram.com", "justdial.com", "business.site", "sites.google.com",
    "linktr.ee", "wa.me", "api.whatsapp.com", "indiamart.com", "g.page", "maps.google.com",
    "youtube.com", "twitter.com", "x.com", "linkedin.com", "blogspot.com",
}
# Website builders: each subdomain is a different business, so key on the full host.
HOSTING_PLATFORMS = {
    "wixsite.com", "weebly.com", "godaddysites.com", "webflow.io", "netlify.app", "vercel.app",
    "github.io", "carrd.co", "mystrikingly.com", "ueniweb.com", "wordpress.com", "jimdosite.com",
    "myshopify.com", "dotpe.in", "mydukaan.io", "site123.me", "webnode.page",
    "grexa.site", "zohosites.in", "zohosites.com", "yolasite.com", "square.site",
}
NAME_STOPWORDS = {
    "the", "and", "pvt", "ltd", "private", "limited", "india", "store", "shop", "centre", "center",
    "service", "services", "repair", "repairs", "authorised", "authorized", "official", "outlet",
}


class PlacesClient:
    def __init__(self, api_key: str | None = None, sleep_s: float = 2.0):
        self.api_key = api_key or os.environ.get("GOOGLE_PLACES_API_KEY", "")
        if not self.api_key:
            raise SystemExit("GOOGLE_PLACES_API_KEY is not set. See README, section Setup.")
        self.sleep_s = sleep_s
        self.calls = 0

    def search(self, text: str, lat: float, lng: float, radius_m: int, max_pages: int = 3) -> list[dict]:
        headers = {
            "Content-Type": "application/json",
            "X-Goog-Api-Key": self.api_key,
            "X-Goog-FieldMask": FIELD_MASK,
        }
        body = {
            "textQuery": text,
            "pageSize": 20,
            "regionCode": "IN",
            "locationBias": {"circle": {"center": {"latitude": lat, "longitude": lng}, "radius": float(radius_m)}},
        }
        out: list[dict] = []
        for _ in range(max_pages):
            r = safe_get(lambda: requests.post(PLACES_URL, json=body, headers=headers, timeout=30))
            self.calls += 1
            if r.status_code != 200:
                raise RuntimeError(f"Places API {r.status_code}: {r.text[:300]}")
            data = r.json()
            out.extend(data.get("places", []))
            token = data.get("nextPageToken")
            if not token:
                break
            body["pageToken"] = token
            time.sleep(self.sleep_s)  # the next page token needs a short delay before it is valid
        return out


def domain_of(url: str) -> str:
    if not url:
        return ""
    host = urlparse(url if "://" in url else f"https://{url}").netloc.lower()
    host = host.split(":")[0].removeprefix("www.")
    parts = host.split(".")
    # keep the registrable part, e.g. cashify.in, ather.energy, foo.co.in
    if len(parts) >= 3 and parts[-2] in {"co", "org", "net", "gov", "ac"}:
        return ".".join(parts[-3:])
    return ".".join(parts[-2:]) if len(parts) >= 2 else host


def name_key(name: str) -> str:
    head = re.split(r"\s[-|–:]\s|\(|\||,", name)[0]
    words = [w for w in re.findall(r"[a-z0-9]+", head.lower()) if w not in NAME_STOPWORDS]
    return " ".join(words[:3]) or name.lower().strip()


def host_of(url: str) -> str:
    return urlparse(url if "://" in url else f"https://{url}").netloc.lower().split(":")[0].removeprefix("www.")


def phone_key(phone: str) -> str:
    digits = re.sub(r"\D", "", phone or "")
    return digits[-10:] if len(digits) >= 10 else ""


def company_key(site: Site, operator_domains: set[str] = frozenset()) -> str:
    """Group listings that belong to the same operator.

    Same company website -> one company (a chain). Never group on name alone: common shop
    names ("Sai Mobile") belong to unrelated owners. Brand domains listed in the config's
    operator_domains (OEM sites used by independently owned authorised centres) are split
    per phone number, because each centre has its own operator.
    """
    d = domain_of(site.website)
    host = host_of(site.website) if site.website else ""
    # Check the full host too: sites.google.com reduces to google.com, which is not generic by itself.
    generic = bool(d) and any(x == g or x.endswith("." + g) for g in GENERIC_DOMAINS for x in (d, host))
    if d and not generic:
        if d in operator_domains:
            ph = phone_key(site.phone)
            return f"operator:{d}:{ph or site.place_id}"
        # Website builders and any other own subdomain (shop1.platform.site): one business per host.
        # Splitting a chain that uses per-store subdomains is harmless; merging strangers inflates scores.
        if d in HOSTING_PLATFORMS or host != d:
            return f"host:{host}"
        return f"domain:{d}"
    ph = phone_key(site.phone)
    return f"phone:{ph}" if ph else f"place:{site.place_id}"


def safe_get(fn, tries: int = 4):
    """Retry transient failures (429, 5xx, network) with backoff."""
    for i in range(tries):
        try:
            r = fn()
        except requests.RequestException:
            if i == tries - 1:
                raise
            time.sleep(2 ** i)
            continue
        if r.status_code == 200 or (r.status_code < 500 and r.status_code != 429) or i == tries - 1:
            return r
        time.sleep(2 ** i)
    return r


def haversine_km(lat1, lng1, lat2, lng2) -> float:
    r = 6371.0
    p1, p2 = math.radians(lat1), math.radians(lat2)
    dp, dl = p2 - p1, math.radians(lng2 - lng1)
    a = math.sin(dp / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(dl / 2) ** 2
    return 2 * r * math.asin(math.sqrt(a))


def to_site(p: dict, area: str, query: str) -> Site:
    loc = p.get("location", {})
    return Site(
        place_id=p["id"],
        name=p.get("displayName", {}).get("text", ""),
        address=p.get("formattedAddress", ""),
        area=area,
        maps_url=p.get("googleMapsUri", ""),
        phone=p.get("nationalPhoneNumber", ""),
        website=p.get("websiteUri", ""),
        rating=p.get("rating"),
        reviews=int(p.get("userRatingCount", 0) or 0),
        lat=loc.get("latitude"),
        lng=loc.get("longitude"),
        query=query,
    )


def discover(cfg: dict, city_id: str, client: PlacesClient, log=print, max_queries: int | None = None,
             on_results=None) -> tuple[list[Company], dict]:
    """on_results(query_text, places) is called after every search so a crash mid-run loses nothing."""
    city = cfg["cities"][city_id]
    disc = cfg.get("discovery", {})
    exclude = [x.lower() for x in cfg.get("exclude_names", [])]
    operator_domains = {d.lower() for d in cfg.get("operator_domains", [])}

    sites: dict[str, tuple[Site, str]] = {}  # place_id -> (site, sub_type)
    stats = Counter()
    n_queries = 0
    for st in cfg["sub_types"]:
        for q in st["queries"]:
            for area in city["areas"]:
                if max_queries is not None and n_queries >= max_queries:
                    break
                n_queries += 1
                text = f"{q} in {area['name']}"
                places = client.search(text, area["lat"], area["lng"], area["radius_m"], disc.get("max_pages_per_query", 3))
                log(f"  {text}: {len(places)} results")
                if on_results:
                    on_results(text, places)
                for p in places:
                    stats["raw"] += 1
                    if p.get("businessStatus", "OPERATIONAL") != "OPERATIONAL":
                        stats["closed"] += 1
                        continue
                    s = to_site(p, area["name"], q)
                    host = host_of(s.website) if s.website else ""
                    if any(x in s.name.lower() or x.replace(" ", "") in host for x in exclude):
                        stats["excluded_name"] += 1
                        continue
                    sites.setdefault(s.place_id, (s, st["name"]))

    # group sites into companies
    groups: dict[str, list[tuple[Site, str]]] = {}
    for s, st_name in sites.values():
        groups.setdefault(company_key(s, operator_domains), []).append((s, st_name))

    companies: list[Company] = []
    for key, members in groups.items():
        # review filter at company level, so small branches of a real chain still count as sites
        if sum(s.reviews for s, _ in members) < disc.get("min_reviews", 0):
            stats["low_reviews"] += 1
            continue
        sub_type = Counter(st for _, st in members).most_common(1)[0][0]
        site_list = [s for s, _ in members]
        best = max(site_list, key=lambda s: s.reviews)
        display = re.split(r"\s[-|–]\s|\|", best.name)[0].strip()
        website = next((s.website for s in site_list if s.website), "")
        c = Company(
            key=key,
            name=Sourced(display, best.maps_url, "places_api", f"Maps listing: {best.name}"),
            sub_type=sub_type,
            city=city["label"],
            sites=site_list,
            website=Sourced(website, best.maps_url, "places_api") if website else Sourced(),
        )
        companies.append(c)

    stats.update({"unique_sites": len(sites), "companies": len(companies), "queries": n_queries, "api_calls": client.calls})
    return companies, dict(stats)
