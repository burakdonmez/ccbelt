"""Incremental reducer over Claude Code JSONL transcripts.

The format is undocumented, so every field is optional and unknown record types are
ignored. Only complete (newline-terminated) lines are consumed; a trailing partial line
from a session that is still being written is left for the next pass.

Several rules here come from measurements in ChatBrain (github.com/Yusuf-EROGLU/ChatBrain, MIT):
`promptSource`/`origin.kind` as the real-prompt signal, stripping `<system-reminder>` blocks
before prefix checks, the narrow slash-command test, and `system/away_summary` as Claude's recap.
"""

from __future__ import annotations

import json
import re
from dataclasses import asdict, dataclass, field, fields
from datetime import datetime
from typing import IO, Any, Literal

from ccbelt.pricing import CACHE_READ, CACHE_WRITE_1H, CACHE_WRITE_5M, INPUT, OUTPUT, bucket_key

FIRST_PROMPT_MAX = 200
LAST_PROMPT_MAX = 500
RECAP_MAX = 1000
LAST_REPLY_MAX = 4000
ENTRY_TEXT_MAX = 8000
VERSIONS_MAX = 10
# Reply ids remembered to count each reply's usage once; a reply's records arrive close together.
USAGE_IDS_KEPT = 32

EntryKind = Literal["prompt", "reply"]

# Absent on older Claude Code versions, so a missing promptSource never rejects a prompt.
# "sdk" is a message sent from the Claude app to a Remote Control session (origin.kind "human").
_ACCEPTED_PROMPT_SOURCES = frozenset({"typed", "queued", "suggestion_accepted", "sdk"})
_REJECTED_PREFIXES = (
    "<command-name>",
    "<command-message>",
    "<command-args>",
    "<local-command-stdout>",
    "<local-command-stderr>",
    "<local-command-caveat>",
    "<system-reminder>",
    "<task-notification>",
    "<user-prompt-submit-hook>",
    "<pre-tool-use-hook>",
    "<post-tool-use-hook>",
    "<bash-input>",
    "<bash-stdout>",
    "<bash-stderr>",
    "Caveat:",
    "This session is being continued from a previous conversation",
    "[Request interrupted by user",
    "[Image: source:",
    "[Pasted text #",
)
_STRIPPED_BLOCK_RES = tuple(
    re.compile(rf"<{tag}>.*?</{tag}>", re.DOTALL) for tag in ("system-reminder", "local-command-caveat")
)
# Claude Code appends this settings hint to its recaps.
_RECAP_HINT_RE = re.compile(r"\s*\(turn off recaps in /config\)\s*$")
# Built-in commands are recorded inside <command-name> tags. A raw "/name args" line is a skill
# invocation the user typed with a request, so only a bare "/name" is rejected here.
_SLASH_COMMAND_RE = re.compile(r"^/[a-z][a-z0-9_:-]*\s*$")
_PASTED_TAG_RE = re.compile(r"</?pasted_content[^>]*>")
_WHITESPACE_RE = re.compile(r"\s+")


@dataclass(slots=True)
class Entry:
    """A searchable piece of text from a transcript, in file order."""

    kind: EntryKind
    timestamp: str | None
    text: str


@dataclass(slots=True)
class ParseState:
    first_cwd: str | None = None
    git_branch: str | None = None
    custom_title: str | None = None
    ai_title: str | None = None
    first_prompt: str | None = None
    last_prompt: str | None = None
    recap: str | None = None
    last_reply: str | None = None
    started_at: str | None = None
    last_active: str | None = None
    prompt_count: int = 0
    reply_count: int = 0
    last_reply_id: str | None = None
    last_text_reply_id: str | None = None
    versions: list[str] = field(default_factory=list)
    # Token buckets keyed by pricing.bucket_key: [input, cache_write_5m, cache_write_1h, cache_read, output].
    usage: dict[str, list[int]] = field(default_factory=dict)
    usage_ids: list[str] = field(default_factory=list)
    bad_lines: int = 0

    def to_json(self) -> str:
        return json.dumps(asdict(self), separators=(",", ":"))

    @classmethod
    def from_json(cls, raw: str) -> ParseState:
        data = json.loads(raw)
        known = {f.name for f in fields(cls)}
        return cls(**{k: v for k, v in data.items() if k in known})

    def copy(self) -> ParseState:
        return ParseState.from_json(self.to_json())


def consume(fh: IO[bytes], state: ParseState, offset: int, sink: list[Entry] | None = None) -> int:
    """Apply every complete line from `offset` onward; return the new offset."""
    fh.seek(offset)
    for line in fh:
        if not line.endswith(b"\n"):
            break
        offset += len(line)
        apply_line(state, line, sink)
    return offset


def apply_line(state: ParseState, line: bytes, sink: list[Entry] | None = None) -> None:
    stripped = line.strip()
    if not stripped:
        return
    try:
        record = json.loads(stripped)
    except ValueError:
        state.bad_lines += 1
        return
    if isinstance(record, dict):
        apply_record(state, record, sink)


def apply_record(state: ParseState, record: dict[str, Any], sink: list[Entry] | None = None) -> None:
    rtype = record.get("type")
    if rtype == "custom-title":
        state.custom_title = _clean_str(record.get("customTitle")) or state.custom_title
        return
    if rtype == "ai-title":
        state.ai_title = _clean_str(record.get("aiTitle")) or state.ai_title
        return
    if rtype == "system":
        if record.get("subtype") == "away_summary" and not record.get("isSidechain"):
            recap = record.get("content")
            if isinstance(recap, str) and (recap := _RECAP_HINT_RE.sub("", recap).strip()):
                state.recap = recap[:RECAP_MAX]
        return
    if rtype == "assistant":
        # Counted before the sidechain check: subagent transcripts are entirely sidechain records.
        _apply_usage(state, record)
    if rtype not in ("user", "assistant") or record.get("isSidechain"):
        return

    cwd = record.get("cwd")
    if state.first_cwd is None and isinstance(cwd, str) and cwd:
        state.first_cwd = cwd
    branch = record.get("gitBranch")
    if isinstance(branch, str):
        state.git_branch = branch
    version = record.get("version")
    if isinstance(version, str) and version not in state.versions and len(state.versions) < VERSIONS_MAX:
        state.versions.append(version)
    timestamp = record.get("timestamp")
    if not isinstance(timestamp, str):
        timestamp = None
    else:
        # Lines are not written in timestamp order, so these are the min and the max.
        if state.started_at is None or timestamp < state.started_at:
            state.started_at = timestamp
        if state.last_active is None or timestamp > state.last_active:
            state.last_active = timestamp

    if rtype == "assistant":
        _apply_assistant(state, record, timestamp, sink)
        return

    prompt = real_prompt_text(record)
    if prompt is None:
        return
    state.prompt_count += 1
    one_line = _one_line(prompt)
    if state.first_prompt is None:
        state.first_prompt = one_line[:FIRST_PROMPT_MAX]
    state.last_prompt = one_line[:LAST_PROMPT_MAX]
    if sink is not None:
        sink.append(Entry("prompt", timestamp, prompt[:ENTRY_TEXT_MAX]))


def _apply_usage(state: ParseState, record: dict[str, Any]) -> None:
    message = record.get("message")
    if not isinstance(message, dict):
        return
    usage = message.get("usage")
    model = message.get("model")
    if not isinstance(usage, dict) or not isinstance(model, str) or model.startswith("<"):
        return
    # Every record of a reply repeats the reply's full usage, so count each reply id once.
    reply_id = message.get("id")
    if isinstance(reply_id, str):
        if reply_id in state.usage_ids:
            return
        state.usage_ids = [*state.usage_ids[-(USAGE_IDS_KEPT - 1) :], reply_id]
    fresh = _tokens(usage.get("input_tokens"))
    written = _tokens(usage.get("cache_creation_input_tokens"))
    read = _tokens(usage.get("cache_read_input_tokens"))
    split = usage.get("cache_creation")
    if isinstance(split, dict):
        written_1h = _tokens(split.get("ephemeral_1h_input_tokens"))
        written_5m = _tokens(split.get("ephemeral_5m_input_tokens"))
        if written_1h + written_5m != written:
            written_5m = max(0, written - written_1h)
    else:
        written_1h, written_5m = 0, written
    long_prompt = fresh + written + read > 100_000
    key = bucket_key(model, usage.get("speed") == "fast", long_prompt)
    bucket = state.usage.setdefault(key, [0, 0, 0, 0, 0])
    bucket[INPUT] += fresh
    bucket[CACHE_WRITE_5M] += written_5m
    bucket[CACHE_WRITE_1H] += written_1h
    bucket[CACHE_READ] += read
    bucket[OUTPUT] += _tokens(usage.get("output_tokens"))


def _tokens(value: object) -> int:
    return value if isinstance(value, int) and not isinstance(value, bool) and value > 0 else 0


def _apply_assistant(
    state: ParseState, record: dict[str, Any], timestamp: str | None, sink: list[Entry] | None
) -> None:
    message = record.get("message")
    reply_id = message.get("id") if isinstance(message, dict) else None
    if not isinstance(reply_id, str):
        reply_id = None
    # Claude writes one record per content block, so a reply spans several records with one id.
    if reply_id is None or reply_id != state.last_reply_id:
        state.reply_count += 1
        state.last_reply_id = reply_id
    text = _content_text(message.get("content")) if isinstance(message, dict) else None
    if not text or not text.strip():
        return
    text = text.strip()
    if reply_id is not None and reply_id == state.last_text_reply_id and state.last_reply:
        state.last_reply = f"{state.last_reply}\n{text}"[:LAST_REPLY_MAX]
    else:
        state.last_reply = text[:LAST_REPLY_MAX]
    state.last_text_reply_id = reply_id
    if sink is not None:
        sink.append(Entry("reply", timestamp, text[:ENTRY_TEXT_MAX]))


def real_prompt_text(record: dict[str, Any]) -> str | None:
    """The text the user actually typed, or None for tool results, slash commands and other plumbing."""
    if record.get("isMeta") or record.get("toolUseResult") is not None or record.get("isCompactSummary"):
        return None
    source = record.get("promptSource")
    if isinstance(source, str) and source not in _ACCEPTED_PROMPT_SOURCES:
        return None
    origin = record.get("origin")
    if isinstance(origin, dict) and isinstance(origin.get("kind"), str) and origin["kind"] != "human":
        return None
    message = record.get("message")
    if not isinstance(message, dict):
        return None
    text = _content_text(message.get("content"))
    if text is None:
        return None
    for block_re in _STRIPPED_BLOCK_RES:
        text = block_re.sub("", text)
    text = text.strip()
    if not text or text.startswith(_REJECTED_PREFIXES) or _SLASH_COMMAND_RE.match(text):
        return None
    cleaned = _PASTED_TAG_RE.sub(" ", text).strip()
    return cleaned or None


def display_name(state: ParseState) -> str:
    return state.custom_title or state.ai_title or state.first_prompt or ""


def is_hidden(state: ParseState) -> bool:
    return state.prompt_count == 0 and state.reply_count == 0


def parse_timestamp(value: str | None) -> float | None:
    if not value:
        return None
    try:
        return datetime.fromisoformat(value.replace("Z", "+00:00")).timestamp()
    except ValueError:
        return None


def _content_text(content: object) -> str | None:
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        parts = [
            block["text"]
            for block in content
            if isinstance(block, dict) and block.get("type") == "text" and isinstance(block.get("text"), str)
        ]
        return "\n".join(parts) if parts else None
    return None


def _one_line(text: str) -> str:
    return _WHITESPACE_RE.sub(" ", text).strip()


def _clean_str(value: object) -> str | None:
    if isinstance(value, str):
        value = _one_line(value)
        return value or None
    return None
