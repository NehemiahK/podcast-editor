"""Command line interface -- milestone 1.

    podcut doctor                     check the machine is ready
    podcut run EPISODE.mp3            transcribe -> AI cuts -> export, in one go
    podcut transcribe EPISODE.mp3     just transcribe, into a project folder
    podcut suggest PROJECT            just the AI pass
    podcut render PROJECT             just the export
    podcut joins PROJECT              export a montage of every join, to listen to
    podcut report PROJECT             what would be cut, and why
    podcut verify PROJECT             confirm the original is byte-identical
"""

from __future__ import annotations

import argparse
import json
import os
import shutil
import sys
import time
from pathlib import Path

from . import __version__
from .config import Settings


# ---------------------------------------------------------------------------
# small output helpers
# ---------------------------------------------------------------------------


def hms(seconds: float) -> str:
    seconds = max(0.0, seconds)
    m, s = divmod(int(round(seconds)), 60)
    h, m = divmod(m, 60)
    return f"{h}:{m:02d}:{s:02d}" if h else f"{m}:{s:02d}"


def say(msg: str) -> None:
    print(msg, flush=True)


class Progress:
    """A one-line progress bar that stays quiet when output is piped."""

    def __init__(self, label: str):
        self.label = label
        self.tty = sys.stdout.isatty()
        self.started = time.monotonic()
        self.last = 0.0

    def __call__(self, frac: float, msg: str) -> None:
        now = time.monotonic()
        if not self.tty:
            if msg and now - self.last > 15:
                self.last = now
                say(f"  {self.label}: {msg}")
            return
        if now - self.last < 0.1 and frac < 1.0:
            return
        self.last = now
        width = 28
        filled = int(width * max(0.0, min(1.0, frac)))
        bar = "#" * filled + "." * (width - filled)
        elapsed = hms(now - self.started)
        from .server import time_left

        left = time_left(now - self.started, frac)
        if left and not msg.endswith("left"):
            msg = f"{msg} -- {left}"
        sys.stdout.write(f"\r  [{bar}] {frac * 100:3.0f}%  {elapsed}  {msg[:48]:<48}")
        sys.stdout.flush()
        if frac >= 1.0:
            sys.stdout.write("\n")
            sys.stdout.flush()


def load_dotenv(path: Path = Path(".env")) -> None:
    """Minimal .env support so the API key does not have to be exported."""
    if not path.exists():
        return
    for line in path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, _, value = line.partition("=")
        key = key.strip()
        value = value.strip().strip("'\"")
        os.environ.setdefault(key, value)


# ---------------------------------------------------------------------------
# commands
# ---------------------------------------------------------------------------


def cmd_doctor(args: argparse.Namespace) -> int:
    settings = Settings.from_env()
    ok = True

    say(f"podcut {__version__}")
    say(f"  python           {sys.version.split()[0]}")

    from .audio import FFmpegMissing, bundled_ffmpeg, require_ffmpeg

    try:
        ffmpeg_path, ffprobe_path = require_ffmpeg()
    except FFmpegMissing:
        say("  ffmpeg           MISSING")
        ok = False
    else:
        where = "bundled with the app" if ffmpeg_path == bundled_ffmpeg() else ffmpeg_path
        say(f"  ffmpeg           {where}")
        # ffprobe is a convenience, not a requirement: PyAV reads the same
        # details out of the same libraries when there is no ffprobe.
        say(f"  ffprobe          {ffprobe_path or 'not needed (PyAV reads the file details)'}")

    # Only the backend the app is set to use has to be here. The other one is
    # reported too, because it is the thing to fall back to, but its absence
    # is a note rather than a failure.
    in_use = settings.whisper.backend
    for name, label, used in (
        ("pywhispercpp", "whisper.cpp", in_use in ("whisper.cpp", "whispercpp")),
        ("faster_whisper", "faster-whisper", in_use == "faster-whisper"),
    ):
        try:
            mod = __import__(name)
        except Exception as exc:  # pragma: no cover
            say(f"  {label:16} {'MISSING' if used else 'not installed'} ({exc})")
            ok = ok and not used
        else:
            version = getattr(mod, "__version__", "installed")
            say(f"  {label:16} {version}{' (in use)' if used else ''}")

    try:
        import anthropic

        say(f"  anthropic        {getattr(anthropic, '__version__', 'installed')}")
    except Exception as exc:  # pragma: no cover
        say(f"  anthropic        MISSING ({exc})")
        ok = False

    # The key is optional, and normally lives in the Keychain rather than the
    # environment, so a missing one is a note and not a failure: everything
    # except the AI pass works without it.
    from .credentials import Credentials

    source = Credentials().source()
    where = {
        "keychain": "saved in the Keychain",
        "file": "saved in a file in your home folder",
        "environment": "set in this shell",
    }.get(source)
    say(f"  Anthropic key    {where if where else 'none (the AI pass is unavailable)'}")

    say("")
    from .transcribe import performance_cores

    threads = settings.whisper.cpu_threads or performance_cores()
    backend = settings.whisper.backend
    if backend in ("whisper.cpp", "whispercpp"):
        try:
            import pywhispercpp  # noqa: F401
        except ImportError:
            where = "whisper.cpp (NOT INSTALLED -- run ./install.sh again)"
        else:
            where = "whisper.cpp on the GPU (Metal)"
        say(f"  whisper model    {settings.whisper.model} via {where},"
            f" language={settings.whisper.language}")
    else:
        say(f"  whisper model    {settings.whisper.model} on {settings.whisper.device}"
            f" ({settings.whisper.compute_type}), language={settings.whisper.language}")
    say(f"  whisper speed    beam {settings.whisper.beam_size},"
        f" {threads} threads{'' if settings.whisper.cpu_threads else ' (the fast cores)'}")
    if backend in ("whisper.cpp", "whispercpp"):
        say("                   faster, but its word timings are too loose to"
            " cut on: expect cuts to land beside short words (README 8)")
    from .diarize import model_dir, models_present

    if not settings.diarize.enabled:
        say("  speaker labels   off (PODCUT_DIARIZE=0)")
    elif not models_present():
        say(f"  speaker labels   models missing from {model_dir()}"
            " — run scripts/get_diarization_models.py")
    else:
        try:
            import sherpa_onnx  # noqa: F401
        except ImportError:
            say("  speaker labels   sherpa-onnx is not installed")
        else:
            how = (f"{settings.diarize.n_speakers} speakers"
                   if settings.diarize.n_speakers > 0
                   else f"threshold {settings.diarize.threshold}")
            say(f"  speaker labels   ready ({how})")
    # Why he is or is not being offered updates. Diagnosing that over the
    # phone is otherwise guesswork, and "he never sees the button" has about
    # five possible causes.
    from .update import UpdateConfig, home_dir

    update = UpdateConfig.from_env()
    if not update.enabled:
        say("  updates          off (PODCUT_UPDATE_ENABLED=0)")
    elif not update.configured():
        say("  updates          no source set up (nothing has been published yet)")
    elif home_dir() is None:
        say("  updates          not from here — this is a source checkout")
    else:
        say(f"  updates          from {update.feed_url}")
        say(f"                   trusting key {update.public_key[:16]}…")
    say(f"  llm model        {settings.llm.model}")
    s = settings.splice
    say(f"  splice           lead-in {s.lead_in_ms:.0f}ms / tail {s.tail_ms:.0f}ms"
        f" / snap +-{s.snap_window_ms:.0f}ms / crossfade {s.crossfade_ms:.0f}ms")
    say(f"  silence          pauses over {s.max_pause_s}s -> {s.target_pause_s}s"
        f" ({'on' if s.trim_silence else 'off'})")

    say("")
    say("Ready." if ok else "Not ready -- see MISSING above. The README has the fix for each.")
    if ok and source is None:
        say("To use the AI pass, open the app, click the gear and paste a key.")
    return 0 if ok else 1


def cmd_transcribe(args: argparse.Namespace) -> int:
    from .project import Project
    from .transcribe import transcribe

    settings = _settings_from_args(args)
    root = Path(args.project or Path(args.audio).with_suffix("").name + ".podcut")

    say(f"Project: {root}")
    project = Project.create(args.audio, root)
    say(f"  original: {project.original_path.name} (read-only, sha256"
        f" {project.meta['original_sha256'][:12]}...)")

    if project.transcript_path.exists() and not args.force:
        say("  transcript.json already exists; use --force to redo it.")
        return 0

    started = time.monotonic()
    transcript = transcribe(str(project.original_path), settings.whisper, Progress("transcribe"))
    transcript.save(project.transcript_path)

    # Cache the loudness envelope so later edits can be re-planned without
    # decoding the audio again.
    from .audio import probe
    from .envelope import Envelope

    say("  building the loudness envelope")
    info = probe(project.original_path)
    Envelope.from_file(
        project.original_path, info.sample_rate, info.channels
    ).save(project.envelope_path)

    elapsed = time.monotonic() - started
    ratio = transcript.duration / elapsed if elapsed else 0
    say(f"  {transcript.n_words} words, {len(transcript.segments)} segments,"
        f" {hms(transcript.duration)} of audio")
    say(f"  took {hms(elapsed)} ({ratio:.1f}x realtime), language={transcript.language}")
    return 0


def cmd_suggest(args: argparse.Namespace) -> int:
    from .edl import EDL, merge_overlapping
    from .llm import propose_cuts
    from .project import Project

    settings = _settings_from_args(args)
    settings = _with_stored_key(settings)
    project = Project.open(args.project)
    transcript = project.load_transcript()

    instructions = args.instructions
    if instructions is None and args.instructions_file:
        instructions = Path(args.instructions_file).read_text(encoding="utf-8")
    if instructions is None:
        instructions = project.instructions
    if instructions:
        project.save_instructions(instructions)

    say(f"AI pass over {transcript.n_words} words"
        f" ({hms(transcript.duration)}) with {settings.llm.model}")
    if instructions.strip():
        say(f"  instructions: {instructions.strip()[:120]}")

    started = time.monotonic()
    result = propose_cuts(
        transcript, instructions, settings.llm, Progress("ai pass"),
        speaker_names=project.speaker_names(),
    )
    elapsed = time.monotonic() - started

    edl = project.load_edl()
    if args.replace_ai:
        edl.cuts = [c for c in edl.cuts if c.source != "ai"]
    edl.cuts = merge_overlapping([*edl.cuts, *result.cuts], transcript)
    project.save_edl(edl)
    project.save_rejections(result.rejections)

    say(f"  {len(result.cuts)} cuts proposed across {result.chunks} chunk(s)"
        f" in {hms(elapsed)}")
    say(f"  tokens: {result.input_tokens} in / {result.output_tokens} out,"
        f" retries: {result.retries}")
    if result.rejections:
        say(f"  {len(result.rejections)} proposed cuts rejected"
            f" -> {project.rejections_path.name}")
        for r in result.rejections[:5]:
            say(f"    - {r.code}: {r.detail}")
        if len(result.rejections) > 5:
            say(f"    ... and {len(result.rejections) - 5} more")
    return 0


def cmd_report(args: argparse.Namespace) -> int:
    from .cutpoints import edited_duration, plan_removals
    from .project import Project

    settings = _settings_from_args(args)
    project = Project.open(args.project)
    transcript = project.load_transcript()
    edl = project.load_edl()

    # With the envelope, because every other caller plans with it -- the
    # window, `render` and `joins`. Without it this printed a different
    # duration and different spans than the export would actually use (0:40
    # against 0:42 on a 50-second sample), so the one command whose whole job
    # is to say what will happen was the one saying something else.
    removals, regions, skipped = plan_removals(
        edl.cuts, transcript, settings.splice, project.load_envelope()
    )
    out_len = edited_duration(regions, settings.splice)

    say(f"{project.root.name}: {hms(transcript.duration)} -> {hms(out_len)}"
        f"  ({hms(transcript.duration - out_len)} removed)")
    say(f"  {len(edl.enabled)} enabled cuts of {len(edl.cuts)},"
        f" {len(regions) - 1 if regions else 0} joins")
    say("")

    for cut in sorted(
        edl.cuts, key=lambda c: transcript.position(c.start_word_id) if transcript.has_word(c.start_word_id) else 0
    ):
        words = transcript.words_between(cut.start_word_id, cut.end_word_id)
        text = _elide(" ".join(w.text for w in words))
        flag = " " if cut.enabled else "x"
        say(f"  [{flag}] {hms(words[0].start):>7}  {cut.reason:<11} {transcript.span_seconds(cut.start_word_id, cut.end_word_id):5.1f}s"
            f"  \"{text}\"")
        if cut.note and args.verbose:
            say(f"          {cut.source}: {cut.note}")

    if skipped:
        say("")
        say(f"  {len(skipped)} cut(s) could not be made:")
        for cut, why in skipped:
            say(f"    - {transcript.text_between(cut.start_word_id, cut.end_word_id)[:40]!r}: {why}")

    if project.rejections_path.exists():
        rejections = json.loads(project.rejections_path.read_text(encoding="utf-8"))
        if rejections:
            say("")
            say(f"  {len(rejections)} proposal(s) were rejected by the validator"
                f" (see {project.rejections_path.name})")
    return 0


def _elide(text: str, limit: int = 70) -> str:
    """Shorten a long quote on word boundaries, so it stays readable."""
    if len(text) <= limit:
        return text
    words = text.split()
    head: list[str] = []
    tail: list[str] = []
    budget = limit - 5
    i, j = 0, len(words) - 1
    while i <= j:
        if sum(map(len, head)) <= sum(map(len, tail)):
            if sum(map(len, head)) + len(words[i]) > budget // 2 + 1:
                break
            head.append(words[i]); i += 1
        else:
            if sum(map(len, tail)) + len(words[j]) > budget // 2 + 1:
                break
            tail.insert(0, words[j]); j -= 1
    if not head:
        head = [words[0]]
    if not tail:
        tail = [words[-1]]
    return " ".join(head) + " ... " + " ".join(tail)


def cmd_render(args: argparse.Namespace) -> int:
    from .audio import probe
    from .cutpoints import edited_duration, plan_removals
    from .envelope import Envelope
    from .export import export_stream
    from .project import Project
    from .splice import join_times

    settings = _settings_from_args(args)
    project = Project.open(args.project)
    transcript = project.load_transcript()
    edl = project.load_edl()

    info = probe(project.original_path)
    say(f"Reading {project.original_path.name}"
        f" ({info.codec}, {info.sample_rate} Hz, {info.channels}ch, {hms(info.duration)})")

    envelope = project.load_envelope()
    if envelope is None:
        say("Building loudness envelope")
        envelope = Envelope.from_file(
            project.original_path, info.sample_rate, info.channels
        )

    removals, regions, skipped = plan_removals(edl.cuts, transcript, settings.splice, envelope)
    planned = edited_duration(regions, settings.splice)
    joins = max(0, len(regions) - 1)
    say(f"  {len(edl.enabled)} cuts -> {len(removals)} removals, {joins} joins")
    say(f"  {hms(transcript.duration)} -> {hms(planned)}")
    for cut, why in skipped:
        say(f"  skipped: {transcript.text_between(cut.start_word_id, cut.end_word_id)[:40]!r} -- {why}")

    out_path = Path(args.output) if args.output else project.exports_dir / "episode.mp3"
    bitrate = args.bitrate or info.mp3_bitrate_kbps

    # One pass over the source writes every output asked for. Nothing is
    # decoded into memory and no temporary file is left behind; see
    # podcut/pcm.py for why.
    outputs = [out_path]
    if args.wav:
        outputs.append(out_path.with_suffix(".wav"))
    montage_src = None
    if args.joins:
        # The montage needs the rendered audio back. Ask for it as another
        # output of the same render rather than rendering a second time.
        montage_src = outputs[1] if args.wav else out_path.with_name(".joins.render.wav")
        if not args.wav:
            outputs.append(montage_src)

    say(f"Splicing and encoding -> {out_path} ({bitrate} kbps"
        f"{', loudnorm ' + str(settings.target_lufs) + ' LUFS' if settings.loudnorm else ''})")
    try:
        frames = export_stream(
            project.original_path, outputs, regions, settings.splice,
            sample_rate=info.sample_rate, channels=info.channels,
            mp3_bitrate_kbps=bitrate, loudnorm=settings.loudnorm,
            target_lufs=settings.target_lufs,
        )
        actual = frames / info.sample_rate
        say(f"  done: {hms(actual)} ({actual:.2f}s), planned {planned:.2f}s")
        if args.wav:
            say(f"  also wrote {outputs[1]}")
        if args.joins:
            _write_joins(project, montage_src, info.sample_rate, info.channels,
                         regions, settings, join_times)
    finally:
        if montage_src is not None and not args.wav:
            montage_src.unlink(missing_ok=True)

    ok, digest = project.verify_original()
    say(f"  original unchanged: {'yes' if ok else 'NO -- ' + digest}")
    return 0 if ok else 1


def cmd_joins(args: argparse.Namespace) -> int:
    from .audio import probe
    from .cutpoints import plan_removals
    from .envelope import Envelope
    from .project import Project
    from .splice import join_times, render_to_wav

    settings = _settings_from_args(args)
    project = Project.open(args.project)
    transcript = project.load_transcript()
    edl = project.load_edl()

    info = probe(project.original_path)
    envelope = project.load_envelope()
    if envelope is None:
        envelope = Envelope.from_file(
            project.original_path, info.sample_rate, info.channels
        )
    _, regions, _ = plan_removals(edl.cuts, transcript, settings.splice, envelope)

    tmp_wav = project.exports_dir / ".joins.render.wav"
    try:
        render_to_wav(
            project.original_path, tmp_wav, regions, settings.splice,
            sample_rate=info.sample_rate, channels=info.channels,
        )
        _write_joins(project, tmp_wav, info.sample_rate, info.channels,
                     regions, settings, join_times, args.output)
    finally:
        tmp_wav.unlink(missing_ok=True)
    return 0


def _write_joins(
    project, rendered_wav, sample_rate, channels, regions, settings, join_times, output=None
) -> None:
    from .export import export
    from .splice import montage_from_file

    times = join_times(regions, settings.splice)
    if not times:
        say("  no joins to listen to")
        return
    clip = montage_from_file(rendered_wav, sample_rate, channels, times, context_s=1.5)
    path = Path(output) if output else project.exports_dir / "joins.mp3"
    export(clip, sample_rate, path, mp3_bitrate_kbps=192, tmp_dir=project.exports_dir)
    say(f"  {len(times)} joins -> {path} ({hms(len(clip) / sample_rate)})")
    say("    Per join: silence, a beep, silence, then ~3s of speech with the")
    say("    join in the middle. Clips fade in and out, so the only thing you")
    say("    should be able to hear is a real join. Count those: that is the")
    say("    acceptance test.")


def cmd_verify(args: argparse.Namespace) -> int:
    from .project import Project

    project = Project.open(args.project)
    ok, digest = project.verify_original()
    recorded = project.meta["original_sha256"]
    say(f"recorded sha256: {recorded}")
    say(f"actual   sha256: {digest}")
    say("Original is byte-identical." if ok else "ORIGINAL HAS CHANGED.")
    return 0 if ok else 1


def cmd_run(args: argparse.Namespace) -> int:
    """transcribe -> suggest -> render. The one-command path for a real episode."""
    rc = cmd_transcribe(args)
    if rc:
        return rc
    args.project = args.project or Path(args.audio).with_suffix("").name + ".podcut"
    say("")
    if args.no_ai:
        say("Skipping the AI pass (--no-ai).")
    else:
        rc = cmd_suggest(args)
        if rc:
            return rc
    say("")
    rc = cmd_report(args)
    if rc:
        return rc
    say("")
    return cmd_render(args)


# ---------------------------------------------------------------------------
# argument plumbing
# ---------------------------------------------------------------------------


def _with_stored_key(settings: Settings) -> Settings:
    """Fill in the saved Anthropic key, for the commands that need one.

    `Settings.from_env()` only sees `ANTHROPIC_API_KEY`, but the key normally
    lives in the Keychain -- that is where the window saves it. Without this
    the AI pass failed from the terminal with the SDK's own "could not resolve
    authentication method", even though `doctor` reported a key was saved,
    because `doctor` reads the Keychain directly and never built an LLM client.
    The window does the same fill-in; see `create_app` in server.py.

    Only called by the commands that talk to the model, so the other
    subcommands never touch the Keychain.
    """
    if settings.llm.api_key:
        return settings
    from dataclasses import replace

    from .credentials import Credentials

    stored = Credentials().read()
    if not stored:
        return settings
    return replace(settings, llm=replace(settings.llm, api_key=stored))


def _settings_from_args(args: argparse.Namespace) -> Settings:
    settings = Settings.from_env()
    overrides = {}
    for name in (
        "lead_in_ms", "tail_ms", "snap_window_ms", "crossfade_ms",
        "max_pause_s", "target_pause_s",
    ):
        value = getattr(args, name, None)
        if value is not None:
            overrides[name] = value
    if getattr(args, "no_trim_silence", False):
        overrides["trim_silence"] = False
    if overrides:
        settings = settings.with_splice(**overrides)
    if getattr(args, "whisper_model", None):
        from dataclasses import replace

        settings = replace(settings, whisper=replace(settings.whisper, model=args.whisper_model))
    if getattr(args, "loudnorm", False):
        from dataclasses import replace

        settings = replace(settings, loudnorm=True)
    return settings


def _add_splice_args(p: argparse.ArgumentParser) -> None:
    g = p.add_argument_group("splice tuning (PRD section 9)")
    g.add_argument("--lead-in-ms", type=float, help="audio kept before the next kept word")
    g.add_argument("--tail-ms", type=float, help="audio kept after the last kept word")
    g.add_argument("--snap-window-ms", type=float, help="how far a cut point may slide to find silence")
    g.add_argument("--crossfade-ms", type=float, help="equal-power crossfade at each join")
    g.add_argument("--max-pause-s", type=float, help="pauses longer than this get shortened")
    g.add_argument("--target-pause-s", type=float, help="what they get shortened to")
    g.add_argument("--no-trim-silence", action="store_true", help="leave all pauses alone")


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        prog="podcut",
        description="Edit a podcast by editing its transcript.",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog=__doc__,
    )
    p.add_argument("--version", action="version", version=f"podcut {__version__}")
    sub = p.add_subparsers(dest="command", required=True)

    sub.add_parser("doctor", help="check this machine is ready").set_defaults(func=cmd_doctor)

    t = sub.add_parser("transcribe", help="transcribe audio into a new project folder")
    t.add_argument("audio")
    t.add_argument("-p", "--project", help="project folder (default: <name>.podcut)")
    t.add_argument("--whisper-model", help="override the whisper model for this run")
    t.add_argument("--force", action="store_true", help="re-transcribe even if a transcript exists")
    t.set_defaults(func=cmd_transcribe)

    s = sub.add_parser("suggest", help="run the AI pass and add its cuts to the EDL")
    s.add_argument("project")
    s.add_argument("-i", "--instructions", help="instructions for this episode")
    s.add_argument("--instructions-file")
    s.add_argument("--replace-ai", action="store_true",
                   help="drop previous AI cuts instead of adding to them")
    s.set_defaults(func=cmd_suggest)

    r = sub.add_parser("report", help="list what would be cut, and why")
    r.add_argument("project")
    r.add_argument("-v", "--verbose", action="store_true")
    _add_splice_args(r)
    r.set_defaults(func=cmd_report)

    e = sub.add_parser("render", help="export the edited episode")
    e.add_argument("project")
    e.add_argument("-o", "--output", help="output file (.mp3, .wav, .m4a)")
    e.add_argument("--bitrate", type=int, help="MP3 kbps (default: matched to the source)")
    e.add_argument("--wav", action="store_true", help="also write a lossless WAV")
    e.add_argument("--loudnorm", action="store_true", help="normalise to -16 LUFS")
    e.add_argument("--joins", action="store_true", help="also write the joins montage")
    _add_splice_args(e)
    e.set_defaults(func=cmd_render)

    j = sub.add_parser("joins", help="export a montage of every join, for blind listening")
    j.add_argument("project")
    j.add_argument("-o", "--output")
    _add_splice_args(j)
    j.set_defaults(func=cmd_joins)

    v = sub.add_parser("verify", help="confirm the original audio is byte-identical")
    v.add_argument("project")
    v.set_defaults(func=cmd_verify)

    a = sub.add_parser("run", help="transcribe, suggest, report and render in one go")
    a.add_argument("audio")
    a.add_argument("-p", "--project")
    a.add_argument("-i", "--instructions", default="")
    a.add_argument("--instructions-file")
    a.add_argument("-o", "--output")
    a.add_argument("--whisper-model")
    a.add_argument("--bitrate", type=int)
    a.add_argument("--wav", action="store_true")
    a.add_argument("--loudnorm", action="store_true")
    a.add_argument("--joins", action="store_true", default=True)
    a.add_argument("--no-ai", action="store_true", help="skip the AI pass")
    a.add_argument("--replace-ai", action="store_true")
    a.add_argument("--force", action="store_true")
    a.add_argument("-v", "--verbose", action="store_true")
    _add_splice_args(a)
    a.set_defaults(func=cmd_run)

    return p


def main(argv: list[str] | None = None) -> int:
    load_dotenv()
    parser = build_parser()
    args = parser.parse_args(argv)
    try:
        return args.func(args)
    except KeyboardInterrupt:
        say("\ninterrupted")
        return 130
    except Exception as exc:
        say(f"\nerror: {exc}")
        if os.environ.get("PODCUT_TRACEBACK"):
            raise
        say("(set PODCUT_TRACEBACK=1 for the full traceback)")
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
