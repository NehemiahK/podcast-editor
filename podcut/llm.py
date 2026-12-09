"""The AI pass: propose cuts as word-id ranges, and never trust the answer.

Contract (PRD section 8):
  in   numbered words grouped into lines + standing rules + episode instructions
  out  {"cuts": [{start_word_id, end_word_id, reason, note}]}

The model's output goes through podcut.edl.validate_cuts before it can affect
a single sample of audio. Anything invalid is rejected and logged, and the run
continues with the cuts that survived -- a bad answer degrades the suggestion
quality, it cannot corrupt the edit.
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from typing import Callable

from .config import LLMConfig
from .edl import Cut, Rejection, merge_overlapping, validate_cuts
from .transcript import Transcript

ProgressFn = Callable[[float, str], None]

TOOL_NAME = "propose_cuts"

CUTS_TOOL = {
    "name": TOOL_NAME,
    "description": (
        "Report the spans of the transcript that should be cut from the episode. "
        "Each span is an inclusive range of word ids taken from the transcript you "
        "were shown. Report an empty list if nothing should be cut."
    ),
    "input_schema": {
        "type": "object",
        "properties": {
            "cuts": {
                "type": "array",
                "items": {
                    "type": "object",
                    "properties": {
                        "start_word_id": {
                            "type": "integer",
                            "description": "First word to remove, inclusive.",
                        },
                        "end_word_id": {
                            "type": "integer",
                            "description": "Last word to remove, inclusive. Equal to start_word_id for a single word.",
                        },
                        "reason": {
                            "type": "string",
                            "enum": ["filler", "retake", "instruction", "other"],
                            "description": "'instruction' only when the user's episode instructions asked for this specific removal.",
                        },
                        "note": {
                            "type": "string",
                            "description": "One short phrase shown to the user explaining the cut, e.g. \"filler 'um'\" or \"repeated sentence, kept the second take\".",
                        },
                    },
                    "required": ["start_word_id", "end_word_id", "reason", "note"],
                },
            }
        },
        "required": ["cuts"],
    },
}


def _strict(schema: dict) -> dict:
    """Copy a JSON schema with `additionalProperties: false` on every object.

    Structured outputs requires it; tool input schemas did not. Deriving it
    rather than writing it out twice keeps CUTS_TOOL the only description of
    the shape.
    """
    out = dict(schema)
    if out.get("type") == "object":
        out["additionalProperties"] = False
        out["properties"] = {
            key: _strict(value) for key, value in (out.get("properties") or {}).items()
        }
    if out.get("type") == "array" and isinstance(out.get("items"), dict):
        out["items"] = _strict(out["items"])
    return out


# The cuts come back as JSON in a text block, not as a tool call: forced tool
# use (`tool_choice` of "tool" or "any") is rejected with a 400 on Sonnet 5.5
# and the other current models, and plain "auto" would be no guarantee that the
# model called the tool at all. Structured outputs is the documented way to
# pin the response to a fixed shape.
CUTS_SCHEMA = _strict(CUTS_TOOL["input_schema"])


REGIONS_TOOL = {
    "name": "report_regions",
    "description": (
        "Report whole passages of the episode that are worth cutting. Each is an "
        "inclusive range of word ids taken from the transcript you were shown. "
        "Report an empty list if the episode should keep everything."
    ),
    "input_schema": {
        "type": "object",
        "properties": {
            "regions": {
                "type": "array",
                "items": {
                    "type": "object",
                    "properties": {
                        "start_word_id": {
                            "type": "integer",
                            "description": "First word of the passage, inclusive.",
                        },
                        "end_word_id": {
                            "type": "integer",
                            "description": "Last word of the passage, inclusive.",
                        },
                        "reason": {
                            "type": "string",
                            "enum": [
                                "tangent", "digression", "repetition",
                                "dead_end", "instruction",
                            ],
                            "description": (
                                "'repetition' when the passage says again what the "
                                "episode already said. 'dead_end' when a thought is "
                                "started and abandoned. 'instruction' only when the "
                                "user's episode instructions asked for this removal."
                            ),
                        },
                        "note": {
                            "type": "string",
                            "description": (
                                "A short phrase naming what this passage is about, shown "
                                "to the user so he can decide without listening, e.g. "
                                "\"a tangent about ticket prices\" or \"retells the "
                                "Poland story from earlier\"."
                            ),
                        },
                    },
                    "required": ["start_word_id", "end_word_id", "reason", "note"],
                },
            }
        },
        "required": ["regions"],
    },
}

REGIONS_PROMPT = """\
You are the editing assistant for an audio-only podcast. You decide WHAT to
cut. You never decide how to cut it: deterministic code widens your ranges to
whole sentences, converts them into audio edits, and crossfades the joins.

You are NOT looking for filler words, "um"s, or stutters. Something else
removes those. You are looking for PASSAGES THE EPISODE IS BETTER WITHOUT:

* a tangent that goes nowhere and does not come back
* a digression off the subject of the episode
* a passage that says again what has already been said
* a thought that is started, abandoned, and restarted

You will be shown part of a transcript as numbered words grouped into lines:

    [1023] so [1024] um [1025] what [1026] I [1027] wanted

Rules you must follow:

* Only ever use word ids that appear in the transcript you were shown. Never
  invent, guess, or extrapolate an id.
* A passage is worth proposing only if it is at least a few sentences long.
  Never propose a single word or a part of a sentence -- that is the other
  pass's job, and a range that small will be rejected.
* Ranges are inclusive and must not overlap each other.
* Begin and end on a sentence boundary. Code will widen your range to whole
  sentences anyway, so a range that starts mid-sentence will take the rest of
  that sentence with it.
* Propose FEW. A handful of real passages across the whole episode is a good
  answer; twenty is almost certainly wrong. Nothing at all is a valid answer
  and often the right one.
* Never cut a story, a joke, or an argument because it is long. Length is not
  a reason. Only cut what the episode is genuinely better without.
* You are removing audio of a real person speaking. The user reviews every
  passage you propose, and he is cutting his own work -- a wrong proposal he
  has to notice and reject costs him more trust than a missed one. When
  unsure, leave it in.
"""

REGIONS_SCHEMA = _strict(REGIONS_TOOL["input_schema"])



SYSTEM_PROMPT = """\
You are the editing assistant for an audio-only podcast. You decide WHAT to cut.
You never decide how to cut it: deterministic code converts your word ranges
into audio edits, pads them, and crossfades the joins.

You will be shown part of a transcript as numbered words grouped into lines:

    [1023] so [1024] um [1025] what [1026] I [1027] wanted

Rules you must follow:

* Only ever use word ids that appear in the transcript you were shown. Never
  invent, guess, or extrapolate an id.
* Ranges are inclusive and must not overlap each other.
* A cut must be a contiguous run of words. To remove two separate things,
  report two cuts.
* Read the words either side of every cut and say them aloud in your head. If
  the join does not sound like a sentence a person would say, do not make the
  cut.
* You are removing audio of a real person speaking. A wrong cut changes what
  he is recorded as having said. When unsure, leave it in.

The user reviews every cut you propose before anything is exported, so a
missed cut costs him a few seconds and a wrong cut costs him his trust in the
tool. Bias towards caution.
"""


#: The two passes. "tidy" removes filler words and stutters, which is accurate
#: but splices mid-phrase: 177 of 186 cuts on the real episode had no pause on
#: either side, and that is what made the export sound choppy. "regions"
#: removes whole passages, widened to whole sentences, so the splice lands in
#: the 220ms pause a sentence boundary actually has.
PASSES = {
    "tidy": (SYSTEM_PROMPT, CUTS_SCHEMA, "cuts"),
    "regions": (REGIONS_PROMPT, REGIONS_SCHEMA, "regions"),
}


@dataclass
class Chunk:
    index: int
    first_word_id: int
    last_word_id: int
    text: str
    # Ids inside the overlap with the previous chunk: cuts here are likely
    # duplicates and get merged downstream.
    overlap_word_ids: frozenset[int] = field(default_factory=frozenset)


@dataclass
class LLMResult:
    cuts: list[Cut]
    rejections: list[Rejection]
    chunks: int
    input_tokens: int = 0
    output_tokens: int = 0
    retries: int = 0


def chunk_transcript(transcript: Transcript, cfg: LLMConfig) -> list[Chunk]:
    """Split into overlapping windows, on segment boundaries where possible."""
    words = transcript.words
    if not words:
        return []

    # Never 0, or the walk below would not advance. Otherwise honour the config
    # exactly: a small chunk size is a legitimate thing to test with.
    size = max(1, cfg.chunk_words)
    overlap = max(0, min(cfg.overlap_words, size // 2))

    chunks: list[Chunk] = []
    start = 0
    index = 0
    while start < len(words):
        end = min(start + size, len(words)) - 1
        first_id = words[start].id
        last_id = words[end].id
        overlap_ids = frozenset(w.id for w in words[start : start + overlap]) if index else frozenset()
        chunks.append(
            Chunk(
                index=index,
                first_word_id=first_id,
                last_word_id=last_id,
                text=transcript.format_lines(first_id, last_id),
                overlap_word_ids=overlap_ids,
            )
        )
        if end >= len(words) - 1:
            break
        start = end + 1 - overlap
        index += 1
    return chunks


def speaker_legend(transcript: Transcript) -> str:
    """Who is who, so that an instruction may name one of them.

    Without this, "cut the guest's tangent" has nothing to attach to: the
    model would see labels on the lines and no idea which is the host. Talk
    time is the clue it needs -- on an interview the host is rarely the one
    talking most, but he is usually the one asking.
    """
    from .diarize import summary

    rows = summary(transcript)
    if len(rows) < 2:
        return ""
    total = sum(seconds for _, seconds, _ in rows) or 1.0
    lines = [
        f"- {who}: {seconds / total * 100:.0f}% of the talking"
        for who, seconds, _ in rows
    ]
    return "\n".join(
        ["## Who is speaking"]
        + lines
        + [
            "These labels come from the audio, not from anyone saying a name."
            " They are reliable about how many voices there are, and a"
            " handover can be a sentence out. Never cut a line only because of"
            " the label on it."
        ]
    )


def build_user_message(
    chunk: Chunk,
    chunk_count: int,
    standing_rules: str,
    instructions: str,
    speakers: str = "",
) -> str:
    parts = [
        "## Standing rules (always apply)",
        standing_rules.strip(),
        "",
        "## Instructions for this episode",
        instructions.strip() if instructions.strip() else "(none for this episode)",
        "",
        *([speakers, ""] if speakers else []),
        f"## Transcript part {chunk.index + 1} of {chunk_count}"
        f" -- word ids {chunk.first_word_id} to {chunk.last_word_id}",
    ]
    if chunk.overlap_word_ids:
        parts.append(
            f"The first {len(chunk.overlap_word_ids)} words repeat the end of the"
            " previous part, for context. Cuts there are fine; duplicates are"
            " merged automatically."
        )
    if chunk_count > 1:
        parts.append(
            "This is one part of a longer episode. Do not cut anything that looks"
            " like a repetition of something you saw in an earlier part -- you can"
            " only see a window, and the speaker may be making a deliberate callback."
        )
    parts += ["", chunk.text, "", "Answer with the cuts for this part."]
    return "\n".join(parts)


# Roughly how many characters of prompt make one token. Nothing like ordinary
# English, which runs about 4: every word is written as "[1023] word", and a
# four-digit id costs several tokens of its own. Measured on two real runs --
# 1.51 on a 70-minute episode, 1.94 on a 50-second clip -- and set to the low
# end of that so the estimate errs high rather than low. The figure was 3.4
# before anyone had billed a real episode, which is how the window came to
# quote 12 cents for a pass that cost 61.
CHARS_PER_TOKEN = 1.5

# What the answer costs to write back. This is NOT a per-chunk constant: the
# model writes one JSON object per cut, so the output grows with how much
# there is to cut, and a chunk that finds sixty cuts writes sixty times as
# much as one that finds one. Measured at 3.5 output tokens per spoken word
# over 11,001 words and 186 cuts; 4.0 to err high.
OUTPUT_TOKENS_PER_WORD = 4.0

# Short clips are all overhead -- the JSON scaffolding and a dense run of
# cuts -- so per-word alone under-reads them. A 152-word clip wrote 1,406
# tokens, where the per-word figure predicts 608. The floor covers that.
OUTPUT_TOKENS_FLOOR_PER_CHUNK = 1500


def estimate_usage(
    transcript: Transcript, cfg: LLMConfig, instructions: str = ""
) -> tuple[int, int]:
    """(input tokens, output tokens) the AI pass would use on this episode.

    Built from the actual prompts, not from a words-per-minute rule, so it
    tracks the real chunking and the real standing rules. The system prompt
    counts too: it is billed with every chunk, and a retry re-sends the lot,
    which is part of why CHARS_PER_TOKEN is pitched low.
    """
    chunks = chunk_transcript(transcript, cfg)
    chars = sum(
        len(build_user_message(c, len(chunks), cfg.standing_rules, instructions))
        + len(SYSTEM_PROMPT)
        for c in chunks
    )
    out = max(
        len(chunks) * OUTPUT_TOKENS_FLOOR_PER_CHUNK,
        round(transcript.n_words * OUTPUT_TOKENS_PER_WORD),
    )
    return round(chars / CHARS_PER_TOKEN), out


def estimate_cost_usd(
    transcript: Transcript, cfg: LLMConfig, usd_per_mtok_in: float,
    usd_per_mtok_out: float, instructions: str = "",
) -> float:
    in_tokens, out_tokens = estimate_usage(transcript, cfg, instructions)
    return in_tokens / 1e6 * usd_per_mtok_in + out_tokens / 1e6 * usd_per_mtok_out


def propose_cuts(
    transcript: Transcript,
    instructions: str,
    cfg: LLMConfig,
    progress: ProgressFn | None = None,
    client=None,
    speaker_names: dict[str, str] | None = None,
    mode: str = "regions",
) -> LLMResult:
    """Run the AI pass over the whole transcript and return validated cuts.

    `speaker_names` are the names he has given the voices. They are applied to
    what the model reads, so that naming someone in the instructions works.

    `mode` picks which pass runs; see `PASSES`. "regions" proposes whole
    passages and is the default, because it is the one whose cuts land in a
    pause. "tidy" is the old filler-and-stutter pass, kept because it saves
    2:15 on a 70-minute episode, and off by default because it does not.
    """
    if mode not in PASSES:
        raise ValueError(f"unknown pass {mode!r}; expected one of {sorted(PASSES)}")
    prompt, schema, payload_key = PASSES[mode]
    if client is None:
        import anthropic

        # With no explicit key, let the SDK find one itself: that covers
        # ANTHROPIC_API_KEY in the environment and a `ant auth login` session.
        try:
            client = (
                anthropic.Anthropic(api_key=cfg.api_key)
                if cfg.api_key
                else anthropic.Anthropic()
            )
        except Exception as exc:
            raise RuntimeError(
                "No Anthropic credentials. Add a key in the window's settings, "
                "or set ANTHROPIC_API_KEY."
            ) from exc

    from .diarize import rename

    transcript = rename(transcript, speaker_names)
    speakers = speaker_legend(transcript)
    chunks = chunk_transcript(transcript, cfg)
    all_raw: list[dict] = []
    rejections: list[Rejection] = []
    in_tokens = out_tokens = retries = 0

    for chunk in chunks:
        if progress:
            progress(chunk.index / max(1, len(chunks)), f"AI pass {chunk.index + 1}/{len(chunks)}")

        messages = [
            {
                "role": "user",
                "content": build_user_message(
                    chunk, len(chunks), cfg.standing_rules, instructions, speakers
                ),
            }
        ]

        for attempt in range(cfg.max_retries + 1):
            response = client.messages.create(
                model=cfg.model,
                max_tokens=cfg.max_tokens,
                system=prompt,
                output_config={
                    "format": {"type": "json_schema", "schema": schema}
                },
                messages=messages,
            )
            usage = getattr(response, "usage", None)
            if usage is not None:
                in_tokens += getattr(usage, "input_tokens", 0) or 0
                out_tokens += getattr(usage, "output_tokens", 0) or 0

            payload, shape_error = extract_tool_payload(response, payload_key)
            if shape_error is None:
                all_raw.extend(payload)
                break

            # Schema error: hand it straight back and let the model correct itself.
            retries += 1
            if attempt >= cfg.max_retries:
                rejections.append(
                    Rejection(
                        "llm_schema",
                        f"part {chunk.index + 1}: {shape_error} (gave up after"
                        f" {cfg.max_retries} retries)",
                        {},
                    )
                )
                break
            correction = (
                f"That response could not be used: {shape_error}\n"
                "Answer again, with valid JSON. Word ids must be"
                f" integers between {chunk.first_word_id} and"
                f" {chunk.last_word_id} that appear in the transcript above."
            )
            echo = _assistant_echo(response)
            # Every tool_use we echo back must be answered by a tool_result with
            # the same id, or the API rejects the next request.
            follow_up: list[dict] = [
                {
                    "type": "tool_result",
                    "tool_use_id": block["id"],
                    "is_error": True,
                    "content": correction,
                }
                for block in echo
                if block.get("type") == "tool_use"
            ]
            follow_up.append({"type": "text", "text": correction})
            messages += [
                {"role": "assistant", "content": echo},
                {"role": "user", "content": follow_up},
            ]

    accepted, validation_rejections = validate_cuts(
        all_raw, transcript, cfg.max_cut_seconds, source="ai", mode=mode
    )
    rejections.extend(validation_rejections)
    merged = merge_overlapping(accepted, transcript)

    if progress:
        progress(1.0, f"{len(merged)} cuts, {len(rejections)} rejected")

    return LLMResult(
        cuts=merged,
        rejections=rejections,
        chunks=len(chunks),
        input_tokens=in_tokens,
        output_tokens=out_tokens,
        retries=retries,
    )


def _cuts_from(payload, key: str = "cuts") -> tuple[list[dict], str | None]:
    """Validate the decoded answer and return its list of spans."""
    if isinstance(payload, str):
        try:
            payload = json.loads(payload)
        except json.JSONDecodeError as exc:
            return [], f"the answer was not valid JSON ({exc})"
    if not isinstance(payload, dict):
        return [], f"the answer was {type(payload).__name__}, expected an object"
    if key not in payload:
        return [], f"the answer has no {key!r} key"
    cuts = payload[key]
    if not isinstance(cuts, list):
        return [], f"{key!r} was {type(cuts).__name__}, expected a list"
    return cuts, None


def extract_tool_payload(
    response, key: str = "cuts"
) -> tuple[list[dict], str | None]:
    """Pull the cuts list out of a response.

    The model answers with JSON in a text block, because the request pins the
    shape with structured outputs. A `tool_use` block is still read, so the
    hand-built responses in the tests -- and any model answering the older way
    -- keep working.

    Returns (cuts, None) or ([], "why it is unusable"). Separated out so it can
    be unit-tested against hand-built responses with no API call.
    """
    blocks = getattr(response, "content", None) or []
    for block in blocks:
        btype = getattr(block, "type", None)
        if btype == "tool_use":
            if getattr(block, "name", None) not in (TOOL_NAME, REGIONS_TOOL["name"]):
                continue
            return _cuts_from(getattr(block, "input", None), key)
        if btype == "text":
            text = getattr(block, "text", None) or ""
            if not text.strip():
                continue
            return _cuts_from(text, key)

    stop = getattr(response, "stop_reason", None)
    if stop == "max_tokens":
        return [], "response hit the token limit before finishing"
    return [], f"no cuts in the response (stop_reason={stop!r})"


def _assistant_echo(response) -> list[dict]:
    """Re-serialise an assistant turn so it can go back in the next request."""
    out: list[dict] = []
    for block in getattr(response, "content", None) or []:
        btype = getattr(block, "type", None)
        if btype == "text":
            out.append({"type": "text", "text": getattr(block, "text", "")})
        elif btype == "tool_use":
            out.append(
                {
                    "type": "tool_use",
                    "id": getattr(block, "id", "toolu_unknown"),
                    "name": getattr(block, "name", TOOL_NAME),
                    "input": getattr(block, "input", {}) or {},
                }
            )
    return out or [{"type": "text", "text": "(empty)"}]
