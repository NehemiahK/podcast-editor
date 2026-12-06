"""The handful of choices the window remembers.

Not secrets — those are in podcut/credentials.py. This is one small JSON file
next to the episodes, so backing up that folder backs up the settings too.
"""

from __future__ import annotations

import json
from dataclasses import asdict, dataclass
from pathlib import Path

# What the window offers, in the order it shows them. Prices are per million
# tokens, input / output, and are only used to estimate what an episode costs
# before it is run; nothing here affects billing.
MODELS: tuple[dict, ...] = (
    {
        "id": "claude-haiku-5-5",
        "label": "Quick",
        "blurb": "Fastest and cheapest. Good at obvious filler, misses subtler repeats.",
        "usd_per_mtok_in": 0.10,
        "usd_per_mtok_out": 0.50,
    },
    {
        "id": "claude-sonnet-5-5",
        "label": "Recommended",
        "blurb": "The best balance. This is the one to use unless you have a reason not to.",
        "usd_per_mtok_in": 2.00,
        "usd_per_mtok_out": 10.00,
    },
    {
        "id": "claude-opus-5-5",
        "label": "Most careful",
        "blurb": "Best judgement on what is worth keeping. Slower, and twice the cost.",
        "usd_per_mtok_in": 4.00,
        "usd_per_mtok_out": 20.00,
    },
)

DEFAULT_MODEL = "claude-sonnet-5-5"

# A stand-in episode, for showing what a model costs before one is open.
# Measured against the real transcripts here: about 3.7 input tokens per
# spoken word, and one tool call per 3000-word chunk.
NOMINAL_MINUTES = 70
NOMINAL_INPUT_TOKENS = 40_000
NOMINAL_OUTPUT_TOKENS = 2_800


def reference_cost_usd(model: dict) -> float:
    """Roughly what one AI pass over a 70-minute episode costs."""
    return (
        NOMINAL_INPUT_TOKENS / 1e6 * model["usd_per_mtok_in"]
        + NOMINAL_OUTPUT_TOKENS / 1e6 * model["usd_per_mtok_out"]
    )
MODEL_IDS = tuple(m["id"] for m in MODELS)


@dataclass
class Prefs:
    model: str = DEFAULT_MODEL
    loudnorm: bool = True
    trim_silence: bool = True

    @classmethod
    def load(cls, path: str | Path) -> "Prefs":
        """A missing or broken file means defaults, never an error: settings
        are not worth losing an episode over."""
        try:
            data = json.loads(Path(path).read_text(encoding="utf-8"))
        except (FileNotFoundError, OSError, ValueError):
            return cls()
        if not isinstance(data, dict):
            return cls()
        prefs = cls(
            model=str(data.get("model") or DEFAULT_MODEL),
            loudnorm=bool(data.get("loudnorm", True)),
            trim_silence=bool(data.get("trim_silence", True)),
        )
        if prefs.model not in MODEL_IDS:
            prefs.model = DEFAULT_MODEL
        return prefs

    def save(self, path: str | Path) -> None:
        path = Path(path)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(asdict(self), indent=1) + "\n", encoding="utf-8")

    def to_dict(self) -> dict:
        return asdict(self)
