"""Fetch public web pages safely and turn them into plain text, emails, phones and links."""
from __future__ import annotations

import ipaddress
import re
import socket
from html.parser import HTMLParser
from urllib.parse import urljoin, urlparse

import requests

UA = "Mozilla/5.0 (compatible; HA-BD-Research/0.1; manual review)"
MAX_BYTES = 2_000_000
EMAIL_RE = re.compile(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}")
IMG_EXT = (".png", ".jpg", ".jpeg", ".gif", ".webp", ".svg")
SUBPAGE_HINTS = ("about", "contact", "team", "founder", "leadership", "management", "franchise", "people", "who-we-are")


class _Text(HTMLParser):
    def __init__(self):
        super().__init__()
        self.parts: list[str] = []
        self.links: list[tuple[str, str]] = []
        self._skip = 0
        self._href = None

    def handle_starttag(self, tag, attrs):
        if tag in ("script", "style", "noscript", "svg"):
            self._skip += 1
        if tag == "a":
            self._href = dict(attrs).get("href")

    def handle_endtag(self, tag):
        if tag in ("script", "style", "noscript", "svg") and self._skip:
            self._skip -= 1
        if tag == "a":
            self._href = None

    def handle_data(self, data):
        if self._skip:
            return
        t = data.strip()
        if t:
            self.parts.append(t)
            if self._href:
                self.links.append((self._href, t))


def is_public_url(url: str) -> bool:
    """Block localhost and private networks: URLs come from Maps listings and model output."""
    try:
        u = urlparse(url)
        if u.scheme not in ("http", "https") or not u.hostname:
            return False
        for info in socket.getaddrinfo(u.hostname, None):
            ip = ipaddress.ip_address(info[4][0])
            if ip.is_private or ip.is_loopback or ip.is_link_local or ip.is_reserved or ip.is_multicast:
                return False
        return True
    except (ValueError, socket.gaierror, UnicodeError):
        return False


def fetch(url: str, timeout: int = 15) -> dict | None:
    """Returns {"url", "text", "emails", "links"} or None. Never raises."""
    try:
        for _ in range(5):  # follow redirects by hand so every hop is checked
            if not is_public_url(url):
                return None
            r = requests.get(url, headers={"User-Agent": UA}, timeout=timeout, stream=True, allow_redirects=False)
            if r.is_redirect and r.headers.get("location"):
                url = urljoin(url, r.headers["location"])
                r.close()
                continue
            break
        else:
            return None
        with r:
            if r.status_code != 200 or "html" not in r.headers.get("content-type", "html"):
                return None
            raw = r.raw.read(MAX_BYTES, decode_content=True)
            html = raw.decode(r.encoding or "utf-8", errors="replace")
    except (requests.RequestException, OSError, ValueError):
        return None
    p = _Text()
    try:
        p.feed(html)
    # malformed HTML should not stop a run; the partial text parsed so far is kept
    except Exception:  # nosec B110
        pass
    text = re.sub(r"\s+", " ", " ".join(p.parts))
    emails = sorted({e.lower().rstrip(".") for e in EMAIL_RE.findall(html) if not e.lower().endswith(IMG_EXT)})
    links = [(urljoin(r.url, h), t) for h, t in p.links if h and not h.startswith(("mailto:", "tel:", "javascript:", "#"))]
    return {"url": r.url, "text": text, "emails": emails, "links": links}


def fetch_site(url: str, max_subpages: int = 3) -> list[dict]:
    """Home page plus a few about/contact/team pages on the same host."""
    home = fetch(url)
    if not home:
        return []
    pages = [home]
    host = urlparse(home["url"]).netloc
    seen = {home["url"]}
    for link, label in home["links"]:
        if len(pages) > max_subpages:
            break
        if urlparse(link).netloc != host or link in seen:
            continue
        if any(h in (link.lower() + " " + label.lower()) for h in SUBPAGE_HINTS):
            seen.add(link)
            pg = fetch(link)
            if pg:
                pages.append(pg)
    return pages
