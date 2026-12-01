"""A session summary built locally, with no network.

Source order (from ChatBrain): Claude's own end-of-turn recap, then the opening of the last
reply, then the first and last prompts. The source is reported so a derived summary is never
mistaken for one Claude wrote.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Literal

from ccbelt.model import SessionInfo

SUMMARY_MAX = 320

SummarySource = Literal["recap", "reply", "prompts", "none"]


@dataclass(frozen=True, slots=True)
class Summary:
    text: str
    source: SummarySource


def summarize(session: SessionInfo) -> Summary:
    if session.recap and session.recap.strip():
        return Summary(_truncate(_collapse(session.recap)), "recap")
    if session.last_reply and (lead := leading_sentences(session.last_reply)):
        return Summary(lead, "reply")
    if session.first_prompt:
        first = _collapse(session.first_prompt)
        last = _collapse(session.last_prompt or "")
        text = first if not last or last == first else f"{first}  →  {last}"
        return Summary(_truncate(text), "prompts")
    return Summary("", "none")


def leading_sentences(reply: str) -> str | None:
    """The first meaningful lines of a reply, without code blocks or markdown markers."""
    in_fence = False
    collected: list[str] = []
    length = 0
    for raw in reply.splitlines():
        line = raw.strip()
        if line.startswith("```"):
            in_fence = not in_fence
            continue
        if in_fence:
            continue
        stripped = _strip_markdown(line)
        if len(stripped) < 3:
            continue
        collected.append(stripped)
        length += len(stripped)
        if length >= SUMMARY_MAX:
            break
    return _truncate(_collapse(" ".join(collected))) if collected else None


def _strip_markdown(line: str) -> str:
    while line and line[0] in "#>-*•|":
        line = line[1:].strip()
    return line.replace("**", "").replace("`", "").strip()


def _collapse(text: str) -> str:
    return " ".join(text.split())


def _truncate(text: str) -> str:
    return text if len(text) <= SUMMARY_MAX else text[: SUMMARY_MAX - 1].rstrip() + "…"
