"""
Fetch a company's website and pull out facts we can point to.

Discovery and enrichment use this as ground truth: a lead is only trusted once
its own website has been opened and matched to the company we were looking for.

URLs come from AI output and user input, so every hop is checked against
private/internal addresses before it is requested.
"""
import asyncio
import ipaddress
import re
import socket
from dataclasses import dataclass, field
from html.parser import HTMLParser
from typing import Dict, List, Optional, Tuple
from urllib.parse import unquote, urljoin, urlsplit

import httpx
from loguru import logger

from app.utils.email_sanitize import extract_first_email

LIVE = "live"                # page loaded with real content
PLACEHOLDER = "placeholder"  # parked / for sale / coming soon
BLOCKED = "blocked"          # site is up but refuses automated visits
UNREACHABLE = "unreachable"  # DNS / connection / HTTP error

MAX_BYTES = 1_500_000
MAX_REDIRECTS = 5
TIMEOUT = httpx.Timeout(12.0, connect=6.0)
HEADERS = {
    "User-Agent": "Mozilla/5.0 (compatible; DeepLeadsBot/1.0)",
    "Accept": "text/html,application/xhtml+xml",
    "Accept-Language": "en",
}

# Only meaningful on near-empty pages: real estate or product sites legitimately
# say "coming soon" about individual listings.
_PLACEHOLDER_RE = re.compile(
    r"coming soon|under construction|launching soon|parked domain|domain (?:name )?(?:is )?"
    r"(?:parked|for sale)|buy this domain|this domain|default web ?page|website is no longer|"
    r"account (?:has been )?suspended|future home of",
    re.I,
)
_PLACEHOLDER_MAX_TEXT = 600

_PAGE_KINDS: List[Tuple[str, re.Pattern]] = [
    ("team", re.compile(r"\b(team|leadership|management|people|founders?)\b", re.I)),
    ("about", re.compile(r"\b(about|company|who we are|our story)\b", re.I)),
    ("contact", re.compile(r"\bcontact\b", re.I)),
    # A bare "jobs" only counts as a whole label or path end: field-service software
    # has pages like /fm-jobs-work-orders.
    ("careers", re.compile(
        r"\b(careers?|join (?:us|our team)|we.?re hiring|vacanc(?:y|ies)|open (?:roles|positions))\b"
        r"|(?:^|\|)\s*jobs?\s*(?:\||$)", re.I)),
]
_JOB_BOARD_HOSTS = (
    "ashbyhq.com", "bamboohr.com", "breezy.hr", "dover.com", "greenhouse.io", "lever.co",
    "personio.com", "recruitee.com", "smartrecruiters.com", "teamtailor.com", "workable.com",
)

_SOCIAL_PATTERNS = {
    "linkedin": re.compile(r"^(?:[a-z]{2,3}\.)?linkedin\.com/(?:company|school|showcase)/[^/]+", re.I),
    "twitter": re.compile(r"^(?:twitter|x)\.com/(?!share|intent|home|search|hashtag|i/)[A-Za-z0-9_]+/?$", re.I),
    "facebook": re.compile(r"^(?:[a-z-]+\.)?facebook\.com/(?!sharer|share|dialog|tr\b|plugins)[^/]+", re.I),
    "instagram": re.compile(r"^instagram\.com/(?!p/|reel/|explore/)[^/]+/?$", re.I),
    "youtube": re.compile(r"^youtube\.com/(?:@|c/|channel/|user/)[^/]+", re.I),
    "github": re.compile(r"^github\.com/[^/]+/?$", re.I),
}

_EMAIL_RE = re.compile(r"[a-zA-Z0-9._%+\-]+@[a-zA-Z0-9.\-]+\.[a-zA-Z]{2,}")
_EMAIL_NOISE = re.compile(
    r"\.(?:png|jpe?g|gif|svg|webp|css|js)$|@(?:example|domain|email|yourcompany|company)\.|"
    r"sentry|wixpress",
    re.I,
)


# Shared mailboxes say nothing about which website a company owns.
FREE_MAIL = {
    "gmail.com", "googlemail.com", "outlook.com", "hotmail.com", "yahoo.com", "icloud.com",
    "live.com", "aol.com", "proton.me", "protonmail.com",
}


class UnsafeUrlError(ValueError):
    """The URL points at something we must not request from the server."""


@dataclass
class SitePage:
    url: str
    title: str
    text: str
    links: List[Tuple[str, str]] = field(default_factory=list)  # (absolute url, link text)
    kind: str = "home"


@dataclass
class SiteReport:
    status: str
    url: str
    pages: List[SitePage] = field(default_factory=list)
    emails: List[str] = field(default_factory=list)
    phones: List[str] = field(default_factory=list)
    socials: Dict[str, str] = field(default_factory=dict)
    careers_url: Optional[str] = None
    detail: str = ""

    @property
    def text(self) -> str:
        return "\n".join(p.text for p in self.pages)

    def as_prompt_text(self, per_page: int = 5000, total: int = 18000) -> str:
        """Page contents labelled by URL, for use as evidence in a prompt."""
        parts = []
        for page in self.pages:
            # Links worth citing: people's profiles, and individual openings on a careers page.
            useful = dict.fromkeys(
                (url, label) for url, label in page.links
                if "linkedin.com/in/" in url.lower()
                or (page.kind == "careers" and label and _is_opening(url, page.url))
            )
            links = "".join(f"\n- {label[:80] or 'profile'}: {url}" for url, label in list(useful)[:40])
            parts.append(
                f"[PAGE {page.url}]\nTITLE: {page.title}"
                + (f"\nLINKS:{links}" if links else "")
                + f"\n{page.text[:per_page]}"
            )
        return "\n\n".join(parts)[:total]

    def mentions(self, name: str) -> bool:
        """True if a person's full name appears on the site (whole words)."""
        words = re.findall(r"\w+", name.lower())
        if len(words) < 2:
            return False
        haystack = " ".join(re.findall(r"\w+", self.text.lower()))
        return f" {' '.join(words)} " in f" {haystack} "


def mentions_company(site: SiteReport, name: str) -> bool:
    """True if the site uses this company's name, ignoring spacing and legal suffixes."""
    def compact(text: str) -> str:
        return re.sub(r"[\W_]+", "", text.lower())

    bare = re.sub(r"\(.*?\)|\b(?:llc|l\.l\.c|ltd|limited|inc|corp|gmbh|fzco|fze|co)\b\.?", " ", name, flags=re.I)
    alternatives = [compact(bare)] + [compact(a) for a in re.findall(r"\((.*?)\)", name)]
    titles = " ".join(p.title for p in site.pages)
    haystack = compact(f"{domain_of(site.url)} {titles} {site.text}")
    return any(a and a in haystack for a in alternatives)


def domain_of(value: Optional[str]) -> Optional[str]:
    """Bare lowercase host of a URL or email ('https://www.a.com/x' -> 'a.com')."""
    if not value:
        return None
    v = str(value).strip().lower()
    if "@" in v and "://" not in v:
        v = v.rsplit("@", 1)[1]
    elif "://" in v:
        v = v.split("://", 1)[1]
    host = re.split(r"[/?#:]", v, maxsplit=1)[0]
    return re.sub(r"^www\.", "", host) or None


def same_site(a: Optional[str], b: Optional[str]) -> bool:
    """Same host, or one is a subdomain of the other."""
    da, db = domain_of(a), domain_of(b)
    if not da or not db:
        return False
    return da == db or da.endswith("." + db) or db.endswith("." + da)


def match_social(platform: str, url: Optional[str]) -> Optional[str]:
    """Return a clean profile URL if it really is one for `platform`, else None."""
    pattern = _SOCIAL_PATTERNS.get(platform)
    if not pattern or not url:
        return None
    bare = re.sub(r"^https?://", "", str(url).strip(), flags=re.I)
    bare = re.sub(r"^www\.", "", bare, flags=re.I).split("?")[0].split("#")[0].rstrip("/")
    if not pattern.match(bare) or " " in bare:
        return None
    # Country and mobile hosts (ae.linkedin.com, m.facebook.com) show the same profile.
    return "https://www." + re.sub(r"^[a-z-]+\.(?=(?:linkedin|facebook)\.com/)", "", bare, flags=re.I)


def _on_job_board(url: str) -> bool:
    host = domain_of(url) or ""
    return any(host == h or host.endswith("." + h) for h in _JOB_BOARD_HOSTS)


def _is_opening(url: str, careers_url: str) -> bool:
    """A link from a careers page to one specific job, rather than site navigation."""
    path, base = urlsplit(url).path.rstrip("/"), urlsplit(careers_url).path.rstrip("/")
    below = same_site(url, careers_url) and bool(base) and path.startswith(base + "/")
    return below or _on_job_board(url) or bool(re.search(r"/(?:jobs?|positions?|vacanc\w+|openings?)/", path, re.I))


class _PageParser(HTMLParser):
    _SKIP = {"script", "style", "noscript", "svg", "template"}

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.title = ""
        self.meta: List[str] = []
        self.chunks: List[str] = []
        self.links: List[List[str]] = []
        self.cf_emails: List[str] = []
        self._skip = 0
        self._in_title = False
        self._in_link = False

    def handle_starttag(self, tag, attrs):
        a = {k: v or "" for k, v in attrs}
        if tag in self._SKIP:
            self._skip += 1
        elif tag == "title":
            self._in_title = True
        elif tag == "meta" and (a.get("name") or a.get("property", "")).lower() in (
            "description", "og:description", "og:site_name",
        ):
            self.meta.append(a.get("content", ""))
        elif tag == "a" and a.get("href"):
            self.links.append([a["href"], a.get("aria-label", "")])
            self._in_link = True
        if a.get("data-cfemail"):
            self.cf_emails.append(a["data-cfemail"])

    def handle_endtag(self, tag):
        if tag in self._SKIP:
            self._skip = max(0, self._skip - 1)
        elif tag == "title":
            self._in_title = False
        elif tag == "a":
            self._in_link = False

    def handle_data(self, data):
        if self._skip or not data.strip():
            return
        text = " ".join(data.split())
        if self._in_title:
            self.title += text
            return
        self.chunks.append(text)
        if self._in_link and self.links:
            self.links[-1][1] = f"{self.links[-1][1]} {text}".strip()


def _decode_cf_email(encoded: str) -> Optional[str]:
    """Cloudflare shows visitors an email but serves it XOR-encoded in the HTML."""
    try:
        raw = bytes.fromhex(encoded)
        return bytes(b ^ raw[0] for b in raw[1:]).decode()
    except (ValueError, IndexError):
        return None


def parse_page(url: str, html: str, kind: str = "home") -> Tuple[SitePage, List[str], List[str]]:
    """Return (page, emails, phones) for one HTML document."""
    parser = _PageParser()
    parser.feed(html)
    text = "\n".join([m for m in parser.meta if m] + parser.chunks)

    emails, phones, links = [], [], []
    for href, label in parser.links:
        href = href.strip()
        low = href.lower()
        if low.startswith("mailto:"):
            emails.append(unquote(href[7:].split("?")[0]))
        elif low.startswith("tel:"):
            phones.append(unquote(href[4:]).strip())
        elif not low.startswith(("javascript:", "#", "data:")):
            try:
                links.append((urljoin(url, href), label))
            except ValueError:
                continue
    emails += [e for e in map(_decode_cf_email, parser.cf_emails) if e]
    emails += _EMAIL_RE.findall(text)

    clean = [extract_first_email(e) for e in emails]
    clean = [e for e in dict.fromkeys(clean) if e and not _EMAIL_NOISE.search(e)]
    phones = [p for p in dict.fromkeys(phones) if len(re.sub(r"\D", "", p)) >= 7]
    page = SitePage(url=url, title=parser.title.strip(), text=text, links=links, kind=kind)
    return page, clean, phones


async def _assert_public(url: str) -> None:
    parts = urlsplit(url)
    if parts.scheme not in ("http", "https") or not parts.hostname:
        raise UnsafeUrlError(f"Unsupported URL: {url}")
    if parts.port not in (None, 80, 443):
        raise UnsafeUrlError(f"Non-standard port: {url}")
    loop = asyncio.get_running_loop()
    infos = await loop.getaddrinfo(parts.hostname, None, type=socket.SOCK_STREAM)
    for info in infos:
        if not ipaddress.ip_address(info[4][0].split("%")[0]).is_global:
            raise UnsafeUrlError(f"Non-public address: {parts.hostname}")


async def _fetch(client: httpx.AsyncClient, url: str) -> Tuple[int, str, str]:
    """GET with per-hop safety checks. Returns (status code, final url, html)."""
    for _ in range(MAX_REDIRECTS + 1):
        await _assert_public(url)
        async with client.stream("GET", url) as resp:
            if resp.is_redirect and resp.headers.get("location"):
                url = urljoin(url, resp.headers["location"])
                continue
            if resp.status_code < 400 and "html" not in resp.headers.get("content-type", "html"):
                return resp.status_code, url, ""
            body = bytearray()
            async for chunk in resp.aiter_bytes():
                body += chunk
                if len(body) >= MAX_BYTES:
                    break
            return resp.status_code, url, bytes(body).decode(resp.encoding or "utf-8", "replace")
    raise httpx.TooManyRedirects("Too many redirects")


def _pick_subpages(home: SitePage, limit: int) -> List[Tuple[str, str]]:
    """One best link per page kind (team, about, contact, careers)."""
    picked: Dict[str, str] = {}
    for link, label in home.links:
        internal = same_site(link, home.url)
        job_board = _on_job_board(link)
        if not (internal or job_board) or link.split("#")[0].rstrip("/") == home.url.rstrip("/"):
            continue
        path = urlsplit(link).path.rstrip("/")
        words = "|".join([re.sub(r"[-_/.]+", " ", path), path.rsplit("/", 1)[-1], label])
        for kind, pattern in _PAGE_KINDS:
            if kind not in picked and (pattern.search(words) or (kind == "careers" and job_board)):
                picked[kind] = link.split("#")[0]
                break
    return list(picked.items())[:limit]


async def inspect_site(
    url: str, max_subpages: int = 0, transport: Optional[httpx.AsyncBaseTransport] = None
) -> SiteReport:
    """Open a website (and optionally its key subpages) and report what is there."""
    url = url if "://" in url else f"https://{url}"
    host = domain_of(url) or ""
    attempts = list(dict.fromkeys([url, f"https://www.{host}", f"http://{host}"]))

    async with httpx.AsyncClient(
        headers=HEADERS, timeout=TIMEOUT, follow_redirects=False, transport=transport
    ) as client:
        code, final_url, html, error = 0, url, "", "no response"
        for attempt in attempts:
            try:
                code, final_url, html = await _fetch(client, attempt)
                error = ""
                if code < 400:
                    break
            except UnsafeUrlError as exc:
                return SiteReport(status=UNREACHABLE, url=url, detail=str(exc))
            except (httpx.HTTPError, httpx.InvalidURL, OSError, ValueError) as exc:
                error = error or type(exc).__name__

        if code in (401, 403, 405, 406, 429, 503):
            return SiteReport(BLOCKED, final_url, detail=f"Site refused automated access (HTTP {code})")
        if not code or code >= 400:
            return SiteReport(UNREACHABLE, url, detail=f"HTTP {code}" if code else f"Could not load ({error})")

        home, emails, phones = parse_page(final_url, html)
        if len(home.text) < _PLACEHOLDER_MAX_TEXT and _PLACEHOLDER_RE.search(f"{home.title} {home.text}"):
            return SiteReport(PLACEHOLDER, final_url, pages=[home], detail="Placeholder or parked page")

        report = SiteReport(LIVE, final_url, pages=[home], emails=emails, phones=phones)
        subpages = _pick_subpages(home, limit=len(_PAGE_KINDS))
        report.careers_url = dict(subpages).get("careers")

        async def load(kind: str, link: str):
            try:
                sub_code, sub_url, sub_html = await _fetch(client, link)
                return parse_page(sub_url, sub_html, kind) if sub_code < 400 and sub_html else None
            except (httpx.HTTPError, httpx.InvalidURL, OSError, ValueError) as exc:
                logger.debug(f"Skipping {link}: {exc}")
                return None

        for loaded in await asyncio.gather(*(load(k, u) for k, u in subpages[:max_subpages])):
            if loaded:
                report.pages.append(loaded[0])
                report.emails += [e for e in loaded[1] if e not in report.emails]
                report.phones += [p for p in loaded[2] if p not in report.phones]

    for page in report.pages:
        for link, _ in page.links:
            for platform in _SOCIAL_PATTERNS:
                if platform not in report.socials and (profile := match_social(platform, link)):
                    report.socials[platform] = profile
    # An address on the company's own domain beats a third party's (e.g. web agency credit).
    report.emails.sort(key=lambda e: not same_site(e, report.url))
    return report
