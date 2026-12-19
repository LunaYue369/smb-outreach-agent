"""Prospecting: parsing scraper output, the three dedup keys, and the whole run with a fake scraper and Drive."""

import csv
import json
import os

import pytest

from auto import prospect_pipeline as pp
from conftest import AVERY

SCRAPER_COLUMNS = ["title", "website", "category", "phone", "review_rating", "review_count", "emails", "complete_address"]


def scraper_row(title, website, emails="", phone="", city="Tacoma", state="WA"):
    return {
        "title": title,
        "website": website,
        "category": "Plumber",
        "phone": phone,
        "review_rating": "4.7",
        "review_count": "88",
        "emails": emails,
        "complete_address": json.dumps({"city": city, "state": state, "country": "US"}),
    }


def write_scraper_csv(path, rows):
    with open(path, "w", encoding="utf-8", newline="") as f:
        writer = csv.DictWriter(f, fieldnames=SCRAPER_COLUMNS)
        writer.writeheader()
        writer.writerows(rows)
    return str(path)


@pytest.fixture
def run(workspace, db, say, monkeypatch, tmp_path):
    """Run the prospect pipeline over the given scraper rows; returns the uploaded file names."""
    uploads = []
    monkeypatch.setattr(pp, "find_email", lambda website: None)
    monkeypatch.setattr(pp.drive_uploader, "upload_csv", lambda user, path, name: uploads.append((path, name)))

    def go(rows, template="comprehensive", found_on_site=None):
        monkeypatch.setattr(pp, "_run_scraper", lambda *a, **k: write_scraper_csv(tmp_path / "raw.csv", rows))
        if found_on_site:
            monkeypatch.setattr(pp, "find_email", lambda website: found_on_site.get(website))
        pp.run_prospect(AVERY, ["plumbers in Tacoma, WA"], say, template=template)
        return uploads

    return go


def read_csv(path):
    with open(path, encoding="utf-8") as f:
        return list(csv.DictReader(f))


# ── parsing ──────────────────────────────────────────────────────────


def test_parse_reads_address_json_and_skips_rows_without_name_or_website(workspace, tmp_path):
    path = write_scraper_csv(
        tmp_path / "raw.csv",
        [
            scraper_row("Harborview Plumbing", "https://harborviewplumbing.test", "office@harborviewplumbing.test"),
            scraper_row("", "https://noname.test", "a@noname.test"),
            scraper_row("No Website Plumbing", "", "x@nowebsite.test"),
        ],
    )
    leads = pp._parse_gosom_csv(path)
    assert [l["company_name"] for l in leads] == ["Harborview Plumbing"]
    assert leads[0]["city"] == "Tacoma" and leads[0]["state"] == "WA" and leads[0]["industry"] == "Plumber"


def test_parse_decodes_url_encoded_addresses_and_skips_junk(workspace, tmp_path):
    path = write_scraper_csv(
        tmp_path / "raw.csv",
        [scraper_row("Harborview Plumbing", "https://harborviewplumbing.test", "noreply@harborviewplumbing.test, %20Office@Harborviewplumbing.test")],
    )
    assert pp._parse_gosom_csv(path)[0]["contact_email"] == "office@harborviewplumbing.test"


def test_parse_tolerates_a_broken_address_field(workspace, tmp_path):
    row = scraper_row("Harborview Plumbing", "https://harborviewplumbing.test")
    row["complete_address"] = "{broken"
    lead = pp._parse_gosom_csv(write_scraper_csv(tmp_path / "raw.csv", [row]))[0]
    assert lead["city"] == "" and lead["contact_email"] == ""


# ── dedup keys ───────────────────────────────────────────────────────


@pytest.mark.parametrize(
    "raw, expected",
    [("(253) 555-0188", "2535550188"), ("+1 253-555-0188", "2535550188"), ("253.555.0188", "2535550188"), ("", ""), (None, "")],
)
def test_normalize_phone(raw, expected):
    assert pp._normalize_phone(raw) == expected


def test_company_key_needs_a_name_and_a_city():
    assert pp._company_key({"company_name": "  Joe's   Pizza ", "city": "Tacoma", "state": "WA"}) == "joe's pizza|tacoma|wa"
    assert pp._company_key({"company_name": "Joe's Pizza", "city": ""}) == ""
    assert pp._company_key({"company_name": "", "city": "Tacoma"}) == ""


@pytest.mark.parametrize(
    "lead",
    [
        {"website": "https://www.harborviewplumbing.test/contact"},
        {"website": "https://other.test", "phone": "+1 (253) 555-0188"},
        {"website": "https://other.test", "company_name": "harborview  plumbing", "city": "TACOMA", "state": "wa"},
    ],
)
def test_any_one_of_three_keys_marks_a_lead_as_already_prospected(lead):
    log = {"domains": {"harborviewplumbing.test"}, "phones": {"2535550188"}, "companies": {"harborview plumbing|tacoma|wa"}}
    assert pp._lead_is_prospected(lead, log)


def test_a_new_lead_is_not_marked_as_prospected():
    log = {"domains": {"harborviewplumbing.test"}, "phones": {"2535550188"}, "companies": set()}
    assert not pp._lead_is_prospected({"website": "https://summitdental.test", "phone": "206-555-0101"}, log)


# ── the whole run ────────────────────────────────────────────────────


def test_run_writes_a_tagged_csv_uploads_it_and_records_the_leads(run, db, say):
    uploads = run([scraper_row("Harborview Plumbing", "https://harborviewplumbing.test", "office@harborviewplumbing.test", "(253) 555-0188")])

    assert len(uploads) == 1
    path, name = uploads[0]
    assert name.startswith("prospect_") and name.endswith("__comprehensive.csv")
    assert read_csv(path)[0]["contact_email"] == "office@harborviewplumbing.test"

    saved = list(db.collection("prospects").docs.values())
    assert saved[0]["domain"] == "harborviewplumbing.test"
    assert saved[0]["phone"] == "2535550188"
    assert saved[0]["company_key"] == "harborview plumbing|tacoma|wa"
    assert saved[0]["prospected_by_user_id"] == AVERY
    assert "Ready in Drive: 1" in say.text


def test_run_without_a_template_writes_an_untagged_file(run):
    uploads = run([scraper_row("Harborview Plumbing", "https://harborviewplumbing.test", "office@harborviewplumbing.test")], template=None)
    assert "__" not in uploads[0][1]


def test_second_run_skips_what_the_first_run_found(run, say):
    rows = [scraper_row("Harborview Plumbing", "https://harborviewplumbing.test", "office@harborviewplumbing.test")]
    run(rows)
    uploads = run(rows)
    assert len(uploads) == 1
    assert "Skipped 1 previously-prospected companies." in say.text
    assert "No new leads after dedup." in say.text


def test_run_skips_companies_this_user_already_emailed(run, db, say):
    db.collection(f"users/{AVERY}/emails").document("m1").set({"status": "sent", "contact_email": "Dana@harborviewplumbing.test"})
    uploads = run([scraper_row("Harborview Plumbing", "https://harborviewplumbing.test", "office@harborviewplumbing.test")])
    assert uploads == []
    assert "Skipped 1 already-contacted companies." in say.text


def test_missing_addresses_are_looked_up_on_the_website(run, say):
    uploads = run(
        [
            scraper_row("Harborview Plumbing", "https://harborviewplumbing.test", ""),
            scraper_row("Summit Dental", "https://summitdental.test", ""),
        ],
        found_on_site={"https://harborviewplumbing.test": "office@harborviewplumbing.test"},
    )
    rows = read_csv(uploads[0][0])
    assert [r["company_name"] for r in rows] == ["Harborview Plumbing"]
    assert "Dropped 1 companies (no email found anywhere)." in say.text


def test_two_companies_sharing_one_inbox_produce_one_row(run, say):
    uploads = run(
        [
            scraper_row("Harborview Plumbing Tacoma", "https://harborview-tacoma.test", "franchise@harborviewgroup.test", "253-555-0101"),
            scraper_row("Harborview Plumbing Lakewood", "https://harborview-lakewood.test", "Franchise@harborviewgroup.test", "253-555-0102", city="Lakewood"),
        ]
    )
    assert len(read_csv(uploads[0][0])) == 1
    assert "Dropped 1 in-batch duplicate emails" in say.text


def test_a_failed_upload_keeps_the_local_file_and_still_records_the_leads(run, db, say, monkeypatch):
    def boom(*args):
        raise RuntimeError("quota")

    monkeypatch.setattr(pp.drive_uploader, "upload_csv", boom)
    run([scraper_row("Harborview Plumbing", "https://harborviewplumbing.test", "office@harborviewplumbing.test")])
    assert "Drive upload failed: quota" in say.text
    assert len(db.collection("prospects").docs) == 1
    folder = pp._prospect_dir(AVERY)
    assert any(name.endswith("__comprehensive.csv") for name in os.listdir(folder))


def test_an_empty_scrape_stops_early(workspace, db, say, monkeypatch):
    monkeypatch.setattr(pp, "_run_scraper", lambda *a, **k: None)
    pp.run_prospect(AVERY, ["plumbers in Tacoma, WA"], say)
    assert say.messages[-1] == "Scraper returned no results."
