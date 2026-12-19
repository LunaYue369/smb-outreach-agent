"""Builds each agent's system prompt from layered markdown files: shared context, agent role, optional per-user template file."""

import logging
import os
from pathlib import Path

from core.user_config import user_config_dir

log = logging.getLogger(__name__)

SOULS_DIR = Path(os.path.dirname(__file__)) / "souls"
_souls: dict[str, str] = {}
_shared: str = ""


def load_all():
    """Load the shared context and the default agent files at startup."""
    global _shared

    if not SOULS_DIR.is_dir():
        log.error("Souls directory not found: %s", SOULS_DIR)
        return

    shared_path = SOULS_DIR / "_shared.md"
    if shared_path.exists():
        _shared = shared_path.read_text(encoding="utf-8")
        log.info("Loaded shared soul (%d chars)", len(_shared))
    else:
        log.warning("Shared soul not found: %s", shared_path)

    for md_file in SOULS_DIR.glob("*.md"):
        if md_file.name.startswith("_"):
            continue
        agent_id = md_file.stem
        _souls[agent_id] = md_file.read_text(encoding="utf-8")
        log.info("Loaded soul: %s (%d chars)", agent_id, len(_souls[agent_id]))

    if not _souls:
        log.warning("No agent souls loaded — check %s", SOULS_DIR)
    else:
        log.info("Soul loader ready — %d agent souls loaded", len(_souls))


def get_shared() -> str:
    """The shared context text."""
    return _shared


def get_soul(agent_id: str) -> str:
    """The default role file of one agent."""
    return _souls.get(agent_id, "")


def _get_user_soul(agent_id: str, user_id: str, template: str = "default") -> str | None:
    if not user_id:
        return None
    user_dir = Path(user_config_dir(user_id)) / f"{agent_id}s"

    template_path = user_dir / f"{template}.md"
    if template_path.exists():
        return template_path.read_text(encoding="utf-8")

    default_path = user_dir / "default.md"
    if default_path.exists():
        return default_path.read_text(encoding="utf-8")
    return None


def build_system_prompt(agent_id: str, user_id: str = "", template: str = "default") -> str:
    """Shared context plus the agent's role plus the user's template file, when one exists. Layers add, they do not replace."""
    parts = []
    if _shared:
        parts.append(_shared)

    soul = get_soul(agent_id)
    if soul:
        parts.append(soul)

    user_soul = _get_user_soul(agent_id, user_id, template)
    if user_soul is not None:
        parts.append(user_soul)
        log.debug("Layered per-user soul for %s (user=%s, template=%s)", agent_id, user_id, template)

    return "\n\n---\n\n".join(parts)
