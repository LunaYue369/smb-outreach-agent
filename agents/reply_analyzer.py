"""Reply analyzer agent: reads a prospect's first reply and returns sentiment, intent and follow-up advice."""

import json
import logging
import os

from openai import OpenAI

from agents.soul_loader import build_system_prompt
from services import usage_tracker

log = logging.getLogger(__name__)

MODEL = os.getenv("AGENT_MODEL", "gpt-4.1-mini")

_client: OpenAI | None = None


def _get_client() -> OpenAI:
    global _client
    if _client is None:
        _client = OpenAI(max_retries=10)
    return _client


def analyze_reply(reply_record: dict, user_id: str = "") -> dict:
    """Analyze one human reply; an unparseable answer falls back to a neutral result."""
    system_prompt = build_system_prompt("reply_analyzer", user_id)
    client = _get_client()

    user_msg = (
        f"ORIGINAL EMAIL:\n"
        f"- To: {reply_record.get('company_name', '')} ({reply_record.get('industry', '')})\n"
        f"- Subject: {reply_record.get('original_subject', '')}\n\n"
        f"REPLY FROM: {reply_record.get('reply_from', '')}\n"
        f"REPLY BODY:\n{reply_record.get('reply_body', '')}"
    )
    
    resp = client.chat.completions.create(
        model=MODEL,
        messages=[
            {"role": "system", "content": system_prompt},
            {"role": "user", "content": user_msg},
        ],

        temperature=0.2,
        max_tokens=800,
        response_format={"type": "json_object"},
    )

    campaign_id = reply_record.get("campaign_id", "tracking")
    usage_tracker.record(user_id, campaign_id, "reply_analyzer", resp.usage.prompt_tokens, resp.usage.completion_tokens)

    try:
        analysis = json.loads(resp.choices[0].message.content)
    except json.JSONDecodeError:
        log.error("Reply analyzer JSON parse failed: %s", resp.choices[0].message.content[:200])
        analysis = {
            "sentiment": "neutral",
            "intent": "other",
            "reason_summary": "Could not parse reply.",
            "why_accepted_or_rejected": "Analysis failed.",
            "follow_up_advice": "Review the reply manually and respond accordingly.",
            "improvement_tip": "N/A.",
            "company_factors": {
                "industry": reply_record.get("industry", "unknown"),
                "size_signal": "unknown",
                "pain_point": None,
                "current_solution": None,
            },
            "objections": [],
            "questions_asked": [],
            "is_decision_maker": False,
            "referral": None,
            "summary": "Could not analyze reply.",
        }

    return analysis
