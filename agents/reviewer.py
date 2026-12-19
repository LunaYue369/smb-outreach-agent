"""Reviewer agent: scores a draft and approves or rejects it with feedback."""

import json
import logging
import os

from openai import OpenAI

from agents.soul_loader import build_system_prompt
from services import usage_tracker

log = logging.getLogger(__name__)

MODEL = os.getenv("AGENT_MODEL", "gpt-4.1-mini")
MAX_ROUNDS = int(os.getenv("REVIEWER_MAX_ROUNDS", "3"))

_client: OpenAI | None = None


def _get_client() -> OpenAI:
    global _client
    if _client is None:
        _client = OpenAI(max_retries=10)
    return _client


def review_email(company: dict, subject: str, body: str, campaign_id: str, user_id: str = "") -> dict:
    """Review one draft; an unparseable answer counts as a rejection."""
    system_prompt = build_system_prompt("reviewer", user_id)
    client = _get_client()

    user_msg = (
        "Return ONLY a JSON object with these keys: "
        '"approved" (boolean), "scores" (object with professionalism/accuracy/tone/cta_clarity/compliance/personalization, each 1-10), '
        '"overall_score" (number), "critical_issues" (array of strings), "suggestions" (array of strings), "verdict" (short string). '
        "Do NOT echo the email, target company, or any other fields back.\n\n"
        f"TARGET COMPANY: {company.get('company_name', '')} "
        f"({company.get('industry', '')}, {company.get('core_business', '')})\n\n"
        f"EMAIL TO REVIEW:\n"
        f"Subject: {subject}\n\n"
        f"{body}"
    )

    resp = client.chat.completions.create(
        model=MODEL,
        messages=[
            {"role": "system", "content": system_prompt},
            {"role": "user", "content": user_msg},
        ],

        temperature=0.2,
        max_tokens=1200,
        response_format={"type": "json_object"},
    )

    usage_tracker.record(user_id, campaign_id, "reviewer", resp.usage.prompt_tokens, resp.usage.completion_tokens)

    try:
        result = json.loads(resp.choices[0].message.content)
    except json.JSONDecodeError:
        log.error("Reviewer JSON parse failed: %s", resp.choices[0].message.content[:200])
        result = {"approved": False, "verdict": "Could not parse review", "scores": {}, "critical_issues": [], "suggestions": []}

    company_name = company.get("company_name", "?")
    approved = result.get("approved", False)
    scores = result.get("scores", {})
    log.info("Review %s: approved=%s scores=%s critical=%s",
             company_name, approved, scores, result.get("critical_issues", []))

    return result


def build_feedback(review: dict) -> str:
    """Turn a review into the feedback text given to the copywriter for a rewrite."""
    parts = []
    if review.get("critical_issues"):
        parts.append("CRITICAL ISSUES:\n" + "\n".join(f"- {i}" for i in review["critical_issues"]))
    if review.get("suggestions"):
        parts.append("SUGGESTIONS:\n" + "\n".join(f"- {s}" for s in review["suggestions"]))
    if review.get("verdict"):
        parts.append(f"VERDICT: {review['verdict']}")
    return "\n\n".join(parts)
