"""Spreadsheet parsing, statistics, the usage ledger, the research cache and the send pacing."""

from datetime import datetime, timedelta, timezone

import pandas as pd
import pytest

from agents import researcher
from conftest import AVERY, BRIEF, JORDAN, company
from services import email_sender, reply_tracker, spreadsheet, stats, usage_tracker

# ── spreadsheet ──────────────────────────────────────────────────────


def test_column_names_from_different_sources_are_mapped(workspace, db):
    frame = pd.DataFrame(
        [{"Company Name": " Harborview Plumbing ", "Email Address": "office@harborviewplumbing.test", "Primary Industry": "Plumber", "Company City": "Tacoma", "Employee Range": "10-50", "Employees": "12", "First Name": "Dana", "Last Name": "Lee"}]
    )
    rows = spreadsheet.parse_dataframe(AVERY, frame)
    assert rows[0]["company_name"] == "Harborview Plumbing"
    assert rows[0]["contact_email"] == "office@harborviewplumbing.test"
    assert rows[0]["industry"] == "Plumber" and rows[0]["city"] == "Tacoma"
    assert rows[0]["employees"] == "10-50"
    assert rows[0]["contact_name"] == "Dana Lee"


def test_rows_without_an_address_are_dropped_and_blanks_become_empty_strings(workspace, db):
    frame = pd.DataFrame([{"company": "A", "email": None, "phone": None}, {"company": "B", "email": "b@b.test", "phone": None}])
    rows = spreadsheet.parse_dataframe(AVERY, frame)
    assert [r["company_name"] for r in rows] == ["B"]
    assert rows[0]["phone"] == ""
    assert rows[0]["contact_name"] == "B's friends"


def test_a_sheet_without_the_required_columns_yields_nothing(workspace, db):
    assert spreadsheet.parse_dataframe(AVERY, pd.DataFrame([{"website": "a.test"}])) == []


def test_dedup_is_per_user(workspace, db):
    db.collection(f"users/{AVERY}/emails").document("m1").set({"status": "sent", "contact_email": "b@b.test"})
    db.collection(f"users/{AVERY}/emails").document("m2").set({"status": "failed", "contact_email": "c@c.test"})
    frame = pd.DataFrame([{"company": "B", "email": "B@b.test"}, {"company": "C", "email": "c@c.test"}])
    assert [r["company_name"] for r in spreadsheet.parse_dataframe(AVERY, frame)] == ["C"]
    assert len(spreadsheet.parse_dataframe(JORDAN, frame)) == 2


# ── statistics ───────────────────────────────────────────────────────

T0 = datetime(2026, 5, 4, 16, 0, tzinfo=timezone.utc)


@pytest.fixture
def history(workspace, db):
    emails = db.collection(f"users/{AVERY}/emails")
    sent = [
        ("m1", "t1", "Harborview Plumbing", "Plumber", "Unpaid invoices at Harborview", 300),
        ("m2", "t2", "Rainier Plumbing", "Plumber", "Scheduling at Rainier", 500),
        ("m3", "t3", "Summit Dental", "Dentist", "Quick question", 800),
        ("m4", "t4", "Old Mill Auto", "Auto repair", "Quick question", 300),
    ]
    for i, (mid, tid, name, industry, subject, length) in enumerate(sent):
        emails.document(mid).set(
            {"status": "sent", "company_name": name, "industry": industry, "subject": subject, "body": "x" * length, "gmail_thread_id": tid, "gmail_message_id": mid, "contact_email": f"c{i}@x.test", "sent_at": T0 + timedelta(minutes=i)}
        )
    emails.document("f1").set({"status": "failed", "company_name": "Nope", "industry": "Plumber", "subject": "x", "contact_email": "n@x.test", "created_at": T0})

    def reply(tid, name, industry, kind, hours, sentiment=None):
        analysis = {"sentiment": sentiment, "intent": "interested", "company_factors": {"size_signal": "small", "pain_point": "late invoices", "current_solution": "paper"}} if sentiment else None
        return {"thread_id": tid, "company_name": name, "industry": industry, "reply_type": kind, "time_to_reply_hours": hours, "analysis": analysis, "reply_from": "x@x.test"}

    reply_tracker._save_reply_log(
        AVERY,
        [
            reply("t1", "Harborview Plumbing", "Plumber", "human", 2.0, "interested"),
            reply("t3", "Summit Dental", "Dentist", "human", 30.0, "rejected"),
            reply("t4", "Old Mill Auto", "Auto repair", "bounce", 0.1),
        ],
    )


def test_overview_counts_only_sent_emails_and_human_replies(history):
    overview = stats.get_overview(AVERY)
    assert overview["total_sent"] == 4
    assert overview["total_replies"] == 2 and overview["reply_rate"] == 50.0
    assert overview["bounces"] == 1 and overview["bounce_rate"] == 25.0
    assert overview["sentiment"] == {"interested": 1, "rejected": 1, "neutral": 0}
    assert overview["avg_time_to_reply_hours"] == 16.0


def test_industry_breakdown_is_sorted_by_reply_rate(history):
    rows = stats.get_industry_stats(AVERY)
    assert [(r["industry"], r["sent"], r["replies"], r["reply_rate"]) for r in rows] == [
        ("Dentist", 1, 1, 100.0),
        ("Plumber", 2, 1, 50.0),
        ("Auto repair", 1, 0, 0.0),
    ]
    assert rows[1]["pain_points"] == ["late invoices"] and rows[1]["size_distribution"] == {"small": 1}


def test_reply_time_buckets(history):
    timing = stats.get_timing_stats(AVERY)
    assert timing["distribution"]["1-4h"] == 1 and timing["distribution"]["1-3d"] == 1
    assert timing["total_replies"] == 2 and timing["avg_hours"] == 16.0


def test_length_buckets_use_the_stored_body(history):
    lengths = stats.get_length_stats(AVERY)
    assert lengths["short (<80)"] == {"sent": 2, "replies": 1, "reply_rate": 50.0}
    assert lengths["medium (80-120)"] == {"sent": 1, "replies": 0, "reply_rate": 0.0}
    assert lengths["long (>120)"] == {"sent": 1, "replies": 1, "reply_rate": 100.0}


def test_subject_stats_join_sent_emails_to_replies_by_thread(history):
    by_company = {s["company"]: s for s in stats.get_subject_stats(AVERY)}
    assert by_company["Harborview Plumbing"]["got_reply"] and by_company["Harborview Plumbing"]["sentiment"] == "interested"
    assert not by_company["Rainier Plumbing"]["got_reply"]
    assert not by_company["Old Mill Auto"]["got_reply"]


def test_report_text_and_the_payload_for_the_insights_agent(history):
    text = stats.format_full_report_slack(AVERY)
    assert "Sent: *4*" in text and "Human replies: *2* (50.0%)" in text and "*Dentist*" in text
    payload = stats.get_full_stats_for_insights(AVERY)
    assert payload["subject_summary"] == {"total_sent": 4, "got_reply": 2, "no_reply": 2, "replied_subjects": payload["subject_summary"]["replied_subjects"]}
    assert len(payload["reply_analyses"]) == 2


def test_report_with_no_data(workspace, db):
    assert stats.get_overview(AVERY)["reply_rate"] == 0.0
    assert stats.get_timing_stats(AVERY) == {"distribution": {}, "avg_hours": 0, "median_hours": 0}


# ── usage ledger ─────────────────────────────────────────────────────


def test_usage_is_summed_by_campaign_and_step(workspace):
    usage_tracker.record(AVERY, "c1", "researcher", 1000, 500)
    usage_tracker.record(AVERY, "c1", "copywriter", 2000, 300)
    usage_tracker.record(AVERY, "c2", "copywriter", 100, 100)
    summary = usage_tracker.get_campaign_summary(AVERY, "c1")
    assert summary["total_calls"] == 2 and summary["total_tokens"] == 3800
    assert summary["by_step"]["copywriter"]["calls"] == 1
    assert summary["total_cost"] == round((3000 * 0.40 + 800 * 1.60) / 1_000_000, 4)
    assert "`c1`" in usage_tracker.format_slack_report(AVERY, "c1")
    assert "no GPT calls recorded" in usage_tracker.format_slack_report(AVERY, "missing")


def test_usage_totals_are_grouped_into_sending_replies_and_reports(workspace):
    usage_tracker.record(AVERY, "c1", "reviewer", 100, 100)
    usage_tracker.record(AVERY, "tracking", "reply_analyzer", 100, 100)
    usage_tracker.record(AVERY, "reporter", "reporter", 100, 100)
    summary = usage_tracker.get_all_summary(AVERY)
    assert summary["total_campaigns"] == 1 and summary["total_calls"] == 3
    assert [summary["categories"][k]["calls"] for k in ("send", "reply_analyzer", "reporter")] == [1, 1, 1]
    assert usage_tracker.get_all_summary(JORDAN)["total_calls"] == 0


def test_admin_dashboard_lists_salespeople_but_not_admins(history):
    usage_tracker.record(AVERY, "c1", "copywriter", 1000, 1000)
    text = usage_tracker.format_all_users_slack_report()
    assert "*Team Dashboard*" in text and "*Avery*" in text and "*Jordan*" in text and "*Sam*" not in text
    assert "Emails sent: *4*" in text


# ── research cache ───────────────────────────────────────────────────


@pytest.mark.parametrize(
    "brief, valid",
    [
        (BRIEF, True),
        ({**BRIEF, "reasoning": "Could not parse GPT response"}, False),
        ({**BRIEF, "reasoning": "Too short."}, False),
        ({**BRIEF, "pain_point": " "}, False),
        ({**BRIEF, "talking_points": []}, False),
        ({**BRIEF, "talking_points": "one string"}, False),
        ("not a dict", False),
    ],
)
def test_only_a_complete_brief_is_worth_caching(brief, valid):
    assert researcher._is_brief_valid(brief) is valid


def test_second_lookup_of_a_domain_uses_the_cache(souls, db, scripted_llm, monkeypatch):
    monkeypatch.setattr(researcher, "_fetch_website", lambda domain: "site text")
    llm = scripted_llm([BRIEF], researcher)
    first = researcher.research_company(company(), "c1", AVERY)
    second = researcher.research_company(company(website="http://harborviewplumbing.test/other-page"), "c2", AVERY)
    assert first["from_cache"] is False and second["from_cache"] is True
    assert second["brief"] == BRIEF
    assert len(llm.requests) == 1


def test_an_expired_cache_entry_is_researched_again(souls, db, scripted_llm, monkeypatch):
    monkeypatch.setattr(researcher, "_fetch_website", lambda domain: "")
    db.collection("research_cache").document("harborviewplumbing.test").set(
        {"brief": {"pain_point": "old"}, "expires_at": datetime.now(tz=timezone.utc) - timedelta(days=1)}
    )
    llm = scripted_llm([BRIEF], researcher)
    result = researcher.research_company(company(), "c1", AVERY)
    assert result["from_cache"] is False and result["brief"] == BRIEF
    assert "(Could not fetch website)" in llm.user_message()


def test_a_bad_brief_is_returned_but_never_cached(souls, db, scripted_llm, monkeypatch):
    monkeypatch.setattr(researcher, "_fetch_website", lambda domain: "")
    scripted_llm(["not json"], researcher)
    result = researcher.research_company(company(), "c1", AVERY)
    assert result["brief"]["talking_points"] == []
    assert db.collection("research_cache").docs == {}


def test_one_failed_company_does_not_sink_the_batch(souls, db, scripted_llm, monkeypatch):
    def flaky(c, campaign_id, user_id):
        if c["company_name"] == "Broken":
            raise RuntimeError("timeout")
        return {**c, "brief": BRIEF, "from_cache": False}

    monkeypatch.setattr(researcher, "research_company", flaky)
    results = researcher.research_batch([company(), company(company_name="Broken")], "c1", AVERY, max_workers=2)
    assert results[0]["brief"] == BRIEF
    assert results[1]["company_name"] == "Broken" and "timeout" in results[1]["brief"]["reasoning"]


# ── send pacing ──────────────────────────────────────────────────────


def test_delays_stay_inside_the_configured_range(monkeypatch):
    monkeypatch.setattr(email_sender, "SEND_DELAY_BREAK_CHANCE", 0.0)
    delays = [email_sender._human_delay() for _ in range(500)]
    assert min(delays) >= email_sender.SEND_DELAY_MIN and max(delays) <= email_sender.SEND_DELAY_MAX


def test_a_break_is_longer_than_any_normal_delay(monkeypatch):
    monkeypatch.setattr(email_sender, "SEND_DELAY_BREAK_CHANCE", 1.0)
    delays = [email_sender._human_delay() for _ in range(100)]
    assert min(delays) >= email_sender.SEND_DELAY_BREAK_MIN and max(delays) <= email_sender.SEND_DELAY_BREAK_MAX
