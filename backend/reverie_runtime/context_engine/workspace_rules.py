"""Recognition shared by tool approval and workspace trust."""

WORKSPACE_RULE_FILES = ("REVERIE.md", "AGENTS.md", "CLAUDE.md")
_RULE_NAMES = {name.casefold(): name for name in WORKSPACE_RULE_FILES}


def workspace_rule_name(path: str) -> str | None:
    return _RULE_NAMES.get(path.casefold())
