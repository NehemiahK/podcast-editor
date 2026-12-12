"""Undo/redo over the EDL (PRD section 7).

Cuts are frozen dataclasses, so a snapshot is just a copy of the list -- no
deep-copying and no risk of a stored state being mutated underneath us.

Every mutation goes through `do()`, which snapshots first. That is the whole
trick: there is no way to change the EDL without recording the previous state,
so undo cannot silently miss an edit.
"""

from __future__ import annotations

from dataclasses import replace
from typing import Callable

from .edl import EDL, Cut
from .transcript import Transcript


class EditHistory:
    """An EDL plus its undo/redo stacks."""

    def __init__(self, edl: EDL, limit: int = 200):
        self.edl = edl
        self.limit = limit
        self._past: list[tuple[str, list[Cut]]] = []
        self._future: list[tuple[str, list[Cut]]] = []

    # -- plumbing --------------------------------------------------------

    def _snapshot(self, label: str) -> None:
        self._past.append((label, list(self.edl.cuts)))
        if len(self._past) > self.limit:
            self._past.pop(0)
        self._future.clear()

    def do(self, label: str, mutate: Callable[[EDL], None]) -> None:
        """Record the current state, then apply `mutate` to the EDL."""
        self._snapshot(label)
        mutate(self.edl)

    @property
    def can_undo(self) -> bool:
        return bool(self._past)

    @property
    def can_redo(self) -> bool:
        return bool(self._future)

    @property
    def undo_label(self) -> str | None:
        return self._past[-1][0] if self._past else None

    @property
    def redo_label(self) -> str | None:
        return self._future[-1][0] if self._future else None

    def undo(self) -> str | None:
        if not self._past:
            return None
        label, cuts = self._past.pop()
        self._future.append((label, list(self.edl.cuts)))
        self.edl.cuts = cuts
        return label

    def redo(self) -> str | None:
        if not self._future:
            return None
        label, cuts = self._future.pop()
        self._past.append((label, list(self.edl.cuts)))
        self.edl.cuts = cuts
        return label

    # -- the operations the UI performs ---------------------------------

    def add_manual_cut(
        self, start_word_id: int, end_word_id: int, transcript: Transcript
    ) -> Cut:
        """Cut a span the user selected. Merges with any cut it touches."""
        from .edl import merge_overlapping

        if not transcript.has_word(start_word_id) or not transcript.has_word(end_word_id):
            raise ValueError("selection refers to words not in this transcript")
        a, b = sorted(
            (transcript.position(start_word_id), transcript.position(end_word_id))
        )
        first = transcript.word_at_position(a).id
        last = transcript.word_at_position(b).id

        text = transcript.text_between(first, last)
        label = f"cut {text[:28]!r}" if text else "cut"
        new = Cut.new(first, last, "user", "other", "removed by hand")

        def mutate(edl: EDL) -> None:
            # Re-enable anything disabled that this selection covers, so the
            # user's explicit action wins over an earlier restore.
            kept = []
            for c in edl.cuts:
                try:
                    ca, cb = transcript.position(c.start_word_id), transcript.position(c.end_word_id)
                except KeyError:
                    kept.append(c)
                    continue
                if ca <= b and cb >= a:
                    continue          # absorbed into the new cut
                kept.append(c)
            edl.cuts = merge_overlapping([*kept, new], transcript)

        self.do(label, mutate)
        return new

    def add_time_cut(self, start: float, end: float, transcript: Transcript) -> Cut:
        """Cut a span of time, chosen on the timeline rather than in the words.

        A cut is still a range of words underneath, because everything that
        reads an EDL -- merging, the review screen, the AI passes -- is built
        on word ids, and a second kind of cut that only the renderer
        understood would have to be special-cased in all of them.

        So the words the span touches carry it, and the exact times he drew
        are kept as hand-placed edges, which already mean "use this, do not
        pad it or snap it". The span he selected is the span that goes, to
        the millisecond, and the rest of the app sees an ordinary cut.
        """
        from .edl import merge_overlapping

        if end < start:
            start, end = end, start
        start = max(0.0, min(start, transcript.duration))
        end = max(0.0, min(end, transcript.duration))
        if end - start <= 0:
            raise ValueError("that selection has no length")
        if not transcript.words:
            raise ValueError("there are no words to hang a cut on")

        # The words the span touches. A span lying entirely in silence
        # touches none, and then the nearest word carries it: something has
        # to own the cut, and an anchor beside the gap is the least wrong.
        touched = [i for i, w in enumerate(transcript.words)
                   if w.end > start and w.start < end]
        if not touched:
            after = [i for i, w in enumerate(transcript.words) if w.start >= end]
            touched = [after[0] if after else len(transcript.words) - 1]
        a, b = touched[0], touched[-1]
        first = transcript.word_at_position(a).id
        last = transcript.word_at_position(b).id

        new = Cut.new(first, last, "user", "other", "removed by hand",
                      start_at=start, end_at=end)
        # Named by what it covers, not by how long it is. The span he drew on
        # the timeline can be longer than what he actually removes, because
        # some of it may already have been cut, and an undo step promising
        # "2.5s" that gives back 2.0s is just wrong.
        text = transcript.text_between(first, last)
        label = f"cut {text[:28]!r}" if text else "cut a span"

        def mutate(edl: EDL) -> None:
            kept = [c for c in edl.cuts if c.id != new.id]
            edl.cuts = merge_overlapping([*kept, new], transcript)

        self.do(label, mutate)
        return new

    def add_insert(self, insert, transcript: Transcript):
        """Put a piece of audio into the episode."""
        def mutate(edl: EDL) -> None:
            edl.inserts = [*edl.inserts, insert]

        self.do(f"add {insert.label or 'audio'}", mutate)
        return insert

    def update_insert(self, insert_id: str, step: str, **changes):
        """Move, trim, rename, silence or switch off a piece of added audio.

        `step` names the undo step, and is deliberately not called `label`:
        an insert has a label of its own, and renaming one would then collide
        with naming the step that renamed it.
        """
        from dataclasses import replace as _replace

        found = next((i for i in self.edl.inserts if i.id == insert_id), None)
        if found is None:
            return None

        def mutate(edl: EDL) -> None:
            edl.inserts = [
                _replace(i, **changes) if i.id == insert_id else i
                for i in edl.inserts
            ]

        self.do(step, mutate)
        return next(i for i in self.edl.inserts if i.id == insert_id)

    def remove_insert(self, insert_id: str) -> bool:
        found = next((i for i in self.edl.inserts if i.id == insert_id), None)
        if found is None:
            return False

        def mutate(edl: EDL) -> None:
            edl.inserts = [i for i in edl.inserts if i.id != insert_id]

        self.do(f"remove {found.label or 'audio'}", mutate)
        return True

    def set_enabled(self, cut_id: str, enabled: bool, transcript: Transcript) -> bool:
        found = next((c for c in self.edl.cuts if c.id == cut_id), None)
        if found is None:
            return False
        # An undecided suggestion is being answered for the first time, so
        # "restore" would be a lie -- nothing was ever taken away.
        if found.proposed:
            verb = "cut" if enabled else "keep"
        else:
            verb = "re-cut" if enabled else "restore"
        text = ""
        if transcript.has_word(found.start_word_id):
            text = transcript.text_between(found.start_word_id, found.end_word_id)
        label = f"{verb} {text[:28]!r}" if text else verb

        def mutate(edl: EDL) -> None:
            from .edl import merge_overlapping

            for i, c in enumerate(edl.cuts):
                if c.id == cut_id:
                    edl.cuts[i] = replace(c, enabled=enabled, proposed=False)
            if found.proposed and enabled:
                # Now that it is a cut like any other, the small filler cuts
                # it was sitting over can fold into it. They could not while
                # it was still a question.
                edl.cuts = merge_overlapping(edl.cuts, transcript)

        self.do(label, mutate)
        return True

    def set_cut_edges(
        self,
        cut_id: str,
        start: float | None,
        end: float | None,
        transcript: Transcript,
    ) -> bool:
        """Place this cut's edges by hand, or (None, None) hand them back.

        One undo step for the pair, because moving one edge and then the other
        is one adjustment to him, not two.
        """
        found = next((c for c in self.edl.cuts if c.id == cut_id), None)
        if found is None:
            return False
        text = ""
        if transcript.has_word(found.start_word_id):
            text = transcript.text_between(found.start_word_id, found.end_word_id)
        verb = "adjust the edges of" if start is not None or end is not None else "re-trim"
        label = f"{verb} {text[:24]!r}" if text else verb

        def mutate(edl: EDL) -> None:
            for i, c in enumerate(edl.cuts):
                if c.id == cut_id:
                    edl.cuts[i] = replace(c, start_at=start, end_at=end)

        self.do(label, mutate)
        return True

    def set_tidy_enabled(self, enabled: bool) -> int:
        """Switch the whole filler-and-stutter group on or off in one step.

        One undo entry for the lot, because the group is one decision for him
        rather than 186. It is the toggle that exists because those cuts are
        individually right and collectively choppy: 177 of the 186 on the real
        episode splice between two words with no pause at all.
        """
        from .edl import is_tidy

        affected = [c for c in self.edl.cuts if c.source == "ai" and is_tidy(c)]

        def mutate(edl: EDL) -> None:
            edl.cuts = [
                replace(c, enabled=enabled)
                if c.source == "ai" and is_tidy(c)
                else c
                for c in edl.cuts
            ]

        self.do(
            "tidy the filler words" if enabled else "keep the filler words",
            mutate,
        )
        return len(affected)

    def replace_ai_cuts(
        self, cuts: list[Cut], transcript: Transcript, mode: str | None = None
    ) -> None:
        """Swap in a fresh set of AI suggestions, keeping the user's own cuts.

        With `mode` given, only that pass's own suggestions are replaced. The
        two passes answer different questions -- what to tidy, and what whole
        passages to drop -- so running one must not throw away the other's
        work.
        """
        from .edl import is_tidy, merge_overlapping

        def mutate(edl: EDL) -> None:
            keep = [c for c in edl.cuts if c.source == "user"]
            if mode is not None:
                other = mode != "tidy"
                keep += [
                    c for c in edl.cuts
                    if c.source == "ai" and is_tidy(c) is other
                ]
            edl.cuts = merge_overlapping([*keep, *cuts], transcript)

        self.do(f"AI pass ({len(cuts)} cuts)", mutate)

    def restore_all(self, transcript: Transcript) -> None:
        def mutate(edl: EDL) -> None:
            edl.cuts = [replace(c, enabled=False) for c in edl.cuts]

        self.do("restore everything", mutate)
