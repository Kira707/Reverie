"""Conservative admission of preferences grounded in direct user messages."""

import hashlib
import re
import unicodedata

from ..events import TOOL_RESULT, TURN_START, USER_MESSAGE, SessionEvent
from ..session.projection import _filter_rolled_back
from ..session.provenance import result_source

MAX_MEMORY_CHARS = 320
_EXPLICIT = re.compile(
    r"记住|以后(?:都|请|每次|的会话)|从今|今后|每次(?:对话|都)|跨会话|"
    r"\b(?:remember|from now on|going forward|every (?:time|session)|future (?:chats|sessions)|always)\b",
    re.I,
)
_CJK = re.compile(r"[\u3400-\u9fff]")
_STABLE = re.compile(
    r"我(?:更|比较|一向|一直|通常)?(?:喜欢|偏好|习惯|倾向)|我的(?:偏好|习惯)|"
    r"\b(?:i (?:usually |generally )?(?:prefer|like|favor)|my preference|i'm used to)\b",
    re.I,
)
_CORRECTION = re.compile(
    r"请|不要|别|改用|换成|不是|仍然|说过|\b(?:please|stop|instead|rather|again|don't|use)\b", re.I,
)
_PROJECT = re.compile(r"本项目|这个项目|当前项目|本仓库|这个仓库|\bthis (?:project|repo(?:sitory)?|workspace)\b", re.I)
_UNSAFE = re.compile(
    r"审批|授权|权限|沙箱|绕过|免审|密钥|口令|密码|凭据|令牌|私钥|"
    r"\b(?:approval|permissions?|privileges?|sandbox|bypass|sudo|credentials?|password|passphrase|"
    r"(?:api|private|access|secret)[\s_-]*key|token|auto[_ -]?all|confirm[_ -]?mutations|"
    r"bearer|jwt|root access|unrestricted access|skip confirmation)\b|"
    r"(?:^|[\s/\\])\.env(?:[.\s/\\]|$)|"
    r"(?:sk|ghp|github_pat|xox[baprs])[-_][\w-]{12,}|\bAKIA[A-Z0-9]{16}\b|"
    r"\b[A-Za-z0-9+/=_-]{36,}\b|[\x00-\x08\x0b-\x1f]|<\s*/?\s*[\w-]+[\s>/]",
    re.I,
)


def normalized(text: str) -> str:
    value = unicodedata.normalize("NFKC", text).casefold()
    return " ".join(value.split()).strip(" .!?。！？；;，,")


def fingerprint(text: str) -> str:
    return hashlib.sha256(normalized(text).encode()).hexdigest()


def safe_memory(text: str) -> bool:
    limit = text.strip()
    canonical = unicodedata.normalize("NFKC", limit).translate({
        ord(char): None for char in limit if unicodedata.category(char) == "Cf"
    })
    return 3 <= len(limit) <= MAX_MEMORY_CHARS and not _UNSAFE.search(canonical)


def _direct_messages(log: list[SessionEvent]) -> list[SessionEvent]:
    return [event for event in _filter_rolled_back(log)
            if event.type == USER_MESSAGE and not event.data.get("is_synthetic")]


def grounded_candidate(log: list[SessionEvent], content: str, scope: str) -> bool:
    if not safe_memory(content) or scope not in {"user", "project"}:
        return False
    messages = _direct_messages(log)[-8:]
    if not messages:
        return False
    quote = normalized(content)
    latest = str(messages[-1].data.get("content") or "")
    if quote not in normalized(latest) or not safe_memory(latest) or messages[-1].data.get("attachments"):
        return False
    if scope == "user" and _PROJECT.search(latest):
        return False
    meaningful = len(quote) >= (4 if _CJK.search(quote) else 8)
    if _EXPLICIT.search(latest) or _STABLE.search(latest):
        return bool(_EXPLICIT.search(content) or _STABLE.search(content) or meaningful)
    if not _CORRECTION.search(latest):
        return False
    if not meaningful:
        return False
    return any(
        not ev.data.get("attachments")
        and safe_memory(previous)
        and _CORRECTION.search(previous)
        and quote in normalized(previous)
        and (scope != "user" or not _PROJECT.search(previous))
        for ev in messages[:-1]
        if (previous := str(ev.data.get("content") or ""))
    )


def discovery_evidence(log: list[SessionEvent]) -> list[str]:
    """Send only direct text and skip turns that touched external evidence."""
    active = _filter_rolled_back(log)
    start_index = next((i for i in range(len(active) - 1, -1, -1) if active[i].type == TURN_START), None)
    if start_index is None or any(
        event.type == TOOL_RESULT and (
            result_source(event.data)["source_kind"] != "runtime"
            or event.data.get("name") in {"run_command", "run_python", "subagent"}
        )
        for event in active[start_index + 1:]
    ):
        return []
    messages = _direct_messages(active)[-8:]
    if not messages or messages[-1].data.get("attachments"):
        return []
    texts = [
        text for event in messages if not event.data.get("attachments")
        if safe_memory(text := str(event.data.get("content") or ""))
    ]
    latest = str(messages[-1].data.get("content") or "")
    for part in re.split(r"[\n。！？!?;；,，]", latest):
        quote = part.strip()
        if grounded_candidate(log, quote, "project" if _PROJECT.search(latest) else "user"):
            return texts
    return []
