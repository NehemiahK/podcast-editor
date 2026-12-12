# podcut

Edit a podcast by editing its transcript.

Two ways in, over the same core:

- **A Mac window** — "Podcast Editor". Double-click, drag in an episode, read
  the transcript, select words and cut them, press Save. No Terminal, no
  browser, no localhost URL. This is the one your dad uses. See
  [section 2](#2-the-mac-window).
- **A command line** — `podcut transcribe / suggest / render / verify`, for
  measuring, tuning and debugging. See [section 4](#4-the-commands).

Milestone 1 (the splicing) was built and tuned first, on purpose: it is the
part that decides whether the whole idea works. If the joins are audible, no
amount of UI saves it. They are not — [section 6b](#6b-what-tuning-on-a-real-episode-actually-showed)
has the measurements and the blind listening test.

The guiding rule is built into the structure, not just the docs:

- The AI only ever returns **word id ranges**. It never sees audio and never
  produces audio.
- Deterministic, tested code turns those ranges into cut points, pads them,
  snaps them into silence and crossfades the joins.
- The window adds **no editing logic of its own**. It toggles `enabled` on
  cuts and adds `source: "user"` ones; every decision about where a cut
  actually lands is made in `podcut/cutpoints.py`, where it is tested. The one
  exception is deliberate and is the point of it: when he drags a cut's edge
  by hand, the time he put it at is the answer, and `cutpoints.py` uses it as
  given rather than deriving one — [section 8e](#8e-moving-an-edge-by-hand).
- The original file is copied once, made read-only, hashed, and never written
  to again. `podcut verify` re-hashes it on demand.

---

## 1. Setup

### Sending it to someone

Releases live at
**[github.com/NehemiahK/podcast-editor/releases](https://github.com/NehemiahK/podcast-editor/releases)** —
send the link, or send the zip itself. Either way they download
`PodcastEditor-<version>.zip`, unzip, and double-click **Install Podcast
Editor**. After that first install, new versions arrive as a button inside
the app; section 8b is how to publish one.

To build a release:

```bash
.venv/bin/python scripts/make_release.py
```

That writes `dist/PodcastEditor-<version>.zip` — about 200 KB, because the
models are downloaded during setup rather than shipped. Small enough to
email. Inside it:

```
READ ME FIRST.txt            what to double-click, and the Gatekeeper step
Install Podcast Editor       double-click this
GUIDE.md                     how to use the app
README.md                    this file
install.sh, podcut/, ...     the thing itself
```

The release is built from a **list**, not by excluding things — see
`CONTENTS` in the script. Building by exclusion is one forgotten rule away
from shipping an episode, a transcript or an API key, so a new file has to be
added there on purpose to go out.

The installer needs **nothing on the Mac first**: no Homebrew, no Xcode
command line tools, no Python. It brings its own Python (24 MB, private to
the app) when the Mac has none new enough, and its own ffmpeg comes in with
the Python packages. It installs itself into
`~/Library/Application Support/Podcast Editor`, so the downloaded folder is
disposable afterwards.

**The one thing to warn them about:** macOS quarantines anything downloaded,
so the first double-click is refused with "cannot be opened because it is
from an unidentified developer". The fix is to right-click it and choose
**Open**, which `READ ME FIRST.txt` says in those words. The installer clears
the quarantine flag from the rest of the folder as its first act, so nothing
else trips over it — including the app it builds, which is created on their
Mac and so is never quarantined at all.

### Why this is not a .app you drag to Applications

It is the obvious thing to want, and it would be worse. An app bundle has to
be **signed with an Apple Developer ID and notarised** ($99/year) or macOS
treats it exactly like this zip — except that the escape hatch is harder, not
easier. For an unsigned *script* like the installer, right-click → Open works
on every macOS. For an unsigned *app*, macOS 15 removed that bypass: the user
has to open System Settings, find Privacy & Security, scroll to a message
about the blocked app and click "Open Anyway". That is more steps, in a place
non-technical people do not go, for the same outcome.

So an app bundle is the right answer only together with a paid Developer ID,
and with one the whole question disappears — a signed, notarised app opens on
a double-click with no warning at all. Until then the installer script is the
gentler path, and what it builds *is* a real Mac app: it lands in
`~/Applications`, opens from Spotlight, and has its own window and Dock icon.

### Or, from a terminal

One command, on his Mac:

```bash
./install.sh
```

That installs ffmpeg and Python if they are missing (through Homebrew),
installs the app's packages, downloads the speech model so the first episode
is not a surprise wait, and builds **~/Applications/Podcast Editor.app**. It
takes about ten minutes, most of it the 1.5 GB model download, and it is safe
to run again — it skips whatever is already done.

If Homebrew is not installed it stops and gives you the one line to paste
first. Options: `--skip-model`, `--fast-model`, `--name "Something Else"`,
`--projects ~/Documents/Episodes`.

When it finishes, open **Podcast Editor** from Spotlight. That is the whole
setup. Everything below is for working on the code.

**[GUIDE.md](GUIDE.md) is the page to hand to whoever actually uses it** — how
to open an episode, cut, name the voices, save, and what is normal rather than
broken. No jargon, nothing about Python.
[GUIDE-WEB.md](GUIDE-WEB.md) is the same thing for the hosted version
(section 8c): no install, a passphrase instead, and the finished episode
arrives as a download rather than in the Finder.

### For development

```bash
python3 -m venv .venv
.venv/bin/pip install -e ".[app,dev]"
.venv/bin/podcut doctor
```

`doctor` should end with `Ready.` If something says `MISSING`, section 9 has
the fix. Then run the self-test — it builds a fake 60-second episode, cuts it
and renders it, so you can confirm the machinery works before spending 20
minutes transcribing something real. No API key, no model download:

```bash
.venv/bin/python scripts/selftest.py
```

---

## 2. The Mac window

### Where it comes from

`install.sh` builds it. Open it from Spotlight, or drag it onto the Dock so it
is one click away. Episodes live in **~/Podcast Editor** — one folder each,
holding the original recording, the transcript, the list of cuts and the
finished file.

Rebuild it (`.venv/bin/python scripts/make_mac_app.py`, or just run
`./install.sh` again) if you move the project folder or recreate the virtual
environment: the app is a thin shell around the code where it sits, not a
frozen copy of it. To give it an icon: `--icon some-art.icns`.

### Using it

1. **Drag an episode in**, or click *Choose a file…*.
2. **Wait once** while the words are written out. This takes roughly a third of
   the episode's length — about 25 minutes for a 70-minute show — and only
   happens once per episode. It is all local; nothing is uploaded.
3. **Read the transcript.** Click any word to hear the episode from there. Each
   paragraph says who is talking — click *Speaker 1* once to give that voice a
   real name, and every paragraph of theirs takes it.
4. **Select words and cut them.** Drag across them and press *Cut this*, or the
   Delete key. Cut words stay on screen with a line through them.
5. **Click a crossed-out word** to hear what was cut, or to put it back.
6. **Save edited file…** writes the MP3 into the episode's folder.

The header always shows what you started with, what you would get, and where
the saving came from. Playing the episode plays the *edited* version: it skips
over everything that is cut, so what you hear is what you get.

### Keyboard

| Key | What it does |
|---|---|
| Space | Play / pause |
| Delete | Cut the selected words |
| ⌘Z | Undo |
| ⌘⇧Z | Redo |
| Esc | Clear the selection |

### Three things worth knowing

**Long pauses are tightened automatically.** Any silence over 1.2 s is pulled
back to 0.7 s, whether or not you cut anything. That is why a freshly opened
episode is already a little shorter than the recording. The header says how
much of the saving is that, and how much is your cuts. *Put everything back*
turns off every cut but leaves the pause tightening; to turn that off too,
there is a checkbox under the gear.

**The speaker names are a guess, and a useful one.** They come from the audio,
not from anyone saying a name, so the app is reliable about *how many* voices
there are and occasionally starts a paragraph a few words early or late.
Renaming
a voice is cosmetic in the best way: it changes nothing but what you read, and
it tells the AI pass who you mean when you write "trim the guest's tangent".

**Nothing is destructive.** The original recording is copied once, made
read-only, hashed, and never written to again. Every edit is a line in a list,
undoable, and the export re-reads the original each time. After every save the
app re-hashes the original and tells you it is untouched.

### The AI pass, and the key

Above the transcript is a box: say what should be cut in your own words, press
*Suggest cuts for me*, and a few passages come back highlighted -- with a
reason, a length, and a mark on the strip so they can be found. **They are
suggestions, and nothing is cut.** The episode is the same length afterwards
as before. Clicking one offers *Hear it*, *Cut this* and *Keep it*, and only
the middle one changes anything.

That is a deliberate asymmetry with the second button. *Tidy filler words*
applies itself, because pressing it is the decision and one press puts all 186
of them back together. Dropping whole passages is too big a thing to do on the
model's word, so the passage pass asks. The state is a real one -- `proposed`
on the cut, separate from `enabled` -- so a suggestion he has turned down is
distinguishable from one he has not read yet, and never asks twice.

It needs an Anthropic API key. **He never has to touch a file or a Terminal
for this.** Click the gear, paste the key, press Save — the app checks it
there and then and says in plain words whether it worked. The key goes into
the Mac's Keychain, encrypted alongside every other password on the machine;
it is never written into the project, never shown again (only its last four
characters, so two keys can be told apart) and never passed on a command line
where another program could see it.

Get a key at <https://console.anthropic.com/settings/keys>; the gear's *Where
do I get one?* button opens that page. **Using your own key is fine** — paste
it once while setting up his Mac and he will never see it or need to know it
exists. The spend lands on your account.

The gear also picks how careful the AI should be, with the real cost for the
open episode next to each choice:

| | Per 70-minute episode | |
|---|---|---|
| Quick | about 3¢ | Catches obvious filler, misses subtler repeats |
| **Recommended** | **about 60¢** | The default. Use this unless you have a reason not to |
| Most careful | about $1.20 | Best judgement on what is worth keeping, slower |

Those are measured, on a real 70-minute episode that produced 186 cuts: the
pass billed 110,115 input and 38,525 output tokens. They used to read 1¢, 11¢
and 22¢, which was the estimator talking to itself -- see section 7.

Everything else — writing out the words, cutting, playing, saving — works
without a key and without the internet. With no key saved, the box becomes a
*Set up the AI…* button that opens the gear, rather than hiding itself.

If you would rather not use a key at all, `ANTHROPIC_API_KEY` in the
environment and a signed-in `ant auth login` session are both picked up
automatically; the app says so and leaves them alone rather than offering to
change them.

---

## 3. Running a real episode

One command does everything:

```bash
./scripts/test_episode.sh ~/Desktop/episode-12.mp3 "Remove the part about the weather and the phone ringing at the start"
```

The instructions argument is optional. The standing rules (filler words, false
starts, retakes) always apply.

It prints timings for each stage and finishes by telling you what to listen to.
Everything lands in a folder called `episode-12.podcut/` next to this one:

```
episode-12.podcut/
  original.mp3          the copy, read-only, never modified
  project.json          metadata and the sha256 of the original
  transcript.json       word-level timestamps; immutable
  instructions.txt      what you asked for this episode
  edl.json              the cuts — the only file that changes
  rejections.json       every proposed cut that was refused, and why
  exports/
    episode.mp3         the edited episode
    joins.mp3           every join, for listening to (see below)
```

### The step that actually matters

`exports/joins.mp3` is a montage of **every join in the episode**, each
preceded by a beep and surrounded by 1.5 seconds of context. Listening to that
file takes a couple of minutes instead of 45, and it is the acceptance test
from the PRD: *count the seams you can hear.* The target is fewer than 1 in 20.

If joins sound clipped or rushed, give the words more room:

```bash
.venv/bin/podcut render episode-12.podcut --tail-ms 90 --lead-in-ms 60 --joins
```

If joins click, lengthen the crossfade:

```bash
.venv/bin/podcut render episode-12.podcut --crossfade-ms 25 --joins
```

Once a setting is right, put it in `.env` so it sticks for the command
line; the window keeps its own settings under the gear.

---

## 4. The commands

```
podcut doctor                     check this machine is ready
podcut run EPISODE.mp3            everything, in one go
podcut transcribe EPISODE.mp3     just transcribe, into a project folder
podcut suggest PROJECT -i "..."   just the AI pass
podcut report PROJECT -v          list what would be cut, and why
podcut render PROJECT --joins     export the episode and the joins montage
podcut joins PROJECT              just the joins montage
podcut verify PROJECT             confirm the original is byte-identical

podcut-app                        open the Mac window (what the .app runs)
podcut-app "Episode name"         open it straight into one episode
```

### Scripts

```
scripts/test_episode.sh    whole pipeline on a real episode, with timings
scripts/selftest.py        synthetic end-to-end check; no model, no API key
scripts/join_report.py     measure every join (see section 4b)
scripts/sweep.py           compare section 9 settings side by side
scripts/filler_cuts.py     build an EDL from fillers with no LLM at all
scripts/ab_test.py         blind listening test: real joins against controls
scripts/make_mac_app.py    build ~/Applications/Podcast Editor.app
scripts/get_diarization_models.py   the 36 MB of ONNX for speaker labels
scripts/serve_for_review.py         the window's server on a fixed port
```

`report` is the one to read before rendering. It shows each cut with its
timecode, reason, length and the words it removes, with `[x]` next to any cut
that has been disabled in `edl.json`.

To restore a cut from the command line, open `edl.json`, find it, and change
`"enabled": true` to `false`, then re-run `render`. The window does exactly
this when you click *Put this back* — same file, same field.

---

## 5. How the window is built

```
Podcast Editor.app
  └── python-gui                 a signed copy of the framework's Python stub,
                                 so macOS calls the app "Podcast Editor" and
                                 not "Python"
        └── podcut/app.py        pywebview window (WKWebView)
              ├── podcut/server.py   FastAPI on 127.0.0.1, random port, in a thread
              └── podcut/web/        the page: index.html, app.css, app.js
```

There is no browser and no URL. The window is a real Mac window; the HTTP
server exists only because a WKWebView needs something to talk to, and it is
bound to the loopback interface on a port the OS hands out at launch.

A few decisions behind it:

**The page never computes an edit.** Every editing endpoint returns the *whole*
recomputed plan — the cuts, the removals in seconds, the resulting length, the
undo state — so the page only ever renders what Python decided. That is what
keeps "the AI decides what to cut, tested code decides where" true once there
is a UI involved.

**Undo lives in the core, not the page** (`podcut/history.py`). It snapshots
the EDL around each change, so undo works the same from the window, a future
UI, or a script.

**The loudness envelope is cached** (`envelope.npz`, ~3 MB for 70 minutes).
Every keystroke re-plans the edit, and planning needs the envelope to snap cut
points into quiet moments. Re-deriving it each time is impossible; re-reading
3 MB is free. If the file is missing or corrupt it is rebuilt on open — about a
second, streamed off disk, and then cached. Only if that fails too (the source
file has been moved) does the planner fall back to clamp-only placement:
slightly worse joins, never a crash.

**Previews decode only what they need.** Auditioning a join decodes the 1.5 s
either side of it, not the episode, so it is instant on a 70-minute file. The
same is true of the join montage and of the export itself (section 6): nothing
in the app ever holds a whole episode.

**Audio is served with HTTP Range support**, or the `<audio>` element could not
seek: without it, clicking a word 50 minutes in would download 50 minutes
first.

**Failures are translated.** `friendly_error()` turns
`Error code: 401 - {'type': 'authentication_error'...}` into "The AI key was
rejected. Check ANTHROPIC_API_KEY and try again." The raw text stays on the job
for debugging.

---

## 6. How the splicing works (PRD section 9)

For each cut, in order:

1. **Bounds.** Find the last kept word before the cut and the first kept word
   after it. Every subsequent step is clamped to that range, so a cut can never
   eat into a word being kept. This is a hard guarantee, not a heuristic.
2. **Padding.** Keep `tail_ms` (60 ms) after the last kept word and
   `lead_in_ms` (40 ms) before the next one. Whisper's word-end timestamps land
   slightly early and its word-starts slightly late; this padding is what saves
   the final consonant and the breath before the next word. In a gap too tight
   for the full padding, both sides scale down proportionally rather than the
   cut being refused.
3. **Snap.** Move each cut point to the quietest moment within
   `snap_window_ms` (±80 ms), using a 5 ms-hop RMS envelope, so the join lands
   in silence instead of mid-vowel.
4. **Crossfade.** An equal-power (not linear) crossfade of `crossfade_ms`
   (15 ms) at every join. Equal power because a linear crossfade dips about
   3 dB in the middle, which is audible on speech as a dropout.

The crossfade is built out of the audio being **discarded** — the 15 ms just
after the kept part, faded out, summed with the 15 ms just before the next kept
part, faded in. So every sample you meant to keep survives bit-for-bit, and
there is still a continuous fade across the seam. The cost is that each join
adds 15 ms to the output, which the duration maths accounts for.

**Silence trimming** is separate: any pause longer than `max_pause_s` (1.2 s) is
shortened to `target_pause_s` (0.7 s) by removing the **middle** of it, which
leaves the breath at the end of one sentence and before the next intact. Dead
air at the very start and end is trimmed to 0.5 s.

Everything here is lossless until the final encode: the source is decoded to
float PCM once, edited, and encoded once — no intermediate file, so nothing is
quantised on the way. Sample rate and channel count are preserved; MP3 bitrate is matched to the source and clamped to 128–192 kbps.
`--loudnorm` runs a two-pass ffmpeg `loudnorm` to −16 LUFS.

**The export never loads the episode, and never stages it.** Cuts are made in
time order, so one forward pass over the file is enough: read the parts being
kept, skip the parts being removed, and pipe each chunk straight into the
encoder (`podcut/pcm.py`, `splice.render_stream`, `export.export_stream`). One
ffmpeg invocation takes several outputs, so asking for the MP3 and the WAV
together costs one render, not two. The audio buffers are a couple of megabytes whatever
the episode's length — against roughly 1.6 GB for a 70-minute file held as
float32, and more while the rendered copy existed alongside the source.
Measured end to end on a 68-minute episode with 70 cuts, exporting to a
loudness-normalised MP3:

| | Peak memory | Time |
|---|---|---|
| Decode-then-splice in memory | 3.20 GB | 316 s |
| Streamed | **0.16 GB** | 300 s |

The two produced the same MP3, byte for byte. On this 8 GB Mac the first one
pushed 2.5 GB into swap to do it.

The crossfade still works, because both halves of the bridge sit inside the
removed span and the stream hands them over in order: the tail right after the
cut, then the head right before the next kept region.

Normalising costs a second pass over the source, because `loudnorm` has to
measure the whole episode before it can apply one gain to it. Reading the
source again is cheaper than writing 1.2 GB of scratch WAV and reading it back
— and it ends the one place where the pipeline quantised the audio twice, since
the encoder now sees the float render rather than a 24-bit copy of it.

There are two renderers and they agree sample for sample: `render` for audio
already in memory (previews, the join montage) and `render_stream` for a full
export. The self-test renders both ways and compares the files byte for byte,
and `tests/test_stream.py` does the same across stereo, no crossfade, a
crossfade longer than the gap it has to fit in, a cut at the very start, a cut
running to the end, and three different chunk sizes. On the real 10-minute
excerpt the exported WAV is byte-identical to the one the in-memory path
produced. The MP3 is not quite: it is now encoded from the float render instead
of from a 24-bit intermediate, so LAME makes a slightly different choice here
and there. Measured against the lossless render, both MP3s sit at −46.3 dBFS
RMS error — that is just MP3 at this bitrate — and they differ from each other
at −61.9 dBFS, 15 dB below the encoder's own noise.

---

## 6b. What tuning on a real episode actually showed

Milestone 1 exists to tune section 9 on real audio before any UI is built.
Here is what a 10-minute excerpt of a real unedited episode (1,562 words, 9
cuts, 18 joins) produced. The tools are `scripts/join_report.py` (measure every
join) and `scripts/sweep.py` (compare settings without re-decoding).

**Three findings changed the code.**

**1. The PRD's ±80 ms snap window is too narrow.** In fluent speech there is
often no silence within 80 ms of a word boundary — the words run together. At
±80 ms, 22% of cut points wanted to move further than allowed and one join in
18 exceeded any sample step present in the source. At **±250 ms, none did**,
and cut points landed markedly quieter. The default is now 250 ms. It is safe
at any width because every cut point is clamped to the neighbouring kept words
(`cut_bounds`), so a wider window can never clip speech.

**2. Silence trims were never snapped — and they were the worst joins in the
file.** Word cuts were snapped to a quiet point; pause trims were computed from
word timestamps alone and spliced blindly. A "pause" in real speech is not
digital silence: it holds breath, room tone and the tail of the last word. The
two worst joins in the episode were both pause trims. Snapping them the same
way as word cuts took the worst join from 1.61× to 0.53×.

**3. A wider snap window used to skip more cuts.** Snapping moves the start
later and the end earlier, so a wide window could shrink a cut below the
minimum and it was dropped — meaning a *better* setting produced *fewer* edits.
It now falls back to the unsnapped points: a cut at a slightly louder point
beats no cut at all, because a skipped cut makes the exported audio disagree
with what the EDL and the review screen say is being removed.

**Measured result after all three fixes**, on that episode:

| | ±80 ms (PRD) | ±250 ms (now) |
| --- | --- | --- |
| worst step at a join | 1.36× | **0.53×** |
| joins exceeding anything in the source | 1 of 18 | **0 of 18** |
| cut-point loudness (median percentile) | 24.9 | **16.1** |
| snap hitting its limit | 22% | **6%** |
| cuts skipped | 0 | **0** |

"Worst step" is the largest sample-to-sample jump at any seam, measured against
the source's own 99.9th-percentile jump. Below 1.0 means no seam is more abrupt
than something the recording already contains — the objective proxy for "no
clicks". The subjective test is still the real one: listen to
`exports/joins.mp3`.

**One finding did not change the code, but changes the plan.** That speaker
used exactly **one** filler word in ten minutes. The PRD assumes filler removal
is the main win; for this speaker it is worth about half a second. The value is
instead in instruction-driven cuts ("remove the part about the weather") and in
silence trimming, which accounted for 9 of the 18 joins and most of the 18
seconds saved. Worth confirming across a few more episodes before weighting the
standing rules toward filler removal.

**And one warning about heuristics.** `scripts/filler_cuts.py` originally
treated any doubled word as a stumble. On the real episode it proposed cutting
`"Wait, wait, wait, wait, wait, wait"` — emphatic speech, not a stumble, and
cutting it would change what the speaker is recorded as saying. It now leaves
runs of three or more alone. That trade is deliberate and it is lossy in the
other direction too: `"you're you're you're"` is a genuine stumble and is now
also left in. Telling emphasis from stumbling needs context a word list does
not have, which is the clearest argument in this whole exercise for the LLM
pass earning its cost.

---

## 7. How the AI pass works (PRD section 8)

The transcript is chunked into ~3,000-word windows with a 200-word overlap. Each
window is sent as numbered words:

```
[1023] so [1024] um [1025] what [1026] I [1027] wanted
```

together with the standing rules and your episode instructions. The shape is
enforced by the API rather than by parsing prose — through structured outputs
(`output_config.format`), which replaced a forced tool call: the current
models answer `tool_choice` of `"tool"` or `"any"` with a 400, and plain
`"auto"` would be no guarantee the tool was called at all. The cuts arrive as
JSON in a text block:

```json
{"cuts": [{"start_word_id": 1024, "end_word_id": 1024,
           "reason": "filler", "note": "filler 'um'"}]}
```

Then — and this is the important part — **nothing the model says is trusted**.
Every proposed cut goes through `validate_cuts`, which rejects any cut that:

- names a word id the transcript does not have (the classic failure: the model
  extrapolating ids it was never shown),
- runs backwards,
- carries a reason outside `filler | retake | instruction | other`,
- overlaps a cut already accepted,
- is longer than `PODCUT_MAX_CUT_SECONDS` (180 s) **unless** its reason is
  `instruction`, since "remove the part about the weather" legitimately removes
  minutes.

Rejections are written to `rejections.json` with a code and an explanation,
never silently dropped. A malformed response is handed back to the model with
the specific error, up to 2 retries, then logged and skipped. One bad cut in a
batch never discards the good ones.

Duplicate proposals from the overlapping windows are merged, and so are
adjacent cuts, so cutting two neighbouring filler words produces **one** join
rather than two.

The standing rules live in `podcut/config.py` as `DEFAULT_STANDING_RULES`, or
point `PODCUT_STANDING_RULES_FILE` at a text file. They already include a rule
about Hebrew words — see below.

### What it costs, and how the estimate got it wrong

The window quotes a price before he presses the button. For a long time it
quoted **12¢ for a pass that billed 61¢** — five times under, always in the
expensive direction. Both halves of `estimate_usage` were wrong, and neither
could have been caught without billing a real episode.

**Input.** `CHARS_PER_TOKEN` was 3.4, which is about right for English prose
and nothing like right for this prompt. Every word goes over as `[1023] word`,
and a four-digit id is several tokens on its own, so the real figure is **1.5**
— measured at 1.51 on the 70-minute episode and 1.94 on a 50-second clip. The
system prompt was also left out of the count entirely, though it is billed with
every chunk.

**Output.** This was the bigger error: `OUTPUT_TOKENS_PER_CHUNK = 700`, a
constant, against a measured **9,631 per chunk**. Output is not per-chunk at
all. The model writes one JSON object per cut, so it grows with how much there
is to cut — 186 cuts on that episode. It is now `max(words x 4.0, chunks x
1500)`: per-word because that is what it tracks, with a floor because a short
clip is mostly scaffolding and a dense run of cuts, and the per-word figure
alone under-reads it.

Against the two real runs the estimate now comes out 9% and 12% high, which is
the direction it should err:

| | words | billed | quoted before | quoted now |
|---|---|---|---|---|
| 70-minute episode | 11,001 | $0.61 | $0.12 | $0.66 |
| 50-second clip | 152 | $0.019 | $0.004 | $0.021 |

Two numbers from one episode is not a calibration, and the per-cut rate is the
part most likely to move: a tighter edit writes less. If the quoted figure
drifts again, that is the term to re-measure.

---

## 8. Decisions I made, and where they differ from the PRD

Four things are worth your attention.

**Language: English with Hebrew mixed in.** Transcription runs with
`language=en` on a **multilingual** model. Hebrew words will come back
transliterated or approximated. That is fine for this tool, because the
splicer only needs the *timing* of each word, and your dad will recognise his
own words in the review screen. It does mean the AI pass must not treat an
odd-looking word as a transcription error, so there is an explicit standing
rule telling it to leave unrecognised words alone. Do **not** switch to an
`.en` model (`medium.en`, `distil-large-v3`): they are English-only and will
mangle the Hebrew far worse. Put recurring Hebrew words and guest names in
`PODCUT_INITIAL_PROMPT` and Whisper will spell them better.

**WhisperX is not used; faster-whisper's native word timestamps are.** The PRD
specifies WhisperX with forced alignment. I did not ship it, for two reasons:
WhisperX pulls in torch and pyannote, which is a heavy install on a machine
that is supposed to be set up by a non-expert; and the RMS snap in step 3 above
is the real defence against timestamp jitter, since it fixes a cut point landing
40 ms off far more cheaply than re-aligning the whole transcript. The
transcriber is a pluggable backend, so an alignment pass can be added as a
post-step without touching anything else. **Tune section 9 on a real episode
first** — if joins are still audible after padding and snapping are dialled in,
that is the evidence that alignment is needed, and it goes in then.

**Transcription on the CPU does not hit the under-10-minutes target; the GPU
does.** This subsection is the CPU search, kept because it is what led to the
GPU backend below, which is now the default and does hit the target. Measured
on an M1 with `medium`, `cpu`, `int8`, on a real 10-minute excerpt: **2.5x
realtime**, so a 45-minute episode takes about 18 minutes and a 70-minute one
about 28.

I went looking for the speed-up and most of the obvious candidates do not
exist. Measured on the same machine and audio:

| | xRT | 70-min episode | words shared with the default | median boundary drift |
| --- | --- | --- | --- | --- |
| `medium`, beam 5 *(default)* | 2.5 | 28 min | — | — |
| `medium`, beam 1 | 3.6 | 20 min | 92% | 20 ms |
| `distil-large-v3.5`, beam 1 | 5.7 | 12 min | 91% | 100 ms |
| `small`, beam 1 | 10.2 | 7 min | 90% | 140 ms |
| `large-v3-turbo`, beam 1 | 3.3 | 21 min | — | — |
| `medium`, beam 1, batched | 3.3 | 21 min | — | — |

Two of those deserve comment. **`large-v3-turbo` is not faster here**, despite
being the obvious candidate: its decoder is tiny but its encoder is large-v3's,
and on a CPU the encoder is the bill. (On the GPU that reverses completely and
it becomes the fastest thing measured, though not the default — see the
whisper.cpp subsection below.
"Not faster" was true of the CPU and only of the CPU, and reading it as a fact
about the model cost this project several weeks of 28-minute transcriptions.) **Batched inference does not help
either** — it is a GPU optimisation; on CPU the cores are already saturated by
one stream.

What *did* help was free: **use the performance cores and only those.** With
all eight cores the same job ran at 2.0x against 3.7x on the four fast ones —
the fast cores end up waiting on the slow ones at every layer boundary.
CTranslate2's default is 4 threads whatever the machine, so podcut now detects
the performance-core count (`sysctl hw.perflevel0.physicalcpu`) and passes it.
No effect on this M1, which has exactly four; a real gain on an M3 Pro, which
has six.

Everything else is a trade, and the drift column is why the defaults did not
move — but not for the reason I expected. Cut points are built from word
boundaries, so a boundary landing 140 ms late ought to be a cut landing 140 ms
late. It mostly is not, because the snap to the quietest moment within ±250 ms
rescues it. I re-applied the same nine cuts to each transcript (matched by
time, not by word id) and measured the joins:

| | cut landed at | loudest cut point | worst step at a seam |
| --- | --- | --- | --- |
| `medium`, beam 5 *(default)* | 15th %ile | 82nd %ile | 0.53x |
| `medium`, beam 1 | 10th %ile | 82nd %ile | 0.53x |
| `small`, beam 1 | 15th %ile | 88th %ile | **0.97x** |

"Cut landed at" is where the cut point sits in the episode's own loudness
distribution — low means it found silence. "Worst step" is the biggest
sample-to-sample jump at any seam, against the source's own 99.9th percentile;
above 1.0 is a discontinuity the source never had, which is a click.

So snapping does its job: `small`'s cut points land in silence just as reliably
as the default's. What it costs is headroom — the worst seam goes from 0.53x to
0.97x, still inside bounds but with half the margin gone. On this episode that
is inaudible; on an episode with less silence to snap into it is where clicks
would start.

Beam 1 is a different case: its joins are indistinguishable from the default's
(0.53x, same worst cut point). The reason it is not the default is the other
column — it changes 8% of the words, and the transcript is the thing he reads
and edits. Saving 8 of 28 minutes is not worth a worse transcript.

So `medium`/beam 5 stays the CPU backend's default, and the faster CPU options
are one environment variable away:

```bash
PODCUT_WHISPER_MODEL=small podcut transcribe episode.m4a    # 7 min, rougher seams
PODCUT_BEAM_SIZE=1 podcut transcribe episode.m4a            # 20 min
PODCUT_CPU_THREADS=6 podcut transcribe episode.m4a          # if you know better
```

Since the wait is real either way, the window now says how long is left
("transcribing 4:32 — about 18 minutes left"), extrapolated from the rate so
far. A twenty-minute wait you can see the end of is a different thing from a
twenty-minute wait that might be a hang.

CTranslate2 also has an experimental Metal backend (`PODCUT_DEVICE=mps`), but
it only supports `float32` — four times the memory traffic of `int8` — and
measured on that M1 it was **slower**, at 1.0x realtime. So CPU is the default.
It is worth re-measuring on an M2/M3/M4, where the GPU is much stronger
relative to the CPU; `podcut doctor` and the transcribe output both print which
device and compute type were actually used.

**faster-whisper with `large-v3-turbo` is the default. whisper.cpp is
faster and more faithful and is still not the default, because its word
timestamps cannot be cut on.** That reversal is the subject of the second half
of this subsection; the speed and faithfulness measurements below are
unchanged and still the reason whisper.cpp is worth keeping as an option. All
of these are the same 10-minute excerpt on the same M1:

| backend and model | speed | a 70-minute episode | words | repetitions kept | worst seam step |
|---|---|---|---|---|---|
| faster-whisper `medium`, beam 5 | 2.47x | 28.3 min | 1562 | 9 | 0.30 |
| whisper.cpp `medium`, beam 5 (Metal) | 5.66x | 12.4 min | 1495 | 9 | 0.37 |
| whisper.cpp `medium`, greedy (Metal) | 5.90x | 11.9 min | 1487 | — | 0.37 |
| **whisper.cpp `large-v3-turbo`, beam 5 (Metal)** *(fast, unusable timings)* | **7.80x** | **9.0 min** | **1699** | **38** | **0.33** |

Three things to read out of that table.

**The speed target is met, by the backend that is not the default.** 9.0
minutes for a 70-minute episode, against the PRD's under-10. Beam search costs
almost nothing on the GPU, so there is no reason to drop to greedy, and the
model loads in 1.2s once the weights are on disk. The default gives this up:
see "the timestamps are the whole problem" below.

**The faithfulness went the right way too, which is the surprising part.**
`large-v3-turbo` writes down **38 immediate word repetitions where
faster-whisper/`medium` found 9** — four times as many — plus 40 fillers
against 1, and 1699 words against 1562 (170 words a minute of transcript
against 156). More words, and the extra ones are the stutters:

The same three seconds of the same recording, through each of them:

```
faster-whisper medium:      ... in the guitar case and and greet the
                            Individual and this is who he was ...
whisper.cpp medium:         ... in the guitar case and greet the individual.
                            And this is who he was.
whisper.cpp large-v3-turbo: ... in the guitar case and and greet the
                            individual and this is who he was ...
```

The middle one reads better. It reads better because the stutter is gone --
and the stutter is the thing the app is for.

I checked those 38 against the obvious failure mode, because large models do
get stuck in repetition loops and a loop would look exactly like a stutter to
a counter. They are real: 38 are plain doublings surrounded by normal speech
("he he went to Poland", "and and greet the individual", "i i think", "um
um"), only 5 are runs of three or more (and `medium` had three of those too,
including a `wait` seven long), and no stretch of audio went missing — the
longest wordless gap in the whole excerpt is 0.8s. A loop eats audio; this
did not.

**Why whisper.cpp was kept off the default for a while, and why that was
right at the time.** Measured with `medium`, whisper.cpp tidied the speech
up: 9 immediate repetitions against faster-whisper's 19 on the same audio,
and it punctuated and capitalised while it was at it. This app exists to cut
false starts, and **the AI pass cannot propose cutting a stutter it cannot
see**, so a transcript that silently cleans up the speech is the one kind of
inaccuracy that costs this project its main feature. The slower backend stayed
the default on that evidence. The evidence was sound and the conclusion was
wrong, because the tidying was `medium`'s doing and not the backend's — and
the test that would have separated the two was simply not run until later.
`podcut/config.py` carries that story next to the default so nobody re-derives
it.

**And then the timestamps turned out to be the whole problem.** Everything
above is about which words get written down. None of it is about *where* they
are, and that is what a cut is made of.

whisper.cpp does not mark where words are. It tiles them: each word's span
runs to the start of the next, so the pauses get swallowed into whichever word
precedes them and every boundary drifts by the accumulated silence. On a
50-second sample it reported **7 gaps wider than 50ms between 151 word
boundaries, where faster-whisper reported 35**. By the fourth word the error
was 0.5s:

| word | really | whisper.cpp | faster-whisper |
|---|---|---|---|
| `show.` | 0.90–1.26 | 0.87–1.28 | 0.90–1.26 |
| `Today,` | 1.56–1.90 | 1.28–1.79 | 1.56–1.90 |
| `um,` | 2.16–2.46 | 1.79–2.21 | 2.16–2.46 |
| `we're` | 2.70–3.00 | 2.21–2.43 | 2.70–3.00 |

It also emits degenerate spans — that second `um` came back 0.05s long where
it really runs 0.30s.

**What that does to an edit.** The AI pass proposed 11 cuts on that sample and
they were all correct as *decisions*. Five of the eleven then removed the wrong
audio: the `um` at 0:02 survived and the tail of `Today,` was clipped instead,
`But, but` lost the middle of the first `but` and kept both, and three more
fillers stayed audible. The six that worked were all multi-word cuts, wide
enough to absorb the drift. **Single-word filler cuts are the most common edit
this app makes, and they are exactly the case that fails.** Removing the wrong
0.3s is worse than removing nothing, because it clips a real word.

The way to catch this is to re-transcribe the export and read it back. Nothing
else does: the plan looks right, the report reads right, the seam does not
click, and the file is the right length.

**The earlier measurement saw this and scored it against the wrong thing.**
The paragraph that used to sit here recorded that "100% of its word-to-word
gaps are exactly zero against 90%", called it coarseness, and concluded it did
not reach anything that mattered — because the metric was seam quality, worst
step 0.33 against 0.30, where 1.0 is where the splice would create a click the
source never had. That conclusion was right about seams and silent about
placement. The envelope snap finds a quiet point near wherever it is pointed,
so a badly placed cut still joins cleanly. A clean join in the wrong place is
the failure this app is supposed to be incapable of.

**Enabling whisper.cpp's DTW alignment does not fix it from here.**
pywhispercpp 1.5.1 does expose it — `dtw_token_timestamps` with
`dtw_aheads_preset=WHISPER_AHEADS_LARGE_V3_TURBO` — and switching it on
returns byte-identical timings. DTW writes a per-token `t_dtw`, while the
pieces `transcribe()` hands back carry their segment's `t0`/`t1`. Reaching it
means walking `whisper_full_get_token_data` through the raw C API and mapping
tokens back to words. That is the route to having both speed and placement,
and it is unbuilt; `whisper_token_data` does carry `t_dtw`, so it is a day's
work rather than a dead end.

**What the default costs.** faster-whisper on `large-v3-turbo` ran the same
sample at 3.0x realtime against whisper.cpp's 6.6x — about 23 minutes for a
70-minute episode instead of 10 — and found the same 152 words, stutters
included. Re-transcribing its export shows every filler gone and nothing else
touched. Both backends now default to `large-v3-turbo`: `medium` is cheaper on
a CPU and writes down about half the stutters, which is the one inaccuracy
this project cannot absorb. `PODCUT_WHISPER_MODEL` still overrides.

The fast backend is still there for a rough pass, with the placement caveat
attached — `podcut doctor` prints the warning whenever it is selected:

```bash
PODCUT_ASR_BACKEND=whisper.cpp
```

Its weights are 1.51 GB in ggml format; `./install.sh --fast-model` fetches
them alongside the default's. `podcut doctor` prints which backend and which
weights are actually in use, and treats only the configured one as required.

**The lesson, since this is the second time.** The speaker-diarization
threshold nearly got "fixed" on synthetic `say` audio that behaved the
opposite way to real speech. This one is the mirror image: a real measurement,
correctly taken, scored against a metric that could not see the defect. Both
come down to the same missing step — check the output, not the plan. For
cutting that means re-transcribing the export; the words either went away or
they did not.

**And a third time, in the tests.** The handover bug in section 8 sat behind
nine fixtures built from twelve words called `w0`…`w11`, with no punctuation
and no pauses. Not one of them could have caught it, because the thing that
was broken — aiming at punctuation that the fixture did not contain — had
nothing to fail against. Two of them had gone further and pinned the broken
behaviour in place as an assertion. Synthetic *input* is the same trap as
synthetic audio: if the fixture does not have the property the code is
supposed to exploit, the test passes for the wrong reason. The fixtures now
carry full stops.

On a CUDA box, set `PODCUT_DEVICE=cuda` and `PODCUT_COMPUTE_TYPE=float16` and
the PRD's target is comfortable.

**Speaker labels are here, and this is what they cost.** The show has guests,
so the transcript says who is talking. Three things are worth knowing.

*The obvious library is the wrong one.* `pyannote.audio` needs a Hugging Face
account, a token, and accepting gated terms on two models, and it pulls in
torch — about 2.5 GB. That undoes the one-command install. `sherpa-onnx` runs
the same pyannote segmentation model exported to ONNX, plus a WeSpeaker
embedding model: **36 MB, no token, no torch**. `scripts/get_diarization_models.py`
fetches both and refuses anything whose SHA-256 does not match.

*The speaker count has to be pinned down, not guessed.* sherpa-onnx's own
example uses a clustering threshold of 0.5. On the real excerpt that found
**fourteen** speakers in a two-person interview:

| clustering | speakers found | how the time divides |
|---|---|---|
| threshold 0.5 (the example's) | 14 | 23%, 16%, 13%, 13%, 8%, … |
| threshold 0.7 | 5 | 38%, 23%, 20%, 15%, 5% |
| **threshold 0.9 (the default here)** | **2** | **52%, 48%** |
| told there are exactly 2 | 2 | 52%, 48% — turn for turn identical |

So 0.9 is the default, and `PODCUT_SPEAKERS=2` is there for an episode where
he knows the number and wants it fixed.

That default is tuned, not universal, and the environment variable was no use
to the person actually editing — so the number is now in the window. The
episode's detail line carries a **"2 voices"** button (or **"no speaker
labels"** when it found none), and clicking it asks how many people talk.
`POST /api/projects/{name}/relabel` then re-runs **labelling only**: word
ids, text and timings are untouched, so nothing already cut moves and there
is no second transcription to sit through. The number is remembered in
`project.json`, so it survives a reload and a re-transcribe.

The control had to live in the detail line rather than on a speaker tag,
because the failure it exists to fix is the one where there are no speaker
tags: when everything collapses into a single voice the transcript renders
none at all, leaving nothing to click.

Worth knowing if you ever retune the threshold: **synthetic speech is not a
valid test for this.** Two macOS `say` voices, which are obviously different
to a listener, come out at 1 voice at threshold 0.9 and 3 at 0.5 — the
opposite direction from the real episode above. Told "2", the same file is
labelled turn for turn perfectly. Tune on real recordings only.

*And then the default stopped being a default.* Everything above tunes the
guess. Two later results say the guess is not worth tuning:

| material | people actually talking | found at threshold 0.9 |
|---|---|---|
| the excerpt the table above was tuned on | 2 | 2 ✓ |
| the same interview, all 70 minutes | 2 | **3** |
| a 50-second two-person clip | 2 | **1** |

The 70-minute result had been sitting in plain sight: `speakers.json` for
that episode reads `{"3": "Speaker 1"}` — the editor renaming Speaker 3 to
match Speaker 1, which is a person saying by hand "these two are the same
voice". The failure was already being worked around before it was noticed.

The two misses go in opposite directions, which is what settles it. On the
50-second clip the thresholds that give the right answer are 0.70–0.80;
below 0.65 it finds three, at 0.85 and above it finds one. The full
interview needs a value at the other end. There is no setting that is right
for both, so there is nothing to tune — one value cannot serve material that
disagrees about which way it is wrong.

So the count is no longer guessed. **Importing an episode asks how many
people are talking, with 2 filled in**, and the number goes to the diarizer
with the transcription request. "Work it out itself" is still there for
anyone who wants the old behaviour, and the **"N voices — change"** control
still re-labels afterwards without re-transcribing.

Asking is not a retreat to a dialog box. It is the one question the person
editing can always answer — he knows who was in the room, and he does not
know what a clustering threshold is — and it is asked once, at the only
moment when the answer is already in his head.

*The handovers are the hard part, and whisper is the reason.* The model says
who is talking to within a few hundred milliseconds, which is not good enough
to land between two words — so a sentence would come out split as "whether it
was pre" from one voice and "-concert" from the other. The fix is the same one
the cut points use: snap to a boundary that means something. Except there is
almost nothing to snap to, which took measuring to find out:

```
1562 words in the excerpt. Gaps between consecutive words:
  exactly 0ms:  1411   (90%)
  over  100ms:   114   (7%)
  over  400ms:    49   (3%)
```

**Whisper gives words contiguous times inside a sentence.** It does not mark
the pauses between them, so nine tenths of the word boundaries are not
boundaries at all. What it does mark is where each sentence starts. Snapping
each handover to the nearest sentence start within 1.2s:

| | handovers landing at a sentence start |
|---|---|
| straight from the model | 8 of 36 |
| snapped | **20 of 36** |

And a segment is only broken in two when both halves are at least four words
(`MIN_SPLIT_WORDS`), because most label disagreements inside one are the
boundary being approximate rather than two people. Before that rule,
"Do you think that was done primarily through the accessibility of his music
or through / the storytelling?" came out as two speakers; after it, it is one
question from one person.

**That table is measuring the wrong thing, and the 70-minute episode showed
it.** "The nearest sentence start" was implemented as the nearest *whisper
segment* start. Those are not sentences: the real episode has 1085 segments
against 349 sentences, and most of them do not fall at the end of one. So the
snapping was aiming at the wrong targets, and worse, aiming at them inside a
1.2-second window when a sentence here is 12 words and about ten seconds long.
It could not reach a real boundary even when one existed.

The symptom was visible in the transcript the whole time — 135 of 231
handovers split a phrase that plainly continues:

```
…the director and the editors are going to || decide what fits in and what doesn't…
…for the risk audience you know we'll try || to get the funding ready for them…
```

That is one person, labelled as two. What misled me was measuring `_snap`
against the targets it had rather than against the audio: it was finding 26%
of an available 29%, which reads like a component at its ceiling. It was, and
the ceiling was the bug.

Two changes, in `sentence_starts` and `_settle`. Snap to real punctuation, and
settle each sentence onto the voice that holds it — with no window at all,
since a window is what made this unfixable. A gap over 200ms counts as a
boundary too, so a change of voice the audio actually corroborates survives
however short it is.

| on the 70-minute episode | shipped in 0.3.0 | now |
|---|---|---|
| handovers at a full stop | 25% | **39%** |
| at a full stop or a pause | 39% | **65%** |
| splitting a continuing phrase | 135 of 231 (58%) | **66 of 191 (34%)** |
| handovers the audio corroborates, kept | — | **95%** |
| words relabelled from the model | — | 2.9% |

`MIN_RUN_WORDS = 10` is the one number here that is a judgement, so it was
measured rather than picked. The model proposes 234 runs of a single voice;
43 are under ten words, and only **4 of those 43** are bounded by a full stop
or a pause at both ends. The rest read like this:

```
…it makes a tremendous ratio and when that that || is || frustrated it's clearly…
```

A one-word change of voice mid-phrase. Absorbing them is right. Fourteen
would score better again (30% splitting a phrase) but starts destroying
handovers the audio supports, dropping from 95% to 91% — so ten is where it
stops.

`MIN_SENTENCE_WORDS = 4` is deliberately a second, separate threshold.
Sharing one would have switched settling off for half the episode, because
the median sentence is 12 words and ten of those were needed for the run
test. Three words split two-and-one is still no evidence of anything, which
is a flaw this had in its first version — `_collapse` kept merging until one
voice was left, overruling the model where there was nothing to go on.

Checking for a constant offset was worth doing and found nothing: shifting
every turn from −1s to +1s in quarter-second steps, zero is already the best
alignment. The remaining errors are the model's own, not a clock problem.

*What it costs.* 9.7x realtime on the four performance cores, so about **7
minutes for a 70-minute episode**, on top of the 28 for transcription. It runs
in the same import, after the words, and the progress bar says which stage it
is in.

*What it is not allowed to do.* Diarization never affects where a cut lands —
a label is a label, and the splicing maths does not read it. A missing model,
a corrupt one, or a crash inside onnxruntime costs the labels and nothing
else: `transcribe_and_label` catches it and the import finishes without them.
An episode he can edit without knowing who said what beats an import that
failed.

*Names.* The transcript stores positional labels forever — "Speaker 1" is
whoever talks most — and the real names live in `speakers.json` beside it.
Clicking a name in the window renames every paragraph of that voice without
rewriting a single word of the transcript, which the data model says is
immutable once transcribed. The names also go into the AI prompt with a talk-
time legend, so "cut where Dave rambles" and "trim the guest's tangent" have
something to attach to.

---

## 8b. Sending him a fix: the self-updater

The gap this closes is not technical. If a fix means "download this,
double-click that, and do it in the right order", it does not reach someone
non-technical and they keep the broken version. So the app checks on launch
and offers a button: **Version 0.2.0 is available — Update**. He clicks it,
waits a few seconds, the window reopens, done.

### Setting it up, once

**This is already done.** The key lives at `~/.podcast-editor-signing-key`
(mode 0600, outside the project so it can never be shipped), its public half
is in `PUBLIC_KEY_HEX`, and `DEFAULT_FEED_URL` points at the repository's
`releases/latest/download/latest.json`, which always resolves to the newest
release and so never needs editing. Kept here for the next time, or for
anyone rebuilding this from scratch:

```bash
.venv/bin/python scripts/make_signing_key.py
```

That writes the private key and prints the public half to paste into
`PUBLIC_KEY_HEX`. **Updates can only be accepted by a copy that already
carries the key**, so it has to happen before the first build you send.

Back the private key up offline. Losing it does not break an existing
install, but it does mean no further updates can be published to it.

### Publishing one

```bash
.venv/bin/python scripts/make_release.py
```

```bash
.venv/bin/python scripts/publish_update.py --url "https://github.com/NehemiahK/podcast-editor/releases/download/v0.2.0/PodcastEditor-0.2.0.zip" --notes "Import is three times faster."
```

```bash
gh release create v0.2.0 dist/PodcastEditor-0.2.0.zip --title 0.2.0 --notes "Import is three times faster." && gh release upload v0.2.0 dist/latest.json
```

The zip goes up first and `latest.json` second, in that order: the moment
`latest.json` is readable, every installed copy offers the update and goes
looking for the zip. Bump `__version__` in `podcut/__init__.py` and `version`
in `pyproject.toml` together before building; `publish_update.py` reads the
first one.

`publish_update.py` verifies its own output with the same code the app uses,
and refuses if the key it signed with is not the key baked into the build —
which is the mistake that would otherwise only surface on his Mac.

**GitHub's CDN caches the feed for a minute or two.** Publishing 0.2.0 and
checking immediately returned the previous `latest.json`, and the app
correctly concluded there was nothing new. It is not a bug and there is
nothing to fix in the app — but do not panic if the button is not there the
instant you upload, and do not publish twice because of it.

### Why it is signed rather than just fetched over HTTPS

This is the one piece of the project that downloads something and then runs
it. HTTPS proves you are talking to the host; it says nothing about whether
the host is still yours. A hijacked hosting account, a stolen GitHub token or
a misconfigured bucket would otherwise be enough to put arbitrary code on his
Mac, under an app he trusts, that starts itself.

So every update carries an Ed25519 signature made by a key that never touches
the host. The manifest names the zip's SHA-256 and the signature covers the
manifest, which means the zip can come from anywhere and still cannot be
swapped. Whoever controls the server gets to serve bytes. They do not get to
install them.

Rehearsed rather than asserted: a same-length bit-flip in the published zip is
refused with "the file that arrived is not the one that was published", and a
zip signed by a different key is refused outright — both against a real
installed copy, both leaving it on the old version.

### What an update may and may not do

| | |
|---|---|
| Replaces | `podcut`, `scripts`, `tests`, the installer, `pyproject.toml`, `requirements.lock`, the docs |
| Never touches | `.venv`, the models, his episodes, `speakers.json`, `.env`, the API key |
| Refuses | a changed `requirements.lock` — it would be installing dependencies for the interpreter it is running on |
| Refuses | a source checkout, which it would replace with a release zip |
| Rolls back | any failure mid-swap, path by path, before raising |

`REPLACEABLE` in `podcut/update.py` is an allow-list for the same reason
`make_release.py`'s is: the failure mode of a deny-list here is losing his
episodes.

For a version that genuinely needs the installer — a new dependency, a newer
Python — publish with `--needs-installer`. The app then tells him a new
version exists and that it needs a hand, instead of half-applying it.

### Switching it off

`PODCUT_UPDATE_ENABLED=0`. `podcut doctor` prints which feed and key are in
use, which is the first thing to check when "he never sees the button".

---

## 8c. Running it hosted, so there is nothing to install

The Mac app is still the default and still works offline. This is the other
way to run the *same* server: at a URL, so he opens a link instead of
installing anything, from any device, and a dead Mac costs him nothing.

### What it costs

For one person and a weekly 70-minute episode, measured against published
rates rather than guessed:

| | |
|---|---|
| Transcription | 2–4 GPU-minutes, about **$0.03 an episode** — and faster than the 9 minutes he gets locally |
| Storage | 20 episodes ≈ 2 GB at ~$0.09/GiB/mo = **~$0.20 a month** |
| Streaming while editing | inside the **1 TiB/month free egress** allowance |

Modal's free tier is around $30 of compute a month, which covers that many
times over. Two caveats worth keeping in view: one tracker reports that
allowance changed in September 2026 and it could not be confirmed against
Modal's own pricing page, and a free tier is a thing somebody else can
withdraw. The local app has neither property, which is why it stays the
default.

### The shape

Two containers, which is the entire reason this costs cents:

- **web** — CPU, holds the FastAPI app, alive while his tab is open. Serving
  a page and streaming audio does not want a GPU.
- **import_episode** — GPU, alive for the two or three minutes an episode
  takes, then gone.

They share a Volume, so the 65 MB episode is written once by the web
container and read in place by the GPU one; nothing large crosses between
them. `deploy/modal_app.py` is the only file in the project that knows Modal
exists — the app takes a worker through `podcut.transcribe.set_worker`, so
another host means rewriting that one file.

The image installs `requirements.lock`, the same file the Mac install uses,
so both run identical pinned versions rather than a second set nobody
checks. For that to work the lock has to be platform-neutral, and one
generated by `pip freeze` on a Mac is not: pywebview and the six pyobjc
packages carry `; sys_platform == 'darwin'` markers, without which
`pyobjc-core` does not just go unused on Linux but refuses to build and
takes the image down. That is how the first real deploy failed, six minutes
in. `tests/test_requirements_lock.py` now asserts it in a second instead.

### Setting it up

Four commands, from a clone of this repo. The first two are one-time per
machine:

```bash
python3.12 -m venv .venv && .venv/bin/pip install modal
```

```bash
.venv/bin/modal setup
```

That opens a browser to create or sign in to a Modal account and writes a
token to `~/.modal.toml`. Nothing else here needs an account.

```bash
python3.12 scripts/set_passphrase.py
```

Any Python 3.11 or newer, with or without a venv — the script is pure
standard library. The one that does not work is macOS's own `python3`, which
is 3.9 and has no `hashlib.scrypt`; the script checks the version up front
and says so rather than failing somewhere inside the hashing.

It prints a scrypt hash and the exact `modal secret create` line to paste.
Take the passphrase it suggests rather than inventing one — the reason is
below. The passphrase itself is never stored or written anywhere, so keep it
in a password manager; it cannot be recovered from the hash.

```bash
.venv/bin/modal secret create podcast-editor PODCUT_PASSPHRASE_HASH='scrypt$...'
```

```bash
.venv/bin/modal deploy deploy/modal_app.py
```

That prints the URL. Send him the URL and the passphrase, by different
routes if you are being careful. Add `ANTHROPIC_API_KEY` to the same secret
if you want the AI pass available without him pasting a key.

**How far this has been rehearsed.** From a clean clone with no Modal
account: the passphrase script runs on a bare `python3.12`, `modal` 1.7.0
installs, and `modal deploy deploy/modal_app.py` loads the file and registers
both functions before stopping at `Token missing`. So the remaining unknowns
are the ones only an account can answer — cold-start time, whether `L4` is
the right GPU, and how the per-response `volume.commit()` behaves under
concurrent requests.

### The door

Hosted, this server is one URL away from anybody, with his recordings and a
key that bills him behind it. So:

- **Sign-in is required and the app refuses to start without a passphrase.**
  Hosted-with-no-passphrase would otherwise come up healthy and accept
  nobody, which is the worst of both.
- **Every route is shut by default.** `OPEN_PATHS` is an allow-list, and
  `tests/test_hosted.py` walks the app's own route table asserting that
  everything else answers 401 — so a route added next year is covered the
  day it is added, rather than the day someone remembers.
- **The passphrase is stored only as a scrypt hash**, salted per deployment,
  measured at ~63 ms an attempt, so about 16 guesses a second per container.
- **The suggested passphrase carries the defence, not the lockout.** Six
  words from an 85-word list is 38 bits: centuries at that rate, where the
  four words this originally suggested was 25 bits, or 18 days — findable,
  not merely weak. `tests/test_passphrase_suggestion.py` asserts the bit
  count, so shortening the suggestion to be friendlier to type fails a test
  instead of quietly costing a factor of a thousand.
- **The lockout is shared across containers, because otherwise it is
  theatre.** Eight tries then five minutes, counted in a `modal.Dict` rather
  than in one container's memory — Modal starts more web containers under
  load, each of which would arrive with a count of zero, so an attacker
  guessing hard would be handed a fresh budget every time one spun up. The
  count fails open if the Dict is unreachable: a Dict outage locking him out
  of his own episodes is the worse failure, and it is only an acceptable
  trade because the entropy above, not this counter, is what has to hold.
- **Sessions are signed cookies, not rows.** Serverless recycles containers
  constantly and a server-side session store would sign him out at random.
  The signing key is derived from the stored hash, so changing the
  passphrase invalidates every existing session for free.
- **`/api/projects/import` is refused when hosted.** It takes a path on the
  server's disk, which on his Mac is his disk and on a server is the
  server's — hosted, it would be a signed-in reader of arbitrary files.
  Drag-and-drop goes through `/api/projects/upload`, which takes bytes.
- **The in-app updater is refused when hosted**, because a hosted copy
  changes by redeploying and the restart endpoint would kill the container.

### What is not done

Deploying needs a Modal account, so the deployment itself is untested — I
built and tested everything up to `modal deploy`. What *is* verified, on a
real server over HTTP: the redirect to sign-in, the wrong passphrase, the
right one, upload, import, and editing a transcript through the browser with
a session. What is not: cold-start times, whether `L4` is the right GPU, and
the Volume commit behaviour under real concurrency.

---

## 8d. What the first real passage pass taught

It cost 19 cents and was worth several times the money, because everything
below was invisible until a real model met a real episode. Both failures were
in our code. Neither was in the model's judgement, which was sound.

### A suggestion that cut itself

The passage pass exists so that nothing is removed until he says so. On its
first real run it removed six and a half minutes unasked.

`merge_overlapping` fuses cuts that touch, and a merged cut took its state
from whichever came first. Every passage the model proposed had filler cuts
inside it — of course it did, there were 186 of them in seventy minutes — so
each suggestion swallowed one and came out `enabled` and decided. Not an edge
case: it hit 100% of proposals.

The test that was supposed to cover this had a suggestion merging with one of
the *user's* cuts, where "the enabled one wins" is the right answer. Against
the AI's own filler cuts the same rule was catastrophic. A test can only find
the shape it was written for, and the shape it was written for was the one I
had thought of.

Suggestions and decided cuts no longer fuse at all. A passage sits over the
filler cuts inside it, and accepting it is what collapses them together.

### Widening to punctuation, in a transcript that is not punctuated

The regions pass widens whatever the model names out to a clean boundary, so
the splice lands in a pause rather than between two coarticulated words. That
was measured and right: a full stop has a median 220ms gap after it, an
ordinary word boundary 0ms.

What it missed is that the punctuation has to be there. Whisper gives up on
it during long conversational stretches, and on this episode:

| | |
|---|---|
| median "sentence" | 12 words |
| 90th percentile | 77 words |
| longest | 425 words |
| words inside a "sentence" over 100 words | 5,169 of 11,001 — **46%** |

Both proposals landed in such a stretch, so widening inflated them to fill it.
A forty-word digression became a 309-word, two-minute cut that took a good
line about hypocrisy and a whole substantive exchange with it. The pass looked
greedy. It was not; the widening was.

The fix is to stop using the proxy and look at the silence itself: widen to
the quietest point within reach, which is a full stop where there is one and a
breath where there is not — and cap the reach, because a cut that swallows a
minute of good material to find a better join is the worse answer. Over 400
synthetic proposals of 30–60 words across the real episode:

| | words added (median) | 90th | worst | joins landing in 50ms+ of silence |
|---|---|---|---|---|
| punctuation only | 0 | +110 | +403 | 77% |
| quietest within 50 words | 0 | +33 | +49 | 77% |

The cap costs nothing in join quality and bounds the damage at about twenty
seconds. The real digression went from 309 words to 80.

### And a fourth time, in the tests

Section 8 already records twice that a synthetic fixture can agree with the
code and with reality and still be wrong. The region fixture here gave every
word the same 0.1s gap, which is not how speech sounds — words inside a phrase
run together and a full stop is followed by a breath. With one uniform gap
there is no quiet place in the transcript to cut, so the fixture could not
tell a correct widening from a broken one. It passed both.

It now spaces sentence ends at 250ms and ordinary words at 20ms, which is
roughly what the real episode does. Two tests failed the moment it did, which
is the entire point.

## 8e. Moving an edge by hand

Everything up to here is the app choosing cut points for him. Section 6
describes the chain: the words give a range, padding pushes it away from the
neighbours, snapping slides it into the nearest quiet spot. On the real
episode that chain puts 77% of joins in silence.

The other 23% are not a tuning problem. Where one word runs into the next —
the vowel of one and the consonant of the next spoken as a single sound —
there is no millisecond in between that is clean, because there is no "in
between". A wider snap window does not find one; it only travels further
looking. Two things can be done about that case, and only one of them works:
keep improving the guess, or stop guessing and hand him the control.

So a cut can now carry `start_at` / `end_at`: edges placed by hand, in
seconds, used exactly as given. No padding, no snapping. Snapping an edge he
has just dragged would move it out from under him, which is the one thing a
manual control must never do.

Three decisions worth recording:

**A hand-set edge may cross into a word being kept.** Every automatic edge is
clamped so it cannot eat into its neighbours. A hand-set one is clamped only
to the episode. This looks like dropping a safety rail and is the opposite:
the whole reason to reach for the handle is that the clean join lies a few
milliseconds inside the next word. Refusing to cross would refuse the
feature. What bounds the damage is the panel — he can only drag within 0.6s
either side of where the automatic edges were, so an unnoticed slip cannot
swallow a word.

**`None` means automatic, and it is the default.** Not "automatic" as a flag
beside a stored pair of times, which would leave two things to keep in step
and a question about which wins. An edge is either a number he put there or
it is not there at all. "Back to automatic" writes `None` and the maths takes
over again, with nothing left behind.

**The panel shows loudness, not a waveform it had to go and compute.** The
envelope is already on disk — RMS frames at a fixed hop, about 3 MB for 70
minutes, saved when the episode is imported because snapping needs it. The
same file answers "how loud is it here" for the drawing. Each pixel column is
the loudest frame under it rather than the mean: a waveform drawn from means
is a flat sausage, and the one thing the eye is looking for is where the
speech stops.

The readout says whether each edge lands in silence, in a breath, or in
speech, read off the same numbers that are drawn. That matters more than it
sounds: he is not an audio engineer and "lands in speech" is the actual
reason a join clicks. It is the panel telling him what is wrong in the words
he would use himself.

## 8f. The editor view, and audio that is not the recording

Everything until now treats the output as **the original file, minus some
spans**. `plan_removals` says which spans; `render_stream` plays the rest.
That is the whole story for an episode nobody has added anything to, and it
is why the original can be read-only and the edit can be a list of word ids.

An intro or an ad break ends that. The output is no longer a subset of one
recording, it is a sequence drawn from several, and no amount of transcript
editing produces one: there are no words to select.

### What actually changed

`podcut/timeline.py` is the new middle: transcript + cuts + inserts in, a
list of `Clip` out, each clip a run of one file. `render_timeline` plays a
clip list; `render_stream` is untouched underneath it and still does all the
real work.

The join between two clips of the same recording is a **splice we are hiding**
— the crossfade in section 6 borrows its bridge from the material being
removed, which is why it is inaudible. The join between two different
recordings has no shared material to borrow and is not meant to be hidden
anyway: an ad starting is supposed to sound like an ad starting. It gets a
30 ms fade so it does not click.

**The property that had to hold, and is tested first:** an episode with no
inserts renders *sample for sample* as it did before. One run, one file, the
old path, `_EdgeFader` a pass-through. That is not tidiness — it is a promise
to edits somebody already listened to and approved.

### An insert is anchored to a word, not to a time

An ad placed "at 12:04" is in the wrong place the moment anything before it
is cut, and nothing on screen would say so. Anchored in front of a word it
stays between the same two things somebody said, however much moves around
it. Where it lands in the finished episode is a **result**, never an input.

That is also what makes the two views agree: dragging a block on the
timeline snaps it to the word it will sit in front of, so the transcript and
the timeline are describing one edit rather than two.

### Cutting by time is still a cut by words

A span drawn on the timeline becomes an ordinary `Cut` over the words it
touches, with the exact times kept as `start_at` / `end_at` — the hand-placed
edges from section 8e, which already mean "use this, do not pad it or snap
it". So merging, the review screen, undo and both AI passes keep working on
one kind of cut. A second kind that only the renderer understood would have
had to be special-cased in all of them.

A span lying entirely in silence touches no words; then the nearest word
carries it, because something has to own a cut.

### Two times, and never confusing them

The timeline is laid out in **finished** time — what you would hear — while a
cut is a span of the **original** recording. They agree until the first cut
and never again. Every conversion goes through `toSource` / `finishedIn`,
which read the clip list rather than recomputing, so there is one answer and
it is the renderer's.

Two places where getting this wrong looked like a bug and was not:

* Selecting 2.0 s of finished audio can span 2.5 s of the recording, because
  part of it was already cut. The episode still gets exactly 2.0 s shorter,
  so that is the number reported. The first version said "cut 2.5s" and read
  as an error.
* Dragging a block right by 9 s does not move it 9 s: it leaves the place it
  was, and everything after that place slides back by its length. The block
  now previews in the layout it is about to create, so what you see while
  dragging is where it lands. Measured jump on drop: zero.

### Why the editor is a separate view

`app.css` still opens with the rule it opened with: nothing that looks like a
mixer. The transcript is still the default and still what his dad uses. The
editor is the other handle on the same edit, for the two jobs words cannot
do — cutting by ear, and putting audio in — and both views write to the same
EDL through the same history, so an edit made in one is undone in the other.
There is one edit, shown two ways.

## 9. When something goes wrong

### The window

**"Podcast Editor" is not in ~/Applications** — run
`.venv/bin/python scripts/make_mac_app.py` again, with the same Python you
installed into.

**It bounces in the Dock and quits** — almost always a moved project folder or
a recreated virtual environment: the app points at where the code was. Rebuild
it. To see the actual error, run the launcher from a Terminal:
`"$HOME/Applications/Podcast Editor.app/Contents/MacOS/launch"`.

**The window is blank** — the engine did not start. Run `podcut doctor`.

**It says ffmpeg is not installed** — section 1, and then rebuild the app so
it picks up the new PATH.

### Everything else


**`ffmpeg MISSING`** — `brew install ffmpeg`, then re-run `podcut doctor`.

**`Anthropic key: none`** — not a problem unless you want AI suggestions.
Add one through the gear in the window; `.env` and an exported
`ANTHROPIC_API_KEY` also work, for the command line.

**"That key was not accepted"** — the key was truncated when copied, or it
belongs to a different account. Keys are one long line starting `sk-ant-`.
The gear's *Test it* button re-checks the saved one without re-pasting.

**First run is slow and seems stuck** — the first transcription downloads the
Whisper model (1.51 GB for `large-v3-turbo`). The installer normally does this
in advance; it is cached either way.

**"transcription produced no words"** — the recording may be very quiet. Try
`PODCUT_VAD_FILTER=0`.

**Joins sound clipped** — raise `--tail-ms` and `--lead-in-ms` (try 90 and 60).

**Joins click** — raise `--crossfade-ms` (try 25).

**Pauses sound unnatural** — raise `--target-pause-s`, or turn it off entirely
with `--no-trim-silence`.

**The AI cut something it should not have** — that is a prompt problem, not a
splicing one. Edit `DEFAULT_STANDING_RULES` in `podcut/config.py`, or point
`PODCUT_STANDING_RULES_FILE` at your own file. Disable the cut in `edl.json`
and re-render in the meantime.

**Any error, with the full traceback** — `PODCUT_TRACEBACK=1` in front of the
command.

---

## 10. Tests

```bash
.venv/bin/python -m pytest -q
```

354 tests, no network and no real audio files needed (some synthesise a short
WAV and need ffmpeg). The two areas the PRD asked for are covered in depth:

- `tests/test_cutpoints.py` — EDL → cut-point conversion: padding, the
  tight-gap scaling case, snapping, the guarantee that snapping never crosses
  into a kept word, cut merging, silence trimming, interval algebra, and that
  the duration shown matches the samples produced.
- `tests/test_llm_validation.py` — LLM output validation: unknown and
  malformed word ids, reversed ranges, bad reasons, overlaps, duplicates, the
  length ceiling and its `instruction` exemption, reading the tool call,
  chunking with overlap, and the retry-on-schema-error loop against a fake
  client.

Plus:

- `tests/test_splice.py` — kept audio survives verbatim, the crossfade is
  equal-power, a join introduces no discontinuity, stereo, and the duration
  shown matches the samples produced.
- `tests/test_pipeline.py` — transcript + EDL → rendered samples end to end,
  including the PRD's acceptance criteria that restoring a cut re-exports the
  right audio and that the original is never modified.
- `tests/test_edl.py` — merging, enable/disable, JSON round-trips.
- `tests/test_history.py` — undo and redo: that a manual cut absorbs the cuts
  it overlaps, that re-running the AI keeps the user's own cuts, and that every
  change is undoable with a label the window can show.
- `tests/test_stream.py` — the streaming export: that it produces the same
  audio as the in-memory renderer (mono and stereo, with and without a
  crossfade, with a crossfade longer than the gap, cutting at the very start
  and through to the end), that the chunk size cannot change the output, that
  the envelope is identical however the audio is chunked, that the reader
  refuses to rewind, that a truncated decode is reported rather than silently
  shortening the episode, and that closing early — which every export with a
  cut near the end does — is not treated as a failure. Then the export on top
  of it: that every requested file comes out of a single render, that the WAV
  deliverable is the render byte for byte, that normalising lands within 1 dB
  of the target loudness, that a failed measurement falls back to a one-pass
  filter rather than skipping normalisation, and that nothing is left in the
  exports folder but the files he asked for.
- `tests/test_server.py` also covers the waiting: that the time-left estimate
  says nothing until it has enough to go on, and reads like a sentence when it
  does.
- `tests/test_diarize.py` — speaker labelling, all of it without a model or an
  audio file, because the part that can go wrong is arithmetic: which voice
  owns a word that straddles a handover or that no turn covers, numbering the
  voices by talk time so "Speaker 1" is the same person every time, that a
  sentence holding a real handover is split while a few stray words are not,
  that a split sentence's halves are timed from their own words, that a
  handover inside a sentence settles onto the sentence start while a long
  sentence is not handed over wholesale and a stretch too short to judge
  keeps both voices, that a sentence split evenly keeps the voice that began
  it, that
  labelling never moves a word or changes its time, and that a missing model
  degrades to no labels rather than a failed import — including that a
  missing model, a crash inside onnxruntime, and labelling turned off each
  leave the transcript itself untouched, because nine minutes of transcription
  must not be thrown away over a 36 MB model that would not load.
- `tests/test_server.py` also covers naming the voices: that they are listed
  most talkative first, that naming one leaves the others alone, that an empty
  name puts the label back, that a name is capped rather than refused, and
  that renaming does not touch the transcript file at all.
- `tests/test_llm_validation.py` also covers the speaker legend: that the
  prompt says who talks how much, that one voice needs no legend, and that a
  name he gave reaches the model both in the legend and on every line.
- `tests/test_whispercpp.py` — the whisper.cpp backend's own arithmetic,
  without the 1.5 GB of weights. That backend returns one piece per word and
  no sentence structure at all, so the paragraph grouping faster-whisper gives
  for free is rebuilt here: a paragraph ends at punctuation, at a pause over
  0.8s, or at 22 words; a full stop inside quotes still ends it; every word
  lands in exactly one paragraph; and paragraphs are timed from their own
  words. Including the known limit, written down rather than pretended away:
  "Mr." ends a paragraph, which is ugly and harmless.
- `tests/test_server.py` also covers the file picker: that what the Open
  dialog offers, what the drop zone takes and what the import endpoint accepts
  are one list — dragging in a .mov used to work while the dialog greyed it
  out.
- `tests/test_hosted.py` — the door, for when this runs somewhere other than
  his Mac. Mostly refusals, and the one that earns its keep walks the app's
  own route table asserting every `/api/` route answers 401 without a
  session — shut by default rather than open by default, and true of routes
  nobody has written yet. Also: that the passphrase is never stored, that a
  mangled secret fails shut instead of 500ing, that two containers accept
  each other's cookies (serverless recycles them constantly, so a session
  store would sign him out at random), that changing the passphrase
  invalidates old sessions, that a hosted copy refuses path-based import and
  self-updating, and that none of it changes anything on his Mac.
- `tests/test_update.py` — the self-updater, which is the one place here that
  installs code, so most of the file is about refusal rather than success: an
  update signed by the wrong key, a manifest edited after signing, a zip that
  does not match its hash (a same-length bit-flip, so the hash is what catches
  it and not the size check), a zip that writes outside its folder, a symlink
  farm, a zip bomb, a signed manifest whose contents are a different version,
  a changed `requirements.lock`, http instead of https, and a source checkout.
  Plus what it must leave alone — his episodes, his `.env`, the virtual
  environment — and that a failure halfway through the swap puts everything
  back. Every test makes its own key pair, so nothing can pass by reusing a
  signature.
- `tests/test_credentials.py` — the API key: that a malformed key is refused
  before it is stored, that the fallback file is created `0600` before anything
  is written to it, that the hint is only ever the last four characters, and
  that neither the key nor its source leaks through the API.
- `tests/test_server.py` — the local API: that every editing endpoint returns
  the whole recomputed plan, that cuts survive a restart, that HTTP Range works
  (open-ended, suffix and past-the-end), that previews leave no temporary files
  behind, that project names cannot escape the projects folder, that a missing
  envelope is rebuilt and cached on open while a corrupt one plus a missing
  source still opens the window, that a failing job reports a sentence and
  keeps the raw text, and that the page and its assets are served.

Dependencies are pinned exactly in `requirements.lock`; `pyproject.toml` holds
the compatible ranges.

One dependency note worth knowing: faster-whisper decodes audio through PyAV,
and its `av.open(..., metadata_errors=...)` call is broken on PyAV 15 and
later. Rather than pin an old PyAV, podcut decodes the audio itself with
ffmpeg and hands faster-whisper a numpy array, which skips that code path
entirely. One audio path for the whole project, and no version coupling.

---

## 11. What is next

Known limits, in the order I would fix them:

- **A third of handovers are still a phrase out.** Speaker labels are correct
  about how many voices there are and who is who, and settling them a sentence
  at a time cut the handovers that split a continuing phrase from 58% to 34%
  on the 70-minute episode. The remaining 34% are the diarization boundary
  itself being approximate where there is no full stop and no pause to move
  to; pushing harder starts destroying handovers the audio corroborates, which
  is the worse error. Section 8 has the numbers. Nothing downstream depends on
  a label, so this is a readability limit, not a correctness one.
- **Import is the slow step and no longer meets the target.** About 23
  minutes to transcribe a 70-minute episode and 7 more to label the voices.
  The GPU backend did it in 9, and is not the default: its word timestamps are
  tiled and cuts made on them land beside short words (section 8). Reading the
  timings off whisper.cpp's DTW tokens would buy back those 14 minutes and is
  the obvious next piece of work. Labelling can be turned off with
  `PODCUT_DIARIZE=0` to get the other 7 minutes back, at the cost of "who said
  this" on each paragraph.
- **The passage pass has now met a real episode, and it found two things.**
  80,805 input tokens, 19 cents, four chunks, nothing rejected. It proposed
  two passages in seventy minutes — the right restraint — and both reasons
  were accurate and specific. It also broke twice, and both breaks were ours,
  not the model's. See section 8d.

The one question the PRD left open — **should the AI run automatically on
import, or only when he asks?** — is settled: it stays a button. Nothing
happens to an episode until he presses something, which is also what makes the
first few episodes legible: he watches it propose cuts and chooses to accept
them, rather than opening a file that has already been edited for him.

So the import flow is: drop in the episode → it transcribes → the transcript
appears with nothing cut → *Suggest cuts* when he wants them. Anyone changing
this later should know it is a decision, not an omission.
