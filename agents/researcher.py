"""Researcher agent: reads a company's listing data and website and returns a brief for the copywriter. Briefs are cached by domain."""

import json
import logging
import os
import re
from datetime import datetime, timedelta, timezone

import requests
from openai import OpenAI

from agents.soul_loader import build_system_prompt
from services import usage_tracker
from services.email_finder import extract_domain
from services.firestore_client import research_cache_col
from concurrent.futures import ThreadPoolExecutor, as_completed

log = logging.getLogger(__name__)

CACHE_TTL_DAYS = int(os.getenv("RESEARCH_CACHE_TTL_DAYS", "30"))
MODEL = os.getenv("AGENT_MODEL", "gpt-4.1-mini")
_client: OpenAI | None = None


def _get_client() -> OpenAI:
    global _client
    if _client is None:
        _client = OpenAI(max_retries=10)
    return _client

def _check_cache(domain: str) -> dict | None:
    doc = research_cache_col().document(domain).get()
    if not doc.exists:
        return None
    entry = doc.to_dict()
    expires_at = entry.get("expires_at")
    if expires_at and expires_at < datetime.now(tz=timezone.utc):
        return None
    return {"brief": entry["brief"], "company_info": entry.get("company_info", {})}


def _write_cache(domain: str, result: dict):
    now = datetime.now(tz=timezone.utc)
    research_cache_col().document(domain).set({
        "domain": domain,
        "brief": result["brief"],
        "company_info": result.get("company_info", {}),
        "cached_at": now,
        "expires_at": now + timedelta(days=CACHE_TTL_DAYS),
    })


def _is_brief_valid(brief: dict) -> bool:
    if not isinstance(brief, dict):
        return False
    reasoning = (brief.get("reasoning") or "").strip()
    pain_point = (brief.get("pain_point") or "").strip()
    talking_points = brief.get("talking_points") or []
    if "Could not parse" in reasoning:
        return False
    if len(reasoning) < 30:
        return False
    if not pain_point:
        return False
    if not isinstance(talking_points, list) or not talking_points:
        return False
    return True

def _fetch_website(url: str) -> str:
    if not url:
        return ""
    for scheme in ("https://", "http://"):
        try:
            resp = requests.get(scheme + url, timeout=10, headers={
                "User-Agent": "Mozilla/5.0 (compatible; SalesResearchBot/1.0)"
            })
            if resp.ok:
                text = resp.text
                text = re.sub(r"<script[^>]*>.*?</script>", "", text, flags=re.DOTALL | re.IGNORECASE)
                text = re.sub(r"<style[^>]*>.*?</style>", "", text, flags=re.DOTALL | re.IGNORECASE)
                text = re.sub(r"<[^>]+>", " ", text)
                text = re.sub(r"\s+", " ", text).strip()
                return text[:3000]
        except Exception:
            continue
    return ""

def research_company(company: dict, campaign_id: str, user_id: str = "") -> dict:
    """Research one company, using the cached brief when it has not expired. Only valid briefs are cached."""
    domain = extract_domain(company.get("website", ""))
    cached = _check_cache(domain) if domain else None
    if cached:
        log.info("Cache hit for %s", domain)
        return {
            **company,
            "brief": cached["brief"],
            "from_cache": True,
        }
    website_text = _fetch_website(domain) if domain else ""
    
    user_msg = f"""Return ONLY a JSON object with these four keys: "reasoning", "pain_point", "talking_points", "personalization_hooks". Do NOT wrap in any other key. Do NOT echo the company info back.

COMPANY INFO:
                - Name: {company.get('company_name', 'Unknown')}
                - Website: {company.get('website', 'N/A')}
                - Industry: {company.get('industry', 'Unknown')}
                - Core Business: {company.get('core_business', 'Unknown')}
                - Country: {company.get('country', 'Unknown')}
                - State: {company.get('state', 'Unknown')}
                - City: {company.get('city', 'Unknown')}
                - Revenue: {company.get('revenue', 'Unknown')}
                - Employees: {company.get('employees', 'Unknown')}
                - Phone: {company.get('phone', 'Unknown')}
                - Google Rating: {company.get('review_rating', 'Unknown')}
                - Review Count: {company.get('review_count', 'Unknown')}
                WEBSITE CONTENT (first 3000 chars):
                {website_text if website_text else '(Could not fetch website)'}"""
    system_prompt = build_system_prompt("researcher", user_id)
    client = _get_client()
    resp = client.chat.completions.create(
        model=MODEL,
        messages=[
            {"role": "system", "content": system_prompt},
            {"role": "user", "content": user_msg},
        ],

        temperature=0.3,
        max_tokens=1200,
        response_format={"type": "json_object"},
    )

    usage_tracker.record(user_id, campaign_id, "researcher", resp.usage.prompt_tokens, resp.usage.completion_tokens)

    try:
        brief = json.loads(resp.choices[0].message.content)
    except json.JSONDecodeError:
        log.error("Researcher JSON parse failed: %s", resp.choices[0].message.content[:200])
        brief = {"reasoning": "Could not parse GPT response", "pain_point": "", "talking_points": [], "personalization_hooks": []}

    if domain and _is_brief_valid(brief):
        company_info = {k: v for k, v in company.items() if k != "brief"}
        _write_cache(domain, {"brief": brief, "company_info": company_info})
    elif domain:
        log.warning("Skipping cache write for %s — brief failed validation (likely GPT parse failure or empty fields)", domain)

    log.info("Researched %s", company.get("company_name"))

    return {
        **company,
        "brief": brief,
        "from_cache": False,
    }


RESEARCH_MAX_WORKERS = int(os.getenv("PIPELINE_MAX_WORKERS", "3"))

def research_batch(companies: list[dict], campaign_id: str, user_id: str = "", max_workers: int = RESEARCH_MAX_WORKERS) -> list[dict]:
    """Research a list of companies concurrently; a failure yields an empty brief for that company only."""
    results = [None] * len(companies)

    with ThreadPoolExecutor(max_workers=max_workers) as pool:
        future_to_idx = {
            pool.submit(research_company, c, campaign_id, user_id): i
            for i, c in enumerate(companies)
        }
        for future in as_completed(future_to_idx):
            idx = future_to_idx[future]
            c = companies[idx]
            try:
                results[idx] = future.result()
            except Exception as e:
                log.error("Research failed for %s: %s", c.get("company_name"), e)
                results[idx] = {
                    **c,
                    "brief": {"reasoning": f"Research error: {e}", "pain_point": "", "talking_points": [], "personalization_hooks": []},
                }
    return results
