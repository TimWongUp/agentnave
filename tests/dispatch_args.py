"""Build a single-item dispatch from a test's task and shared arguments."""

from collections.abc import Mapping


def dispatch_args(arguments: Mapping[str, object]) -> dict[str, object]:
    shared = {"cwd", "title", "manager_model", "manager_session_id", "wait"}
    if not {"role", "session_id", "bot"} & arguments.keys():
        arguments = {"role": "check", **arguments}
    return {
        "tasks": [{key: value for key, value in arguments.items() if key not in shared}],
        **{key: value for key, value in arguments.items() if key in shared},
    }
