"""User registry: config/users.json maps a Slack user to a folder, a Gmail address, a Drive folder and email templates."""

import json
import logging
import os
import threading

log = logging.getLogger(__name__)

_PROJECT_ROOT = os.path.join(os.path.dirname(__file__), "..")
CONFIG_DIR = os.path.join(_PROJECT_ROOT, "config")
DATA_DIR = os.path.join(_PROJECT_ROOT, "data")
USERS_PATH = os.path.join(CONFIG_DIR, "users.json")
_lock = threading.Lock()


def _load_users() -> dict:
    if os.path.exists(USERS_PATH):
        with open(USERS_PATH, "r", encoding="utf-8") as f:
            return json.load(f)
    return {}


def _save_users(data: dict):
    os.makedirs(os.path.dirname(USERS_PATH), exist_ok=True)
    with open(USERS_PATH, "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, indent=2)


def _get_user_dir(user_id: str) -> str | None:
    config = get_user_config(user_id)
    if not config:
        return None
    return config.get("dir", user_id)


def get_user_config(user_id: str) -> dict | None:
    """The config of one user, or None when the user is not registered."""
    with _lock:
        users = _load_users()
    return users.get(user_id)


def get_drive_folder_id(user_id: str) -> str:
    """The Drive folder this user's prospect files live in."""
    config = get_user_config(user_id)
    if not config:
        return ""
    return config.get("drive_folder_id", "")


def get_user_name(user_id: str) -> str:
    """The user's display name, falling back to the Slack id."""
    config = get_user_config(user_id)
    if not config:
        return user_id
    return config.get("name", user_id)


def user_config_dir(user_id: str) -> str:
    """The user's config folder (config/<dir>/), created if needed."""
    d = _get_user_dir(user_id) or user_id
    path = os.path.join(CONFIG_DIR, d)
    os.makedirs(path, exist_ok=True)
    return path


def user_data_dir(user_id: str) -> str:
    """The user's runtime data folder (data/<dir>/), created if needed."""
    d = _get_user_dir(user_id) or user_id
    path = os.path.join(DATA_DIR, d)
    os.makedirs(path, exist_ok=True)
    return path


def is_registered(user_id: str) -> bool:
    """Whether this Slack user may use the bot."""
    return get_user_config(user_id) is not None


def is_admin(user_id: str) -> bool:
    """Whether this user sees the team dashboard."""
    config = get_user_config(user_id)
    if not config:
        return False
    return config.get("role") == "admin"


def get_template_config(user_id: str, template: str = "default") -> dict:
    """Greeting, signature and static body of one of the user's templates."""
    config = get_user_config(user_id)
    if not config:
        return {}

    templates = config.get("templates")
    if templates and template in templates:
        return templates[template]

    if template == "default":
        result = {}
        for key in ("signature", "greeting_style"):
            if key in config:
                result[key] = config[key]
        return result

    return {}


def list_templates(user_id: str) -> list[str]:
    """Names of the templates configured for a user; empty for users without any."""
    config = get_user_config(user_id)
    if not config:
        return []
    templates = config.get("templates") or {}
    return list(templates.keys())


def list_users() -> dict:
    """Every registered user."""
    with _lock:
        return _load_users()
