"""User-defined generic ACP CLI profiles stored in ``<data_root>/acp.json`` (ADR-0182)."""

from __future__ import annotations

import json
import os
import re
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import cast

ACP_PROFILE_ID_PATTERN = r"^[a-z0-9][a-z0-9-]{0,31}$"
_PROFILE_ID_RE = re.compile(ACP_PROFILE_ID_PATTERN)
_RESUME_METHOD_RE = re.compile(r"^[a-zA-Z0-9_/-]{1,64}$")
RESERVED_ACP_PROFILE_IDS = frozenset({"default", "opencode"})
DEFAULT_RESUME_METHOD = "session/load"
_TOP_LEVEL_KEYS = frozenset({"version", "default_profile", "profiles"})
_PROFILE_KEYS = frozenset({"label", "command", "env", "resume_method", "models"})


@dataclass(frozen=True, slots=True)
class AcpProfile:
    id: str
    label: str
    command: tuple[str, ...]
    env: Mapping[str, str]
    resume_method: str = DEFAULT_RESUME_METHOD
    models: tuple[str, ...] = ()


@dataclass(frozen=True, slots=True)
class AcpProfilesDocument:
    version: int
    default_profile: str | None
    profiles: Mapping[str, AcpProfile]


def _has_surrogates(value: str) -> bool:
    return any(0xD800 <= ord(ch) <= 0xDFFF for ch in value)


def _has_control_chars(value: str) -> bool:
    return any(ord(ch) < 32 or ord(ch) == 127 or 0xD800 <= ord(ch) <= 0xDFFF for ch in value)


def validate_profile_id(profile_id: str) -> str:
    if not _PROFILE_ID_RE.fullmatch(profile_id):
        raise ValueError(
            f"invalid ACP profile id {profile_id!r}: must match {ACP_PROFILE_ID_PATTERN}"
        )
    if profile_id in RESERVED_ACP_PROFILE_IDS:
        raise ValueError(f"ACP profile id {profile_id!r} is reserved")
    return profile_id


def acp_profiles_path(data_dir: Path | None = None) -> Path:
    if data_dir is not None:
        return data_dir / "acp.json"
    env_dir = os.environ.get("AGENTNAVE_DATA_DIR", "").strip()
    root = Path(env_dir).expanduser() if env_dir else Path.home() / ".agentnave"
    return root / "acp.json"


def _parse_profile(profile_id: str, raw: object) -> AcpProfile:
    validate_profile_id(profile_id)
    if not isinstance(raw, dict):
        raise ValueError(f"acp.json profile {profile_id!r} must be an object")
    data = cast(dict[str, object], raw)
    unknown = sorted(set(data) - _PROFILE_KEYS)
    if unknown:
        raise ValueError(
            f"acp.json profile {profile_id!r} has unknown field(s): {', '.join(unknown)}"
        )

    raw_label = data.get("label", profile_id)
    if not isinstance(raw_label, str) or not raw_label.strip() or _has_control_chars(raw_label):
        raise ValueError(
            f"acp.json profile {profile_id!r} label must be a non-empty string without control characters"
        )
    label = raw_label.strip()

    raw_command = data.get("command")
    if not isinstance(raw_command, list) or not raw_command:
        raise ValueError(
            f"acp.json profile {profile_id!r} command must be a non-empty array of strings"
        )
    command_items = cast(list[object], raw_command)
    command: list[str] = []
    for index, arg in enumerate(command_items):
        if not isinstance(arg, str) or not arg or _has_control_chars(arg):
            raise ValueError(
                f"acp.json profile {profile_id!r} command[{index}] must be a non-empty string without control characters"
            )
        command.append(arg)

    raw_env = data.get("env", {})
    if not isinstance(raw_env, dict):
        raise ValueError(f"acp.json profile {profile_id!r} env must be an object of string pairs")
    env_items = cast(dict[object, object], raw_env)
    env: dict[str, str] = {}
    for key, val in env_items.items():
        if (
            not isinstance(key, str)
            or not key
            or "=" in key
            or _has_control_chars(key)
            or not isinstance(val, str)
            or "\0" in val
            or _has_surrogates(val)
        ):
            raise ValueError(
                f"acp.json profile {profile_id!r} env must map valid variable names to string values"
            )
        env[key] = val

    raw_resume = data.get("resume_method", DEFAULT_RESUME_METHOD)
    if not isinstance(raw_resume, str) or not _RESUME_METHOD_RE.fullmatch(raw_resume):
        raise ValueError(
            f"acp.json profile {profile_id!r} resume_method must match ^[a-zA-Z0-9_/-]{{1,64}}$"
        )

    raw_models = data.get("models", [])
    if not isinstance(raw_models, list):
        raise ValueError(f"acp.json profile {profile_id!r} models must be an array of strings")
    model_items = cast(list[object], raw_models)
    models: list[str] = []
    for index, item in enumerate(model_items):
        if not isinstance(item, str) or not item.strip() or _has_control_chars(item):
            raise ValueError(
                f"acp.json profile {profile_id!r} models[{index}] must be a non-empty string"
            )
        models.append(item.strip())

    return AcpProfile(
        id=profile_id,
        label=label,
        command=tuple(command),
        env=env,
        resume_method=raw_resume,
        models=tuple(models),
    )


def parse_acp_profiles(raw: object) -> AcpProfilesDocument:
    if not isinstance(raw, dict):
        raise ValueError("acp.json root must be a JSON object")
    data = cast(dict[str, object], raw)
    unknown = sorted(set(data) - _TOP_LEVEL_KEYS)
    if unknown:
        raise ValueError(f"acp.json has unknown top-level field(s): {', '.join(unknown)}")
    version = data.get("version")
    if type(version) is not int or version != 1:
        raise ValueError("acp.json version must be 1")
    raw_profiles = data.get("profiles")
    if not isinstance(raw_profiles, dict):
        raise ValueError("acp.json profiles must be an object")
    profiles_map = cast(dict[object, object], raw_profiles)
    profiles: dict[str, AcpProfile] = {}
    for key, val in profiles_map.items():
        if not isinstance(key, str):
            raise ValueError("acp.json profile keys must be strings")
        profiles[key] = _parse_profile(key, val)
    default_profile = data.get("default_profile")
    if default_profile is not None:
        if not isinstance(default_profile, str):
            raise ValueError("acp.json default_profile must be a string or null")
        validate_profile_id(default_profile)
        if default_profile not in profiles:
            raise ValueError(
                f"acp.json default_profile {default_profile!r} is not defined in profiles"
            )
    return AcpProfilesDocument(version=1, default_profile=default_profile, profiles=profiles)


def load_acp_profiles(data_dir: Path | None = None) -> AcpProfilesDocument | None:
    path = acp_profiles_path(data_dir)
    if path.is_symlink():
        raise ValueError("acp.json must not be a symbolic link")
    if not path.is_file():
        return None
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise ValueError(f"failed to read acp.json: {exc}") from exc
    return parse_acp_profiles(raw)


def resolve_acp_profile(
    profile_id: str | None, *, data_dir: Path | None = None
) -> AcpProfile | None:
    """Resolve an ACP profile by id, default_profile, or sole entry.

    Returns None only when profile_id is None and acp.json is absent or has no profiles.
    """
    if profile_id is not None:
        validate_profile_id(profile_id)
    doc = load_acp_profiles(data_dir)
    if profile_id is not None:
        if doc is None or profile_id not in doc.profiles:
            known = sorted(doc.profiles) if doc is not None else []
            hint = (
                f"已配置 / Configured: {', '.join(known)}"
                if known
                else "acp.json 未配置任何条目 / no profiles configured in acp.json"
            )
            raise ValueError(
                f"未找到 ACP 配置 {profile_id!r} (unknown ACP profile {profile_id!r}); {hint}"
            )
        return doc.profiles[profile_id]
    if doc is None or not doc.profiles:
        return None
    if doc.default_profile is not None:
        return doc.profiles[doc.default_profile]
    if len(doc.profiles) == 1:
        return next(iter(doc.profiles.values()))
    known = ", ".join(sorted(doc.profiles))
    raise ValueError(
        f"acp.json 包含多个配置但未设置 default_profile；请指定 profile（可用：{known}） / "
        f"multiple ACP profiles exist without default_profile; specify profile (available: {known})"
    )
