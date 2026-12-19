"""Records emails that were never sent: pipeline errors and drafts the reviewer rejected in every round."""

import logging
from datetime import datetime, timezone

from services.firestore_client import user_emails_col

log = logging.getLogger(__name__)


def _compact_now() -> str:
    return datetime.now(tz=timezone.utc).strftime("%Y%m%d_%H%M%S")


def _base_doc(user_id: str, company: dict, campaign_id: str, now: datetime) -> dict:
    return {
        "campaign_id": campaign_id,
        "user_id": user_id,
        "template": company.get("template"),
        "company_name": company.get("company_name", "?"),
        "contact_email": company.get("contact_email", ""),
        "industry": company.get("industry", ""),
        "source_drive_file_id": company.get("source_drive_file_id"),
        "source_csv_filename": company.get("source_csv_filename"),
        "subject": company.get("subject"),
        "body": None,
        "created_at": now,
        "approved_at": None,
        "approved_by": None,
        "sent_at": None,
        "reviewer_rounds": company.get("reviewer_rounds"),
        "reviewer_scores": company.get("reviewer_scores"),
        "reviewer_verdict": company.get("reviewer_verdict"),
        "gmail_thread_id": None,
        "gmail_message_id": None,
    }


def record_error(user_id: str, company: dict, campaign_id: str, error: str):
    """Record a company whose email failed before sending."""
    now = datetime.now(tz=timezone.utc)
    contact = company.get("contact_email", "noemail")
    doc_id = f"failed_{contact}_{_compact_now()}"
    doc = {
        **_base_doc(user_id, company, campaign_id, now),
        "status": "failed",
        "rejected_reason": None,
        "error": error,
    }
    user_emails_col(user_id).document(doc_id).set(doc)


def record_discarded(user_id: str, company: dict, campaign_id: str):
    """Record a draft that failed every review round."""
    now = datetime.now(tz=timezone.utc)
    contact = company.get("contact_email", "noemail")
    doc_id = f"discarded_{contact}_{_compact_now()}"
    doc = {
        **_base_doc(user_id, company, campaign_id, now),
        "status": "rejected_by_reviewer",
        "rejected_reason": "GPT Reviewer 3-round failure",
        "error": None,
    }
    user_emails_col(user_id).document(doc_id).set(doc)


def get_failed_log(user_id: str) -> list[dict]:
    """This user's failed and rejected emails, oldest first."""
    docs = user_emails_col(user_id).where(
        "status", "in", ["failed", "rejected_by_reviewer", "rejected_by_human"]
    ).stream()
    return sorted(
        (doc.to_dict() for doc in docs),
        key=lambda d: d.get("created_at") or datetime.min.replace(tzinfo=timezone.utc),
    )
