"""The copywriter: output parsing, defensive cleanup, code-owned greeting and signature, static templates."""

import pytest

from agents import copywriter
from agents.copywriter import _clean_body, _ensure_paragraphs, _parse_email_output, write_email
from conftest import AVERY, BRIEF, GOOD_DRAFT, JORDAN, company


def test_parse_splits_subject_and_body():
    subject, body = _parse_email_output("Subject: Scheduling at Harborview\n\nFirst line.\n\nSecond line.")
    assert subject == "Scheduling at Harborview"
    assert body == "First line.\n\nSecond line."


def test_parse_accepts_any_case_and_leading_lines():
    subject, body = _parse_email_output("Here you go:\nSUBJECT: hello there\nBody.")
    assert (subject, body) == ("hello there", "Body.")


def test_parse_without_a_subject_is_a_failed_draft():
    with pytest.raises(ValueError):
        _parse_email_output("Just a body with no subject line.")


@pytest.mark.parametrize(
    "raw, expected",
    [
        ("Hi Dana,\n\nSaw your trucks.", "Saw your trucks."),
        ("Hello Harborview team,\nSaw your trucks.", "Saw your trucks."),
        ("Saw your trucks.\n\nBest,\nAvery Stone\nPinecrest", "Saw your trucks."),
        ("Saw your trucks.\n\nThanks,\nAvery", "Saw your trucks."),
        ("Saw your trucks.\n\nP.S. We also do scheduling.", "Saw your trucks."),
        ("Saw your trucks.\n\nOpen to a call?", "Saw your trucks.\n\nOpen to a call?"),
    ],
)
def test_clean_body_removes_a_greeting_sign_off_and_ps(raw, expected):
    assert _clean_body(raw) == expected


def test_one_block_of_text_is_split_into_paragraphs():
    body = "One. Two. Three. Four. Five."
    assert _ensure_paragraphs(body) == "One. Two.\n\nThree. Four.\n\nFive."
    assert _ensure_paragraphs("Already.\n\nSplit.") == "Already.\n\nSplit."
    assert _ensure_paragraphs("Short. Note.") == "Short. Note."


def test_greeting_and_signature_come_from_the_template_not_the_model(souls, scripted_llm):
    llm = scripted_llm(["Subject: Unpaid invoices\n\nHey there,\n\nSaw your trucks.\n\nCheers,\nSome Invented Name"], copywriter)
    subject, body, usage = write_email(company(brief=BRIEF), "c1", AVERY, template="comprehensive")

    assert subject == "Unpaid invoices"
    assert body.startswith("Hello,\n\nSaw your trucks.")
    assert body.endswith("Avery Stone\nPinecrest Software\n(253) 555-0136\navery@pinecrest.example")
    assert "Invented" not in body and "Cheers" not in body
    assert usage == {"prompt": 100, "completion": 50}
    assert len(llm.requests) == 1


def test_the_prompt_layers_shared_default_and_template_files(souls, scripted_llm):
    llm = scripted_llm([GOOD_DRAFT], copywriter)
    write_email(company(brief=BRIEF), "c1", AVERY, template="discovery")
    system = llm.system_message()
    assert system.index("# Shared Context") < system.index("# Copywriter Agent (Default)") < system.index("`discovery` template")
    assert "`comprehensive` template" not in system
    assert "You are Avery from Pinecrest Software writing TO Harborview Plumbing." in llm.user_message()
    assert "24-hour emergency service" in llm.user_message()


def test_a_rewrite_sends_the_feedback_the_old_draft_and_the_research(souls, scripted_llm):
    llm = scripted_llm([GOOD_DRAFT], copywriter)
    write_email(company(brief=BRIEF), "c1", AVERY, feedback="CRITICAL ISSUES:\n- invented number", previous_email="Subject: x\n\nold body", template="comprehensive")
    message = llm.user_message()
    assert "YOUR PREVIOUS EMAIL WAS REJECTED" in message
    assert "invented number" in message and "old body" in message
    assert "Invoices go out days after the work" in message


def test_usage_is_recorded_per_campaign(souls, scripted_llm):
    from services import usage_tracker

    scripted_llm([GOOD_DRAFT], copywriter)
    write_email(company(brief=BRIEF), "c7", AVERY, template="comprehensive")
    summary = usage_tracker.get_campaign_summary(AVERY, "c7")
    assert summary["total_calls"] == 1 and summary["by_step"]["copywriter"]["prompt_tokens"] == 100


def test_a_static_template_makes_no_model_call(souls, scripted_llm):
    llm = scripted_llm([], copywriter)
    subject, body, usage = write_email(company(contact_name="dana LEE"), "c1", JORDAN, template="quick-note")
    assert subject == "quick question"
    assert body.startswith("Hi Dana,\n\nI live over in Tacoma")
    assert body.endswith("Jordan Reyes\nPinecrest Software")
    assert usage == {"prompt": 0, "completion": 0}
    assert llm.requests == []


def test_static_template_prefers_an_explicit_first_name(souls, scripted_llm):
    scripted_llm([], copywriter)
    _, body, _ = write_email(company(first_name="lee", contact_name="Dana Lee"), "c1", JORDAN, template="quick-note")
    assert body.startswith("Hi Lee,")


def test_an_unknown_user_gets_the_default_greeting_and_signature(souls, scripted_llm):
    scripted_llm([GOOD_DRAFT], copywriter)
    _, body, _ = write_email(company(brief=BRIEF), "c1", "", template="comprehensive")
    assert body.startswith("Hi Harborview Plumbing team,\n\n")
    assert body.endswith("Best,\nPinecrest Software\nhttps://pinecrest.example")


def test_greeting_style_placeholders(souls, monkeypatch):
    monkeypatch.setattr(copywriter, "get_template_config", lambda user, template: {"greeting_style": "Hi {contact},"})
    assert copywriter._get_user_greeting(AVERY, "Harborview Plumbing", "Dana") == "Hi Dana,\n\n"
    assert copywriter._get_user_greeting(AVERY, "Harborview Plumbing", "") == "Hi Harborview Plumbing team,\n\n"
    monkeypatch.setattr(copywriter, "get_template_config", lambda user, template: {"greeting_style": "Hello {company},"})
    assert copywriter._get_user_greeting(AVERY, "Harborview Plumbing") == "Hello Harborview Plumbing,\n\n"
