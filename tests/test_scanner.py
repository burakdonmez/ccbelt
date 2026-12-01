from __future__ import annotations

import json
import os
from collections.abc import Callable
from pathlib import Path

from conftest import FakeRoot, assistant, jsonl, usage, user

from ccbelt.indexer.scanner import Scanner
from ccbelt.indexer.store import Store, search_tokens
from ccbelt.pricing import OUTPUT, bucket_key

SID = "11111111-2222-3333-4444-555555555555"


def scanner_for(root: FakeRoot, tmp_path: Path) -> Scanner:
    return Scanner(Store(tmp_path / "index.sqlite3"), (root.path,))


class TestScanning:
    def test_lists_sessions_with_derived_fields(self, make_root: Callable[..., FakeRoot], tmp_path: Path) -> None:
        root = make_root()
        root.session([user("plan the release", minute=1), assistant("m1", minute=2)], SID)
        scanner = scanner_for(root, tmp_path)
        assert scanner.scan()
        [info] = scanner.sessions()
        assert info.session_id == SID
        assert info.name == "plan the release"
        assert info.cwd == "/work/app"
        assert info.project == "app"
        assert info.message_count == 2

    def test_main_branch_is_shown_and_head_means_no_branch(
        self, make_root: Callable[..., FakeRoot], tmp_path: Path
    ) -> None:
        root = make_root()
        root.session([user("a", branch="HEAD")], SID)
        scanner = scanner_for(root, tmp_path)
        scanner.scan()
        assert scanner.sessions()[0].git_branch is None

    def test_unchanged_files_are_not_reparsed(self, make_root: Callable[..., FakeRoot], tmp_path: Path) -> None:
        root = make_root()
        root.session([user("a")], SID)
        scanner = scanner_for(root, tmp_path)
        assert scanner.scan()
        assert not scanner.scan()

    def test_appended_lines_are_parsed_incrementally(self, make_root: Callable[..., FakeRoot], tmp_path: Path) -> None:
        root = make_root()
        file = root.session([user("first")], SID)
        scanner = scanner_for(root, tmp_path)
        scanner.scan()
        with file.open("a") as fh:
            fh.write(jsonl([user("second", minute=9)]))
        assert scanner.scan()
        info = scanner.get(SID)
        assert info is not None
        assert info.prompt_count == 2
        assert [p.text for p in scanner.prompts(info)] == ["first", "second"]

    def test_a_rewritten_file_is_parsed_from_scratch(self, make_root: Callable[..., FakeRoot], tmp_path: Path) -> None:
        root = make_root()
        file = root.session([user("old one"), user("old two")], SID)
        scanner = scanner_for(root, tmp_path)
        scanner.scan()
        # Same size or larger but different content: the anchor check must catch it.
        file.write_text(jsonl([user("new prompt that is longer than before"), user("x")]))
        scanner.scan()
        info = scanner.get(SID)
        assert info is not None
        assert info.first_prompt == "new prompt that is longer than before"
        assert [p.text for p in scanner.prompts(info)] == ["new prompt that is longer than before", "x"]

    def test_a_shrunk_file_is_parsed_from_scratch(self, make_root: Callable[..., FakeRoot], tmp_path: Path) -> None:
        root = make_root()
        file = root.session([user("one"), user("two"), user("three")], SID)
        scanner = scanner_for(root, tmp_path)
        scanner.scan()
        file.write_text(jsonl([user("only")]))
        scanner.scan()
        info = scanner.get(SID)
        assert info is not None
        assert info.prompt_count == 1

    def test_deleted_files_leave_the_index(self, make_root: Callable[..., FakeRoot], tmp_path: Path) -> None:
        root = make_root()
        file = root.session([user("a")], SID)
        scanner = scanner_for(root, tmp_path)
        scanner.scan()
        os.remove(file)
        assert scanner.scan()
        assert scanner.sessions() == []
        assert scanner.search("a") == set()

    def test_cache_survives_a_restart(self, make_root: Callable[..., FakeRoot], tmp_path: Path) -> None:
        root = make_root()
        root.session([user("persisted")], SID)
        scanner_for(root, tmp_path).scan()
        again = scanner_for(root, tmp_path)
        assert not again.scan()
        assert again.sessions()[0].name == "persisted"

    def test_rename_sidecar_overrides_the_title(self, make_root: Callable[..., FakeRoot], tmp_path: Path) -> None:
        root = make_root()
        file = root.session([user("q")], SID)
        sidecar = file.with_suffix("") / "custom-title.json"
        sidecar.parent.mkdir()
        sidecar.write_text(json.dumps({"customTitle": "renamed in claude"}))
        scanner = scanner_for(root, tmp_path)
        scanner.scan()
        assert scanner.sessions()[0].name == "renamed in claude"

    def test_files_that_are_not_session_transcripts_are_skipped(
        self, make_root: Callable[..., FakeRoot], tmp_path: Path
    ) -> None:
        root = make_root()
        root.session([user("real")], SID)
        (root.path / "projects" / "-work-app" / "notes.jsonl").write_text(jsonl([user("not a session")]))
        scanner = scanner_for(root, tmp_path)
        scanner.scan()
        assert [s.session_id for s in scanner.sessions()] == [SID]


class TestSubagents:
    def test_subagent_usage_rolls_up_into_its_session(self, make_root: Callable[..., FakeRoot], tmp_path: Path) -> None:
        root = make_root()
        file = root.session([user("q"), assistant("m1", usage=usage(out=10))], SID)
        root.subagent(file, [user("task", isSidechain=True), assistant("s1", usage=usage(out=5), isSidechain=True)])
        scanner = scanner_for(root, tmp_path)
        scanner.scan()
        [info] = scanner.sessions()
        key = bucket_key("claude-opus-5-5", False, False)
        assert info.usage[key][OUTPUT] == 10
        assert info.subagent_usage[key][OUTPUT] == 5
        # The subagent is not a session of its own, and its prompt is not searchable.
        assert info.prompt_count == 1
        assert scanner.search("task") == set()


class TestSearch:
    def test_finds_text_anywhere_in_prompts_and_replies(
        self, make_root: Callable[..., FakeRoot], tmp_path: Path
    ) -> None:
        root = make_root()
        root.session(
            [user("first"), user("look at the payment webhook"), assistant("m1", "Fixed the retry logic")], SID
        )
        scanner = scanner_for(root, tmp_path)
        scanner.scan()
        assert scanner.search("webhook") == {SID}
        assert scanner.search("retr") == {SID}
        assert scanner.search("payment retry") == {SID}
        assert scanner.search("payment nothing") == set()

    def test_accents_are_ignored(self, make_root: Callable[..., FakeRoot], tmp_path: Path) -> None:
        root = make_root()
        root.session([user("café menu")], SID)
        scanner = scanner_for(root, tmp_path)
        scanner.scan()
        assert scanner.search("cafe") == {SID}

    def test_query_syntax_cannot_be_injected(self, make_root: Callable[..., FakeRoot], tmp_path: Path) -> None:
        assert search_tokens('"; DROP TABLE x --') == ["DROP", "TABLE", "x"]
        assert search_tokens("  ***  ") == []
        assert search_tokens("NEAR(a b) OR c") == ["NEAR", "a", "b", "OR", "c"]
        root = make_root()
        root.session([user("normal text")], SID)
        scanner = scanner_for(root, tmp_path)
        scanner.scan()
        assert scanner.search('"*) OR (') == set()
