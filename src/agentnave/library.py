"""Read-only specialist skill/MCP library and atomic proposal service."""

from __future__ import annotations

import hashlib
import json
import os
import re
import secrets
import stat
from collections.abc import Sequence
from contextlib import suppress
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Literal, cast

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from agentnave.accounts import AccountsFile
from agentnave.bots import (
    STEWARD_BOT_ID,
    BotsFile,
    _absolute,  # pyright: ignore[reportPrivateUsage]
    _bot_id,  # pyright: ignore[reportPrivateUsage]
    _read_config,  # pyright: ignore[reportPrivateUsage]
    _root_dedup_key,  # pyright: ignore[reportPrivateUsage]
    _skill_rel_path,  # pyright: ignore[reportPrivateUsage]
    _skill_root,  # pyright: ignore[reportPrivateUsage]
    read_bots,
)
from agentnave.members import MemberFile, check_cli_model
from agentnave.models import BotMcpBridgeSpec
from agentnave.orchestration_roles import (
    ProviderName,
    ReviewSeat,
    SeatChoice,
    reject_weights,
)

LIBRARY_FILE = "library.json"
LIBRARY_KEYS_FILE = "library-keys.json"
# The App's list of what the CLIs already have, for agents; only ever read here.
LIBRARY_INVENTORY_FILE = "library-inventory.json"
PROPOSALS_DIR = "library-proposals"
MAX_PENDING_PROPOSALS = 32
MAX_NEW_BOTS = 8
MAX_PERSONA_CHARS = 20_000
_RESERVED_MCP_IDS = {"agentnave", "agentnave-lib", "agn"}
_ID = re.compile(r"[a-z0-9][a-z0-9_-]{0,63}\Z")
_ENV_KEY = re.compile(r"[^=\x00\r\n]+\Z")
_SHA = re.compile(r"[0-9a-f]{64}\Z")


class LibraryConfigError(ValueError):
    """A library file is invalid or cannot be safely read.

    Messages deliberately describe fields and file operations without including file contents.
    """


class _Document(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)


class _Versioned(_Document):
    version: Literal[1] = 1

    @field_validator("version", mode="before")
    @classmethod
    def strict_version(cls, value: object) -> object:
        if type(value) is not int:
            raise ValueError("version must be the integer 1")
        return value


def _id(value: str) -> str:
    if not _ID.fullmatch(value):
        raise ValueError("must match the lowercase library id format")
    return value


def _nonblank_bounded(value: str, limit: int) -> str:
    if not value.strip():
        raise ValueError("must not be blank")
    if len(value) > limit:
        raise ValueError(f"must contain at most {limit} characters")
    return value


def _description(value: str) -> str:
    return (
        value
        if len(value) <= 500
        else (_ for _ in ()).throw(ValueError("must contain at most 500 characters"))
    )


def _env_key(value: str) -> str:
    if not _ENV_KEY.fullmatch(value) or not value:
        raise ValueError("must be a non-empty environment key without '=', NUL or newlines")
    return value


def _no_nul(value: str) -> str:
    if "\0" in value:
        raise ValueError("must not contain NUL")
    return value


def _basename_lower(token: str) -> str:
    return token.replace("\\", "/").rstrip("/").rsplit("/", 1)[-1].lower()


def _is_self_module(name: str) -> bool:
    return name == "agentnave" or name.startswith("agentnave.")


def _command_self_invokes(command: str, args: Sequence[str]) -> bool:
    self_names = {
        "agentnave",
        "agentnave-mcp",
        "agentnave.exe",
        "agentnave-mcp.exe",
    }
    if _basename_lower(command.strip()) in self_names:
        return True
    tokens = [*command.split(), *args]
    if not tokens:
        return False
    if _basename_lower(tokens[0]) in self_names:
        return True
    for index, token in enumerate(tokens):
        nxt = tokens[index + 1] if index + 1 < len(tokens) else None
        if token == "--module" and nxt is not None and _is_self_module(nxt):
            return True
        if token.startswith("--module=") and _is_self_module(token.removeprefix("--module=")):
            return True
        if token.startswith("-") and not token.startswith("--") and len(token) > 1:
            flags = token[1:]
            m_pos = flags.find("m")
            if m_pos != -1 and all(ch.isascii() and ch.isalpha() for ch in flags[:m_pos]):
                inline_mod = flags[m_pos + 1 :]
                if inline_mod:
                    if _is_self_module(inline_mod):
                        return True
                elif nxt is not None and _is_self_module(nxt):
                    return True
        if token in {"run", "exec"} and any(
            _basename_lower(later) in self_names for later in tokens[index + 1 :]
        ):
            return True
    return False


def _command(value: str) -> str:
    if not _nonblank_bounded(value, 4096) or any(ch in value for ch in "\0\r\n"):
        raise ValueError("must be non-blank and contain no NUL or newlines")
    if _command_self_invokes(value, ()):
        raise ValueError("command must not invoke AgentNave MCP")
    return value


def _absolute_no_controls(value: str) -> str:
    if any(ch in value for ch in "\0\r\n") or any(
        part in (".", "..") for part in value.replace("\\", "/").split("/")
    ):
        raise ValueError("path must be absolute and contain no dot segments or controls")
    return _absolute(value)


class LibrarySkill(_Document):
    id: str
    name: str
    description: str = ""
    root: str
    path: str

    _id_valid = field_validator("id")(_id)
    _root_valid = field_validator("root")(_skill_root)
    _path_valid = field_validator("path")(_skill_rel_path)

    @field_validator("name")
    @classmethod
    def name_limit(cls, value: str) -> str:
        return _nonblank_bounded(value, 120)

    @field_validator("description")
    @classmethod
    def description_limit(cls, value: str) -> str:
        return _description(value)


class LibraryMcp(_Document):
    id: str
    name: str
    description: str = ""
    command: str
    args: list[str] = Field(default_factory=list, max_length=64)
    env: dict[str, str] = Field(default_factory=dict, max_length=64)
    secret_env_keys: list[str] = Field(default_factory=list, max_length=64)
    cwd: str | None = None
    source_host: str | None = None

    @field_validator("id")
    @classmethod
    def mcp_id(cls, value: str) -> str:
        value = _id(value)
        if value in _RESERVED_MCP_IDS:
            raise ValueError("reserved MCP id")
        return value

    @field_validator("name")
    @classmethod
    def mcp_name(cls, value: str) -> str:
        return _nonblank_bounded(value, 120)

    @field_validator("description")
    @classmethod
    def mcp_description(cls, value: str) -> str:
        return _description(value)

    _command_valid = field_validator("command")(_command)

    @field_validator("args")
    @classmethod
    def args_valid(cls, value: list[str]) -> list[str]:
        if any("\0" in item for item in value):
            raise ValueError("args must not contain NUL")
        return value

    @field_validator("env")
    @classmethod
    def env_valid(cls, value: dict[str, str]) -> dict[str, str]:
        for key, item in value.items():
            _env_key(key)
            _no_nul(item)
        return value

    @field_validator("secret_env_keys")
    @classmethod
    def secret_keys_valid(cls, value: list[str]) -> list[str]:
        if len(set(value)) != len(value):
            raise ValueError("secret_env_keys must be unique")
        for key in value:
            _env_key(key)
        return value

    @field_validator("cwd")
    @classmethod
    def cwd_valid(cls, value: str | None) -> str | None:
        return None if value is None else _absolute_no_controls(value)

    @field_validator("source_host")
    @classmethod
    def host_valid(cls, value: str | None) -> str | None:
        return None if value is None else _nonblank_bounded(value, 64)

    @model_validator(mode="after")
    def no_secret_overlap(self) -> LibraryMcp:
        if _command_self_invokes(self.command, self.args):
            raise ValueError("command must not invoke AgentNave MCP")
        if set(self.env).intersection(self.secret_env_keys):
            raise ValueError("secret_env_keys must not overlap env keys")
        return self


class LibraryFile(_Versioned):
    skills: list[LibrarySkill] = Field(default_factory=lambda: list[LibrarySkill](), max_length=256)
    mcps: list[LibraryMcp] = Field(default_factory=lambda: list[LibraryMcp](), max_length=128)
    bot_mcps: dict[str, list[str]] = Field(default_factory=dict, max_length=256)

    @model_validator(mode="after")
    def unique_and_linked(self) -> LibraryFile:
        if len({item.id for item in self.skills}) != len(self.skills):
            raise ValueError("skill ids must be unique")
        if len({item.id for item in self.mcps}) != len(self.mcps):
            raise ValueError("MCP ids must be unique")
        seen: set[tuple[str, str]] = set()
        for item in self.skills:
            key = (_root_dedup_key(item.root), item.path)
            if key in seen:
                raise ValueError("duplicate skill root and path")
            seen.add(key)
        known = {item.id for item in self.mcps}
        for bot, ids in self.bot_mcps.items():
            if bot == STEWARD_BOT_ID:
                raise ValueError("steward cannot receive MCP assignments")
            _bot_id(bot)
            if len(ids) > 32 or len(set(ids)) != len(ids):
                raise ValueError("bot MCP assignments must be unique and contain at most 32 items")
            if any(item not in known for item in ids):
                raise ValueError("bot MCP assignment references an unknown MCP")
        return self


class LibraryKeysFile(_Versioned):
    mcps: dict[str, dict[str, str]] = Field(default_factory=dict, max_length=128)

    @field_validator("mcps")
    @classmethod
    def keys_valid(cls, value: dict[str, dict[str, str]]) -> dict[str, dict[str, str]]:
        for mcp_id, values in value.items():
            _id(mcp_id)
            if mcp_id in _RESERVED_MCP_IDS:
                raise ValueError("reserved MCP id")
            for key, secret in values.items():
                _env_key(key)
                if not secret or "\0" in secret:
                    raise ValueError(
                        "secret environment values must be non-empty and contain no NUL"
                    )
        return value


class ProposalBotAssignment(_Document):
    bot: str
    add_skills: list[str] = Field(default_factory=list, max_length=32)
    remove_skills: list[str] = Field(default_factory=list, max_length=32)
    add_mcps: list[str] = Field(default_factory=list, max_length=32)
    remove_mcps: list[str] = Field(default_factory=list, max_length=32)

    @field_validator("bot")
    @classmethod
    def assignment_bot(cls, value: str) -> str:
        if value == STEWARD_BOT_ID:
            raise ValueError("steward cannot receive assignments")
        return _bot_id(value)

    @field_validator("add_skills", "remove_skills", "add_mcps", "remove_mcps")
    @classmethod
    def assignment_ids(cls, value: list[str]) -> list[str]:
        if len(set(value)) != len(value):
            raise ValueError("assignment ids must be unique")
        return [_id(item) for item in value]

    @model_validator(mode="after")
    def has_change(self) -> ProposalBotAssignment:
        if (
            not self.add_skills
            and not self.remove_skills
            and not self.add_mcps
            and not self.remove_mcps
        ):
            raise ValueError("assignment must contain at least one change")
        return self


class ProposalNewBot(_Document):
    """A specialist the user creates by confirming the proposal; its skills and MCP servers come
    from the bot_assignments entry of the same id."""

    id: str = Field(description="English slug such as video-maker; permanent, also its folder name")
    name: str = Field(description="display name")
    description: str = Field(description="one line on what it does, at most 200 characters")
    persona: str = Field(default="", max_length=MAX_PERSONA_CHARS, description="PERSONA.md text")
    provider: ProviderName
    account: str | None = Field(default=None, description="account id; null for the default one")
    model: str
    effort: str = ""
    fallbacks: list[SeatChoice] = Field(default_factory=list[SeatChoice], max_length=3)

    @field_validator("id")
    @classmethod
    def new_id(cls, value: str) -> str:
        if value == STEWARD_BOT_ID:
            raise ValueError("reserved specialist id")
        return _bot_id(value)

    @field_validator("name")
    @classmethod
    def name_limit(cls, value: str) -> str:
        return _nonblank_bounded(value, 120)

    @field_validator("description")
    @classmethod
    def short_description(cls, value: str) -> str:
        return _nonblank_bounded(value, 200)

    @model_validator(mode="after")
    def valid_seat(self) -> ProposalNewBot:
        reject_weights(self.seat().weights(), "a specialist's seat")
        return self

    def seat(self) -> ReviewSeat:
        return ReviewSeat(
            provider=self.provider,
            account=self.account,
            model=self.model,
            effort=self.effort,
            fallbacks=self.fallbacks,
        )


class LibraryProposal(_Versioned):
    id: str
    created_at: str
    source_host: str
    summary: str
    base_sha256: str
    skills: list[LibrarySkill] = Field(default_factory=lambda: list[LibrarySkill](), max_length=256)
    mcps: list[LibraryMcp] = Field(default_factory=lambda: list[LibraryMcp](), max_length=128)
    bot_assignments: list[ProposalBotAssignment] = Field(
        default_factory=lambda: list[ProposalBotAssignment](), max_length=256
    )
    # Left out when empty, so an App without it still reads every other proposal (ADR-0170).
    new_bots: list[ProposalNewBot] = Field(
        default_factory=lambda: list[ProposalNewBot](),
        max_length=MAX_NEW_BOTS,
        exclude_if=lambda value: not value,
    )

    @field_validator("id")
    @classmethod
    def proposal_id(cls, value: str) -> str:
        return _id(value)

    @field_validator("created_at")
    @classmethod
    def utc_time(cls, value: str) -> str:
        try:
            parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
        except ValueError as exc:
            raise ValueError("created_at must be ISO-8601") from exc
        if parsed.tzinfo is None:
            raise ValueError("created_at must include a timezone")
        return value

    @field_validator("source_host")
    @classmethod
    def source_valid(cls, value: str) -> str:
        return _nonblank_bounded(value, 64)

    @field_validator("summary")
    @classmethod
    def summary_valid(cls, value: str) -> str:
        return _nonblank_bounded(value, 300)

    @field_validator("base_sha256")
    @classmethod
    def sha_valid(cls, value: str) -> str:
        if value and not _SHA.fullmatch(value):
            raise ValueError("base_sha256 must be 64 lowercase hexadecimal characters or empty")
        return value

    @model_validator(mode="after")
    def has_change(self) -> LibraryProposal:
        if not (self.skills or self.mcps or self.bot_assignments or self.new_bots):
            raise ValueError("proposal must contain at least one change")
        if len({item.id for item in self.skills}) != len(self.skills):
            raise ValueError("proposal skill ids must be unique")
        seen_skills: set[tuple[str, str]] = set()
        for item in self.skills:
            key = (_root_dedup_key(item.root), item.path)
            if key in seen_skills:
                raise ValueError("proposal skill root and path must be unique")
            seen_skills.add(key)
        if len({item.id for item in self.mcps}) != len(self.mcps):
            raise ValueError("proposal MCP ids must be unique")
        if len({item.bot for item in self.bot_assignments}) != len(self.bot_assignments):
            raise ValueError("proposal bot assignments must be unique")
        if len({item.id for item in self.new_bots}) != len(self.new_bots):
            raise ValueError("proposal new specialist ids must be unique")
        return self


def _safe_bytes(path: Path, label: str) -> bytes:
    try:
        st = os.lstat(path)
        if not stat.S_ISREG(st.st_mode):
            raise LibraryConfigError(f"{label} must be a regular file")
        fd = os.open(path, os.O_RDONLY | getattr(os, "O_BINARY", 0) | getattr(os, "O_NOFOLLOW", 0))
        try:
            if not stat.S_ISREG(os.fstat(fd).st_mode):
                raise LibraryConfigError(f"{label} must be a regular file")
            chunks: list[bytes] = []
            total = 0
            while total <= 4 * 1024 * 1024:
                chunk = os.read(fd, min(65536, 4 * 1024 * 1024 + 1 - total))
                if not chunk:
                    break
                chunks.append(chunk)
                total += len(chunk)
            raw = b"".join(chunks)
        finally:
            os.close(fd)
        if len(raw) > 4 * 1024 * 1024:
            raise LibraryConfigError(f"{label} is too large")
        return raw
    except FileNotFoundError:
        raise
    except LibraryConfigError:
        raise
    except OSError as exc:
        raise LibraryConfigError(f"Unable to read {label} ({type(exc).__name__})") from None


class _SafeJSON:
    @staticmethod
    def read(path: Path, label: str) -> object:
        try:
            st = os.lstat(path)
            if not stat.S_ISREG(st.st_mode):
                raise LibraryConfigError(f"{label} must be a regular file")
            flags = os.O_RDONLY | getattr(os, "O_BINARY", 0) | getattr(os, "O_NOFOLLOW", 0)
            fd = os.open(path, flags)
            try:
                if not stat.S_ISREG(os.fstat(fd).st_mode):
                    raise LibraryConfigError(f"{label} must be a regular file")
                chunks: list[bytes] = []
                total = 0
                while total <= 4 * 1024 * 1024:
                    chunk = os.read(fd, min(65536, 4 * 1024 * 1024 + 1 - total))
                    if not chunk:
                        break
                    chunks.append(chunk)
                    total += len(chunk)
                raw = b"".join(chunks)
            finally:
                os.close(fd)
            if len(raw) > 4 * 1024 * 1024:
                raise LibraryConfigError(f"{label} is too large")
            return json.loads(raw.decode("utf-8"))
        except FileNotFoundError:
            raise
        except LibraryConfigError:
            raise
        except (OSError, UnicodeError, json.JSONDecodeError, RecursionError) as exc:
            raise LibraryConfigError(f"Unable to read {label} ({type(exc).__name__})") from None


def _validate[T: BaseModel](data: object, model: type[T], label: str) -> T:
    try:
        return model.model_validate(data)
    except (ValueError, TypeError) as exc:
        raise LibraryConfigError(f"Invalid {label}: {type(exc).__name__}") from None


def _root(data_dir: Path | str) -> Path:
    return Path(data_dir)


def load_library(data_dir: Path | str) -> tuple[LibraryFile, str | None]:
    path = _root(data_dir) / LIBRARY_FILE
    try:
        raw_bytes = _safe_bytes(path, LIBRARY_FILE)
        raw = json.loads(raw_bytes.decode("utf-8"))
    except FileNotFoundError:
        return LibraryFile(), None
    except (UnicodeError, json.JSONDecodeError, RecursionError):
        raise LibraryConfigError(f"Unable to read {LIBRARY_FILE} (invalid JSON)") from None
    digest = hashlib.sha256(raw_bytes).hexdigest()
    return _validate(raw, LibraryFile, LIBRARY_FILE), digest


def load_library_keys(data_dir: Path | str) -> LibraryKeysFile:
    try:
        raw = _SafeJSON.read(_root(data_dir) / LIBRARY_KEYS_FILE, LIBRARY_KEYS_FILE)
    except FileNotFoundError:
        return LibraryKeysFile()
    return _validate(raw, LibraryKeysFile, LIBRARY_KEYS_FILE)


def list_pending_proposals(data_dir: Path | str) -> list[LibraryProposal]:
    directory = _root(data_dir) / PROPOSALS_DIR
    try:
        entries = (
            list(directory.iterdir()) if directory.is_dir() and not directory.is_symlink() else []
        )
    except OSError:
        return []
    result: list[LibraryProposal] = []
    for path in entries:
        if path.suffix != ".json" or path.name.startswith(".") or ".tmp" in path.name:
            continue
        try:
            result.append(_validate(_SafeJSON.read(path, path.name), LibraryProposal, path.name))
        except (FileNotFoundError, LibraryConfigError):
            continue
    return sorted(result, key=lambda item: item.created_at)


def load_library_inventory(data_dir: Path | str) -> dict[str, Any] | None:
    """Where the App's list of the skills and MCP servers the CLIs have is, with its counts; None
    before the App first wrote it. The list itself is read from the file: it runs to tens of KB."""
    path = _root(data_dir) / LIBRARY_INVENTORY_FILE
    try:
        raw = _SafeJSON.read(path, LIBRARY_INVENTORY_FILE)
    except FileNotFoundError:
        return None
    except LibraryConfigError as exc:
        return {"path": str(path), "error": str(exc)}
    document = cast(dict[str, Any], raw) if isinstance(raw, dict) else {}
    if document.get("version") != 1:
        return {"path": str(path), "error": f"Unsupported {LIBRARY_INVENTORY_FILE}"}

    def count(key: str) -> int:
        items = document.get(key)
        return len(cast(list[Any], items)) if isinstance(items, list) else 0

    return {
        "path": str(path),
        "generated_at": document.get("generated_at"),
        "specialists": count("specialists"),
        "skills": count("skills"),
        "mcps": count("mcps"),
        "failures": document.get("failures", []),
    }


def library_snapshot_for_agent(data_dir: Path | str) -> dict[str, Any]:
    library, _ = load_library(data_dir)
    keys = load_library_keys(data_dir)
    secret_names = {
        mcp_id: sorted(name for name, value in values.items() if value)
        for mcp_id, values in keys.mcps.items()
    }
    return {
        "skills": [item.model_dump() for item in library.skills],
        "mcps": [
            {
                **item.model_dump(),
                "configured_secret_keys": secret_names.get(item.id, []),
            }
            for item in library.mcps
        ],
        "bot_mcps": library.bot_mcps,
        "pending_proposals": [
            {"id": item.id, "created_at": item.created_at, "summary": item.summary}
            for item in list_pending_proposals(data_dir)
        ],
        "inventory": load_library_inventory(data_dir),
    }


def _mkdir_private(path: Path) -> None:
    path.mkdir(mode=0o700, parents=True, exist_ok=True)
    if os.name != "nt":
        os.chmod(path, 0o700)


def _check_new_bots(root: Path, new_bots: Sequence[ProposalNewBot], bots: BotsFile | None) -> None:
    """Refuse now what the App would refuse, or could never run, once the user confirms."""
    if not new_bots:
        return
    if bots is not None and bots.bots and bots.version < 3:
        raise LibraryConfigError(
            "bots.json is in an older format; ask the user to save any specialist once in "
            "AgentNave Settings → Specialists, then propose again"
        )
    taken = {item.id for item in bots.bots} if bots is not None else set[str]()
    try:
        accounts = _read_config("accounts.json", AccountsFile, root)
        members = _read_config("members.json", MemberFile, root)
    except ValueError:
        raise LibraryConfigError("Invalid accounts.json or members.json") from None
    registered = {(item.provider, item.id) for item in (accounts.accounts if accounts else ())}
    for bot in new_bots:
        if bot.id in taken:
            raise LibraryConfigError(f"specialist id {bot.id!r} is already taken")
        for choice in (bot.seat(), *bot.fallbacks):
            if choice.account is not None and (choice.provider, choice.account) not in registered:
                raise LibraryConfigError(
                    f"account {choice.account!r} is not registered for {choice.provider}"
                )
            try:
                check_cli_model(
                    members.clis.get(choice.provider) if members else None,
                    choice.provider,
                    choice.model,
                )
            except ValueError as exc:
                raise LibraryConfigError(str(exc)) from None


def create_proposal(
    data_dir: Path | str,
    *,
    source_host: str,
    summary: str,
    skills: Sequence[LibrarySkill | dict[str, Any]] | None = None,
    mcps: Sequence[LibraryMcp | dict[str, Any]] | None = None,
    bot_assignments: Sequence[ProposalBotAssignment | dict[str, Any]] | None = None,
    new_bots: Sequence[ProposalNewBot | dict[str, Any]] | None = None,
) -> dict[str, Any]:
    root = _root(data_dir)
    library, digest = load_library(root)
    pending = list_pending_proposals(root)
    if len(pending) >= MAX_PENDING_PROPOSALS:
        raise LibraryConfigError("Too many pending library proposals")
    try:
        proposal = LibraryProposal(
            id=f"prop-{secrets.token_hex(12)}",
            created_at=datetime.now(UTC).isoformat().replace("+00:00", "Z"),
            source_host=source_host,
            summary=summary,
            base_sha256=digest or "",
            skills=[
                item if isinstance(item, LibrarySkill) else LibrarySkill.model_validate(item)
                for item in (skills or [])
            ],
            mcps=[
                item if isinstance(item, LibraryMcp) else LibraryMcp.model_validate(item)
                for item in (mcps or [])
            ],
            bot_assignments=[
                item
                if isinstance(item, ProposalBotAssignment)
                else ProposalBotAssignment.model_validate(item)
                for item in (bot_assignments or [])
            ],
            new_bots=[
                item if isinstance(item, ProposalNewBot) else ProposalNewBot.model_validate(item)
                for item in (new_bots or [])
            ],
        )
    except (ValueError, TypeError) as exc:
        raise LibraryConfigError(f"Invalid proposal: {type(exc).__name__}") from None
    try:
        bots = read_bots(root)
    except ValueError:
        raise LibraryConfigError("Invalid bots.json") from None
    _check_new_bots(root, proposal.new_bots, bots)
    created = {item.id for item in proposal.new_bots}
    known_bots: set[str] = {item.id for item in bots.bots} if bots else set()
    known_bots.discard(STEWARD_BOT_ID)
    known_bots |= created
    known_skills = {item.id for item in library.skills} | {item.id for item in proposal.skills}
    known_mcps = {item.id for item in library.mcps} | {item.id for item in proposal.mcps}
    for assignment in proposal.bot_assignments:
        if assignment.bot not in known_bots:
            raise LibraryConfigError("proposal assignment references an unknown specialist")
        if (
            bots is not None
            and bots.version < 2
            and assignment.add_skills
            and assignment.bot not in created
        ):
            raise LibraryConfigError(
                "bots.json v1 does not support skills; upgrade in AgentNave App first"
            )
        if any(item not in known_skills for item in assignment.add_skills):
            raise LibraryConfigError("proposal assignment references an unknown skill")
        if any(item not in known_mcps for item in assignment.add_mcps):
            raise LibraryConfigError("proposal assignment references an unknown MCP")
    directory = root / PROPOSALS_DIR
    try:
        if directory.is_symlink() or (directory.exists() and not directory.is_dir()):
            raise LibraryConfigError("library-proposals must be a regular directory")
    except OSError:
        raise LibraryConfigError("Unable to inspect library-proposals") from None
    _mkdir_private(directory)
    payload = json.dumps(proposal.model_dump(), ensure_ascii=False, indent=2).encode("utf-8")
    temporary = directory / f".{proposal.id}.tmp"
    flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_BINARY", 0)
    try:
        fd = os.open(temporary, flags, 0o600)
        try:
            os.write(fd, payload)
        finally:
            os.close(fd)
        if os.name != "nt":
            os.chmod(temporary, 0o600)
        os.replace(temporary, directory / f"{proposal.id}.json")
    except OSError as exc:
        with suppress(OSError):
            temporary.unlink()
        raise LibraryConfigError(f"Unable to write proposal ({type(exc).__name__})") from None
    return {
        "id": proposal.id,
        "status": "pending_confirmation",
        "message": "Proposal saved. Ask the user to confirm it once in AgentNave Settings → Specialists.",
    }


@dataclass(frozen=True, slots=True)
class ResolvedBotMcp:
    mcp: LibraryMcp
    secret_values: dict[str, str]


def resolve_bot_mcps(data_dir: Path | str, bot_id: str) -> list[ResolvedBotMcp]:
    """Return the bound local stdio MCPs and declared secret env values for one specialist."""
    if bot_id == STEWARD_BOT_ID:
        return []
    library, _ = load_library(data_dir)
    mcp_ids = library.bot_mcps.get(bot_id)
    if not mcp_ids:
        return []
    keys = load_library_keys(data_dir)
    by_id = {item.id: item for item in library.mcps}
    resolved: list[ResolvedBotMcp] = []
    for mcp_id in mcp_ids:
        mcp = by_id.get(mcp_id)
        if mcp is None:
            raise LibraryConfigError(f"bot MCP assignment references an unknown MCP ({mcp_id})")
        stored = keys.mcps.get(mcp.id, {})
        secret_values = {
            key: stored[key] for key in mcp.secret_env_keys if key in stored and stored[key]
        }
        resolved.append(ResolvedBotMcp(mcp=mcp, secret_values=secret_values))
    return resolved


def resolve_bot_mcp_bridge(data_dir: Path | str, bot_id: str) -> BotMcpBridgeSpec | None:
    """Build a secret-free per-task bridge descriptor with a change-sensitive fingerprint."""
    resolved = resolve_bot_mcps(data_dir, bot_id)
    if not resolved:
        return None
    digest_input = [
        {
            "id": item.mcp.id,
            "command": item.mcp.command,
            "args": item.mcp.args,
            "env": sorted(item.mcp.env.items()),
            "cwd": item.mcp.cwd,
            "secrets": sorted(
                (key, hashlib.sha256(value.encode("utf-8")).hexdigest())
                for key, value in item.secret_values.items()
            ),
        }
        for item in resolved
    ]
    fingerprint = hashlib.sha256(
        json.dumps(digest_input, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    ).hexdigest()
    return BotMcpBridgeSpec(
        bot_id=bot_id,
        data_dir=Path(data_dir).resolve(),
        fingerprint=fingerprint,
    )


def bridge_command(spec: BotMcpBridgeSpec) -> tuple[str, tuple[str, ...]]:
    """Executable and arguments for launching the per-task local stdio MCP bridge."""
    return spec.bridge_command()


__all__ = [
    "LibraryConfigError",
    "LibraryFile",
    "LibraryKeysFile",
    "LibrarySkill",
    "LibraryMcp",
    "LibraryProposal",
    "ProposalBotAssignment",
    "ProposalNewBot",
    "ResolvedBotMcp",
    "MAX_PENDING_PROPOSALS",
    "load_library",
    "load_library_keys",
    "list_pending_proposals",
    "library_snapshot_for_agent",
    "create_proposal",
    "resolve_bot_mcps",
    "resolve_bot_mcp_bridge",
    "bridge_command",
]
