"""Finds a contact address on a company website: four extraction strategies, scoring, junk filtering and an MX check."""

import dns.resolver
import json
import logging
import re
from functools import lru_cache
from urllib.parse import urlparse

import requests
from bs4 import BeautifulSoup

from services.junk_list import is_learned_junk

log = logging.getLogger(__name__)

EMAIL_RE = re.compile(
    r"[a-zA-Z0-9](?:[a-zA-Z0-9._%+\-]{0,62}[a-zA-Z0-9])?@"
    r"[a-zA-Z0-9](?:[a-zA-Z0-9\-]{0,61}[a-zA-Z0-9])?"
    r"(?:\.[a-zA-Z0-9](?:[a-zA-Z0-9\-]{0,61}[a-zA-Z0-9])?)*"
    r"\.[a-zA-Z]{2,}"
)
MAILTO_RE = re.compile(r'mailto:([^"\'?\s&]+)', re.IGNORECASE)

CONTACT_PATHS = [
    "/contact", "/contact-us", "/about", "/about-us",
    "/team", "/about/contact", "/company/contact",
    "/get-in-touch", "/reach-us", "/support",
]

FAKE_SUFFIXES = (
    ".png", ".jpg", ".jpeg", ".gif", ".svg", ".css", ".js", ".webp",
    ".woff", ".woff2", ".ttf", ".eot", ".ico", ".map", ".pdf",
)

PLACEHOLDER_EMAILS = {
    "user@domain.com", "email@domain.com", "info@domain.com",
    "contact@domain.com", "admin@domain.com", "user@example.com",
    "email@example.com", "info@example.com", "test@example.com",
    "your@email.com", "name@domain.com", "example@example.com",
    "someone@example.com", "youremail@domain.com", "mail@example.com",
    "username@domain.com", "yourname@email.com", "name@email.com",
}

PLACEHOLDER_DOMAINS = {
    "domain.com", "example.com", "example.org", "example.net",
    "mysite.com", "yoursite.com", "yourdomain.com",
    "mywebsite.com", "yourwebsite.com", "yourname.com",
}

JUNK_DOMAINS = {
    "sentry.io", "wixpress.com", "sentry-next.wixpress.com",
    "bugsnag.com", "rollbar.com", "loggly.com", "newrelic.com",
    "w3.org", "schema.org", "json-ld.org", "microformats.org",
    "googleusercontent.com", "googleapis.com", "gstatic.com",
    "cloudflare.com", "cloudflare-dns.com", "cdnjs.cloudflare.com",
    "amazonaws.com", "azurewebsites.net", "herokuapp.com",
    "wordpress.org", "wordpress.com", "squarespace.com",
    "wix.com", "weebly.com", "shopify.com", "godaddy.com",
    "facebook.com", "twitter.com", "instagram.com", "linkedin.com",
    "youtube.com", "tiktok.com", "pinterest.com",
    "google.com", "apple.com", "microsoft.com",
    "mailchimp.com", "sendgrid.net", "mailgun.org", "constantcontact.com",
    "campaign-archive.com", "list-manage.com",
    "gov", "mil",
    "linktr.ee", "bit.ly", "t.co", "tinyurl.com", "goo.gl", "ow.ly",
}

JUNK_LOCAL_PREFIXES = (
    "noreply", "no-reply", "no_reply", "donotreply", "do-not-reply",
    "mailer-daemon", "postmaster", "hostmaster", "webmaster",
    "abuse", "unsubscribe", "bounce", "auto-reply",
    "example", "yourname",
)

HEX_HASH_RE = re.compile(r"^[0-9a-f]{16,}$")

GARBAGE_LOCAL_RE = re.compile(r"^[0-9a-f\-]{30,}$")

CONTACT_PREFIXES = {
    "info": 10, "contact": 10, "hello": 9, "hi": 9,
    "inquiries": 8, "inquiry": 8, "enquiries": 8,
    "sales": 7, "support": 6, "help": 6,
    "admin": 5, "office": 5, "general": 5,
    "reception": 5, "frontdesk": 5, "appointments": 5,
    "reservations": 5, "booking": 5, "orders": 5,
}

HEADERS = {
    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
                  "AppleWebKit/537.36 (KHTML, like Gecko) "
                  "Chrome/131.0.0.0 Safari/537.36",
    "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
    "Accept-Language": "en-US,en;q=0.5",
}

MX_CACHE_SIZE = 512


def is_junk_email(email: str) -> bool:
    """Whether an address is a placeholder, a technical address or one that bounced before."""
    e = email.lower().strip()
    if not e or "@" not in e:
        return True
    if e in PLACEHOLDER_EMAILS:
        return True
    local, _, domain = e.partition("@")
    if _is_junk_domain(domain):
        return True
    if _is_junk_local(local):
        return True
    if any(e.endswith(s) for s in FAKE_SUFFIXES):
        return True
    if is_learned_junk(e):
        return True
    return False


def find_email(website: str) -> str | None:
    """Try the contact pages, then the homepage; return the best address that passes validation, or None."""
    if not website:
        return None

    base = website.rstrip("/")
    if not base.startswith(("http://", "https://")):
        base = "https://" + base

    site_domain = extract_domain(base)

    paths_to_try = CONTACT_PATHS + [""]
    for path in paths_to_try:
        url = base + path
        try:
            resp = requests.get(url, timeout=10, headers=HEADERS, allow_redirects=True)
            if not resp.ok:
                continue

            best = _extract_best_email(resp.text, site_domain)
            if best:
                log.info("Found email %s on %s", best, url)
                return best

        except Exception:
            continue

    return None


def _extract_best_email(html: str, site_domain: str) -> str | None:
    candidates: dict[str, int] = {}

    soup = BeautifulSoup(html, "html.parser")

    _extract_mailto(html, candidates, base_score=50)

    _extract_jsonld(soup, candidates, base_score=40)

    _extract_visible_text(soup, candidates, base_score=20)

    _extract_raw_html(html, candidates, base_score=10)

    if not candidates:
        return None

    valid = {e: s for e, s in candidates.items() if not is_junk_email(e)}
    if not valid:
        return None

    scored = {}
    for email, score in valid.items():
        local = email.split("@")[0]
        prefix_bonus = CONTACT_PREFIXES.get(local, 0)
        domain = email.split("@")[1]
        domain_bonus = 15 if _domains_match(domain, site_domain) else 0
        scored[email] = score + prefix_bonus + domain_bonus

    best_email = max(scored, key=scored.get)

    domain = best_email.split("@")[1]
    if not _has_mx_record(domain):
        log.debug("No MX record for %s, skipping %s", domain, best_email)
        for email in sorted(scored, key=scored.get, reverse=True)[1:]:
            d = email.split("@")[1]
            if _has_mx_record(d):
                return email
        return None

    return best_email


def _extract_mailto(html: str, candidates: dict, base_score: int):
    for match in MAILTO_RE.finditer(html):
        raw = match.group(1).strip()
        email = raw.split("?")[0].lower().strip()
        if EMAIL_RE.fullmatch(email):
            candidates[email] = max(candidates.get(email, 0), base_score)


def _extract_jsonld(soup: BeautifulSoup, candidates: dict, base_score: int):
    for script in soup.find_all("script", type="application/ld+json"):
        try:
            data = json.loads(script.string or "")
            _walk_jsonld(data, candidates, base_score)
        except (json.JSONDecodeError, TypeError):
            continue


def _walk_jsonld(data, candidates: dict, base_score: int):
    if isinstance(data, dict):
        for key in ("email", "contactPoint", "author", "member"):
            if key in data:
                val = data[key]
                if isinstance(val, str):
                    email = val.lower().replace("mailto:", "").strip()
                    if EMAIL_RE.fullmatch(email):
                        candidates[email] = max(candidates.get(email, 0), base_score)
                elif isinstance(val, (dict, list)):
                    _walk_jsonld(val, candidates, base_score)
        for v in data.values():
            if isinstance(v, (dict, list)):
                _walk_jsonld(v, candidates, base_score)
    elif isinstance(data, list):
        for item in data:
            _walk_jsonld(item, candidates, base_score)


def _extract_visible_text(soup: BeautifulSoup, candidates: dict, base_score: int):
    for tag in soup.find_all(["script", "style", "noscript", "head", "meta", "link"]):
        tag.decompose()

    text = soup.get_text(separator=" ")
    for match in EMAIL_RE.finditer(text):
        email = match.group(0).lower()
        candidates[email] = max(candidates.get(email, 0), base_score)


def _extract_raw_html(html: str, candidates: dict, base_score: int):
    for match in EMAIL_RE.finditer(html):
        email = match.group(0).lower()
        if email not in candidates:
            candidates[email] = base_score


def _is_junk_domain(domain: str) -> bool:
    domain = domain.lower()
    if domain in PLACEHOLDER_DOMAINS:
        return True
    for junk in JUNK_DOMAINS:
        if domain == junk or domain.endswith("." + junk):
            return True
    return False


def _is_junk_local(local: str) -> bool:
    local = local.lower()
    if any(local.startswith(p) for p in JUNK_LOCAL_PREFIXES):
        return True
    if HEX_HASH_RE.match(local):
        return True
    if GARBAGE_LOCAL_RE.match(local):
        return True
    if len(local) < 2 or len(local) > 64:
        return True
    return False


@lru_cache(maxsize=MX_CACHE_SIZE)
def _has_mx_record(domain: str) -> bool:
    try:
        answers = dns.resolver.resolve(domain, "MX", lifetime=5)
        return len(answers) > 0
    except dns.resolver.NXDOMAIN:
        return False
    except (dns.resolver.NoAnswer, dns.resolver.NoNameservers,
            dns.exception.Timeout, dns.resolver.LifetimeTimeout):
        return True
    except Exception:
        return True


def extract_domain(url: str) -> str:
    """The bare lowercase hostname of a URL, without scheme, www, path or query."""
    if not url:
        return ""
    s = url.strip()
    if not s.startswith(("http://", "https://")):
        s = "http://" + s
    try:
        parsed = urlparse(s)
        host = parsed.hostname or ""
        return host.lower().removeprefix("www.")
    except Exception:
        return ""


def _domains_match(email_domain: str, site_domain: str) -> bool:
    ed = email_domain.lower().removeprefix("www.")
    sd = site_domain.lower().removeprefix("www.")
    return ed == sd or ed.endswith("." + sd) or sd.endswith("." + ed)
