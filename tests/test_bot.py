"""The Slack command router, user configuration, persona layering and the progress card."""

import pytest

from agents import soul_loader
from conftest import ADMIN, AVERY, JORDAN
from core import bot, state, user_config
from slack_ui.blocks import build_progress_blocks, build_result_blocks


class ImmediateThread:
    """Records what a command would have started instead of running it."""

    started = []

    def __init__(self, target, args=(), daemon=None):
        self._target, self._args = target, args

    def start(self):
        ImmediateThread.started.append((self._target, self._args))


@pytest.fixture
def slack(workspace, say, monkeypatch):
    ImmediateThread.started = []
    monkeypatch.setattr(bot.threading, "Thread", ImmediateThread)
    monkeypatch.setattr(bot, "has_pending_flow", lambda user: False)

    def send(text, user=AVERY, **extra):
        bot.handle_message({"text": text, "user": user, "channel": "D1", **extra}, say)
        return say

    yield send
    for user in (AVERY, JORDAN):
        state.stop_auto(user)
        state.stop_tracking(user)


def test_unregistered_users_are_told_how_to_get_access(slack):
    say = slack("help", user="U0STRANGER")
    assert "You are not registered" in say.text and "`U0STRANGER`" in say.text and "config/users.json" in say.text


def test_bot_messages_are_ignored(slack):
    assert slack("help", bot_id="B1").messages == []
    assert slack("help", subtype="bot_message").messages == []


def test_the_mention_prefix_is_stripped(slack):
    assert "*SMB Outreach Agent: Commands*" in slack("<@U0BOT> help").text


def test_prospect_parses_queries_and_flags(slack):
    slack("prospect plumbers in Tacoma, WA | dental clinic in Denver, CO --template comprehensive --depth 5 --debug")
    target, args = ImmediateThread.started[0]
    assert target is bot.run_prospect
    user, queries, _, depth, debug, template = args
    assert user == AVERY
    assert queries == ["plumbers in Tacoma, WA", "dental clinic in Denver, CO"]
    assert (depth, debug, template) == (5, True, "comprehensive")


def test_prospect_with_an_unknown_template_is_refused(slack):
    say = slack("prospect plumbers in Tacoma, WA --template quick-note")
    assert ImmediateThread.started == []
    assert "Unknown template `quick-note`" in say.text and "`comprehensive`, `discovery`" in say.text


def test_prospect_without_a_query_shows_help(slack):
    assert "*Prospect — Google Maps Lead Finder*" in slack("prospect").text
    assert ImmediateThread.started == []


def test_auto_starts_once(slack):
    slack("auto")
    assert ImmediateThread.started[0][0] is bot.run_auto_pipeline
    assert state.is_auto_running(AVERY)
    assert "already running" in slack("auto").text
    assert len(ImmediateThread.started) == 1


def test_auto_needs_at_least_one_template(slack):
    say = slack("auto", user=ADMIN)
    assert "You have no templates configured" in say.text and ImmediateThread.started == []


def test_stop_auto_clears_the_flag(slack):
    slack("auto")
    assert "Stopping auto mode" in slack("stop auto").text
    assert not state.is_auto_running(AVERY)
    assert "Auto mode is not running." in slack("stop auto").text


def test_state_is_separate_per_user(slack):
    slack("auto", user=AVERY)
    assert state.is_auto_running(AVERY) and not state.is_auto_running(JORDAN)


def test_templates_lists_static_and_ai_templates(slack):
    text = slack("templates", user=JORDAN).text
    assert "`local` — *AI-generated*" in text
    assert "`quick-note` — *static* · subject: _quick question_" in text


def test_a_pasted_redirect_url_completes_authorization(slack, monkeypatch):
    exchanged = []
    monkeypatch.setattr(bot, "has_pending_flow", lambda user: True)
    monkeypatch.setattr(bot, "exchange_auth_code", lambda user, code: exchanged.append(code))
    say = slack("http://localhost/?code=4/0AbCdEf&scope=https://www.googleapis.com/auth/gmail.send")
    assert exchanged == ["4/0AbCdEf"]
    assert "Gmail authorized successfully for *Avery*" in say.text


def test_a_command_during_authorization_is_still_a_command(slack, monkeypatch):
    monkeypatch.setattr(bot, "has_pending_flow", lambda user: True)
    monkeypatch.setattr(bot, "exchange_auth_code", lambda user, code: pytest.fail("a command was treated as a code"))
    assert "*SMB Outreach Agent: Commands*" in slack("help").text


def test_a_failed_code_exchange_asks_the_user_to_start_again(slack, monkeypatch):
    def boom(user, code):
        raise RuntimeError("invalid_grant")

    monkeypatch.setattr(bot, "has_pending_flow", lambda user: True)
    monkeypatch.setattr(bot, "exchange_auth_code", boom)
    assert "Authorization failed: invalid_grant" in slack("4/0AbCdEf").text


# ── configuration and personas ───────────────────────────────────────


def test_user_config_lookups(workspace):
    assert user_config.is_registered(AVERY) and not user_config.is_registered("U0STRANGER")
    assert user_config.is_admin(ADMIN) and not user_config.is_admin(AVERY)
    assert user_config.get_user_name(JORDAN) == "Jordan" and user_config.get_user_name("U0STRANGER") == "U0STRANGER"
    assert user_config.list_templates(AVERY) == ["comprehensive", "discovery"]
    assert user_config.list_templates(ADMIN) == []
    assert user_config.get_template_config(AVERY, "discovery")["greeting_style"] == "Hello,"
    assert user_config.get_template_config(AVERY, "missing") == {}
    assert user_config.user_data_dir(AVERY).endswith("avery")


def test_prompt_is_shared_then_agent_then_template(souls):
    prompt = soul_loader.build_system_prompt("copywriter", JORDAN, "local")
    parts = prompt.split("\n\n---\n\n")
    assert len(parts) == 3
    assert parts[0].startswith("# Shared Context")
    assert parts[1].startswith("# Copywriter Agent (Default)")
    assert parts[2].startswith("# Copywriter: Jordan Reyes (`local` template)")


def test_agents_without_a_personal_file_get_two_layers(souls):
    assert len(soul_loader.build_system_prompt("reviewer", AVERY).split("\n\n---\n\n")) == 2
    assert len(soul_loader.build_system_prompt("copywriter", JORDAN, "quick-note").split("\n\n---\n\n")) == 2


def test_every_agent_has_a_persona_file(souls):
    for agent in ("researcher", "copywriter", "reviewer", "reply_analyzer", "reporter"):
        assert soul_loader.get_soul(agent), agent


# ── progress card ────────────────────────────────────────────────────


def test_progress_card_marks_done_current_and_pending_stages():
    blocks = build_progress_blocks("write", template="comprehensive", extra="Writing 12 emails...", company_count=12)
    lines = blocks[2]["text"]["text"].split("\n")
    assert lines[0] == ":white_check_mark:  Parsing spreadsheet"
    assert lines[2] == ":pencil:  *Writing emails...*"
    assert lines[3] == ":white_circle:  Reviewing emails"
    assert "Template: `comprehensive`" in blocks[0]["text"]["text"]
    assert blocks[3]["elements"][0]["text"] == ":busts_in_silhouette: 12 companies  |  Writing 12 emails..."


def test_static_campaigns_have_a_shorter_stage_list():
    lines = build_progress_blocks("generate", is_static=True)[2]["text"]["text"].split("\n")
    assert len(lines) == 4 and "Researching" not in "".join(lines)


def test_result_card_headline_depends_on_failures():
    assert "All 5 Emails Sent" in build_result_blocks(5, 0, "c1")[0]["text"]["text"]
    assert "2 Failed" in build_result_blocks(3, 2, "c1")[0]["text"]["text"]
