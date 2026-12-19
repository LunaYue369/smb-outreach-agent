"""The learned junk list: bounces block the address, and three bounces block the whole domain."""

import json

import pytest

from services import junk_list
from services.email_finder import is_junk_email


@pytest.fixture(autouse=True)
def _isolated(workspace):
    pass


def test_a_bounced_address_is_blocked_from_then_on():
    assert not is_junk_email("dana@oldmill.test")
    junk_list.report_bounce("Dana@OldMill.test ", "Avery")
    assert junk_list.is_learned_junk("dana@oldmill.test")
    assert is_junk_email("dana@oldmill.test")


def test_one_bounce_does_not_block_the_domain():
    junk_list.report_bounce("dana@oldmill.test")
    assert not junk_list.is_learned_junk("office@oldmill.test")


def test_three_bounces_block_the_domain():
    for name in ("dana", "lee", "sam"):
        junk_list.report_bounce(f"{name}@oldmill.test")
    assert junk_list.is_learned_junk("anyone@oldmill.test")
    assert junk_list.get_stats() == {"blocked_emails": 3, "blocked_domains": 1, "pending_domains": 1}


def test_the_list_is_written_to_disk_and_read_back(monkeypatch):
    junk_list.report_bounce("dana@oldmill.test", "Avery")
    with open(junk_list._JUNK_PATH, encoding="utf-8") as f:
        saved = json.load(f)
    assert saved["emails"]["dana@oldmill.test"]["user"] == "Avery"

    monkeypatch.setattr(junk_list, "_cache", None)
    assert junk_list.is_learned_junk("dana@oldmill.test")


def test_garbage_input_is_ignored():
    junk_list.report_bounce("")
    junk_list.report_bounce("not-an-address")
    assert junk_list.get_stats()["blocked_emails"] == 0


def test_a_corrupt_file_starts_an_empty_list(monkeypatch):
    with open(junk_list._JUNK_PATH, "w", encoding="utf-8") as f:
        f.write("{broken")
    monkeypatch.setattr(junk_list, "_cache", None)
    assert not junk_list.is_learned_junk("dana@oldmill.test")
