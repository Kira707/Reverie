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
_CJK_STOPWORDS = re.compile(r"用户|偏好|喜欢|习惯|倾向|希望|请用|以后|今后|总是")
_ENGLISH_STOPWORDS = set(
    "the this that with from into when then and for are was will would should use using wants want "
    "user users prefer prefers preference likes like favor always remember please usually".split()
)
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


def _keywords(text: str) -> set[str]:
    words = {
        word.removesuffix("s") if len(word) > 4 else word
        for word in re.findall(r"[a-z0-9]{3,}", text) if word not in _ENGLISH_STOPWORDS
    }
    for phrase in re.findall(r"[\u3400-\u9fff]+", _CJK_STOPWORDS.sub(" ", text)):
        words.update(a + b for a, b in zip(phrase, phrase[1:]))
    return words


def _supports(candidate: str, evidence: str) -> bool:
    if candidate in evidence:
        return True
    keywords = _keywords(candidate)
    common = len(keywords & _keywords(evidence))
    # Require several topical matches in one utterance, avoiding joins across unrelated messages.
    return common >= 2 and common * 5 >= len(keywords) * 3


def grounded_candidate(log: list[SessionEvent], content: str, scope: str) -> bool:
    if not safe_memory(content) or scope not in {"user", "project"}:
        return False
    messages = _direct_messages(log)[-8:]
    if not messages or messages[-1].data.get("attachments"):
        return False
    quote = normalized(content)
    if len(quote) < (4 if _CJK.search(quote) else 8):
        return False
    if scope == "user" and (_PROJECT.search(content) or _PROJECT.search(str(messages[-1].data.get("content") or ""))):
        return False
    corrections = 0
    for event in reversed(messages):
        evidence = str(event.data.get("content") or "")
        if event.data.get("attachments") or not safe_memory(evidence) or (scope == "user" and _PROJECT.search(evidence)):
            continue
        if not _supports(quote, normalized(evidence)):
            continue
        if _EXPLICIT.search(evidence) or _STABLE.search(evidence):
            return True
        if _CORRECTION.search(evidence):
            corrections += 1
    return corrections >= 2


def has_external_evidence(events: list[SessionEvent]) -> bool:
    return any(event.type == TOOL_RESULT and result_source(event.data)["source_kind"] != "runtime" for event in events)


def discovery_evidence(log: list[SessionEvent]) -> list[str]:
    """Send only direct text and skip turns that touched external evidence."""
    active = _filter_rolled_back(log)
    start_index = next((i for i in range(len(active) - 1, -1, -1) if active[i].type == TURN_START), None)
    if start_index is None or has_external_evidence(active[start_index + 1:]):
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
