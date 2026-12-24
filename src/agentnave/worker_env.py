"""The environment names that carry a worker channel.

A channel binds one invocation. One this service inherited must never reach a process it starts;
a process that may hold a channel gets its own through `extra_env`, written after this strip.
Helpers started by `spawn_process` (the Claude and agy terminals, the protocol wrappers) hold a
lawful channel in their own environment and must pass it on, so they do not strip.
"""

from __future__ import annotations

import os
from collections.abc import Mapping

WORKER_CHANNEL_ENV_PREFIX = "AGENTNAVE_WORKER_"


def is_worker_channel_env(name: str) -> bool:
    """Whether `name` belongs to a worker channel; Windows names ignore case."""
    return (name.upper() if os.name == "nt" else name).startswith(WORKER_CHANNEL_ENV_PREFIX)


def without_worker_channel(env: Mapping[str, str]) -> dict[str, str]:
    """A copy of `env` with no worker channel in it."""
    return {name: value for name, value in env.items() if not is_worker_channel_env(name)}
