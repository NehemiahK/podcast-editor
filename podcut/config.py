"""Configuration. Everything tunable, all of it overridable by env var."""

from __future__ import annotations

import os
from dataclasses import dataclass, field, replace

from .cutpoints import SpliceConfig

# Standing rules, PRD section 8. Editable here now; a settings page later.
DEFAULT_STANDING_RULES = """\
1. Remove filler words -- "um", "uh", "er", "like" used as filler, "you know"
   used as filler -- but ONLY where removing them leaves a sentence that still
   sounds natural when spoken. If the filler is carrying a pause that the
   sentence needs, leave it.
2. Remove false starts and retakes. When the speaker restarts a sentence or
   says the same thing twice, keep the LAST take and cut the earlier ones.
3. Remove stumbles and repeated words ("the the", "I I think").
4. Do not remove long silences; those are handled separately by the splicer.
5. Never change the meaning of what was said. Never cut a negation, a
   qualifier ("roughly", "I think", "not"), or half of a pair like
   "not only ... but also".
6. Never cut across a speaker change.
7. This podcast is mostly English with occasional Hebrew words and names mixed
   in. Hebrew words may be transcribed approximately or transliterated -- do
   NOT treat an odd-looking word as a transcription error to be cut. When in
   doubt about a word you do not recognise, leave it in.
8. Prefer a few clean cuts over many tiny ones. Err towards leaving material
   in; the user reviews every cut and it is much easier to confirm a cut than
   to notice a missing word.
"""


#: The weights each backend wants when nobody says otherwise. turbo on the CPU
#: is slower than medium would be, and it is still what faster-whisper gets:
#: medium tidies the speech up, writing down half the stutters this app exists
#: to cut (README section 8). Overridden by PODCUT_WHISPER_MODEL.
DEFAULT_MODELS = {
    "whisper.cpp": "large-v3-turbo",
    "whispercpp": "large-v3-turbo",
    "faster-whisper": "large-v3-turbo",
}


@dataclass(frozen=True)
class WhisperConfig:
    # Multilingual models only. The ".en" variants mangle the Hebrew words.
    #   small            fastest, noticeably worse word timings
    #   medium           good timings; the CPU backend's default
    #   large-v3-turbo   the default: best words, and the fastest on the GPU
    #   large-v3         best of all, but three times turbo's work for it
    model: str = "large-v3-turbo"
    language: str | None = "en"
    device: str = "cpu"           # "cuda" if you ever run this on a GPU box
    compute_type: str = "int8"    # "float16" on CUDA
    beam_size: int = 5            # greedy is faster but changes words: README 6c
    cpu_threads: int = 0          # 0 = the performance cores only (README 6c)
    vad_filter: bool = True       # keeps Whisper from inventing words in silence
    condition_on_previous_text: bool = False  # avoids repetition loops
    # Recurring names, Hebrew words, show title -- helps Whisper spell them.
    initial_prompt: str | None = None
    # "faster-whisper" (CPU) or "whisper.cpp" (Metal on Apple Silicon).
    #
    # faster-whisper is the default because whisper.cpp's word timestamps are
    # not usable for cutting. It tiles them: each word's span runs to the start
    # of the next, so the pauses are swallowed and every boundary drifts. On
    # the 50-second sample it reported 7 gaps between 151 words where
    # faster-whisper reported 35, and by the fourth word the error was 0.5s.
    # Cutting one "um" then removed the wrong 0.3s and clipped the word before
    # it -- worse than not cutting, and the most common edit there is. Enabling
    # whisper.cpp's DTW alignment does not help from here: it writes a per-token
    # t_dtw, while the pieces this code reads carry the segment's own t0/t1, so
    # the timings come back identical.
    #
    # The cost is speed, not faithfulness: 3.0x realtime against 6.6x, so about
    # 23 minutes for a 70-minute episode instead of 10. Both backends on
    # large-v3-turbo found the same 152 words on the sample, stutters included.
    #
    # whisper.cpp is still here behind PODCUT_ASR_BACKEND for a fast rough
    # pass. Do not make it the default again without first reading word
    # timings off the raw tokens. README section 8 has the measurements.
    backend: str = "faster-whisper"


@dataclass(frozen=True)
class DiarizeConfig:
    """Speaker labelling. See podcut/diarize.py and README section 8."""

    enabled: bool = True
    #: How many voices are in the episode. 0 means work it out, which is
    #: markedly worse than being told -- see the README.
    n_speakers: int = 0
    #: Only used when n_speakers is 0: how readily two voices are merged.
    #: 0.9 measured right on a real two-person episode; 0.5 (the sherpa-onnx
    #: example value) split those two voices into fourteen. README section 8.
    threshold: float = 0.9
    min_duration_on: float = 0.3    # ignore a "turn" shorter than this
    min_duration_off: float = 0.5   # a gap shorter than this does not end a turn
    threads: int = 0                # 0 = the performance cores


@dataclass(frozen=True)
class LLMConfig:
    model: str = "claude-sonnet-5-5"
    max_tokens: int = 8000
    chunk_words: int = 3000
    overlap_words: int = 200
    max_retries: int = 2
    max_cut_seconds: float = 180.0
    standing_rules: str = DEFAULT_STANDING_RULES
    api_key: str | None = None


@dataclass(frozen=True)
class Settings:
    whisper: WhisperConfig = field(default_factory=WhisperConfig)
    diarize: DiarizeConfig = field(default_factory=DiarizeConfig)
    llm: LLMConfig = field(default_factory=LLMConfig)
    splice: SpliceConfig = field(default_factory=SpliceConfig)
    loudnorm: bool = False
    target_lufs: float = -16.0

    @classmethod
    def from_env(cls, env: dict[str, str] | None = None) -> "Settings":
        e = os.environ if env is None else env

        def s(key: str, default):
            return e.get(key, default)

        def f(key: str, default: float) -> float:
            raw = e.get(key)
            return float(raw) if raw not in (None, "") else default

        def i(key: str, default: int) -> int:
            raw = e.get(key)
            return int(raw) if raw not in (None, "") else default

        def b(key: str, default: bool) -> bool:
            raw = e.get(key)
            if raw in (None, ""):
                return default
            return raw.strip().lower() in ("1", "true", "yes", "on")

        base = SpliceConfig()
        splice = SpliceConfig(
            lead_in_ms=f("PODCUT_LEAD_IN_MS", base.lead_in_ms),
            tail_ms=f("PODCUT_TAIL_MS", base.tail_ms),
            snap_window_ms=f("PODCUT_SNAP_WINDOW_MS", base.snap_window_ms),
            crossfade_ms=f("PODCUT_CROSSFADE_MS", base.crossfade_ms),
            min_cut_ms=f("PODCUT_MIN_CUT_MS", base.min_cut_ms),
            trim_silence=b("PODCUT_TRIM_SILENCE", base.trim_silence),
            max_pause_s=f("PODCUT_MAX_PAUSE_S", base.max_pause_s),
            target_pause_s=f("PODCUT_TARGET_PAUSE_S", base.target_pause_s),
            trim_edges=b("PODCUT_TRIM_EDGES", base.trim_edges),
            max_edge_silence_s=f("PODCUT_MAX_EDGE_SILENCE_S", base.max_edge_silence_s),
        )

        wbase = WhisperConfig()
        language = s("PODCUT_LANGUAGE", wbase.language)
        backend = s("PODCUT_ASR_BACKEND", wbase.backend)
        whisper = WhisperConfig(
            # Switching backend by env var switches the weights with it, unless
            # the weights were named too. See DEFAULT_MODELS.
            model=s("PODCUT_WHISPER_MODEL", DEFAULT_MODELS.get(backend, wbase.model)),
            language=None if language in ("", "auto") else language,
            device=s("PODCUT_DEVICE", wbase.device),
            compute_type=s("PODCUT_COMPUTE_TYPE", wbase.compute_type),
            beam_size=i("PODCUT_BEAM_SIZE", wbase.beam_size),
            cpu_threads=i("PODCUT_CPU_THREADS", wbase.cpu_threads),
            vad_filter=b("PODCUT_VAD_FILTER", wbase.vad_filter),
            condition_on_previous_text=b(
                "PODCUT_CONDITION_ON_PREVIOUS", wbase.condition_on_previous_text
            ),
            initial_prompt=s("PODCUT_INITIAL_PROMPT", wbase.initial_prompt) or None,
            backend=backend,
        )

        dbase = DiarizeConfig()
        diarize = DiarizeConfig(
            enabled=b("PODCUT_DIARIZE", dbase.enabled),
            n_speakers=i("PODCUT_SPEAKERS", dbase.n_speakers),
            threshold=f("PODCUT_SPEAKER_THRESHOLD", dbase.threshold),
            min_duration_on=f("PODCUT_SPEAKER_MIN_ON", dbase.min_duration_on),
            min_duration_off=f("PODCUT_SPEAKER_MIN_OFF", dbase.min_duration_off),
            threads=i("PODCUT_CPU_THREADS", dbase.threads),
        )

        lbase = LLMConfig()
        rules_path = e.get("PODCUT_STANDING_RULES_FILE")
        rules = lbase.standing_rules
        if rules_path:
            from pathlib import Path

            rules = Path(rules_path).read_text(encoding="utf-8")
        llm = LLMConfig(
            model=s("PODCUT_LLM_MODEL", lbase.model),
            max_tokens=i("PODCUT_LLM_MAX_TOKENS", lbase.max_tokens),
            chunk_words=i("PODCUT_CHUNK_WORDS", lbase.chunk_words),
            overlap_words=i("PODCUT_CHUNK_OVERLAP_WORDS", lbase.overlap_words),
            max_retries=i("PODCUT_LLM_MAX_RETRIES", lbase.max_retries),
            max_cut_seconds=f("PODCUT_MAX_CUT_SECONDS", lbase.max_cut_seconds),
            standing_rules=rules,
            api_key=e.get("ANTHROPIC_API_KEY"),
        )

        return cls(
            whisper=whisper,
            diarize=diarize,
            llm=llm,
            splice=splice,
            loudnorm=b("PODCUT_LOUDNORM", False),
            target_lufs=f("PODCUT_TARGET_LUFS", -16.0),
        )

    def with_splice(self, **kwargs) -> "Settings":
        return replace(self, splice=replace(self.splice, **kwargs))
