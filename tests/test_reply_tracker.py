"""Reply tracking: classification without a model, quoted-text stripping, and matching replies to sent threads."""

import base64
from datetime import datetime, timedelta, timezone

import pytest

from agents import reply_analyzer
from auto import track_pipeline
from conftest import AVERY
from services import junk_list, reply_tracker
from services.reply_tracker import _classify_reply, _decode_body, _strip_quoted_text


def header(name, value):
    return {"name": name, "value": value}


@pytest.mark.parametrize(
    "sender, subject, body, headers, expected",
    [
        ("Mail Delivery Subsystem <mailer-daemon@googlemail.test>", "Delivery Status Notification (Failure)", "Address not found", [], "bounce"),
        ("it@oldmill.test", "Undeliverable: Unpaid invoices", "", [], "bounce"),
        ("it@oldmill.test", "Re: hello", "550 5.1.1 user unknown", [], "bounce"),
        ("dana@harborviewplumbing.test", "Automatic reply: Unpaid invoices", "Back Monday.", [], "ooo"),
        ("dana@harborviewplumbing.test", "Re: Unpaid invoices", "Back Monday.", [header("Auto-Submitted", "auto-replied")], "ooo"),
        ("dana@harborviewplumbing.test", "Re: Unpaid invoices", "Back Monday.", [header("X-Autoreply", "yes")], "ooo"),
        ("filter@harborviewplumbing.test", "Re: Unpaid invoices", "Your message was identified as spam.", [], "spam_auto"),
        ("dana@harborviewplumbing.test", "Re: Unpaid invoices", "Sure, call me Tuesday.", [header("Auto-Submitted", "no")], "human"),
        ("dana@harborviewplumbing.test", "Re: Unpaid invoices", "Not interested, thanks.", [], "human"),
    ],
)
def test_classification(sender, subject, body, headers, expected):
    assert _classify_reply(sender, subject, body, headers) == expected


def test_quoted_history_is_removed():
    body = "Sure, call me Tuesday.\n\nOn Mon, May 4, 2026 at 9:12 AM Avery Stone <avery@pinecrest.example> wrote:\n> Hello,\n> Saw your trucks."
    assert _strip_quoted_text(body) == "Sure, call me Tuesday."


def test_outlook_style_history_is_removed():
    body = "Please remove me.\n\n-----Original Message-----\nFrom: Avery Stone\nSent: Monday\nHello,"
    assert _strip_quoted_text(body) == "Please remove me."


def test_inline_quote_lines_are_dropped_but_the_answer_is_kept():
    assert _strip_quoted_text("> who sends the invoice?\nI do, at night.") == "I do, at night."


def encode(text):
    return base64.urlsafe_b64encode(text.encode()).decode()


def test_decode_finds_plain_text_at_any_depth():
    assert _decode_body({"mimeType": "text/plain", "body": {"data": encode("top")}}) == "top"
    nested = {"mimeType": "multipart/mixed", "parts": [{"mimeType": "multipart/alternative", "parts": [{"mimeType": "text/html", "body": {"data": encode("<p>x</p>")}}, {"mimeType": "text/plain", "body": {"data": encode("deep")}}]}]}
    assert _decode_body(nested) == "deep"
    assert _decode_body({"mimeType": "text/html", "body": {"data": encode("<p>x</p>")}}) == ""


# ── matching replies to what was sent ────────────────────────────────


class Call:
    def __init__(self, result):
        self._result = result

    def execute(self):
        return self._result


class FakeGmailService:
    """Serves an inbox listing and full threads the way the Gmail API client does."""

    def __init__(self, threads):
        self._threads = threads
        self.thread_fetches = []

    def users(self):
        return self

    def messages(self):
        return self

    def threads(self):
        return self

    def list(self, **kwargs):
        return Call({"messages": [{"threadId": tid} for tid in self._threads]})

    def get(self, id, **kwargs):
        self.thread_fetches.append(id)
        return Call({"messages": self._threads[id]})


def message(msg_id, sender, subject, text, when, headers=()):
    return {
        "id": msg_id,
        "internalDate": str(int(when.timestamp() * 1000)),
        "payload": {
            "mimeType": "text/plain",
            "body": {"data": encode(text)},
            "headers": [header("From", sender), header("Subject", subject), header("Date", when.isoformat()), *headers],
        },
    }


SENT_AT = datetime(2026, 5, 4, 16, 0, tzinfo=timezone.utc)


@pytest.fixture
def inbox(workspace, db, monkeypatch):
    emails = db.collection(f"users/{AVERY}/emails")
    emails.document("m1").set(
        {"status": "sent", "contact_email": "office@harborviewplumbing.test", "company_name": "Harborview Plumbing", "industry": "Plumber", "subject": "Unpaid invoices", "body": "x" * 400, "campaign_id": "c1", "gmail_thread_id": "t1", "gmail_message_id": "m1", "sent_at": SENT_AT}
    )
    emails.document("m2").set(
        {"status": "sent", "contact_email": "info@oldmill.test", "company_name": "Old Mill Auto", "industry": "Auto repair", "subject": "Scheduling", "body": "y", "campaign_id": "c1", "gmail_thread_id": "t2", "gmail_message_id": "m2", "sent_at": SENT_AT}
    )

    def install(threads):
        service = FakeGmailService(threads)
        monkeypatch.setattr(reply_tracker, "get_gmail_service", lambda user: service)
        return service

    return install


def test_a_human_reply_is_matched_to_the_sent_email(inbox):
    ours = message("m1", "Avery <avery@pinecrest.example>", "Unpaid invoices", "Hello", SENT_AT)
    theirs = message("r1", '"Dana Lee" <dana@harborviewplumbing.test>', "Re: Unpaid invoices", "Sure, call me Tuesday.\n\nOn Mon Avery wrote:\n> Hello", SENT_AT + timedelta(hours=3))
    inbox({"t1": [ours, theirs]})

    replies = reply_tracker.check_replies(AVERY)

    assert len(replies) == 1
    reply = replies[0]
    assert reply["reply_type"] == "human"
    assert reply["company_name"] == "Harborview Plumbing" and reply["original_subject"] == "Unpaid invoices"
    assert reply["reply_from_name"] == "Dana Lee"
    assert reply["reply_body"] == "Sure, call me Tuesday."
    assert reply["time_to_reply_hours"] == 3.0
    assert reply["original_body_length"] == 400
    assert reply_tracker.get_reply_log(AVERY) == replies


def test_only_the_first_reply_per_contact_is_recorded(inbox):
    ours = message("m1", "avery@pinecrest.example", "Unpaid invoices", "Hello", SENT_AT)
    first = message("r1", "dana@harborviewplumbing.test", "Re: Unpaid invoices", "Sure.", SENT_AT + timedelta(hours=1))
    second = message("r2", "dana@harborviewplumbing.test", "Re: Unpaid invoices", "Actually, Wednesday.", SENT_AT + timedelta(hours=2))
    service = inbox({"t1": [ours, first, second]})

    assert [r["reply_message_id"] for r in reply_tracker.check_replies(AVERY)] == ["r1"]
    assert reply_tracker.check_replies(AVERY) == []
    assert service.thread_fetches == ["t1"]


def test_a_thread_with_only_our_own_message_is_not_a_reply(inbox):
    inbox({"t1": [message("m1", "avery@pinecrest.example", "Unpaid invoices", "Hello", SENT_AT)]})
    assert reply_tracker.check_replies(AVERY) == []


def test_a_bounce_teaches_the_junk_list(inbox):
    ours = message("m2", "avery@pinecrest.example", "Scheduling", "Hello", SENT_AT)
    bounce = message("b1", "Mail Delivery Subsystem <mailer-daemon@googlemail.test>", "Delivery Status Notification (Failure)", "Address not found", SENT_AT + timedelta(minutes=1))
    inbox({"t2": [ours, bounce]})

    replies = reply_tracker.check_replies(AVERY)
    assert replies[0]["reply_type"] == "bounce"
    assert junk_list.is_learned_junk("info@oldmill.test")


def test_threads_from_other_mail_are_ignored(inbox):
    stranger = message("x1", "someone@elsewhere.test", "Lunch?", "Friday?", SENT_AT)
    service = inbox({"t99": [stranger]})
    assert reply_tracker.check_replies(AVERY) == []
    assert service.thread_fetches == []


# ── analysis and notification ────────────────────────────────────────

ANALYSIS = {
    "sentiment": "interested",
    "intent": "requesting_info",
    "reason_summary": "Wants to see how reminders work.",
    "why_accepted_or_rejected": "The unpaid-invoice question matched a current problem.",
    "follow_up_advice": "Offer Tuesday, since they named it.",
    "improvement_tip": "Lead with the invoice question.",
    "company_factors": {"industry": "Plumber", "size_signal": "small", "pain_point": "late invoices", "current_solution": "paper"},
    "objections": [],
    "questions_asked": [],
    "is_decision_maker": True,
    "referral": None,
    "summary": "Interested.",
}


def test_human_replies_are_analyzed_saved_and_posted(inbox, souls, scripted_llm, say):
    ours = message("m1", "avery@pinecrest.example", "Unpaid invoices", "Hello", SENT_AT)
    theirs = message("r1", "dana@harborviewplumbing.test", "Re: Unpaid invoices", "Sure, call me Tuesday.", SENT_AT + timedelta(hours=3))
    inbox({"t1": [ours, theirs]})
    llm = scripted_llm([ANALYSIS], reply_analyzer)

    track_pipeline._process_replies(AVERY, reply_tracker.check_replies(AVERY), say)

    assert "Sure, call me Tuesday." in llm.user_message()
    assert reply_tracker.get_reply_log(AVERY)[0]["analysis"]["sentiment"] == "interested"
    assert "*New Reply: Harborview Plumbing* (Plumber)" in say.text
    assert "Positive - prospect is interested" in say.text
    assert "> Sure, call me Tuesday." in say.text


def test_bounces_and_auto_replies_are_posted_without_a_model_call(souls, scripted_llm, say):
    llm = scripted_llm([], reply_analyzer)
    replies = [
        {"reply_type": "bounce", "company_name": "Old Mill Auto", "contact_email": "info@oldmill.test"},
        {"reply_type": "ooo", "company_name": "Summit Dental", "contact_email": "hello@summitdental.test"},
    ]
    track_pipeline._process_replies(AVERY, replies, say)
    assert llm.requests == []
    assert "*Bounce*" in say.messages[0] and "*Out-of-Office*" in say.messages[1]


def test_an_unparseable_analysis_falls_back_to_neutral(souls, scripted_llm):
    scripted_llm(["not json"], reply_analyzer)
    analysis = reply_analyzer.analyze_reply({"company_name": "Harborview Plumbing", "industry": "Plumber", "reply_body": "ok"}, AVERY)
    assert analysis["sentiment"] == "neutral" and analysis["company_factors"]["industry"] == "Plumber"
