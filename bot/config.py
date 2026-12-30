"""Configuration and team definitions for the HEC Member Tag Bot."""

from __future__ import annotations

import os
from dataclasses import dataclass

from dotenv import load_dotenv


@dataclass(frozen=True)
class Team:
    """Represents a Hills Editing Community sub-group."""

    key: str
    label: str
    tag: str
    icon_custom_emoji_id: str


TEAMS: tuple[Team, ...] = (
    Team(
        key="prime",
        label="Prime💥",
        tag="Prime",
        icon_custom_emoji_id="5884137579573421194",
    ),
    Team(
        key="davinci",
        label="Davinci 👨🏻🎨",
        tag="Davinci",
        icon_custom_emoji_id="5884457477327562905",
    ),
    Team(
        key="infinity",
        label="Infinity ♾️",
        tag="Infinity",
        icon_custom_emoji_id="5884412255616900187",
    ),
    Team(
        key="dynasty",
        label="Dynasty 🏛",
        tag="Dynasty",
        icon_custom_emoji_id="5883975405903290700",
    ),
    Team(
        key="vanguard",
        label="Vanguard 🛡",
        tag="Vanguard",
        icon_custom_emoji_id="5884445756361811515",
    ),
    Team(
        key="legacy",
        label="Legacy 🔥",
        tag="Legacy",
        icon_custom_emoji_id="5884030158146381237",
    ),
    Team(
        key="aventra",
        label="Aventra 🧭",
        tag="Aventra",
        icon_custom_emoji_id="5884022616183809515",
    ),
    Team(
        key="vision",
        label="Vision 👁",
        tag="Vision",
        icon_custom_emoji_id="5884099126731219427",
    ),
)

TEAMS_BY_KEY: dict[str, Team] = {team.key: team for team in TEAMS}

DEFAULT_DB_PATH = "data/hec_bot.db"
DEFAULT_ALLOW_TAG_CHANGE = "0"


@dataclass(frozen=True)
class Config:
    """Runtime configuration loaded from environment variables."""

    bot_token: str
    group_id: int
    admin_ids: frozenset[int] = frozenset()
    db_path: str = DEFAULT_DB_PATH
    group_invite_link: str = ""


def _parse_admin_ids(raw: str | None) -> frozenset[int]:
    if not raw or not raw.strip():
        return frozenset()
    ids: set[int] = set()
    for part in raw.split(","):
        item = part.strip()
        if item:
            ids.add(int(item))
    return frozenset(ids)


def load_config(require_token: bool = True) -> Config:
    """Load configuration from `.env` and process environment variables."""
    load_dotenv()

    bot_token = os.getenv("BOT_TOKEN", "").strip()
    if require_token and not bot_token:
        raise ValueError("BOT_TOKEN environment variable is required.")

    raw_group_id = os.getenv("GROUP_ID", "").strip()
    if not raw_group_id:
        raise ValueError("GROUP_ID environment variable is required.")
    group_id = int(raw_group_id)

    admin_ids = _parse_admin_ids(os.getenv("ADMIN_IDS"))
    db_path = os.getenv("DB_PATH", DEFAULT_DB_PATH).strip() or DEFAULT_DB_PATH
    group_invite_link = os.getenv("GROUP_INVITE_LINK", "").strip()

    return Config(
        bot_token=bot_token,
        group_id=group_id,
        admin_ids=admin_ids,
        db_path=db_path,
        group_invite_link=group_invite_link,
    )
