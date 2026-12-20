"""Service-authored dispatch notes. Never translate or rewrite the task itself."""

import re
from dataclasses import dataclass

SLASH_GUARD = "[AgentNave]\n"
TASK_SEPARATOR = "\n\n---\nAgentNave · "
READ_ONLY_INSTRUCTIONS = (
    "Read-only: leave files unchanged. Don't commit, push, send messages or post comments. "
    "Read-only commands and tests may create caches and temporary files."
)
READ_ONLY_ZH = "只读，不改文件、不提交、不推送、不发消息或评论。可运行只读命令和测试，允许其产生缓存和临时文件。"


@dataclass(frozen=True, slots=True)
class DispatchState:
    """Facts sent to a worker. Never retain a turn's channel credentials or command."""

    role: str | None
    read_only: bool
    can_ask: bool
    channel: bool
    swarm_role: str | None = None


def chinese_task(task: str) -> bool:
    """Prefer Chinese for mixed briefs with Chinese prose, ignoring code and paths."""
    prose = re.sub(
        r"```[\s\S]*?```|`[^`\n]*`|(?:^|\s)[a-zA-Z0-9_.:~-]*[/\\][^\s，。；：、！？（）【】「」《》“”‘’]*",
        " ",
        task,
    )
    return bool(re.search(r"[\u3400-\u9fff]", prose))
