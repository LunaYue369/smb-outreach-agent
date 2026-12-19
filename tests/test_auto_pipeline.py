"""The campaign run: template routing by file name, the write-review loop, sending, and the stop signal."""

import pandas as pd
import pytest

from agents import copywriter, researcher, reviewer
from auto import auto_pipeline as ap
from conftest import APPROVE, AVERY, BRIEF, GOOD_DRAFT, JORDAN, REJECT, company
from core import state
from services import email_sender

# ── template routing ─────────────────────────────────────────────────


@pytest.mark.parametrize(
    "name, expected",
    [
        ("prospect_20260514_101500__comprehensive.csv", "comprehensive"),
        ("prospect_20260514_101500__quick-note.csv", "quick-note"),
        ("leads__old__discovery.xlsx", "discovery"),
        ("prospect_20260514_101500.csv", None),
        ("prospect__two_words.csv", None),
        ("prospect__.csv", None),
    ],
)
def test_template_is_read_from_the_file_name_suffix(name, expected):
    assert ap._extract_template_from_filename(name) == expected


# ── write and review ─────────────────────────────────────────────────


def test_approved_on_the_first_round(souls, scripted_llm):
    llm = scripted_llm([GOOD_DRAFT, APPROVE], copywriter, reviewer)
    result = ap._write_and_review(company(brief=BRIEF), "c1", AVERY, "comprehensive")
    assert result["_review_failed"] is False
    assert result["subject"] == "Unpaid invoices at Harborview"
    assert result["reviewer_rounds"] == 1 and result["reviewer_verdict"] == "Clear and specific."
    assert result["template"] == "comprehensive"
    assert len(llm.requests) == 2


def test_a_rejected_draft_is_rewritten_with_the_feedback(souls, scripted_llm):
    second = GOOD_DRAFT.replace("Unpaid invoices at Harborview", "Second attempt")
    llm = scripted_llm([GOOD_DRAFT, REJECT, second, APPROVE], copywriter, reviewer)
    result = ap._write_and_review(company(brief=BRIEF), "c1", AVERY, "comprehensive")

    assert result["_review_failed"] is False
    assert result["subject"] == "Second attempt"
    assert result["reviewer_rounds"] == 2
    rewrite_request = llm.user_message(2)
    assert "States a 40% saving that is not in the product facts" in rewrite_request
    assert "Subject: Unpaid invoices at Harborview" in rewrite_request


def test_three_rejections_discard_the_email(souls, scripted_llm):
    llm = scripted_llm([GOOD_DRAFT, REJECT, GOOD_DRAFT, REJECT, GOOD_DRAFT, REJECT, GOOD_DRAFT], copywriter, reviewer)
    result = ap._write_and_review(company(brief=BRIEF), "c1", AVERY, "comprehensive")
    assert result["_review_failed"] is True
    assert result["reviewer_rounds"] == 3
    assert len(llm.requests) == 7


def test_an_unparseable_review_counts_as_a_rejection(souls, scripted_llm):
    scripted_llm([GOOD_DRAFT, "not json", GOOD_DRAFT, APPROVE], copywriter, reviewer)
    result = ap._write_and_review(company(brief=BRIEF), "c1", AVERY, "comprehensive")
    assert result["_review_failed"] is False and result["reviewer_rounds"] == 2


# ── the whole run ────────────────────────────────────────────────────


class FakeGmail:
    def __init__(self, fail_for=()):
        self.sent = []
        self._fail_for = set(fail_for)

    def __call__(self, user_id, to, subject, body):
        if to in self._fail_for:
            return None
        self.sent.append({"to": to, "subject": subject, "body": body})
        return {"id": f"msg{len(self.sent)}", "threadId": f"thr{len(self.sent)}"}


@pytest.fixture
def campaign(souls, db, say, monkeypatch):
    """Run one Drive file through the pipeline with fake Drive, research cache, Gmail and no delays."""
    gmail = FakeGmail()
    monkeypatch.setattr(email_sender, "send_email", gmail)
    monkeypatch.setattr(email_sender, "_human_delay", lambda: 0)
    monkeypatch.setattr(ap.time, "sleep", lambda seconds: None)
    monkeypatch.setattr(researcher, "_fetch_website", lambda domain: "Emergency plumbing in Tacoma.")
    marked = []
    monkeypatch.setattr(ap.drive_poller, "mark_processed", lambda user, file_id, name: marked.append(name))

    def go(user_id, file_name, rows):
        frame = pd.DataFrame(rows)
        monkeypatch.setattr(ap.drive_poller, "poll_new_files", lambda user: [{"id": "f1", "name": file_name, "mimeType": "text/csv"}])
        monkeypatch.setattr(ap.drive_poller, "download_file", lambda user, info: frame)
        state.start_auto(user_id)
        ap.run_auto_pipeline(user_id, say)
        return gmail, marked

    yield go
    state.stop_auto(AVERY)
    state.stop_auto(JORDAN)


ROWS = [
    {"Company Name": "Harborview Plumbing", "Email": "office@harborviewplumbing.test", "Website": "harborviewplumbing.test", "Industry": "Plumber"},
    {"Company Name": "Summit Dental", "Email": "hello@summitdental.test", "Website": "summitdental.test", "Industry": "Dentist"},
]


def test_ai_template_researches_writes_reviews_and_sends(campaign, scripted_llm, db, say, monkeypatch):
    monkeypatch.setattr(ap, "MAX_WORKERS", 1)
    scripted_llm([BRIEF, BRIEF, GOOD_DRAFT, APPROVE, GOOD_DRAFT, APPROVE], researcher, copywriter, reviewer)

    gmail, marked = campaign(AVERY, "prospect_1__comprehensive.csv", ROWS)

    assert sorted(m["to"] for m in gmail.sent) == ["hello@summitdental.test", "office@harborviewplumbing.test"]
    assert all(m["body"].startswith("Hello,\n\n") for m in gmail.sent)
    stored = list(db.collection(f"users/{AVERY}/emails").docs.values())
    assert {d["status"] for d in stored} == {"sent"}
    assert {d["template"] for d in stored} == {"comprehensive"}
    assert all(d["reviewer_rounds"] == 1 and d["gmail_thread_id"] for d in stored)
    assert marked == ["prospect_1__comprehensive.csv"]
    assert "Campaign complete — sent 2, failed 0" in say.text
    assert say.messages[-1] == ":white_check_mark: Auto run complete."


def test_research_is_cached_by_domain(campaign, scripted_llm, db, monkeypatch):
    monkeypatch.setattr(ap, "MAX_WORKERS", 1)
    scripted_llm([BRIEF, GOOD_DRAFT, APPROVE], researcher, copywriter, reviewer)
    campaign(AVERY, "prospect_1__comprehensive.csv", ROWS[:1])
    cached = db.collection("research_cache").docs["harborviewplumbing.test"]
    assert cached["brief"]["pain_point"] == BRIEF["pain_point"]
    assert cached["expires_at"] > cached["cached_at"]


def test_a_discarded_email_is_recorded_and_not_sent(campaign, scripted_llm, db, say, monkeypatch):
    monkeypatch.setattr(ap, "MAX_WORKERS", 1)
    scripted_llm([BRIEF, GOOD_DRAFT, REJECT, GOOD_DRAFT, REJECT, GOOD_DRAFT, REJECT, GOOD_DRAFT], researcher, copywriter, reviewer)
    gmail, _ = campaign(AVERY, "prospect_1__comprehensive.csv", ROWS[:1])

    assert gmail.sent == []
    stored = list(db.collection(f"users/{AVERY}/emails").docs.values())
    assert [d["status"] for d in stored] == ["rejected_by_reviewer"]
    assert stored[0]["reviewer_rounds"] == 3
    assert ":warning: No emails passed review. Nothing to send." in say.text


def test_static_template_sends_without_any_model_call(campaign, scripted_llm, db):
    llm = scripted_llm([], researcher, copywriter, reviewer)
    gmail, _ = campaign(JORDAN, "prospect_1__quick-note.csv", [dict(ROWS[0], **{"First Name": "dana"})])
    assert llm.requests == []
    assert gmail.sent[0]["subject"] == "quick question"
    assert gmail.sent[0]["body"].startswith("Hi Dana,")
    assert list(db.collection(f"users/{JORDAN}/emails").docs.values())[0]["template"] == "quick-note"


def test_a_file_without_a_template_suffix_is_skipped(campaign, scripted_llm, say):
    llm = scripted_llm([], researcher, copywriter, reviewer)
    gmail, _ = campaign(AVERY, "prospect_1.csv", ROWS)
    assert gmail.sent == [] and llm.requests == []
    assert "has no `__<template>` suffix" in say.text


def test_a_file_tagged_for_someone_elses_template_is_skipped(campaign, scripted_llm, say):
    scripted_llm([], researcher, copywriter, reviewer)
    gmail, _ = campaign(AVERY, "prospect_1__quick-note.csv", ROWS)
    assert gmail.sent == []
    assert "tags template `quick-note` which you don't have" in say.text
    assert "`comprehensive`, `discovery`" in say.text


def test_addresses_already_emailed_are_not_emailed_again(campaign, scripted_llm, db, say):
    scripted_llm([], researcher, copywriter, reviewer)
    emails = db.collection(f"users/{JORDAN}/emails")
    emails.document("old1").set({"status": "sent", "contact_email": "OFFICE@harborviewplumbing.test"})
    gmail, _ = campaign(JORDAN, "prospect_1__quick-note.csv", ROWS[:1])
    assert gmail.sent == []
    assert "No new companies" in say.text


def test_a_gmail_failure_is_recorded_as_failed(campaign, scripted_llm, db, say, monkeypatch):
    scripted_llm([], researcher, copywriter, reviewer)
    monkeypatch.setattr(email_sender, "send_email", FakeGmail(fail_for={"office@harborviewplumbing.test"}))
    campaign(JORDAN, "prospect_1__quick-note.csv", ROWS)
    statuses = sorted(d["status"] for d in db.collection(f"users/{JORDAN}/emails").docs.values())
    assert statuses == ["failed", "sent"]
    assert "Campaign complete — sent 1, failed 1" in say.text


def test_stop_auto_halts_before_the_next_email(campaign, scripted_llm, db, say, monkeypatch):
    scripted_llm([], researcher, copywriter, reviewer)
    sent = []

    def send_then_stop(user_id, to, subject, body):
        sent.append(to)
        state.stop_auto(user_id)
        return {"id": "msg1", "threadId": "thr1"}

    monkeypatch.setattr(email_sender, "send_email", send_then_stop)
    campaign(JORDAN, "prospect_1__quick-note.csv", ROWS)
    assert len(sent) == 1
    assert say.messages[-1] == ":stop_sign: Auto run interrupted by `stop auto`."


def test_an_empty_folder_tells_the_user_to_prospect_first(souls, db, say, monkeypatch):
    monkeypatch.setattr(ap.drive_poller, "poll_new_files", lambda user: [])
    state.start_auto(AVERY)
    ap.run_auto_pipeline(AVERY, say)
    assert "No unprocessed files in Drive" in say.text
    assert not state.is_auto_running(AVERY)
