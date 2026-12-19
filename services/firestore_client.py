"""Firestore client singleton and the collection paths used by the rest of the code."""

import logging
import os
import threading

from google.cloud import firestore

log = logging.getLogger(__name__)

PROJECT_ID = os.getenv("GCP_PROJECT_ID") or None
SA_KEY_PATH = os.getenv("FIRESTORE_SA_KEY", "firebase-sa.json")

_client: firestore.Client | None = None
_lock = threading.Lock()


def get_db() -> firestore.Client:
    """The shared Firestore client, created on first use."""
    global _client
    if _client is not None:
        return _client
    with _lock:
        if _client is not None:
            return _client
        if os.path.exists(SA_KEY_PATH) and not os.getenv("GOOGLE_APPLICATION_CREDENTIALS"):
            os.environ["GOOGLE_APPLICATION_CREDENTIALS"] = SA_KEY_PATH
            log.info("Firestore auth: service account key %s", SA_KEY_PATH)
        else:
            log.info("Firestore auth: Application Default Credentials")
        _client = firestore.Client(project=PROJECT_ID)
        log.info("Firestore client initialized for project %s", PROJECT_ID)
        return _client


def prospects_col():
    return get_db().collection("prospects")


def research_cache_col():
    return get_db().collection("research_cache")


def user_emails_col(user_id: str):
    return get_db().collection("users").document(user_id).collection("emails")


def user_usage_col(user_id: str):
    return get_db().collection("users").document(user_id).collection("usage")


def user_replies_col(user_id: str):
    return get_db().collection("users").document(user_id).collection("replies")


def user_processed_files_col(user_id: str):
    return get_db().collection("users").document(user_id).collection("processed_files")
