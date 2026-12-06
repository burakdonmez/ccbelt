from __future__ import annotations

import io
import json

from conftest import assistant, jsonl, usage, user

from ccbelt.indexer import parser
from ccbelt.indexer.parser import Entry, ParseState
from ccbelt.pricing import CACHE_READ, CACHE_WRITE_1H, CACHE_WRITE_5M, INPUT, OUTPUT, bucket_key


def parse(records: list[dict[str, object]]) -> tuple[ParseState, list[Entry]]:
    state = ParseState()
    entries: list[Entry] = []
    data = jsonl(records).encode()
    parser.consume(io.BytesIO(data), state, 0, entries)
    return state, entries


class TestRealPrompts:
    def test_typed_prompt_counts(self) -> None:
        assert parser.real_prompt_text(user("fix the login bug", promptSource="typed")) == "fix the login bug"

    def test_missing_prompt_source_is_accepted_for_older_versions(self) -> None:
        assert parser.real_prompt_text(user("hello there")) == "hello there"

    def test_queued_prompt_counts(self) -> None:
        assert parser.real_prompt_text(user("and also this", promptSource="queued")) == "and also this"

    def test_a_message_from_the_claude_app_counts_and_names_the_session(self) -> None:
        record = user("speaker for the mini pc", promptSource="sdk", origin={"kind": "human"})
        assert parser.real_prompt_text(record) == "speaker for the mini pc"
        state, _ = parse([record])
        assert parser.display_name(state) == "speaker for the mini pc"
        assert not parser.is_hidden(state)

    def test_system_and_non_human_origins_are_rejected(self) -> None:
        assert parser.real_prompt_text(user("<task-notification>x", promptSource="system")) is None
        assert parser.real_prompt_text(user("from a peer", origin={"kind": "peer"})) is None

    def test_tool_results_meta_and_compact_summaries_are_rejected(self) -> None:
        assert parser.real_prompt_text(user("result", toolUseResult={"ok": True})) is None
        assert parser.real_prompt_text(user("meta", isMeta=True)) is None
        assert parser.real_prompt_text(user("summary", isCompactSummary=True)) is None

    def test_slash_commands_and_plumbing_are_rejected(self) -> None:
        for text in [
            "<command-name>/model</command-name>",
            "/compact",
            "/code-review",
            "<local-command-stdout>ok</local-command-stdout>",
            "This session is being continued from a previous conversation that ran out of context.",
            "[Request interrupted by user]",
        ]:
            assert parser.real_prompt_text(user(text)) is None, text

    def test_a_skill_invoked_with_a_request_is_a_prompt(self) -> None:
        text = "/code-review 4635 and share your findings"
        assert parser.real_prompt_text(user(text, origin={"kind": "human"})) == text

    def test_paths_that_start_with_a_slash_are_still_prompts(self) -> None:
        assert parser.real_prompt_text(user("/Users/me/app/main.py fails, why?")) is not None

    def test_system_reminder_blocks_are_stripped_before_checks(self) -> None:
        text = "<system-reminder>be nice</system-reminder>\nplease refactor this"
        assert parser.real_prompt_text(user(text)) == "please refactor this"
        assert parser.real_prompt_text(user("<system-reminder>only this</system-reminder>")) is None

    def test_pasted_content_wrapper_is_unwrapped(self) -> None:
        text = '<pasted_content id="ab12">\nplan the release\n</pasted_content>'
        assert parser.real_prompt_text(user(text)) == "plan the release"

    def test_block_content_with_an_image_keeps_the_text(self) -> None:
        content = [{"type": "text", "text": "what is this?"}, {"type": "image", "source": {}}]
        assert parser.real_prompt_text(user(content)) == "what is this?"


class TestTitlesAndCounts:
    def test_name_prefers_custom_then_ai_title_then_first_prompt(self) -> None:
        state, _ = parse([user("first question", promptSource="typed")])
        assert parser.display_name(state) == "first question"
        state, _ = parse([user("first question"), {"type": "ai-title", "aiTitle": "Auto title"}])
        assert parser.display_name(state) == "Auto title"
        state, _ = parse(
            [user("q"), {"type": "ai-title", "aiTitle": "Auto"}, {"type": "custom-title", "customTitle": "Mine"}]
        )
        assert parser.display_name(state) == "Mine"

    def test_a_reply_split_over_several_records_counts_once(self) -> None:
        state, _ = parse(
            [user("q"), assistant("msg_1", "part one"), assistant("msg_1", "part two"), assistant("msg_2")]
        )
        assert state.prompt_count == 1
        assert state.reply_count == 2
        assert state.last_reply == "Done."

    def test_session_without_a_real_prompt_is_hidden(self) -> None:
        state, _ = parse([user("<command-name>/model</command-name>")])
        assert parser.is_hidden(state)

    def test_session_with_replies_but_no_counted_prompt_is_visible(self) -> None:
        state, _ = parse([user("/code-review"), assistant("msg_1", "Reviewing.")])
        assert not parser.is_hidden(state)

    def test_first_cwd_wins_and_latest_branch_wins(self) -> None:
        state, _ = parse([user("a", cwd="/work/app", branch="main"), user("b", cwd="/work/app/sub", branch="feature")])
        assert state.first_cwd == "/work/app"
        assert state.git_branch == "feature"

    def test_timestamps_are_min_and_max_even_out_of_order(self) -> None:
        state, _ = parse([user("a", minute=30), user("b", minute=5), user("c", minute=20)])
        assert state.started_at == "2026-11-20T10:05:00.000Z"
        assert state.last_active == "2026-11-20T10:30:00.000Z"

    def test_metadata_lines_without_timestamps_do_not_move_last_active(self) -> None:
        state, _ = parse([user("a", minute=10), {"type": "cost-state", "totalCostUSD": 1}])
        assert state.last_active == "2026-11-20T10:10:00.000Z"

    def test_sidechain_records_are_not_prompts(self) -> None:
        state, entries = parse([user("subagent task", isSidechain=True)])
        assert state.prompt_count == 0
        assert entries == []

    def test_recap_is_kept_without_claudes_settings_hint(self) -> None:
        recap = {
            "type": "system",
            "subtype": "away_summary",
            "content": "Built X. Next: Y. (turn off recaps in /config)",
        }
        state, _ = parse([user("q"), recap])
        assert state.recap == "Built X. Next: Y."

    def test_entries_hold_prompts_and_replies_for_search(self) -> None:
        _, entries = parse([user("find the bug"), assistant("m1", "Found it in auth.py")])
        assert [(e.kind, e.text) for e in entries] == [("prompt", "find the bug"), ("reply", "Found it in auth.py")]


class TestRobustness:
    def test_truncated_last_line_is_left_for_the_next_pass(self) -> None:
        complete = jsonl([user("first")]).encode()
        partial = json.dumps(user("second")).encode()[:40]
        state = ParseState()
        offset = parser.consume(io.BytesIO(complete + partial), state, 0)
        assert offset == len(complete)
        assert state.prompt_count == 1

    def test_garbage_lines_are_counted_not_fatal(self) -> None:
        state = ParseState()
        parser.consume(io.BytesIO(b"not json\n" + jsonl([user("ok")]).encode() + b"[1,2]\n"), state, 0)
        assert state.bad_lines == 1
        assert state.prompt_count == 1

    def test_unknown_record_types_and_missing_fields_are_ignored(self) -> None:
        state, _ = parse([{"type": "brand-new-type", "x": 1}, {"type": "user"}, {"type": "assistant", "message": 5}])
        assert state.prompt_count == 0

    def test_state_round_trips_through_json(self) -> None:
        state, _ = parse([user("q"), assistant("m1", usage=usage(out=5))])
        assert ParseState.from_json(state.to_json()) == state

    def test_state_from_an_older_schema_ignores_unknown_keys(self) -> None:
        assert ParseState.from_json('{"prompt_count": 3, "removed_field": 1}').prompt_count == 3


class TestUsage:
    def test_usage_is_counted_once_per_reply_id(self) -> None:
        u = usage(fresh=10, written=100, read=1000, out=50)
        state, _ = parse([assistant("m1", "a", usage=u), assistant("m1", "b", usage=u)])
        tokens = state.usage[bucket_key("claude-opus-5-5", False, False)]
        assert tokens[INPUT] == 10
        assert tokens[CACHE_READ] == 1000
        assert tokens[OUTPUT] == 50

    def test_cache_writes_split_by_ttl(self) -> None:
        u = usage(written=300, cache_creation={"ephemeral_5m_input_tokens": 100, "ephemeral_1h_input_tokens": 200})
        state, _ = parse([assistant("m1", usage=u)])
        tokens = state.usage[bucket_key("claude-opus-5-5", False, False)]
        assert (tokens[CACHE_WRITE_5M], tokens[CACHE_WRITE_1H]) == (100, 200)

    def test_sidechain_usage_counts_because_subagent_files_are_all_sidechain(self) -> None:
        state, _ = parse([assistant("m1", usage=usage(out=7), isSidechain=True)])
        assert state.usage[bucket_key("claude-opus-5-5", False, False)][OUTPUT] == 7

    def test_long_prompts_and_fast_mode_get_their_own_buckets(self) -> None:
        state, _ = parse(
            [
                assistant("m1", model="claude-haiku-5-5", usage=usage(read=150_000, out=1)),
                assistant("m2", model="claude-opus-5-5", usage=usage(out=1, speed="fast")),
            ]
        )
        assert bucket_key("claude-haiku-5-5", False, True) in state.usage
        assert bucket_key("claude-opus-5-5", True, False) in state.usage

    def test_synthetic_messages_are_ignored(self) -> None:
        state, _ = parse([assistant("m1", model="<synthetic>", usage=usage(out=5))])
        assert state.usage == {}
