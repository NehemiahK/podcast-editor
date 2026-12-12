# Podcast Editor — how to use it

You edit the episode by editing its words. Cross out a sentence in the
transcript and it disappears from the audio. That is the whole idea.

**Your recording is never changed.** The app copies it, locks the copy, and
reads from it. Whatever you do here, the original file on your disk is exactly
as it was. You cannot break it.

---

## Opening an episode

Drag the audio file onto the window, or click **Choose a file…**.

The first time you open an episode, it writes out the words. This takes a
while — roughly an eighth as long as the episode, so about 8 minutes for an
hour-long show, plus a few more to work out who is speaking — and it tells you
how much longer it has to go. You can leave it and come back; it keeps going.
**This happens once per episode.** Opening the same episode again is instant.

Nothing leaves your Mac. There is no uploading and it works with the wifi off.

---

## Editing

**To hear the episode from any point**, click a word.

**To cut something**, drag across the words and click **✂ Cut this**, or press
the Delete key. The words stay on screen with a line through them so you can
see what you took out.

**To put something back**, click any crossed-out word, then **↩ Put this
back**.

**If a cut sounds rough**, click the crossed-out words and choose **⇤⇥ Adjust
the edges**. A panel opens showing the sound itself for those few seconds,
with the words above it and a shaded band over what is being removed. Drag
either edge of the band, or use the small arrows, until the join sounds
right. The readout underneath tells you whether each edge lands in silence,
in a breath, or in the middle of someone speaking. **▶ Hear the join** plays
it. **Back to automatic** puts it back the way the app had it.

You will not need this often — only where one word runs straight into the
next and there is no clean gap to cut at.

**To undo**, press ⌘Z. To redo, ⌘⇧Z. Every single change is undoable, all the
way back to the start.

**Press Space to play or pause.** What you hear is the edited episode — it
skips over everything you cut, so you are always listening to what you would
get.

At the top it always shows the length you started with, the length you have
now, and how much shorter that is.

---

## Renaming or deleting an episode

On the opening screen, each episode has **Rename** and **Delete** beside it.

Deleting never erases the recording. The whole folder is moved into a folder
called `.deleted` next to your episodes, so if you change your mind you can
drag it back in Finder.

---

## How many people are talking

When you bring in a new episode it asks **how many people are talking**,
with **2** already filled in. Count everyone whose voice you hear. If you
are not sure, leave it at 2 — you can change it afterwards.

It asks because working this out by itself is the part it is worst at. It
has read a two-person interview as three people, and a different two-person
recording as one. You know the answer in a second; it does not.

If the labels come out wrong anyway, click **"2 voices — change"** near the
top and give it the right number. It only redoes the labels — nothing you
have cut moves, and there is no second wait for the words.

---

## Who is talking

Each paragraph is marked with who is speaking — *Speaker 1*, *Speaker 2*.

**Click one of those labels to give that person a real name.** Type "Dave",
press Return, and every paragraph of theirs says Dave from then on.

The app works this out from the sound of the voices, not from anyone saying a
name, so it is good at telling *how many* people are talking and occasionally
starts a paragraph one sentence early or late. It is worth naming them anyway:
it makes the transcript much easier to read, and it lets you write things like
"cut the guest's long tangent" in the box below.

---

## Getting the AI to suggest cuts

In the box near the top, write what you want cut, in your own words:

> Cut the false starts and anywhere I repeat myself. Leave the jokes.
> Trim Dave's tangent about parking.

Then click **Suggest cuts for me**. It reads the whole transcript and marks a
few passages it thinks could go — a tangent, something said twice, a thought
that was started and dropped. It does **not** cut them. The episode is exactly
as long afterwards as it was before.

Each suggestion is highlighted in yellow and shows up as a yellow mark on the
strip at the top, so you can find them without scrolling. Click one and it
tells you why it was suggested and how long it runs, and offers three things:

* **Hear it** — play just that passage.
* **Cut this** — now it goes. The length at the top drops.
* **Keep it** — the highlight disappears and it never asks again.

If you change your mind, **Undo** at the top puts the question back.

It costs about 60 cents for an hour-long episode, and it only runs when you
press the button. It never runs on its own.

The first time, the button says **Set up the AI…** instead: it needs a key
from Anthropic, pasted in once. Everything
else in this app — writing out the words, cutting, saving — works without it,
and offline.

---

## Adding an intro or an ad

Open an episode and click **Editor** at the top. You get the episode drawn
as sound rather than words.

**To add audio**, click **+ Add audio…** and choose a file. It drops in
wherever the line is, as a block you can see. Drag the block to move it;
drag its edges to use only part of it. The panel underneath lets you rename
it, make it quieter or louder, hear it, or take it out again.

**To cut by ear**, drag across the picture of the sound and click **Cut
selection**. Useful for a cough, a bump, or a laugh that ran on — anything
with no words to select.

**+ and − zoom**; **Fit** shows the whole episode.

Everything here is the same edit as the transcript, so ⌘Z undoes it and the
transcript updates to match. Click **Transcript** to go back.

---

## Saving the finished episode

Click **Save edited file…**. It writes a new MP3 into the episode's own
folder and tells you where. Your recording is still untouched; this is a new
file alongside it.

It also checks the original afterwards and confirms it is unchanged.

---

## Things that are normal, not bugs

**The episode is already slightly shorter when it opens.** Any silence longer
than about a second is tightened automatically. That is why. The top of the
window tells you how much of the saving is that and how much is your own
cuts. You can turn it off under the gear.

**A few words are spelled oddly**, especially names and Hebrew words. The
transcript is only a map to the audio — what you export is your real voice,
not the text. A misspelled word still cuts exactly the right audio.

**A paragraph starts one sentence early.** See "Who is talking" above. It
never affects where a cut actually lands.

---

## When it says there is a new version

Sometimes a blue strip appears across the top:

> **Version 0.2.0 is available. You have 0.1.0.** &nbsp; [Update] [Later]

Click **Update**. It takes a few seconds, then it offers to reopen the window.
Say yes. That is the whole thing.

Nothing of yours changes — your episodes, your cuts and your settings are all
still there afterwards. If you would rather not right now, click **Later** and
it will ask again next time.

If a strip ever appears in **orange** saying an update could not be installed,
nothing was installed and nothing is broken. You are still on the version you
were on. Let whoever set this up for you know what it says.

---

## If something looks wrong

**macOS says it cannot verify the app.** Expected, and not about this app in
particular — it says that about anything not from the App Store. Open
System Settings → Privacy & Security, scroll to the bottom, and click
**Open Anyway**. That button only appears for about an hour after something
was blocked, so if it is not there, double-click the installer again first.
On older Macs, right-clicking and choosing Open may be enough.

**It bounces in the Dock and quits.** Run the installer again — double-click
"Install Podcast Editor" in the folder you downloaded. It is safe to run as
many times as you like.

**A file won't go in.** It takes mp3, m4a, wav, aac, flac, ogg, aiff, and the
mp4 and mov that video recordings come as. If yours is something else, convert
it first.

**It ran out of disk part way through saving.** It says so plainly. Free up a
couple of gigabytes and press save again. Nothing was damaged.

**Anything else:** nothing you do in this app can hurt the original recording.
Close it, open it again, and your cuts will still be there.
