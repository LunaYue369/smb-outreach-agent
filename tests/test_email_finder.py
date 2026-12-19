"""Email discovery: junk filtering, candidate scoring, the MX gate and domain handling."""

from types import SimpleNamespace

import pytest

from services import email_finder
from services.email_finder import _extract_best_email, extract_domain, find_email, is_junk_email


@pytest.fixture(autouse=True)
def _isolated(workspace, monkeypatch):
    monkeypatch.setattr(email_finder, "_has_mx_record", lambda domain: True)


@pytest.mark.parametrize(
    "address",
    [
        "",
        "not-an-email",
        "user@example.com",
        "info@domain.com",
        "hello@mysite.com",
        "abc123@sentry.io",
        "errors@o12345.ingest.sentry.io",
        "press@facebook.com",
        "clerk@cityhall.gov",
        "noreply@harborviewplumbing.test",
        "no-reply@harborviewplumbing.test",
        "postmaster@harborviewplumbing.test",
        "0123456789abcdef0123@harborviewplumbing.test",
        "a@harborviewplumbing.test",
        "logo@2x.png",
        "yourname@harborviewplumbing.test",
    ],
)
def test_junk_addresses_are_rejected(address):
    assert is_junk_email(address)


@pytest.mark.parametrize(
    "address",
    ["office@harborviewplumbing.test", "Dana.Lee@Harborviewplumbing.test ", "info@summitdental.test"],
)
def test_real_addresses_pass(address):
    assert not is_junk_email(address)


def test_mailto_beats_an_address_in_plain_text():
    html = """
    <p>Write to accounts@harborviewplumbing.test for billing.</p>
    <a href="mailto:dana@harborviewplumbing.test?subject=Hi">Email Dana</a>
    """
    assert _extract_best_email(html, "harborviewplumbing.test") == "dana@harborviewplumbing.test"


def test_contact_prefix_breaks_a_tie():
    html = "<p>dana@harborviewplumbing.test or info@harborviewplumbing.test</p>"
    assert _extract_best_email(html, "harborviewplumbing.test") == "info@harborviewplumbing.test"


def test_an_address_on_the_site_domain_beats_an_outside_one():
    html = """
    <a href="mailto:studio@webdesignco.test">Site by Web Design Co</a>
    <a href="mailto:dana@harborviewplumbing.test">Dana</a>
    """
    assert _extract_best_email(html, "harborviewplumbing.test") == "dana@harborviewplumbing.test"


def test_json_ld_email_is_found_inside_nested_data():
    html = """
    <script type="application/ld+json">
    {"@type": "Plumber", "contactPoint": [{"@type": "ContactPoint", "email": "mailto:office@harborviewplumbing.test"}]}
    </script>
    """
    assert _extract_best_email(html, "harborviewplumbing.test") == "office@harborviewplumbing.test"


def test_broken_json_ld_is_ignored():
    html = '<script type="application/ld+json">{not json</script><p>office@harborviewplumbing.test</p>'
    assert _extract_best_email(html, "harborviewplumbing.test") == "office@harborviewplumbing.test"


def test_address_only_inside_a_script_is_a_last_resort():
    html = '<script>var owner = "office@harborviewplumbing.test";</script>'
    assert _extract_best_email(html, "harborviewplumbing.test") == "office@harborviewplumbing.test"


def test_page_with_only_junk_returns_none():
    html = '<a href="mailto:noreply@harborviewplumbing.test">x</a> <img src="icon@2x.png"> user@example.com'
    assert _extract_best_email(html, "harborviewplumbing.test") is None


def test_mx_gate_falls_back_to_the_next_candidate(monkeypatch):
    monkeypatch.setattr(email_finder, "_has_mx_record", lambda domain: domain != "harborviewplumbing.test")
    html = """
    <a href="mailto:info@harborviewplumbing.test">Info</a>
    <p>dana.harborview@mailhost.test</p>
    """
    assert _extract_best_email(html, "harborviewplumbing.test") == "dana.harborview@mailhost.test"


def test_mx_gate_returns_none_when_no_domain_can_receive_mail(monkeypatch):
    monkeypatch.setattr(email_finder, "_has_mx_record", lambda domain: False)
    html = '<a href="mailto:info@harborviewplumbing.test">Info</a>'
    assert _extract_best_email(html, "harborviewplumbing.test") is None


@pytest.mark.parametrize(
    "url, expected",
    [
        ("https://www.harborviewplumbing.test/tacoma/?utm_source=gbp", "harborviewplumbing.test"),
        ("harborviewplumbing.test/contact", "harborviewplumbing.test"),
        ("WWW.Harborviewplumbing.TEST", "harborviewplumbing.test"),
        ("http://shop.harborviewplumbing.test:8080/x", "shop.harborviewplumbing.test"),
        ("", ""),
        (None, ""),
    ],
)
def test_extract_domain(url, expected):
    assert extract_domain(url) == expected


def test_find_email_tries_contact_pages_before_the_homepage(monkeypatch):
    requested = []

    def fake_get(url, **kwargs):
        requested.append(url)
        if url.endswith("/about"):
            return SimpleNamespace(ok=True, text='<a href="mailto:office@harborviewplumbing.test">Office</a>')
        return SimpleNamespace(ok=False, text="")

    monkeypatch.setattr(email_finder.requests, "get", fake_get)
    assert find_email("harborviewplumbing.test/") == "office@harborviewplumbing.test"
    assert requested[0] == "https://harborviewplumbing.test/contact"
    assert requested[-1] == "https://harborviewplumbing.test/about"


def test_find_email_survives_network_errors(monkeypatch):
    def fake_get(url, **kwargs):
        raise ConnectionError("down")

    monkeypatch.setattr(email_finder.requests, "get", fake_get)
    assert find_email("harborviewplumbing.test") is None
    assert find_email("") is None
