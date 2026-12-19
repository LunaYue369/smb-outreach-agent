"""Shared fixtures: an in-memory Firestore, a temporary config and data tree, and a scripted OpenAI client.

No test touches the network, Google APIs, Slack or OpenAI.
"""

import itertools
import json
import shutil
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

AVERY = "U0DEMOAVERY"
JORDAN = "U0DEMOJORDAN"
ADMIN = "U0DEMOADMIN"


class FakeSnapshot:
    def __init__(self, doc_id, data):
        self.id = doc_id
        self._data = data
        self.exists = data is not None

    def to_dict(self):
        return dict(self._data) if self._data is not None else None


class FakeDocument:
    def __init__(self, collection, doc_id):
        self._collection = collection
        self.id = doc_id

    def get(self):
        return FakeSnapshot(self.id, self._collection.docs.get(self.id))

    def set(self, data):
        self._collection.docs[self.id] = dict(data)

    def collection(self, name):
        return self._collection.db.collection(f"{self._collection.path}/{self.id}/{name}")


class FakeQuery:
    def __init__(self, snapshots):
        self._snapshots = snapshots

    def stream(self):
        return iter(self._snapshots)


class FakeBatch:
    def __init__(self):
        self._writes = []
        self.commits = 0

    def set(self, document, data):
        self._writes.append((document, data))

    def commit(self):
        for document, data in self._writes:
            document.set(data)
        self._writes = []
        self.commits += 1


class FakeCollection:
    _ids = itertools.count(1)

    def __init__(self, db, path):
        self.db = db
        self.path = path
        self.docs = {}
        self._client = db

    def document(self, doc_id=None):
        return FakeDocument(self, doc_id or f"auto_{next(self._ids)}")

    def stream(self):
        return iter([FakeSnapshot(i, d) for i, d in self.docs.items()])

    def where(self, field, op, value):
        if op == "==":
            keep = lambda d: d.get(field) == value
        elif op == "in":
            keep = lambda d: d.get(field) in value
        else:
            raise NotImplementedError(op)
        return FakeQuery([FakeSnapshot(i, d) for i, d in self.docs.items() if keep(d)])


class FakeFirestore:
    def __init__(self):
        self._collections = {}

    def collection(self, path):
        if path not in self._collections:
            self._collections[path] = FakeCollection(self, path)
        return self._collections[path]

    def batch(self):
        return FakeBatch()


@pytest.fixture
def db(monkeypatch):
    """Replace the Firestore client with an in-memory one."""
    from services import firestore_client

    fake = FakeFirestore()
    monkeypatch.setattr(firestore_client, "get_db", lambda: fake)
    return fake


@pytest.fixture
def workspace(tmp_path, monkeypatch):
    """Copy config/ to a temporary folder and point config, data and the junk list at it."""
    from core import user_config
    from services import junk_list

    config_dir = tmp_path / "config"
    shutil.copytree(ROOT / "config", config_dir)
    data_dir = tmp_path / "data"
    data_dir.mkdir()
    monkeypatch.setattr(user_config, "CONFIG_DIR", str(config_dir))
    monkeypatch.setattr(user_config, "DATA_DIR", str(data_dir))
    monkeypatch.setattr(user_config, "USERS_PATH", str(config_dir / "users.json"))
    monkeypatch.setattr(junk_list, "_JUNK_PATH", str(data_dir / "junk_learned.json"))
    monkeypatch.setattr(junk_list, "_cache", None)
    return tmp_path


@pytest.fixture
def souls(workspace):
    """Load the shared agent files once for tests that build prompts."""
    from agents import soul_loader

    soul_loader.load_all()
    return soul_loader


class ScriptedOpenAI:
    """Returns queued replies in order and records every request."""

    def __init__(self, replies):
        self._replies = list(replies)
        self.requests = []
        self.chat = SimpleNamespace(completions=SimpleNamespace(create=self._create))

    def _create(self, **kwargs):
        self.requests.append(kwargs)
        if not self._replies:
            raise AssertionError("the test made more model calls than it scripted")
        reply = self._replies.pop(0)
        if isinstance(reply, Exception):
            raise reply
        if not isinstance(reply, str):
            reply = json.dumps(reply)
        return SimpleNamespace(
            choices=[SimpleNamespace(message=SimpleNamespace(content=reply))],
            usage=SimpleNamespace(prompt_tokens=100, completion_tokens=50),
        )

    def user_message(self, index=-1):
        return self.requests[index]["messages"][1]["content"]

    def system_message(self, index=-1):
        return self.requests[index]["messages"][0]["content"]


@pytest.fixture
def scripted_llm(monkeypatch):
    """Install one scripted client for a list of agent modules: scripted_llm(replies, copywriter, reviewer)."""

    def install(replies, *modules):
        client = ScriptedOpenAI(replies)
        for module in modules:
            monkeypatch.setattr(module, "_get_client", lambda client=client: client)
        return client

    return install


class Say:
    """Collects everything the bot would have posted to Slack."""

    def __init__(self):
        self.messages = []

    def __call__(self, text):
        self.messages.append(text)

    @property
    def text(self):
        return "\n".join(self.messages)


@pytest.fixture
def say():
    return Say()


def company(**overrides):
    base = {
        "company_name": "Harborview Plumbing",
        "contact_email": "office@harborviewplumbing.test",
        "website": "https://www.harborviewplumbing.test/",
        "industry": "Plumber",
        "city": "Tacoma",
        "state": "WA",
        "country": "US",
        "phone": "(253) 555-0188",
        "review_rating": "4.8",
        "review_count": "212",
    }
    base.update(overrides)
    return base


BRIEF = {
    "reasoning": "Harborview advertises 24-hour emergency call-outs across three towns and bills after the job.",
    "pain_point": "Invoices go out days after the work and nobody chases them.",
    "talking_points": ["invoice on the day", "automatic reminders", "crew schedule on the phone"],
    "personalization_hooks": ["24-hour emergency service in Tacoma, Lakewood and Puyallup"],
}

GOOD_DRAFT = (
    "Subject: Unpaid invoices at Harborview\n\n"
    "Saw that you cover emergency call-outs in three towns.\n\n"
    "That usually means invoices go out late. We make a small tool that sends them the same day.\n\n"
    "Would a 15-minute walkthrough next week be useful?"
)

APPROVE = {
    "approved": True,
    "scores": {"professionalism": 8, "accuracy": 8, "tone": 8, "cta_clarity": 9, "compliance": 9, "personalization": 7},
    "overall_score": 8,
    "critical_issues": [],
    "suggestions": [],
    "verdict": "Clear and specific.",
}

REJECT = {
    "approved": False,
    "scores": {"professionalism": 6, "accuracy": 3, "tone": 6, "cta_clarity": 6, "compliance": 8, "personalization": 5},
    "overall_score": 5,
    "critical_issues": ["States a 40% saving that is not in the product facts"],
    "suggestions": ["Remove the statistic"],
    "verdict": "Invented number.",
}
