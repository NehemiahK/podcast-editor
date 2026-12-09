"""LLM output validation. The PRD calls this out as a required test area.

Nothing the model says reaches the audio without passing through
``validate_cuts``, so these tests are the boundary between "the AI suggested
something odd" and "the export is wrong".
"""

from __future__ import annotations

import json
from types import SimpleNamespace

import pytest

from podcut.config import LLMConfig
from podcut.edl import REASONS, validate_cuts
from podcut.llm import (
    TOOL_NAME,
    build_user_message,
    chunk_transcript,
    extract_tool_payload,
    propose_cuts,
)

from .conftest import build_transcript, evenly_spaced

MAX = 180.0


def t10():
    return build_transcript(evenly_spaced(10), duration=7.0)


# ---------------------------------------------------------------------------
# the happy path
# ---------------------------------------------------------------------------


def test_a_valid_cut_is_accepted():
    accepted, rejected = validate_cuts(
        [{"start_word_id": 3, "end_word_id": 4, "reason": "filler", "note": "um"}],
        t10(), MAX,
    )
    assert rejected == []
    assert len(accepted) == 1
    assert accepted[0].start_word_id == 3
    assert accepted[0].end_word_id == 4
    assert accepted[0].reason == "filler"
    assert accepted[0].note == "um"
    assert accepted[0].source == "ai"
    assert accepted[0].enabled is True
    assert accepted[0].id  # every cut gets an id so the UI can toggle it


def test_a_single_word_cut_is_accepted():
    accepted, rejected = validate_cuts(
        [{"start_word_id": 5, "end_word_id": 5, "reason": "filler", "note": ""}], t10(), MAX
    )
    assert len(accepted) == 1 and rejected == []


def test_an_empty_proposal_is_fine():
    accepted, rejected = validate_cuts([], t10(), MAX)
    assert accepted == [] and rejected == []


@pytest.mark.parametrize("reason", REASONS)
def test_every_documented_reason_is_accepted(reason):
    accepted, rejected = validate_cuts(
        [{"start_word_id": 2, "end_word_id": 2, "reason": reason, "note": "x"}], t10(), MAX
    )
    assert len(accepted) == 1, rejected


# ---------------------------------------------------------------------------
# bad word ids
# ---------------------------------------------------------------------------


def test_an_id_the_transcript_does_not_have_is_rejected():
    """The classic failure: the model invents or extrapolates an id."""
    accepted, rejected = validate_cuts(
        [{"start_word_id": 1, "end_word_id": 9999, "reason": "filler", "note": ""}], t10(), MAX
    )
    assert accepted == []
    assert [r.code for r in rejected] == ["unknown_word_id"]


def test_a_start_id_the_transcript_does_not_have_is_rejected():
    accepted, rejected = validate_cuts(
        [{"start_word_id": 0, "end_word_id": 3, "reason": "filler", "note": ""}], t10(), MAX
    )
    assert accepted == []
    assert rejected[0].code == "unknown_word_id"


def test_a_reversed_range_is_rejected():
    accepted, rejected = validate_cuts(
        [{"start_word_id": 7, "end_word_id": 3, "reason": "filler", "note": ""}], t10(), MAX
    )
    assert accepted == []
    assert rejected[0].code == "reversed"


def test_a_missing_id_field_is_rejected():
    accepted, rejected = validate_cuts(
        [{"end_word_id": 3, "reason": "filler", "note": ""}], t10(), MAX
    )
    assert accepted == []
    assert rejected[0].code == "bad_ids"


@pytest.mark.parametrize("value", ["three", None, 3.5, [3], {"id": 3}, True])
def test_a_non_integer_id_is_rejected(value):
    accepted, rejected = validate_cuts(
        [{"start_word_id": value, "end_word_id": 4, "reason": "filler", "note": ""}],
        t10(), MAX,
    )
    assert accepted == []
    assert rejected[0].code == "bad_ids"


def test_an_id_sent_as_a_numeric_string_is_accepted():
    """Models sometimes quote integers; that is not worth discarding a cut over."""
    accepted, rejected = validate_cuts(
        [{"start_word_id": "3", "end_word_id": "4", "reason": "filler", "note": ""}],
        t10(), MAX,
    )
    assert len(accepted) == 1 and rejected == []


def test_a_float_id_that_is_a_whole_number_is_accepted():
    accepted, rejected = validate_cuts(
        [{"start_word_id": 3.0, "end_word_id": 4.0, "reason": "filler", "note": ""}],
        t10(), MAX,
    )
    assert len(accepted) == 1 and rejected == []


# ---------------------------------------------------------------------------
# bad shapes
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("payload", ["a string", 42, None, ["nested"]])
def test_a_proposal_that_is_not_an_object_is_rejected(payload):
    accepted, rejected = validate_cuts([payload], t10(), MAX)
    assert accepted == []
    assert rejected[0].code == "not_an_object"


def test_an_unknown_reason_is_rejected():
    accepted, rejected = validate_cuts(
        [{"start_word_id": 3, "end_word_id": 4, "reason": "boring", "note": ""}], t10(), MAX
    )
    assert accepted == []
    assert rejected[0].code == "bad_reason"


def test_a_missing_reason_defaults_to_other():
    accepted, rejected = validate_cuts(
        [{"start_word_id": 3, "end_word_id": 4, "note": ""}], t10(), MAX
    )
    assert len(accepted) == 1
    assert accepted[0].reason == "other"


def test_a_non_string_note_is_coerced_rather_than_rejected():
    accepted, rejected = validate_cuts(
        [{"start_word_id": 3, "end_word_id": 4, "reason": "filler", "note": 7}], t10(), MAX
    )
    assert len(accepted) == 1
    assert accepted[0].note == "7"


# ---------------------------------------------------------------------------
# overlap
# ---------------------------------------------------------------------------


def test_a_cut_overlapping_an_accepted_cut_is_rejected():
    accepted, rejected = validate_cuts(
        [
            {"start_word_id": 2, "end_word_id": 5, "reason": "retake", "note": "first"},
            {"start_word_id": 4, "end_word_id": 7, "reason": "retake", "note": "second"},
        ],
        t10(), MAX,
    )
    assert len(accepted) == 1
    assert accepted[0].note == "first"      # first wins, later one is refused
    assert rejected[0].code == "overlaps"


def test_an_identical_duplicate_is_rejected_as_an_overlap():
    cut = {"start_word_id": 3, "end_word_id": 3, "reason": "filler", "note": "um"}
    accepted, rejected = validate_cuts([cut, dict(cut)], t10(), MAX)
    assert len(accepted) == 1
    assert rejected[0].code == "overlaps"


def test_a_cut_fully_inside_another_is_rejected():
    accepted, rejected = validate_cuts(
        [
            {"start_word_id": 2, "end_word_id": 8, "reason": "retake", "note": "outer"},
            {"start_word_id": 4, "end_word_id": 5, "reason": "filler", "note": "inner"},
        ],
        t10(), MAX,
    )
    assert len(accepted) == 1 and rejected[0].code == "overlaps"


def test_touching_but_not_overlapping_cuts_are_both_accepted():
    """Words 2-3 and 4-5 do not overlap; merging them is a later step."""
    accepted, rejected = validate_cuts(
        [
            {"start_word_id": 2, "end_word_id": 3, "reason": "filler", "note": "a"},
            {"start_word_id": 4, "end_word_id": 5, "reason": "filler", "note": "b"},
        ],
        t10(), MAX,
    )
    assert len(accepted) == 2 and rejected == []


# ---------------------------------------------------------------------------
# length ceiling
# ---------------------------------------------------------------------------


def long_transcript():
    """200 words at 1s each: word 1 starts at 1.0, word 200 ends at ~200.4."""
    return build_transcript(evenly_spaced(200, word_s=0.9, gap_s=0.1), duration=210.0)


def test_a_cut_longer_than_the_ceiling_is_rejected():
    accepted, rejected = validate_cuts(
        [{"start_word_id": 1, "end_word_id": 200, "reason": "other", "note": "everything"}],
        long_transcript(), max_cut_seconds=60.0,
    )
    assert accepted == []
    assert rejected[0].code == "too_long"
    assert "60s" in rejected[0].detail


def test_the_ceiling_does_not_apply_to_an_explicit_instruction():
    """'Remove the part about the weather' legitimately removes minutes."""
    accepted, rejected = validate_cuts(
        [{"start_word_id": 1, "end_word_id": 200, "reason": "instruction", "note": "weather"}],
        long_transcript(), max_cut_seconds=60.0,
    )
    assert len(accepted) == 1 and rejected == []


def test_a_cut_exactly_at_the_ceiling_is_accepted():
    transcript = long_transcript()
    span = transcript.span_seconds(1, 50)
    accepted, rejected = validate_cuts(
        [{"start_word_id": 1, "end_word_id": 50, "reason": "retake", "note": ""}],
        transcript, max_cut_seconds=span,
    )
    assert len(accepted) == 1 and rejected == []


# ---------------------------------------------------------------------------
# rejections are reported, and good cuts survive a bad batch
# ---------------------------------------------------------------------------


def test_one_bad_cut_does_not_discard_the_good_ones():
    accepted, rejected = validate_cuts(
        [
            {"start_word_id": 2, "end_word_id": 2, "reason": "filler", "note": "ok"},
            {"start_word_id": 1, "end_word_id": 9999, "reason": "filler", "note": "bad id"},
            {"start_word_id": 8, "end_word_id": 8, "reason": "filler", "note": "also ok"},
        ],
        t10(), MAX,
    )
    assert [c.note for c in accepted] == ["ok", "also ok"]
    assert len(rejected) == 1


def test_every_rejection_carries_a_code_a_reason_and_the_original():
    _, rejected = validate_cuts(
        [{"start_word_id": 1, "end_word_id": 9999, "reason": "filler", "note": "x"}],
        t10(), MAX,
    )
    r = rejected[0].to_dict()
    assert r["code"] and r["detail"]
    assert r["cut"]["end_word_id"] == 9999        # logged, so it can be reviewed
    assert json.dumps(r)                           # and it is serialisable


# ---------------------------------------------------------------------------
# reading the API response
# ---------------------------------------------------------------------------


def tool_use(payload, name=TOOL_NAME):
    return SimpleNamespace(
        content=[SimpleNamespace(type="tool_use", id="toolu_1", name=name, input=payload)],
        stop_reason="tool_use",
        usage=SimpleNamespace(input_tokens=10, output_tokens=5),
    )


def test_a_well_formed_tool_call_is_read():
    cuts, err = extract_tool_payload(tool_use({"cuts": [{"start_word_id": 1, "end_word_id": 1}]}))
    assert err is None
    assert len(cuts) == 1


def test_an_empty_cuts_list_is_read_as_no_cuts():
    cuts, err = extract_tool_payload(tool_use({"cuts": []}))
    assert err is None and cuts == []


def test_tool_input_arriving_as_a_json_string_is_parsed():
    cuts, err = extract_tool_payload(tool_use('{"cuts": [{"start_word_id": 1, "end_word_id": 1}]}'))
    assert err is None and len(cuts) == 1


def test_tool_input_that_is_broken_json_is_an_error():
    cuts, err = extract_tool_payload(tool_use('{"cuts": ['))
    assert cuts == [] and "not valid JSON" in err


def test_a_response_with_no_cuts_key_is_an_error():
    cuts, err = extract_tool_payload(tool_use({"edits": []}))
    assert cuts == [] and "no 'cuts' key" in err


def test_cuts_that_is_not_a_list_is_an_error():
    cuts, err = extract_tool_payload(tool_use({"cuts": "all of it"}))
    assert cuts == [] and "expected a list" in err


def test_prose_instead_of_json_is_an_error():
    """The cuts arrive as JSON in a text block, so prose there is unusable.

    It still has to be *rejected* rather than half-read: the caller retries on
    the message, and a cut invented from prose would edit the wrong audio.
    """
    response = SimpleNamespace(
        content=[SimpleNamespace(type="text", text="I think you should cut the intro.")],
        stop_reason="end_turn",
    )
    cuts, err = extract_tool_payload(response)
    assert cuts == [] and "not valid JSON" in err


def test_json_in_a_text_block_is_read():
    response = SimpleNamespace(
        content=[SimpleNamespace(type="text", text='{"cuts": [{"start_word_id": 1}]}')],
        stop_reason="end_turn",
    )
    cuts, err = extract_tool_payload(response)
    assert err is None and cuts == [{"start_word_id": 1}]


def test_an_empty_response_says_so():
    response = SimpleNamespace(content=[], stop_reason="end_turn")
    cuts, err = extract_tool_payload(response)
    assert cuts == [] and "no cuts in the response" in err


def test_a_truncated_response_says_so():
    response = SimpleNamespace(content=[], stop_reason="max_tokens")
    cuts, err = extract_tool_payload(response)
    assert cuts == [] and "token limit" in err


# ---------------------------------------------------------------------------
# chunking and retries, against a fake client
# ---------------------------------------------------------------------------


class FakeClient:
    """Records requests and replays canned responses."""

    def __init__(self, responses):
        self._responses = list(responses)
        self.requests = []
        self.messages = self

    def create(self, **kwargs):
        self.requests.append(kwargs)
        return self._responses.pop(0) if self._responses else tool_use({"cuts": []})


def test_a_short_transcript_is_one_chunk():
    cfg = LLMConfig(chunk_words=3000)
    assert len(chunk_transcript(t10(), cfg)) == 1


def test_a_long_transcript_is_chunked_with_overlap():
    transcript = build_transcript(evenly_spaced(500), duration=600.0)
    cfg = LLMConfig(chunk_words=200, overlap_words=20)
    chunks = chunk_transcript(transcript, cfg)
    assert len(chunks) > 1
    # Consecutive chunks share words, so a cut spanning a boundary is visible.
    assert chunks[1].first_word_id < chunks[0].last_word_id
    assert chunks[1].overlap_word_ids
    # Every word is covered.
    assert chunks[0].first_word_id == 1
    assert chunks[-1].last_word_id == 500


def test_every_chunk_only_shows_its_own_word_ids():
    transcript = build_transcript(evenly_spaced(100), duration=200.0)
    chunks = chunk_transcript(transcript, LLMConfig(chunk_words=40, overlap_words=5))
    for chunk in chunks:
        shown = {int(tok[1:-1]) for tok in chunk.text.split() if tok.startswith("[")}
        assert min(shown) == chunk.first_word_id
        assert max(shown) == chunk.last_word_id


def test_the_prompt_contains_the_rules_the_instructions_and_the_numbered_words():
    transcript = build_transcript([("hello", 1.0, 1.4), ("world", 1.5, 1.9)], duration=3.0)
    chunk = chunk_transcript(transcript, LLMConfig())[0]
    message = build_user_message(chunk, 1, "RULE ONE", "drop the weather bit")
    assert "RULE ONE" in message
    assert "drop the weather bit" in message
    assert "[1] hello" in message and "[2] world" in message


def test_duplicate_cuts_from_overlapping_chunks_are_merged_not_doubled():
    transcript = build_transcript(evenly_spaced(60), duration=120.0)
    cfg = LLMConfig(chunk_words=40, overlap_words=10)
    # Both chunks propose the same cut, which sits in their shared overlap.
    duplicate = {"cuts": [{"start_word_id": 32, "end_word_id": 32, "reason": "filler", "note": "um"}]}
    client = FakeClient([tool_use(duplicate), tool_use(duplicate)])

    result = propose_cuts(transcript, "", cfg, client=client, mode="tidy")
    assert len(client.requests) == 2
    assert len(result.cuts) == 1


def test_a_schema_error_is_retried_and_then_succeeds():
    cfg = LLMConfig(max_retries=2)
    good = {"cuts": [{"start_word_id": 3, "end_word_id": 3, "reason": "filler", "note": "um"}]}
    client = FakeClient([tool_use({"nope": True}), tool_use(good)])

    result = propose_cuts(t10(), "", cfg, client=client, mode="tidy")
    assert result.retries == 1
    assert len(result.cuts) == 1
    assert result.rejections == []
    # The retry told the model what was wrong, and answered the tool_use block.
    follow_up = client.requests[1]["messages"][-1]["content"]
    assert any(b.get("type") == "tool_result" for b in follow_up)
    assert any("no 'cuts' key" in str(b.get("content", "")) for b in follow_up)


def test_retries_are_capped_and_the_failure_is_recorded():
    cfg = LLMConfig(max_retries=2)
    client = FakeClient([tool_use({"nope": True})] * 5)

    result = propose_cuts(t10(), "", cfg, client=client, mode="tidy")
    assert len(client.requests) == 3            # the first try plus two retries
    assert result.cuts == []
    assert [r.code for r in result.rejections] == ["llm_schema"]


def test_token_usage_is_reported():
    client = FakeClient([tool_use({"cuts": []})])
    result = propose_cuts(t10(), "", LLMConfig(), client=client, mode="tidy")
    assert result.input_tokens == 10 and result.output_tokens == 5


def test_the_shape_is_pinned_with_structured_outputs():
    client = FakeClient([tool_use({"cuts": []})])
    propose_cuts(t10(), "", LLMConfig(), client=client, mode="tidy")
    request = client.requests[0]
    fmt = request["output_config"]["format"]
    assert fmt["type"] == "json_schema"
    assert fmt["schema"]["required"] == ["cuts"]
    assert "start_word_id" in (
        fmt["schema"]["properties"]["cuts"]["items"]["properties"]
    )


def test_the_regions_pass_is_the_default_and_asks_for_passages():
    """The default pass is the one whose cuts land in a pause."""
    from podcut.llm import REGIONS_PROMPT

    client = FakeClient([tool_use({"regions": []}, name="report_regions")])
    propose_cuts(t10(), "", LLMConfig(), client=client)
    request = client.requests[0]
    fmt = request["output_config"]["format"]
    assert fmt["schema"]["required"] == ["regions"]
    assert request["system"] is REGIONS_PROMPT


def test_forced_tool_choice_is_never_sent():
    """The current models answer a forced `tool_choice` with a 400.

    Sonnet 5.5 and the rest reject both "any" and "tool", which is why the
    shape is pinned with structured outputs instead. Asking for the tool again
    would break every AI pass, so it is worth a test of its own.
    """
    client = FakeClient([tool_use({"cuts": []})])
    propose_cuts(t10(), "", LLMConfig(), client=client, mode="tidy")
    request = client.requests[0]
    assert "tool_choice" not in request
    assert "tools" not in request


def test_every_object_in_the_schema_forbids_extra_keys():
    """Structured outputs rejects a schema whose objects allow extra keys."""
    from podcut.llm import CUTS_SCHEMA

    def check(node):
        if node.get("type") == "object":
            assert node.get("additionalProperties") is False, node
            for child in (node.get("properties") or {}).values():
                check(child)
        if node.get("type") == "array" and isinstance(node.get("items"), dict):
            check(node["items"])

    check(CUTS_SCHEMA)


# ---------------------------------------------------------------- speakers
#
# An instruction like "cut the guest's tangent" only works if the prompt says
# who is who. The labels are already on the transcript lines; this is the key
# to them.


def labelled_transcript():
    from podcut.diarize import Turn, label

    # A full stop where the voice changes, as speech has. Without one the
    # whole unpunctuated stretch settles onto a single voice -- correctly, on
    # this evidence -- and there is no legend left to check.
    tx = build_transcript(
        [
            (f"w{i}" + ("." if i in (7, 11) else ""), float(i), float(i) + 0.9)
            for i in range(12)
        ],
        duration=20.0, words_per_segment=6,
    )
    return label(tx, [Turn(0.0, 8.0, 0), Turn(8.0, 12.0, 1)])


def test_the_prompt_says_who_is_speaking_and_how_much():
    from podcut.llm import speaker_legend

    legend = speaker_legend(labelled_transcript())
    assert "Speaker 1: 67% of the talking" in legend
    assert "Speaker 2: 33% of the talking" in legend
    assert "handover can be a sentence out" in legend


def test_one_voice_needs_no_legend():
    from podcut.llm import speaker_legend

    tx = build_transcript([("a", 0.0, 1.0)], duration=2.0)
    assert speaker_legend(tx) == ""


def test_the_names_he_gave_reach_the_model():
    """He types "cut where Dave rambles"; the model must see Dave."""
    client = FakeClient([])
    propose_cuts(
        labelled_transcript(), "cut where Dave rambles", LLMConfig(),
        client=client, speaker_names={"1": "Dave"},
    )
    sent = client.requests[0]["messages"][0]["content"]
    assert "Dave: 67% of the talking" in sent
    assert "Dave: [1] w0" in sent, "the lines must carry the name too"
    assert "Speaker 1" not in sent


# ----------------------------------------------------------- what it costs
#
# The window shows this number before he presses the button, so it decides
# whether he trusts the thing. It read 12 cents for a pass that billed 61 --
# CHARS_PER_TOKEN was set for ordinary English, and the output was modelled as
# a per-chunk constant when it actually grows with the number of cuts. These
# pin it to the two runs it was calibrated on.
#
#   70-minute episode  11,001 words, 4 chunks, 186 cuts -> 110,115 in / 38,525 out
#   50-second clip        152 words, 1 chunk,  13 cuts  ->   2,170 in /  1,406 out


def speech_of(n_words: int):
    """n_words of plausible speech, half a second each."""
    return build_transcript(
        [(f"word{i}", i * 0.5, i * 0.5 + 0.4) for i in range(n_words)],
        duration=n_words * 0.5 + 1,
    )


def test_the_estimate_is_close_to_what_a_real_episode_billed():
    from podcut.llm import estimate_usage

    got_in, got_out = estimate_usage(speech_of(11001), LLMConfig(), "cut the filler")
    # Real words are shorter than "word10000", so the input estimate here is
    # not the measured 110k; what must hold is the shape of the output model.
    assert got_out == pytest.approx(11001 * 4.0, rel=0.01)
    assert got_out > 38525, "must err high against the measured 38,525"


def test_output_grows_with_the_episode_rather_than_the_chunk_count():
    """The bug: a per-chunk constant. Ten times the words, ten times the answer."""
    from podcut.llm import estimate_usage

    _, small = estimate_usage(speech_of(1000), LLMConfig(), "")
    _, big = estimate_usage(speech_of(10000), LLMConfig(), "")
    assert big > small * 5


def test_a_short_clip_is_not_under_read():
    """Short clips are all scaffolding; the floor covers them."""
    from podcut.llm import estimate_usage

    _, out = estimate_usage(speech_of(152), LLMConfig(), "")
    assert out >= 1406, "the 50-second clip really billed 1,406 output tokens"


def test_the_system_prompt_is_counted():
    """It is billed with every chunk, and was being left out of the estimate."""
    from podcut.llm import SYSTEM_PROMPT, CHARS_PER_TOKEN, estimate_usage

    one, _ = estimate_usage(speech_of(50), LLMConfig(), "")
    assert one > len(SYSTEM_PROMPT) / CHARS_PER_TOKEN
