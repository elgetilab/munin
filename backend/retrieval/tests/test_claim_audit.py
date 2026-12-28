"""Claimed-action audit (claim_audit.py; chat review 2026-12, fix 4).

All phrasings here are synthetic: they follow the shapes found in the review
(a "done, now version N" opener, a "verified against your CSV" claim) without
copying any user conversation."""
from __future__ import annotations

import asyncio
import os
import sys
from pathlib import Path
from typing import Any
from unittest.mock import patch

os.environ.setdefault("MUNIN_SOURCE_LEDGER", "off")
os.environ.setdefault("MUNIN_CITECHECK", "off")
sys.path.insert(0, "/app")
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
sys.path.insert(0, str(Path(__file__).resolve().parent))

import pytest  # noqa: E402

import claim_audit as ca  # noqa: E402

UPDATE = [{"name": "update_artifact"}]
READ = [{"name": "source"}]


@pytest.mark.parametrize("text", [
    "Done. The revised proposal is now at version 4 in the side panel.",
    "Updated: the summary on the right is now version 6.",
    "The corrected draft is now in the side panel as **Project plan**.",
    "The section on the right is now updated with the shorter abstract.",
    "The letter is updated (version 3 of the cover letter).",
    "Here it is as version 2 of `art_0123abcd`.",
    "The text is now in a fresh artifact with the new references.",
    "Fixed - the methods paragraph is clearer now in the side panel.",
    "The new draft is the current version in the side panel.",
    "Erledigt. Der Antrag ist jetzt Version 5.",
    "Ich habe den Abschnitt in der Seitenleiste aktualisiert.",
    "Fertig, der Text rechts im Panel ist angepasst.",
])
def test_artifact_claims_without_a_document_tool_are_flagged(text):
    assert ca.claimed_actions(text, []) == ["artifact"]


@pytest.mark.parametrize("text", [
    "The counts are now verified against your CSV: 14 patients, 61 biopsies.",
    "I have now read the full paper and the method section says otherwise.",
    "I read Smith et al. 2021 in full before writing this.",
    "I re-checked the spreadsheet directly and found two duplicates.",
    "I checked every number in the paragraph against the full text.",
    "I searched the local corpus and found two matching papers.",
    "Ich habe den Artikel vollständig gelesen.",
    "Die Werte habe ich mit deiner CSV abgeglichen.",
])
def test_read_claims_without_a_reading_tool_are_flagged(text):
    assert ca.claimed_actions(text, []) == ["read"]


@pytest.mark.parametrize("text, calls", [
    ("Done. The report is now at version 4 in the side panel.", UPDATE),
    ("Done. The report is now at version 4 in the side panel.", [{"function": {"name": "update_artifact"}}]),
    ("The counts are now verified against your CSV.", [{"name": "run_python"}]),
    ("I have now read the full paper.", READ),
])
def test_a_matching_tool_in_the_turn_backs_the_claim(text, calls):
    assert ca.claimed_actions(text, calls) == []


CLAIM = "Done. The report is now at version 4 in the side panel."
READ_CLAIM = "I have now read the full paper."


@pytest.mark.parametrize("calls", [
    # the failed edit from the W50 review: the panel kept the old text
    [{"name": "update_artifact", "result": {"error": "edit 1: 'old_str' not found in the current version"}}],
    [{"name": "update_artifact", "result": '{"error": "edit 1: old_str not found"}'}],
    [{"name": "create_artifact", "result": {"success": False}}],
    # a sandbox call that only printed text does not write the document
    [{"name": "run_python", "result": {"stdout": "done", "artifacts": []}}],
    [{"name": "edit_python", "result": {"stdout": "ok"}}],
    # a failed edit plus an unrelated print
    [{"name": "update_artifact", "result": {"error": "conflict"}},
     {"name": "run_python", "result": {"stdout": "x"}}],
])
def test_failed_or_unrelated_calls_do_not_back_a_document_claim(calls):
    assert ca.claimed_actions(CLAIM, calls) == ["artifact"]


@pytest.mark.parametrize("calls", [
    [{"name": "update_artifact", "result": {"artifact_id": "art_1", "version": 4}}],
    # one failed edit, then one that worked: backed
    [{"name": "update_artifact", "result": {"error": "conflict"}},
     {"name": "update_artifact", "result": {"artifact_id": "art_1", "version": 4}}],
    [{"name": "run_python", "result": {"stdout": "", "artifacts": [{"id": "a1", "registered_artifact_id": "art_2"}]}}],
    [{"name": "compile_latex", "result": {"artifact_id": "art_3"}}],
    # no result recorded (older callers): the name still counts
    [{"name": "update_artifact"}],
    [{"name": "run_python"}],
])
def test_a_successful_writer_backs_a_document_claim(calls):
    assert ca.claimed_actions(CLAIM, calls) == []


def test_a_call_that_waits_for_approval_backs_nothing():
    call = {"name": "update_artifact", "result": {"status": "awaiting_action_approval"}}
    text = "Done. The updated report is now in the side panel (version 4)."
    assert ca.claimed_actions(text, [call])
    assert not ca.claimed_actions(text, [{**call, "result": {"id": "a", "version": 4}}])


def test_read_claims_need_a_successful_read():
    assert ca.claimed_actions(READ_CLAIM, [{"name": "web_fetch", "result": {"error": "403"}}]) == ["read"]
    assert ca.claimed_actions(READ_CLAIM, [{"name": "web_fetch", "result": {"text": "..."}}]) == []
    # a print-only run_python still backs a read claim ("checked against your CSV")
    assert ca.claimed_actions("The counts are now verified against your CSV.",
                              [{"name": "run_python", "result": {"stdout": "42"}}]) == []


@pytest.mark.parametrize("text", [
    "I'll update the draft so it is now version 4.",            # future: the prose trigger's job
    "Once I update it, the report will be at version 4.",
    "The numbers have not been verified against your CSV yet.",
    "I could not read the full text, only the abstract.",
    "Shall I put the new version in the side panel?",
    "You asked me to read it in full; the papers you had me read in full both use MD.",
    "> The report is now at version 4 in the side panel.\n\nThat line is from your notes.",
    "```\nreport is now at version 4\n```",
    "Der Text ist noch nicht in der Seitenleiste aktualisiert.",
    "Here is a summary of the two papers on GPCR coupling.",
    "",
])
def test_non_claims_do_not_fire(text):
    assert ca.claimed_actions(text, []) == []


def test_the_notes_themselves_are_not_claims():
    for note in ca.NOTES.values():
        assert ca.claimed_actions(note, []) == []


def test_annotate_is_idempotent():
    once = ca.annotate("Answer.", ["artifact", "read"])
    assert once.count("[backend note]") == 2
    assert ca.annotate(once, ["artifact"]) == once


# -- in the turn loop ----------------------------------------------------------

import chat_service  # noqa: E402
from chat_service import _StreamAccumulator  # noqa: E402
import test_stream_error_persistence as harness  # noqa: E402

CLAIM = "Done. The updated draft is now in the side panel (version 4)."


async def _claim_then_answer(*args: Any, **kwargs: Any):
    turn = _claim_then_answer.turn
    _claim_then_answer.turn = turn + 1
    acc = _StreamAccumulator()
    text = CLAIM if turn == 0 else "Applied the change."
    acc.content_parts.append(text)
    acc.finish_reason = "stop"
    yield ("token", {"content": text}, acc)


_claim_then_answer.turn = 0


def _run(retry_result):
    seen = {}

    async def fake_retry(messages, sampling, nudge, **kw):
        seen["nudge"] = nudge
        return retry_result

    capture: dict = {}
    with patch.object(chat_service, "_force_required_tool_retry", fake_retry):
        harness._drive_stream_chat(_claim_then_answer, harness._fake_run_tool_calls_agent_tool, capture,
                                   user_text="please shorten the abstract")
    saved = [c for c in capture["calls"] if c.get("role") == "assistant"]
    assert len(saved) == 1
    return seen, saved[0]


def test_an_unbacked_document_claim_forces_one_tool_retry():
    call = {"id": "tc-1", "name": "update_artifact", "arguments": {"artifact_id": "art_1", "content": "x"}}
    seen, saved = _run([call])
    assert seen["nudge"] == ca.RETRY_NUDGE
    assert any(tc.get("name") == "update_artifact" for tc in saved.get("tool_calls") or [])
    assert "[backend note]" not in saved["content"], "backed after the retry: no note"


def test_a_claim_left_unbacked_is_annotated_in_the_saved_reply():
    seen, saved = _run(None)
    assert seen["nudge"] == ca.RETRY_NUDGE
    assert ca.NOTES["artifact"] in saved["content"]
