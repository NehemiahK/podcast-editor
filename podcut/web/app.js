/* The editing logic lives in Python (podcut/cutpoints.py, podcut/history.py).
   This file only shows words, toggles cuts, adds user cuts, and plays audio.
   If you find yourself computing a cut point here, it belongs in Python. */

"use strict";

const $ = (id) => document.getElementById(id);
const el = {
  home: $("home"), bar: $("bar"), stage: $("stage"), transport: $("transport"),
  doc: $("doc"), outline: $("outline"), title: $("title"), lengths: $("lengths"), recent: $("recent"),
  recentHead: $("recent-head"), drop: $("drop"), pick: $("pick"), back: $("back"),
  undo: $("undo"), redo: $("redo"), restore: $("restore"), save: $("save"),
  play: $("play"), clock: $("clock"), strip: $("strip"), head: $("head"),
  pop: $("pop"), banner: $("banner"), audio: $("audio"), detail: $("detail"),
  ask: $("ask"), instructions: $("instructions"), find: $("find"), askhint: $("askhint"),
  tidy: $("tidy"),
  views: $("views"), vdoc: $("vdoc"), vedit: $("vedit"),
  editor: $("editor"), tlScroll: $("tlscroll"), tlInner: $("tlinner"),
  tlCanvas: $("tlcanvas"), tlClips: $("tlclips"), tlBand: $("tlband"),
  tlHead: $("tlhead"), tlInfo: $("tlinfo"), tlSel: $("tlsel"),
  tlAdd: $("tladd"), tlCut: $("tlcut"),
  tlZin: $("tlzin"), tlZout: $("tlzout"), tlFit: $("tlfit"),
  trim: $("trim"), trimWhy: $("trimwhy"), trimClose: $("trimclose"),
  trimWords: $("trimwords"), trimWave: $("trimwave"), trimCanvas: $("trimcanvas"),
  trimBand: $("trimband"), trimA: $("trimA"), trimB: $("trimB"),
  trimRead: $("trimread"), trimHear: $("trimhear"), trimAuto: $("trimauto"),
  detailLengths: $("detail-lengths"), detailParts: $("detail-parts"),
  voices: $("voices"),
  settings: $("settings"), gear: $("gear"), gearHome: $("gear-home"),
  keyInput: $("key"), keyState: $("key-state"), keyMsg: $("key-msg"),
  keySave: $("key-save"), keyCheck: $("key-check"), keyRemove: $("key-remove"),
  keyGet: $("key-get"), models: $("models"),
  prefLoudnorm: $("pref-loudnorm"), prefTrim: $("pref-trim"),
  settingsDone: $("settings-done"),
  sessionRow: $("session-row"), signout: $("signout"),
  overlay: $("overlay"), ovTitle: $("ov-title"), ovNote: $("ov-note"),
  ovBar: $("ov-bar"), ovRow: $("ov-row"), ovInput: $("ov-input"),
  update: $("update"), updateText: $("update-text"),
  updateGo: $("update-go"), updateLater: $("update-later"),
};

const S = {
  name: null,          // open project
  transcript: null,
  plan: null,
  spans: [],           // word spans, in transcript order
  gaps: [],            // the space after each word, as a span of its own
  posOf: new Map(),    // word id -> position
  removals: [],        // [{start, end}] seconds, from the server
  proposals: [],       // suggested passages, still waiting for an answer
  hearing: null,       // a removal we are deliberately playing through
  nowSpan: null,
};

// ---------------------------------------------------------------- helpers

async function api(path, opts = {}) {
  const res = await fetch(path, {
    ...opts,
    headers: opts.body instanceof FormData || !opts.body
      ? opts.headers
      : { "Content-Type": "application/json", ...(opts.headers || {}) },
  });
  const text = await res.text();
  let data = null;
  try { data = text ? JSON.parse(text) : null; } catch { data = { error: text }; }
  if (!res.ok) throw new Error((data && data.error) || res.statusText);
  return data;
}

/** The Mac window, as opposed to a browser tab. The two differ in exactly
    three places -- picking a file, revealing a finished one, and opening the
    Anthropic console -- so the test lives here rather than being rewritten
    at each of them. */
const inApp = () => !!(window.pywebview && window.pywebview.api);

const post = (p, body) => api(p, { method: "POST", body: body ? JSON.stringify(body) : "{}" });
const put = (p, body) => api(p, { method: "PUT", body: JSON.stringify(body || {}) });
const del = (p) => api(p, { method: "DELETE" });

function fmt(s) {
  s = Math.max(0, Math.round(s || 0));
  const h = Math.floor(s / 3600), m = Math.floor((s % 3600) / 60), sec = s % 60;
  const mm = h ? String(m).padStart(2, "0") : String(m);
  return (h ? h + ":" : "") + mm + ":" + String(sec).padStart(2, "0");
}

function plural(n, one, many) { return n === 1 ? `1 ${one}` : `${n} ${many}`; }

/** Reasons that came from the filler-and-stutter pass. Mirrors edl.TIDY_REASONS. */
const TIDY_REASONS = new Set(["filler", "retake", "other"]);

function say(text, good = false) {
  el.banner.textContent = text;
  el.banner.className = "on" + (good ? " good" : "");
  clearTimeout(say.t);
  say.t = setTimeout(() => { el.banner.className = ""; }, good ? 6000 : 9000);
}

// A modal that is either a progress box or a question. Returns nothing;
// buttons do the work.
function modal(title, note, buttons = [], opts = {}) {
  hidePop();
  el.ovTitle.textContent = title;
  el.ovNote.textContent = note || "";
  el.ovRow.innerHTML = "";
  for (const b of buttons) {
    const btn = document.createElement("button");
    btn.textContent = b.label;
    if (b.primary) btn.className = "primary";
    btn.onclick = b.onClick;
    el.ovRow.appendChild(btn);
  }
  // An optional one-line answer, for "who is this?"
  el.ovInput.classList.toggle("hidden", !opts.ask);
  if (opts.ask) {
    el.ovInput.value = opts.value || "";
    el.ovInput.placeholder = opts.placeholder || "";
    const primary = buttons.find((b) => b.primary);
    el.ovInput.onkeydown = (e) => {
      if (e.key === "Enter" && primary) { e.preventDefault(); primary.onClick(); }
      if (e.key === "Escape") modalClose();
    };
    setTimeout(() => { el.ovInput.focus(); el.ovInput.select(); }, 0);
  }
  el.overlay.classList.add("on");
}
function modalProgress(frac, note) {
  el.ovBar.parentElement.classList.remove("hidden");
  el.ovBar.style.width = Math.round(Math.min(1, Math.max(0, frac)) * 100) + "%";
  if (note !== undefined) el.ovNote.textContent = note;
}
let onModalClose = null;
function modalClose() {
  el.overlay.classList.remove("on");
  el.ovRow.innerHTML = "";
  el.ovInput.classList.add("hidden");
  el.ovInput.onkeydown = null;
  // Whoever is waiting on an answer hears about Escape too, or a question
  // dismissed with the keyboard would leave them waiting for ever.
  const waiting = onModalClose;
  onModalClose = null;
  if (waiting) waiting();
}

/** Poll a job until it finishes. `onTick` gets {progress, message}. */
async function runJob(job, onTick) {
  let j = job;
  while (j.status === "running") {
    onTick(j);
    await new Promise((r) => setTimeout(r, 400));
    j = await api(`/api/jobs/${j.id}`);
  }
  onTick(j);
  if (j.status === "error") throw new Error(j.message || "it failed");
  return j;
}

// ---------------------------------------------------------------- home

async function showHome() {
  stopAudio();
  S.name = null;
  for (const n of [el.bar, el.stage, el.transport, el.detail]) n.classList.add("hidden");
  el.editor.classList.add("hidden");
  TL.open = false;
  TL.levels = null; TL.detail = null; TL.clips = []; TL.inserts = [];
  TL.sel = null; TL.picked = null; TL.head = 0;
  el.home.classList.remove("hidden");
  hidePop();

  const list = await api("/api/projects");
  el.recent.innerHTML = "";
  el.recentHead.style.display = list.length ? "" : "none";
  for (const p of list) {
    // A row, not a button: the open action is a button and so are rename and
    // delete, and a button inside a button is not a thing a browser allows.
    const card = document.createElement("div");
    card.className = "card";
    const bits = [];
    if (p.duration) bits.push(fmt(p.duration));
    if (!p.has_transcript) bits.push("not written out yet");
    else if (p.n_cuts) bits.push(plural(p.n_cuts, "cut", "cuts"));
    else bits.push("no cuts yet");
    card.innerHTML =
      `<button class="open"><span class="grow">` +
      `<span class="name"></span><br><span class="meta"></span></span></button>` +
      `<button class="rowbtn rename" title="Rename this episode">Rename</button>` +
      `<button class="rowbtn remove" title="Remove this episode from the list">Delete</button>`;
    card.querySelector(".name").textContent = p.name;
    card.querySelector(".meta").textContent = bits.join(" · ");
    card.querySelector(".open").onclick =
      () => openProject(p.name).catch((e) => say(e.message));
    card.querySelector(".rename").onclick = () => renameProject(p.name);
    card.querySelector(".remove").onclick = () => removeProject(p.name, bits.join(" · "));
    el.recent.appendChild(card);
  }
}

function renameProject(name) {
  const save = async () => {
    const wanted = el.ovInput.value.trim();
    modalClose();
    if (!wanted || wanted === name) return;
    try {
      const got = await post(
        `/api/projects/${encodeURIComponent(name)}/rename`, { name: wanted });
      await showHome();
      // A folder name cannot hold every character, so an apostrophe or a
      // slash becomes an underscore. Better to say so than to let him wonder
      // why the name on screen is not the one he typed.
      if (got.name !== wanted) {
        say(`Saved as “${got.name}” — a folder name can only have letters, ` +
            "numbers, spaces, dots and dashes.", true);
      }
    } catch (e) { say(e.message); }
  };
  modal("Rename this episode",
        "This is the name of its folder too, so keep it to letters, numbers and spaces.",
        [{ label: "Save", primary: true, onClick: save },
         { label: "Cancel", onClick: modalClose }],
        { ask: true, value: name, placeholder: name });
}

// Deleting never erases the recording. It moves the folder aside, because the
// original may be the only copy of it that exists.
function removeProject(name, meta) {
  modal(`Delete “${name}”?`,
        `${meta}. The recording is not erased — the whole folder is moved into ` +
        "a “.deleted” folder beside your episodes, so you can get it back from " +
        "Finder if you want it.",
        [{ label: "Cancel", onClick: modalClose },
         { label: "Delete it", primary: true, onClick: async () => {
             modalClose();
             try {
               const out = await del(`/api/projects/${encodeURIComponent(name)}`);
               await showHome();
               say(`“${out.deleted}” was moved aside, not erased.`, true);
             } catch (e) { say(e.message); }
           } }]);
}

async function importPath(path) {
  modal("Opening the file", "copying it into its own folder");
  modalProgress(0.2);
  try {
    const p = await post("/api/projects/import", { path });
    modalClose();
    await openProject(p.name);
  } catch (e) { modalClose(); say(e.message); }
}

/** Upload with a bar that actually moves.

   fetch() cannot report upload progress -- there is no event for it -- and
   an hour-long episode is 60-ish MB, which is a minute or more of nothing
   happening on a home connection. A minute of a frozen bar reads as "it has
   crashed", so this one case uses XMLHttpRequest, which can. */
function uploadFile(file) {
  const mb = (file.size / 1e6).toFixed(0);
  modal("Sending the episode", `${file.name} — ${mb} MB`);
  modalProgress(0.02);

  return new Promise((resolve) => {
    const request = new XMLHttpRequest();
    request.open("POST", "/api/projects/upload");

    request.upload.onprogress = (event) => {
      if (!event.lengthComputable) return;
      const sent = event.loaded / event.total;
      // Sending is most of the wait but not all of it: the server still has
      // to read the audio before it answers, so the bar stops at 90% rather
      // than hitting 100% and then sitting there.
      modalProgress(0.02 + sent * 0.88,
        sent < 1 ? `${(event.loaded / 1e6).toFixed(0)} of ${mb} MB`
                 : "checking the audio\u2026");
    };

    request.onload = async () => {
      let body = null;
      try { body = JSON.parse(request.responseText); } catch { body = null; }
      if (request.status >= 200 && request.status < 300 && body) {
        modalProgress(1, "");
        modalClose();
        await openProject(body.name);
      } else if (request.status === 401) {
        // The session went while he was uploading. Say so rather than
        // showing him a parse error.
        modalClose();
        location.replace("/signin");
      } else {
        modalClose();
        say((body && body.error) || `Upload failed (${request.status}).`);
      }
      resolve();
    };
    request.onerror = () => {
      modalClose();
      say("The upload stopped. Check the connection and try again.");
      resolve();
    };
    request.onabort = () => { modalClose(); resolve(); };

    const fd = new FormData();
    fd.append("file", file);
    request.send(fd);
  });
}

el.pick.onclick = async () => {
  // In the Mac window, ask the real file picker. In a plain browser there is
  // no path to be had, so fall back to an upload.
  if (inApp()) {
    const path = await window.pywebview.api.pick_audio();
    if (path) importPath(path);
    return;
  }
  const input = document.createElement("input");
  input.type = "file";
  // From the server, so the picker always offers exactly what import takes:
  // dragging in a .mov used to work while the picker greyed it out.
  const kinds = (CONFIG && CONFIG.audio_suffixes) || [];
  input.accept = ["audio/*", "video/*", ...kinds].join(",");
  input.onchange = () => input.files[0] && uploadFile(input.files[0]);
  input.click();
};

for (const [ev, fn] of [
  ["dragover", (e) => { e.preventDefault(); el.drop.classList.add("over"); }],
  ["dragleave", () => el.drop.classList.remove("over")],
  ["drop", (e) => {
    e.preventDefault();
    el.drop.classList.remove("over");
    const f = e.dataTransfer.files[0];
    if (f) f.path ? importPath(f.path) : uploadFile(f);
  }],
]) {
  el.drop.addEventListener(ev, fn);
  if (ev !== "dragleave") document.addEventListener(ev, (e) => e.preventDefault());
}

// ---------------------------------------------------------------- open

/** How many people are talking. Resolves to a number, or null if he backs out.
 *
 * Asked rather than worked out, because working it out is the part that goes
 * wrong -- and wrong in both directions. On a real two-person interview the
 * automatic pass found three voices, and the editor had to merge two of them
 * by hand; on a two-person test clip it found one and ran the whole episode
 * together. The clustering threshold that is right for one is wrong for the
 * other, so there is no value to tune here.
 *
 * It is also the one question he can always answer. He knows who is in the
 * room; he does not know what a clustering threshold is. Two is the default
 * because an interview is two people, which is what this is for.
 */
function askVoices() {
  return new Promise((resolve) => {
    onModalClose = () => resolve(null);
    modal("How many people are talking?",
      "Count everyone whose voice you hear in this episode. If you are not "
      + "sure, leave it at 2 — you can change it afterwards.",
      [{ label: "Write out the words", primary: true, onClick: () => {
           const n = parseInt(el.ovInput.value.trim(), 10);
           if (!Number.isFinite(n) || n < 1 || n > 10) {
             say("Give a number between 1 and 10.");
             return;      // leave the question up; he has not answered it yet
           }
           resolve(n);
           modalClose();
         } },
       { label: "Work it out itself", onClick: () => { resolve(0); modalClose(); } }],
      // A real value, not a placeholder: a greyed "2" looks filled in, and
      // pressing the obvious blue button then answers "give a number".
      { ask: true, value: "2", placeholder: "2" });
  });
}

async function openProject(name) {
  const info = await api(`/api/projects/${encodeURIComponent(name)}`);
  S.name = name;
  el.title.textContent = name;

  if (!info.has_transcript) {
    const voices = await askVoices();
    if (voices === null) { await showHome(); return; }
    modal("Writing out the words",
      "This happens once per episode and takes a while — about a third of the episode's length. You can leave it running.");
    modalProgress(0.02);
    try {
      const job = await post(`/api/projects/${encodeURIComponent(name)}/transcribe`,
                             { n_speakers: voices });
      await runJob(job, (j) => modalProgress(j.progress, j.message));
    } catch (e) {
      modalClose();
      say("Could not write out the words: " + e.message);
      return;
    }
    modalClose();
  }

  S.transcript = await api(`/api/projects/${encodeURIComponent(name)}/transcript`);
  el.instructions.value = info.instructions || "";
  S.costs = null;
  try {
    CONFIG = { ...(CONFIG || {}), ...(await api("/api/settings")) };
  } catch { /* leave whatever start-up found */ }
  paintAsk();
  el.home.classList.add("hidden");
  for (const n of [el.bar, el.stage, el.transport]) n.classList.remove("hidden");
  el.editor.classList.add("hidden");
  el.vdoc.classList.add("on");
  el.vedit.classList.remove("on");
  TL.open = false;

  el.audio.src = `/api/projects/${encodeURIComponent(name)}/audio`;
  renderTranscript();
  applyPlan(await api(`/api/projects/${encodeURIComponent(name)}/plan`));
  refreshVoices();
  el.stage.scrollTop = 0;
}

// ------------------------------------------------------------- who is talking
//
// Auto-detection is good and not reliable, and until now the only way to
// correct it was PODCUT_SPEAKERS -- an environment variable, which is no use
// to the person doing the editing. Worse, when it collapses everyone into one
// voice the transcript shows no speaker tags at all, so there is nothing to
// click: the way to fix it has to live somewhere that is always on screen.

async function refreshVoices() {
  if (!S.name) return;
  try {
    S.speakers = await api(`${P()}/speakers`);
  } catch { return; }
  const st = S.speakers || {};
  if (!st.available) { el.voices.classList.add("hidden"); return; }
  const found = st.found || 0;
  const pinned = st.asked_for || 0;
  // "1 voice" on its own reads as a status, not a button -- which is how it
  // was missed in testing. The trailing "change" is what says it can be
  // clicked, and it is spelled out rather than left to an icon.
  const what = found
    ? `${found} ${found === 1 ? "voice" : "voices"}`
    : "no speaker labels";
  el.voices.textContent = `${what} \u2014 change`;
  el.voices.title = pinned
    ? `You said there are ${pinned}. Click to change that.`
    : "Click to say how many people are talking.";
  el.voices.classList.remove("hidden");
  showDetail(true);
}

el.voices.onclick = () => {
  const st = S.speakers || {};
  const found = st.found || 0;
  const pinned = st.asked_for || 0;
  const body = found
    ? `It worked out ${found}. If that is wrong, type how many people actually talk in this episode and it will label them again. Nothing you have cut will move.`
    : "It could not tell the voices apart. Type how many people talk in this episode and it will try again, told the number. Nothing you have cut will move.";
  modal("How many people are talking?", body,
        // Arrow functions on purpose: a bare `onClick: relabel` is handed
        // the click event as its first argument, which only happened to
        // behave because a MouseEvent is not 0.
        [{ label: "Label them again", primary: true, onClick: () => relabel() },
         { label: "Work it out itself", onClick: () => relabel(0) },
         { label: "Cancel", onClick: modalClose }],
        // A real value, not a placeholder. The placeholder rendered as a
        // greyed "2" that looked filled in, so pressing the obvious blue
        // button on an empty field answered "Give a number between 1 and 10".
        // Two is also the right guess for an interview.
        { ask: true, value: String(pinned || 2), placeholder: "2" });
};

async function relabel(forced) {
  const auto = forced === 0;
  const typed = auto ? 0 : parseInt(el.ovInput.value.trim(), 10);
  if (!auto && (!Number.isFinite(typed) || typed < 1 || typed > 10)) {
    say("Give a number between 1 and 10.");
    return;
  }
  modalClose();
  try {
    const job = await post(`${P()}/relabel`, { n_speakers: auto ? 0 : typed });
    await runJob(job, (j) => say(j.message || "working out who is speaking"));
    // The words and their timings are untouched, so only the labels and the
    // paragraph breaks need redrawing -- the plan and the audio stay put.
    S.transcript = await api(`${P()}/transcript`);
    renderTranscript();
    applyPlan(S.plan);
    await refreshVoices();
    const n = (S.speakers || {}).found || 0;
    say(n ? `${n} ${n === 1 ? "voice" : "voices"} \u2014 click a name to say who it is` : "still could not tell them apart");
  } catch (err) { say(err.message); }
}

// ---------------------------------------------------------------- render

/** A scannable list down the side, so a 70-minute episode can be navigated.
 *
 * Built from the episode's own shape -- a change of voice, or a pause -- and
 * not from anything the model says, so it costs nothing and is always there.
 * Paragraphs are merged until an entry is worth its own line; 1094 of them is
 * not an outline.
 */
const OUTLINE_MIN_S = 75;

function renderOutline(paras) {
  if (!el.outline) return;
  el.outline.innerHTML = "";
  if (paras.length < 4) { el.outline.classList.add("hidden"); return; }

  const entries = [];
  for (const para of paras) {
    const last = entries[entries.length - 1];
    // Merge on length alone. Breaking on a change of voice was the first
    // try and it is wrong: 191 handovers over 70 minutes gives 200 entries,
    // which is a list of turns, not an outline. What this has to answer is
    // "roughly where am I", so entries are a minute or so of episode each.
    if (last && last.to - last.at < OUTLINE_MIN_S) {
      last.to = para.to;
      if (last.label.length < 56 && para.text.length) {
        last.label += " " + para.text.slice(0, 6).join(" ");
      }
      continue;
    }
    entries.push({
      at: para.at, to: para.to, who: para.who,
      label: para.text.slice(0, 10).join(" "),
    });
  }

  const frag = document.createDocumentFragment();
  for (const entry of entries) {
    const row = document.createElement("button");
    row.className = "orow";
    row.type = "button";
    row.dataset.at = String(entry.at);
    const when = document.createElement("span");
    when.className = "owhen";
    when.textContent = fmt(entry.at);
    const text = document.createElement("span");
    text.className = "otext";
    text.textContent = entry.label;
    const len = document.createElement("span");
    len.className = "olen";
    len.textContent = Math.round((entry.to - entry.at) / 60) >= 1
      ? Math.round((entry.to - entry.at) / 60) + "m"
      : Math.round(entry.to - entry.at) + "s";
    row.append(when, text, len);
    frag.appendChild(row);
  }
  el.outline.appendChild(frag);
  el.outline.classList.remove("hidden");
}

function renderTranscript() {
  el.doc.innerHTML = "";
  S.spans = [];
  S.gaps = [];
  S.posOf = new Map();
  const words = S.transcript.words;
  words.forEach((w, i) => S.posOf.set(w.id, i));

  // Paragraphs: break where the speaker pauses, or every ~110 words, so the
  // page reads like a document rather than a wall.
  const segs = S.transcript.segments.length
    ? S.transcript.segments
    : [{ word_ids: words.map((w) => w.id), start: 0, end: S.transcript.duration }];

  const names = S.transcript.speaker_names || {};
  const shown = (label) => names[label] || label;

  let p = null, count = 0, prevEnd = null, prevWho = null;
  const frag = document.createDocumentFragment();
  // Each paragraph carries where it is and how long it runs. Without that the
  // page is words and nothing else, and there is no way to judge "is this
  // worth cutting?" without playing it.
  const paras = [];
  const stamp = () => {
    const last = paras[paras.length - 1];
    if (!last) return;
    last.mark.textContent = `${fmt(last.at)} \u00b7 ${Math.round(last.to - last.at)}s`;
  };
  for (const seg of segs) {
    const gap = prevEnd === null ? 0 : seg.start - prevEnd;
    const who = seg.speaker || null;
    // A new voice always starts a new paragraph, whatever the pause: that is
    // what makes a transcript readable as a conversation.
    const changed = who !== prevWho;
    if (!p || changed || gap > 1.2 || count > 110) {
      stamp();
      p = document.createElement("p");
      const mark = document.createElement("button");
      mark.className = "at";
      mark.type = "button";
      mark.dataset.at = String(seg.start);
      mark.title = "Play from here";
      p.appendChild(mark);
      paras.push({ mark, at: seg.start, to: seg.end, who, text: [] });
      if (who && changed) {
        const tag = document.createElement("button");
        tag.className = "who";
        tag.type = "button";
        tag.dataset.speaker = who;
        tag.textContent = shown(who);
        tag.title = "Click to say who this is";
        p.appendChild(tag);
      }
      frag.appendChild(p);
      count = 0;
    }
    prevWho = who;
    for (const id of seg.word_ids) {
      const pos = S.posOf.get(id);
      if (pos === undefined) continue;
      const span = document.createElement("span");
      span.className = "w";
      span.dataset.w = String(id);
      span.textContent = words[pos].text;
      p.appendChild(span);
      // The space is a span of its own. Without it a marked passage is a row
      // of coloured words with white slots between them -- stripes, not a
      // block -- and the strikethrough on a cut breaks at every space too.
      const gap = document.createElement("span");
      gap.className = "sp";
      gap.textContent = " ";
      p.appendChild(gap);
      S.spans[pos] = span;
      S.gaps[pos] = gap;
      if (paras.length) {
        const here = paras[paras.length - 1];
        here.to = words[pos].end;
        if (here.text.length < 14) here.text.push(words[pos].text);
      }
      count++;
    }
    prevEnd = seg.end;
  }
  stamp();
  el.doc.appendChild(frag);
  renderOutline(paras);

  // Any word a segment forgot still has to be clickable and cuttable.
  words.forEach((w, i) => {
    if (S.spans[i]) return;
    const span = document.createElement("span");
    span.className = "w";
    span.dataset.w = String(w.id);
    span.textContent = w.text;
    el.doc.lastElementChild.appendChild(span);
    const gap = document.createElement("span");
    gap.className = "sp";
    gap.textContent = " ";
    el.doc.lastElementChild.appendChild(gap);
    S.spans[i] = span;
    S.gaps[i] = gap;
  });
}

function applyPlan(plan) {
  S.plan = plan;
  S.removals = plan.removals || [];

  for (const span of S.spans) {
    if (span) span.classList.remove("cut", "prop", "pl", "pr");
  }
  for (const gap of S.gaps) if (gap) gap.classList.remove("cut", "prop");

  // Mark a word range, gaps included, and round only its two outer ends so a
  // passage reads as one block with a beginning and an end.
  const mark = (c, cls) => {
    const a = S.posOf.get(c.start_word_id), b = S.posOf.get(c.end_word_id);
    if (a === undefined || b === undefined) return 0;
    const lo = Math.min(a, b), hi = Math.max(a, b);
    let n = 0;
    for (let i = lo; i <= hi; i++) {
      if (S.spans[i]) { S.spans[i].classList.add(cls); n++; }
      if (i < hi && S.gaps[i]) S.gaps[i].classList.add(cls);
    }
    if (S.spans[lo]) S.spans[lo].classList.add("pl");
    if (S.spans[hi]) S.spans[hi].classList.add("pr");
    return n;
  };

  let nWords = 0;
  S.proposals = [];
  // Suggestions first, so an accepted cut that overlaps one still shows as
  // cut rather than as a question.
  for (const c of plan.cuts) if (c.proposed) { mark(c, "prop"); S.proposals.push(c); }
  for (const c of plan.cuts) if (c.enabled) nWords += mark(c, "cut");

  const saved = plan.original_seconds - plan.edited_seconds;
  el.lengths.innerHTML =
    `${fmt(plan.original_seconds)} &rarr; <b>${fmt(plan.edited_seconds)}</b>` +
    (saved > 0.5 ? ` <span class="saved">(${fmt(saved)} shorter)</span>` : "");

  // Where the saving came from, on a line of its own so the header cannot
  // reflow and shove the buttons about as the numbers change. Pause trimming
  // runs whether or not anything is cut, so without this a freshly opened
  // episode looks shorter for no visible reason.
  const parts = [];
  // What is waiting goes first: it is the only line that asks him for
  // something, and it says how much time the answer is worth.
  if (S.proposals.length) {
    const worth = S.proposals.reduce(
      (t, c) => t + Math.max(0, (c.end_seconds || 0) - (c.start_seconds || 0)), 0);
    parts.push(
      plural(S.proposals.length, "suggestion", "suggestions") + " to look at"
      + (worth > 1 ? ` (${fmt(worth)})` : ""));
  }
  if (nWords) parts.push(plural(nWords, "word cut", "words cut"));
  if (plan.n_pauses) {
    parts.push(plural(plan.n_pauses, "long pause", "long pauses") + " tightened automatically");
  }
  if (plan.skipped && plan.skipped.length) {
    parts.push(plural(plan.skipped.length, "cut too tight to make", "cuts too tight to make"));
  }
  el.detailParts.textContent = parts.join("  \u00b7  ");
  // At narrow widths the toolbar drops the lengths, so this line carries them.
  el.detailLengths.textContent =
    `${fmt(plan.original_seconds)} \u2192 ${fmt(plan.edited_seconds)}` +
    (saved > 0.5 ? ` (${fmt(saved)} shorter)` : "") +
    (parts.length ? "  \u00b7  " : "");
  showDetail(parts.length);

  el.undo.disabled = !plan.can_undo;
  el.undo.title = plan.can_undo ? `Undo ${plan.undo_label} (⌘Z)` : "Nothing to undo";
  el.redo.classList.toggle("hidden", !plan.can_redo);
  el.redo.title = plan.can_redo ? `Redo ${plan.redo_label}` : "";
  el.restore.disabled = !plan.cuts.some((c) => c.enabled);

  drawStrip();
}

let detailWanted = false;

function showDetail(hasParts) {
  detailWanted = !!hasParts;
  // Hide the strip only when it would be empty: under 900px it still shows
  // the lengths, because the toolbar no longer does.
  el.detail.classList.toggle("hidden", !detailWanted && window.innerWidth > 900);
}

window.addEventListener("resize", () => showDetail(detailWanted));

function drawStrip() {
  for (const n of [...el.strip.querySelectorAll(".gone, .sugg")]) n.remove();
  const total = S.plan.original_seconds || S.transcript.duration || 1;
  // Four suggestions in a seventy-minute transcript are impossible to find by
  // scrolling. On the strip they are four marks, and the strip already seeks.
  for (const c of S.proposals) {
    if (c.start_seconds === undefined) continue;
    const d = document.createElement("div");
    d.className = "sugg";
    d.style.left = (c.start_seconds / total) * 100 + "%";
    d.style.width = `max(2px, ${((c.end_seconds - c.start_seconds) / total) * 100}%)`;
    d.title = "A suggested cut — click to hear it";
    el.strip.insertBefore(d, el.head);
  }
  for (const r of S.removals) {
    const d = document.createElement("div");
    d.className = "gone";
    d.style.left = (r.start / total) * 100 + "%";
    // A 200 ms removal on a 70-minute strip is a third of a pixel: show a
    // hairline instead of nothing, or the strip would look wrong.
    d.style.width = `max(1.5px, ${((r.end - r.start) / total) * 100}%)`;
    el.strip.insertBefore(d, el.head);
  }
}

async function refreshPlan(promise) {
  try { applyPlan(await promise); }
  catch (e) { say(e.message); }
}

// ---------------------------------------------------------------- editing

const P = () => `/api/projects/${encodeURIComponent(S.name)}`;

function cutAt(wordId) {
  // The enabled cut covering this word, if any.
  const pos = S.posOf.get(wordId);
  for (const c of S.plan.cuts) {
    if (!c.enabled) continue;
    const a = S.posOf.get(c.start_word_id), b = S.posOf.get(c.end_word_id);
    if (a === undefined || b === undefined) continue;
    if (pos >= Math.min(a, b) && pos <= Math.max(a, b)) return c;
  }
  return null;
}

// The suggested passage covering this word, if any. Separate from cutAt:
// a suggestion is not a cut, and the two offer different choices.
function proposalAt(wordId) {
  const pos = S.posOf.get(wordId);
  for (const c of S.plan.cuts) {
    if (!c.proposed) continue;
    const a = S.posOf.get(c.start_word_id), b = S.posOf.get(c.end_word_id);
    if (a === undefined || b === undefined) continue;
    if (pos >= Math.min(a, b) && pos <= Math.max(a, b)) return c;
  }
  return null;
}

el.undo.onclick = () => refreshPlan(post(`${P()}/undo`));
el.redo.onclick = () => refreshPlan(post(`${P()}/redo`));
el.restore.onclick = () => {
  const n = S.plan.cuts.filter((c) => c.enabled).length;
  // Pause tightening is not a cut and restore-all does not touch it, so do not
  // promise the full length back while it is still running.
  const after = S.plan.n_pauses
    ? "Only the automatic pause tightening stays."
    : "The episode goes back to its full length.";
  modal("Put everything back?", `This turns off all ${n} cuts. ${after} You can undo it.`,
    [
      { label: "Cancel", onClick: modalClose },
      { label: "Put everything back", primary: true, onClick: async () => {
          modalClose();
          await refreshPlan(post(`${P()}/restore-all`));
        } },
    ]);
  el.ovBar.parentElement.classList.add("hidden");
};

// ---------------------------------------------------------------- popover

const WHY = {
  filler: "a filler word",
  retake: "a repeated start",
  instruction: "what you asked for",
  tangent: "goes off the subject",
  digression: "wanders away and comes back",
  repetition: "says again what was already said",
  dead_end: "starts something and drops it",
};

function hidePop() { el.pop.classList.remove("on"); }

function showPop(rect, buttons) {
  el.pop.innerHTML = "";
  for (const b of buttons) {
    if (b.text !== undefined) {        // a plain note, not a choice
      const note = document.createElement("span");
      note.className = "note";
      note.textContent = b.text;
      el.pop.appendChild(note);
      continue;
    }
    const btn = document.createElement("button");
    btn.textContent = b.label;
    btn.onclick = (e) => { e.stopPropagation(); b.onClick(); };
    el.pop.appendChild(btn);
  }
  el.pop.classList.add("on");
  const w = el.pop.offsetWidth, h = el.pop.offsetHeight;
  const x = Math.min(Math.max(8, rect.left + rect.width / 2 - w / 2), innerWidth - w - 8);
  // Flip below the word when there is no room above it. The boundary is the
  // top of the transcript, not of the window, or the popover would float over
  // the toolbar.
  const ceiling = el.stage.getBoundingClientRect().top;
  let y = rect.top + scrollY - h - 9;
  if (rect.top - h - 9 < ceiling) y = rect.bottom + scrollY + 9;
  el.pop.style.left = x + "px";
  el.pop.style.top = y + "px";
}

/** Word ids the user has selected, or null. */
function selectedRange() {
  const sel = window.getSelection();
  if (!sel || sel.isCollapsed || sel.rangeCount === 0) return null;
  const range = sel.getRangeAt(0);
  if (!el.doc.contains(range.commonAncestorContainer)) return null;

  const touched = [...el.doc.querySelectorAll(".w")].filter((s) => range.intersectsNode(s));
  if (!touched.length) return null;
  const ids = touched.map((s) => Number(s.dataset.w));
  const positions = ids.map((id) => S.posOf.get(id)).filter((p) => p !== undefined);
  if (!positions.length) return null;
  const lo = Math.min(...positions), hi = Math.max(...positions);
  return {
    startId: S.transcript.words[lo].id,
    endId: S.transcript.words[hi].id,
    rect: range.getBoundingClientRect(),
    count: hi - lo + 1,
  };
}

async function cutSelection() {
  const r = selectedRange();
  if (!r) return;
  window.getSelection().removeAllRanges();
  hidePop();
  await refreshPlan(post(`${P()}/cuts`, { start_word_id: r.startId, end_word_id: r.endId }));
}

document.addEventListener("selectionchange", () => {
  if (!S.name) return;
  const r = selectedRange();
  if (!r) { if (el.pop.dataset.mode === "sel") hidePop(); return; }
  el.pop.dataset.mode = "sel";
  showPop(r.rect, [
    { label: "✂ Cut this", onClick: cutSelection },
    { label: "▶ Hear it", onClick: () => {
        const w = S.transcript.words[S.posOf.get(r.startId)];
        const end = S.transcript.words[S.posOf.get(r.endId)].end;
        playFrom(w.start, { until: end, through: true });
      } },
  ]);
});

el.doc.addEventListener("click", (e) => {
  const mark = e.target.closest(".at");
  if (mark) { playFrom(Number(mark.dataset.at)); hidePop(); return; }
  const span = e.target.closest(".w");
  if (!span) return;
  const sel = window.getSelection();
  if (sel && !sel.isCollapsed) return;                    // a drag, not a click
  const id = Number(span.dataset.w);
  const word = S.transcript.words[S.posOf.get(id)];
  const cut = cutAt(id);

  // A suggestion asks a question, so it gets the question's buttons. Nothing
  // has been removed here: "Cut this" is the first thing that would remove it.
  if (!cut) {
    const sugg = proposalAt(id);
    if (sugg) {
      el.pop.dataset.mode = "sugg";
      const sa = S.posOf.get(sugg.start_word_id), sb = S.posOf.get(sugg.end_word_id);
      const from = S.transcript.words[Math.min(sa, sb)].start;
      const to = S.transcript.words[Math.max(sa, sb)].end;
      const words = Math.abs(sb - sa) + 1;
      showPop(span.getBoundingClientRect(), [
        { text: `${sugg.note || WHY[sugg.reason] || "suggested"} — `
                + `${words} words, ${fmt(to - from)}` },
        // through: it is still in the audio, and the pause trimming inside it
        // should not make the playhead jump while he is judging it.
        { label: "▶ Hear it", onClick: () => playFrom(from, { until: to, through: true }) },
        { label: "✂ Cut this", onClick: async () => {
            hidePop();
            await refreshPlan(post(`${P()}/cuts/${sugg.id}/enabled`, { enabled: true }));
          } },
        { label: "Keep it", onClick: async () => {
            hidePop();
            await refreshPlan(post(`${P()}/cuts/${sugg.id}/enabled`, { enabled: false }));
          } },
      ]);
      return;
    }
    playFrom(word.start);
    hidePop();
    return;
  }

  el.pop.dataset.mode = "cut";
  const a = S.posOf.get(cut.start_word_id), b = S.posOf.get(cut.end_word_id);
  const from = S.transcript.words[Math.min(a, b)].start;
  const to = S.transcript.words[Math.max(a, b)].end;
  const why = cut.note || WHY[cut.reason];
  showPop(span.getBoundingClientRect(), [
    ...(cut.source === "ai" && why ? [{ text: why }] : []),
    { label: "▶ Hear what was cut", onClick: () => playFrom(from, { until: to, through: true }) },
    // Only for cuts that are actually being made: there are no edges to move
    // on a cut that is switched off.
    ...(cut.enabled ? [{ label: "⇤⇥ Adjust the edges", onClick: () => openTrim(cut) }] : []),
    { label: "↩ Put this back", onClick: async () => {
        hidePop();
        await refreshPlan(post(`${P()}/cuts/${cut.id}/enabled`, { enabled: false }));
      } },
  ]);
});

// Click a speaker's name to say who it really is. The name is kept beside the
// transcript, not in it: renaming must never rewrite the words.
el.doc.addEventListener("click", async (e) => {
  const tag = e.target.closest(".who");
  if (!tag) return;
  const label = tag.dataset.speaker;
  // Names are stored by position ("1" is whoever talks most), because the
  // transcript keeps the canonical label and is never rewritten.
  const position = (label.match(/\d+/) || [])[0];
  if (!position) return;
  const names = S.transcript.speaker_names || {};
  const shown = names[label] || "";
  const save = async () => {
    const name = el.ovInput.value.trim();
    modalClose();
    try {
      const got = await put(`${P()}/speakers`, { names: { [position]: name } });
      S.transcript.speaker_names = got.names || {};
      renderTranscript();
      applyPlan(S.plan);
    } catch (err) { say(err.message); }
  };
  modal("Who is this?",
        `Every “${shown || label}” in the transcript gets this name. Leave it empty to go back to ${label}.`,
        [{ label: "Save", primary: true, onClick: save },
         { label: "Cancel", onClick: modalClose }],
        { ask: true, value: shown, placeholder: label });
});

document.addEventListener("mousedown", (e) => {
  if (!el.pop.contains(e.target) && !e.target.closest(".w")) hidePop();
});

// The outline jumps and plays. It never edits: a list you can accidentally
// cut from is not a list you can scan safely.
el.outline.addEventListener("click", (e) => {
  const row = e.target.closest(".orow");
  if (!row) return;
  for (const other of el.outline.querySelectorAll(".orow.on")) other.classList.remove("on");
  row.classList.add("on");
  playFrom(Number(row.dataset.at));
});

// ---------------------------------------------------------------- playback

let stopAt = null;          // pause here (hearing a selection)
let playThrough = false;    // ignore removals while hearing a cut

function playFrom(t, opts = {}) {
  stopAt = opts.until ?? null;
  playThrough = !!opts.through;
  el.audio.currentTime = Math.max(0, t);
  el.audio.play().catch(() => {});
}

function stopAudio() { el.audio.pause(); stopAt = null; playThrough = false; }

el.play.onclick = () => {
  if (el.audio.paused) { stopAt = null; playThrough = false; el.audio.play().catch(() => {}); }
  else el.audio.pause();
};

for (const ev of ["play", "pause"]) {
  el.audio.addEventListener(ev, () => {
    el.play.innerHTML = el.audio.paused ? "&#9654;" : "&#10073;&#10073;";
  });
}

/** The removal containing t, if any. */
function removalAt(t) {
  let lo = 0, hi = S.removals.length - 1;
  while (lo <= hi) {
    const mid = (lo + hi) >> 1, r = S.removals[mid];
    if (t < r.start) hi = mid - 1;
    else if (t >= r.end) lo = mid + 1;
    else return r;
  }
  return null;
}

el.audio.addEventListener("timeupdate", () => {
  const t = el.audio.currentTime;

  if (stopAt !== null && t >= stopAt) { el.audio.pause(); stopAt = null; playThrough = false; }
  else if (!playThrough) {
    // Playing the EDITED episode: jump over anything that is cut. This is the
    // same removal list the export uses, so what he hears is what he gets
    // (minus the 15 ms crossfade, which only the export applies).
    const r = removalAt(t);
    if (r) { el.audio.currentTime = r.end + 0.001; return; }
  }

  const total = S.plan ? S.plan.original_seconds : el.audio.duration || 1;
  el.head.style.left = (t / total) * 100 + "%";
  if (TL.open) { TL.head = finishedNow(t); placeHead(); }
  el.clock.textContent = `${fmt(editedPositionOf(t))} / ${fmt(S.plan ? S.plan.edited_seconds : total)}`;
  highlight(t);
});

/** Where we are in the EDITED episode, which is the number he cares about. */
function editedPositionOf(t) {
  let gone = 0;
  for (const r of S.removals) {
    if (r.end <= t) gone += r.end - r.start;
    else if (r.start < t) gone += t - r.start;
    else break;
  }
  return t - gone;
}

function highlight(t) {
  const words = S.transcript.words;
  let lo = 0, hi = words.length - 1, found = -1;
  while (lo <= hi) {
    const mid = (lo + hi) >> 1;
    if (t < words[mid].start) hi = mid - 1;
    else if (t > words[mid].end) lo = mid + 1;
    else { found = mid; break; }
  }
  const span = found >= 0 ? S.spans[found] : null;
  if (span === S.nowSpan) return;
  if (S.nowSpan) S.nowSpan.classList.remove("now");
  S.nowSpan = span;
  if (!span) return;
  span.classList.add("now");
  const box = span.getBoundingClientRect();
  if (box.top < 70 || box.bottom > innerHeight - 70) {
    span.scrollIntoView({ block: "center", behavior: "smooth" });
  }
}

el.strip.addEventListener("click", (e) => {
  const box = el.strip.getBoundingClientRect();
  const total = S.plan ? S.plan.original_seconds : el.audio.duration || 1;
  playFrom(((e.clientX - box.left) / box.width) * total);
});

// ---------------------------------------------------------------- export

el.save.onclick = async () => {
  const n = S.plan.cuts.filter((c) => c.enabled).length;
  modal("Save the edited episode?",
    n ? `${plural(n, "cut", "cuts")} will be applied. The recording you started with is not touched.`
      : "Nothing is cut yet, so this will just re-save the episode as it is.",
    [
      { label: "Cancel", onClick: modalClose },
      { label: "Save it", primary: true, onClick: doExport },
    ]);
  el.ovBar.parentElement.classList.add("hidden");
};

async function doExport() {
  modal("Saving", "this takes a minute or two");
  modalProgress(0.05);
  try {
    const job = await post(`${P()}/export`, { loudnorm: true });
    const done = await runJob(job, (j) => modalProgress(j.progress, j.message));
    const file = (done.result.files || [])[0];
    const where = `${P()}/exports/${file}`;
    modal("Saved", `${file} — ${fmt(done.result.seconds)} long.` +
      (done.result.original_unchanged ? " Your original recording is untouched." : ""),
      [
        { label: inApp() ? "Show the file" : "Download it", onClick: async () => {
            if (inApp()) {
              await window.pywebview.api.reveal(S.name, file);
              return;
            }
            // ?download=1 makes the server send it as an attachment, so the
            // browser saves it instead of playing an mp3 in a new tab.
            const link = document.createElement("a");
            link.href = `${where}?download=1`;
            link.download = file;
            document.body.appendChild(link);
            link.click();
            link.remove();
          } },
        { label: "Done", primary: true, onClick: modalClose },
      ]);
    el.ovBar.parentElement.classList.add("hidden");
  } catch (e) {
    modalClose();
    say("Could not save: " + e.message);
  }
}

// ---------------------------------------------------------------- ask the AI

el.find.onclick = async () => {
  if (!(CONFIG && CONFIG.has_key)) { openSettings(); return; }
  modal("Reading the episode", "the AI is deciding what to suggest");
  modalProgress(0.03);
  try {
    const job = await post(`${P()}/suggest`, { instructions: el.instructions.value.trim() });
    const done = await runJob(job, (j) => modalProgress(j.progress, j.message));
    modalClose();
    await refreshPlan(api(`${P()}/plan`));
    const n = done.result.n_cuts, bad = done.result.n_rejected;
    say(
      (n
        ? `${plural(n, "passage", "passages")} suggested, and nothing has been cut. `
          + "The highlighted parts are only marked — click one to hear it, then "
          + "cut it or keep it. They are on the strip too."
        : "Nothing stood out as worth cutting.")
      + (bad ? ` (${plural(bad, "suggestion", "suggestions")} did not match the transcript ` +
               `and ${bad === 1 ? "was" : "were"} dropped.)` : ""),
      true,
    );
  } catch (e) {
    modalClose();
    say("The AI pass failed: " + e.message);
  }
};

// The filler pass is a second, optional pass, and a single decision rather
// than 186 of them. It is accurate -- the words it removes really are "uh"s
// and real stutters -- but 177 of its 186 cuts on the real episode splice
// between two words with no pause at all, and that is what made the export
// sound choppy. So it is offered, listened to, and switched off as a group.
el.tidy.onclick = async () => {
  const already = (S.plan && S.plan.cuts || []).filter(
    (c) => c.source === "ai" && TIDY_REASONS.has(c.reason),
  );
  if (already.length) {
    const on = already.some((c) => c.enabled);
    await refreshPlan(post(`${P()}/cuts/tidy`, { enabled: !on }));
    say(on
      ? `Put back ${plural(already.length, "filler word", "filler words")}. `
        + "Listen again — this is the pass that can sound choppy."
      : `Tidied ${plural(already.length, "filler word", "filler words")}.`,
      true);
    return;
  }
  modal("Listening for filler", "finding the \u201cum\u201ds and the repeated words");
  modalProgress(0.03);
  try {
    const job = await post(`${P()}/suggest`,
      { instructions: el.instructions.value.trim(), mode: "tidy" });
    const done = await runJob(job, (j) => modalProgress(j.progress, j.message));
    modalClose();
    await refreshPlan(api(`${P()}/plan`));
    say(`${plural(done.result.n_cuts, "filler word", "filler words")} tidied. `
        + "Hear it before you keep it — lots of small cuts can sound choppy.", true);
  } catch (e) {
    modalClose();
    say("The filler pass failed: " + e.message);
  }
};

// Keep what he typed, so running it again does not mean typing it again.
el.instructions.addEventListener("change", () => {
  if (!S.name) return;
  api(`${P()}/instructions`,
      { method: "PUT", body: JSON.stringify({ text: el.instructions.value }) })
    .catch(() => {});
});

el.back.onclick = () => showHome().catch((e) => say(e.message));


// ---------------------------------------------------------------- settings

// The key itself never comes back from the server; only whether one is set
// and its last four characters, so two keys can be told apart.
let CONFIG = null;

function describeKey(c) {
  const where = {
    keychain: "It is kept in this Mac's Keychain.",
    file: "It is kept in a private file in your home folder.",
  }[c.key_source] || "";
  switch (c.key_source) {
    case null:
    case undefined:
      return ["No key saved yet. Without one the AI cannot suggest cuts; everything else works.", ""];
    case "environment":
      return ["A key is set in this computer's environment, so it is managed outside this app.", "good"];
    case "ant":
      return ["Signed in with the Anthropic command line.", "good"];
    default:
      return [`A key is saved (ending ${c.key_hint}). ${where}`, "good"];
  }
}

function paintSettings(c) {
  CONFIG = { ...(CONFIG || {}), ...c };
  const [text, tone] = describeKey(CONFIG);
  el.keyState.textContent = text;
  el.keyState.className = "state " + tone;

  const editable = CONFIG.editable !== false;
  el.keyInput.disabled = !editable;
  el.keySave.disabled = !editable;
  el.keyRemove.disabled = !editable || !CONFIG.has_key;
  el.keyCheck.disabled = !CONFIG.has_key;

  el.prefLoudnorm.checked = !!CONFIG.loudnorm;
  el.prefTrim.checked = !!CONFIG.trim_silence;
  paintModels();
  paintAsk();
}

/** With no key the box stays visible and becomes the way in to Settings:
    hidden, nobody would ever find the feature. */
function paintAsk() {
  if (!S.name) return;
  const ready = !!(CONFIG && CONFIG.has_key);
  el.ask.classList.remove("hidden");
  el.instructions.disabled = !ready;
  el.find.textContent = ready ? "Suggest cuts for me" : "Set up the AI\u2026";
  const chosen = (CONFIG.models || []).find((m) => m.id === CONFIG.model);
  el.askhint.textContent = ready
    ? ""
    : `Needs an Anthropic key — ${chosen ? money(chosen.reference_usd) : "a few pence"} an episode.`;
}

function paintModels() {
  if (!CONFIG || !CONFIG.models) return;
  el.models.innerHTML = "";
  for (const m of CONFIG.models) {
    const usd = (S.costs && S.costs[m.id] !== undefined) ? S.costs[m.id] : m.reference_usd;
    const per = (S.costs && S.costs[m.id] !== undefined)
      ? "for this episode" : `for a ${CONFIG.reference_minutes}-minute episode`;

    const row = document.createElement("label");
    row.className = "choice" + (m.id === CONFIG.model ? " on" : "");
    row.innerHTML =
      `<input type="radio" name="model">` +
      `<span class="grow"><span class="price"></span>` +
      `<span class="label"></span><span class="blurb"></span></span>`;
    row.querySelector("input").checked = m.id === CONFIG.model;
    row.querySelector(".label").textContent = m.label;
    row.querySelector(".price").textContent = `${money(usd)} ${per}`;
    row.querySelector(".blurb").textContent = m.blurb;
    row.onclick = () => savePrefs({ model: m.id });
    el.models.appendChild(row);
  }
}

/** Pennies read better than $0.0185 for someone deciding if this is worth it. */
function money(usd) {
  if (usd === undefined || usd === null) return "";
  if (usd < 0.01) return "under 1\u00a2";
  if (usd < 1) return `about ${Math.round(usd * 100)}\u00a2`;
  return `about $${usd.toFixed(2)}`;
}

async function openSettings() {
  hidePop();
  el.settings.classList.add("on");
  el.keyMsg.textContent = "";
  el.keyInput.value = "";
  try {
    paintSettings(await api("/api/settings"));
    if (S.name) {
      const cost = await api(`${P()}/cost`);
      S.costs = Object.fromEntries(cost.models.map((m) => [m.id, m.usd]));
      paintModels();
    }
  } catch (e) { say(e.message); }
}

function closeSettings() {
  el.settings.classList.remove("on");
  el.keyInput.value = "";          // never leave a key sitting in the field
}

async function savePrefs(patch) {
  try {
    paintSettings(await api("/api/settings", { method: "PUT", body: JSON.stringify(patch) }));
    if (S.name) await refreshPlan(api(`${P()}/plan`));   // trim_silence changes it
  } catch (e) { say(e.message); }
}

function keyBusy(busy, note) {
  for (const b of [el.keySave, el.keyCheck, el.keyRemove]) b.disabled = busy;
  el.keyMsg.className = "state";
  el.keyMsg.textContent = note || "";
}

el.keySave.onclick = async () => {
  const key = el.keyInput.value.trim();
  if (!key) { el.keyMsg.className = "state bad"; el.keyMsg.textContent = "Paste a key first."; return; }
  keyBusy(true, "Saving and checking it\u2026");
  try {
    const res = await api("/api/settings/key", { method: "PUT", body: JSON.stringify({ key }) });
    el.keyInput.value = "";
    paintSettings(res);
    el.keyMsg.className = "state " + (res.ok ? "good" : "bad");
    el.keyMsg.textContent = res.message;
  } catch (e) {
    el.keyMsg.className = "state bad";
    el.keyMsg.textContent = e.message;
  } finally { keyBusy(false, el.keyMsg.textContent); paintSettings(CONFIG); }
};

el.keyCheck.onclick = async () => {
  keyBusy(true, "Checking\u2026");
  try {
    const res = await api("/api/settings/key/check", { method: "POST" });
    paintSettings(res);
    el.keyMsg.className = "state " + (res.ok ? "good" : "bad");
    el.keyMsg.textContent = res.message;
  } catch (e) {
    el.keyMsg.className = "state bad";
    el.keyMsg.textContent = e.message;
  } finally { keyBusy(false, el.keyMsg.textContent); paintSettings(CONFIG); }
};

el.keyRemove.onclick = async () => {
  try {
    paintSettings(await api("/api/settings/key", { method: "DELETE" }));
    el.keyMsg.className = "state";
    el.keyMsg.textContent = "Removed.";
  } catch (e) { say(e.message); }
};

el.keyGet.onclick = async () => {
  if (inApp()) await window.pywebview.api.open_console();
  else window.open(CONFIG.console_url, "_blank");
};

// Only shown where there is a session to end: on his Mac there is none.
el.signout.onclick = async () => {
  el.signout.disabled = true;
  try { await post("/api/signout"); } catch { /* going anyway */ }
  location.replace("/signin");
};

el.prefLoudnorm.onchange = () => savePrefs({ loudnorm: el.prefLoudnorm.checked });
el.prefTrim.onchange = () => savePrefs({ trim_silence: el.prefTrim.checked });

el.gear.onclick = openSettings;
el.gearHome.onclick = openSettings;
el.settingsDone.onclick = closeSettings;
el.settings.addEventListener("mousedown", (e) => {
  if (e.target === el.settings) closeSettings();
});

// ---------------------------------------------------------------- keys

document.addEventListener("keydown", (e) => {
  if (el.settings.classList.contains("on")) {
    if (e.key === "Escape") closeSettings();
    return;
  }
  if (!S.name || el.overlay.classList.contains("on")) return;
  if (e.target.tagName === "TEXTAREA" || e.target.tagName === "INPUT") return;
  const mod = e.metaKey || e.ctrlKey;

  if (mod && e.key.toLowerCase() === "z") {
    e.preventDefault();
    if (e.shiftKey) { if (S.plan.can_redo) el.redo.click(); }
    else if (S.plan.can_undo) el.undo.click();
    return;
  }
  if (e.key === " ") { e.preventDefault(); el.play.onclick(); return; }
  if (e.key === "Backspace" || e.key === "Delete") {
    if (selectedRange()) { e.preventDefault(); cutSelection(); }
    return;
  }
  if (e.key === "Escape") {
    hidePop();
    closeTrim();
    window.getSelection().removeAllRanges();
  }
});

// ---------------------------------------------------------------- updating

/* The whole of the update interface. Three states and nothing else:
     - nothing to say        the strip stays hidden
     - a new version         one sentence and an Update button
     - something went wrong  the same strip, in the warning colour, no button

   The strip is never shown while a check is still in flight, so it appears
   once, with an answer, instead of flickering into existence. */

function updateStrip(html, kind) {
  el.updateText.innerHTML = html;
  el.update.className = kind ? kind : "";
  el.update.classList.remove("hidden");
}

function hideUpdateStrip() { el.update.classList.add("hidden"); }

/** Install it, then offer the restart. The only button that runs new code. */
async function applyUpdate(version) {
  el.updateGo.disabled = true;
  modal("Updating\u2026", "Fetching and checking version " + version + ".");
  modalProgress(0.25);
  try {
    const done = await post("/api/update");
    modalProgress(1, "");
    if (done.restartable) {
      modal(
        "Updated to " + done.version,
        "The window needs to reopen to use it. Nothing of yours has changed.",
        [
          { label: "Reopen now", primary: true, onClick: async () => {
              modal("Reopening\u2026", "This takes a few seconds.");
              try { await post("/api/update/restart"); }
              catch (e) { modal("Nearly there", "Quit Podcast Editor and open it "
                                + "again to finish. (" + e.message + ")",
                                [{ label: "OK", primary: true, onClick: modalClose }]); }
            } },
          { label: "Later", onClick: () => {
              modalClose();
              updateStrip("Version " + done.version + " is installed. It starts "
                          + "being used the next time you open the app.", "done");
              el.updateGo.classList.add("hidden");
              el.updateLater.textContent = "Dismiss";
            } },
        ]
      );
    } else {
      modal("Updated to " + done.version,
            "Quit Podcast Editor and open it again to finish.",
            [{ label: "OK", primary: true, onClick: modalClose }]);
    }
  } catch (e) {
    modalClose();
    // Includes the case that matters most: an update that did not verify.
    // No retry button -- retrying would simply fetch the same bad thing.
    updateStrip("This update could not be installed. <i>" + escapeHtml(e.message)
                + "</i>", "bad");
    el.updateGo.classList.add("hidden");
    el.updateLater.textContent = "Dismiss";
  } finally {
    el.updateGo.disabled = false;
  }
}

function escapeHtml(text) {
  const d = document.createElement("div");
  d.textContent = String(text == null ? "" : text);
  return d.innerHTML;
}

/** Ask the server what it found, waiting out a check that is still running. */
async function checkForUpdate() {
  for (let attempt = 0; attempt < 8; attempt++) {
    let u;
    try { u = await api("/api/update"); } catch { return; }

    if (u.just_updated) {
      updateStrip("Updated to version " + escapeHtml(u.just_updated) + ".", "done");
      el.updateGo.classList.add("hidden");
      el.updateLater.textContent = "Dismiss";
      return;
    }
    if (!u.checking) {
      if (!u.available) return;                     // up to date, or not set up
      const notes = u.notes ? "<i>" + escapeHtml(u.notes) + "</i>" : "";
      if (u.can_apply) {
        updateStrip("Version " + escapeHtml(u.version)
                    + " is available. You have " + escapeHtml(u.current) + ". " + notes);
        el.updateGo.onclick = () => applyUpdate(u.version);
      } else if (u.needs_installer) {
        updateStrip("Version " + escapeHtml(u.version) + " is available, but it "
                    + "needs installing rather than updating. " + notes);
        el.updateGo.classList.add("hidden");
      } else {
        updateStrip("Version " + escapeHtml(u.version) + " is available, but this "
                    + "copy cannot update itself. <i>" + escapeHtml(u.problem) + "</i>");
        el.updateGo.classList.add("hidden");
      }
      return;
    }
    await new Promise((r) => setTimeout(r, 1200));
  }
}

el.updateLater.onclick = hideUpdateStrip;

// ---------------------------------------------------------------- start

(async function start() {
  try {
    const health = await api("/api/health");
    CONFIG = { ...health };
    el.sessionRow.classList.toggle("hidden", !health.hosted);
    document.body.classList.toggle("hosted", !!health.hosted);
    if (!health.ffmpeg) {
      say("ffmpeg is not installed, so audio cannot be read. See the README.");
    }
    await showHome();
    const only = new URLSearchParams(location.search).get("open");
    if (only) await openProject(only);
  } catch (e) { say("Could not start: " + e.message); }
  // Last, and never awaited by anything above it: whether there is a new
  // version is the least urgent thing the window does.
  checkForUpdate();
})();

window.podcut = { openProject, showHome, S };   // for the window shell and tests

// ---------------------------------------------------------- trimming a cut
//
// Why this exists at all: a cut's edges are worked out from the words, padded
// away from the neighbours and snapped into the nearest silence. That is right
// nearly always and wrong exactly where it matters most -- at the edge of a
// word, where the end of one and the start of the next are spoken as a single
// sound. There is no clean millisecond there to find, so the only honest
// answer is to let him put the edge where his ear says it goes.

const T = {
  cut: null, win: null, a: 0, b: 0, auto: null,
  levels: [], words: [], minCut: 0.02, dirty: false,
};

const NUDGE_S = 0.02;        // one click, about one consonant
const FINE_S = 0.005;        // with shift held

const atX = (t) => {
  const span = T.win.end - T.win.start || 1;
  return ((t - T.win.start) / span) * el.trimWave.clientWidth;
};
const atT = (x) => {
  const span = T.win.end - T.win.start || 1;
  return T.win.start + (x / (el.trimWave.clientWidth || 1)) * span;
};

async function openTrim(cut) {
  hidePop();
  try {
    const d = await api(`${P()}/cuts/${cut.id}/edges`);
    Object.assign(T, {
      cut, win: d.window, auto: d.automatic, a: d.now.start, b: d.now.end,
      levels: d.levels || [], words: d.words || [],
      minCut: d.min_cut_s || 0.02, dirty: false,
    });
    el.trimWhy.textContent = cut.note || WHY[cut.reason] || "this cut";
    el.trim.classList.remove("hidden");
    drawTrim();
    el.trimA.focus();
  } catch (e) { say(e.message); }
}

function closeTrim() {
  el.trim.classList.add("hidden");
  T.cut = null;
}

/** How quiet it is where an edge sits, 0..1, read off the drawn loudness. */
function loudnessAt(t) {
  if (!T.levels.length) return null;
  const span = T.win.end - T.win.start || 1;
  const i = Math.round(((t - T.win.start) / span) * (T.levels.length - 1));
  return T.levels[Math.min(Math.max(i, 0), T.levels.length - 1)];
}

function drawTrim() {
  const wave = el.trimWave, c = el.trimCanvas;
  const w = wave.clientWidth, h = wave.clientHeight;
  const dpr = window.devicePixelRatio || 1;
  c.width = Math.max(1, Math.round(w * dpr));
  c.height = Math.max(1, Math.round(h * dpr));
  const g = c.getContext("2d");
  g.setTransform(dpr, 0, 0, dpr, 0, 0);
  g.clearRect(0, 0, w, h);

  const ink = getComputedStyle(document.body).getPropertyValue("--ink-soft").trim();
  const n = T.levels.length;
  if (n) {
    g.fillStyle = ink;
    const step = w / n;
    for (let i = 0; i < n; i++) {
      // Drawn from the middle outwards: a waveform, not a bar chart, because
      // that is the shape everyone already knows how to read.
      const tall = Math.max(1, T.levels[i] * (h - 6));
      g.globalAlpha = 0.5;
      g.fillRect(i * step, (h - tall) / 2, Math.max(1, step - 0.5), tall);
    }
    g.globalAlpha = 1;
  } else {
    g.fillStyle = ink;
    g.globalAlpha = 0.3;
    g.fillRect(0, h / 2 - 1, w, 2);
    g.globalAlpha = 1;
  }

  el.trimBand.style.left = atX(T.a) + "px";
  el.trimBand.style.width = Math.max(1, atX(T.b) - atX(T.a)) + "px";
  el.trimA.style.left = atX(T.a) + "px";
  el.trimB.style.left = atX(T.b) + "px";

  // The words, laid out on the same timeline as the audio under them.
  el.trimWords.innerHTML = "";
  for (const word of T.words) {
    const span = document.createElement("span");
    span.className = "tw" + (word.cut ? " gone" : "");
    span.textContent = word.text;
    span.style.left = atX(word.start) + "px";
    span.style.width = Math.max(6, atX(word.end) - atX(word.start)) + "px";
    el.trimWords.appendChild(span);
  }

  const quiet = (t) => {
    const v = loudnessAt(t);
    if (v === null) return "";
    return v < 0.12 ? "lands in silence" : v < 0.3 ? "lands in a breath" : "lands in speech";
  };
  const moved = T.cut && (T.cut.start_at !== null || T.cut.end_at !== null || T.dirty);
  el.trimRead.textContent =
    `cutting ${(T.b - T.a).toFixed(2)}s · start ${quiet(T.a)} · end ${quiet(T.b)}`
    + (moved ? " · set by hand" : "");
  el.trimAuto.disabled = !moved;
}

function moveEdge(which, to) {
  const lo = T.win.start, hi = T.win.end;
  if (which === "a") T.a = Math.min(Math.max(to, lo), T.b - T.minCut);
  else T.b = Math.max(Math.min(to, hi), T.a + T.minCut);
  T.dirty = true;
  drawTrim();
}

async function saveTrim() {
  if (!T.cut || !T.dirty) return;
  T.dirty = false;
  try {
    await refreshPlan(post(`${P()}/cuts/${T.cut.id}/edges`, { start: T.a, end: T.b }));
    // The plan is the truth about this cut now; keep the panel's copy in step.
    const fresh = (S.plan.cuts || []).find((c) => c.id === T.cut.id);
    if (fresh) T.cut = fresh;
    drawTrim();
  } catch (e) { say(e.message); }
}

for (const [grip, which] of [[el.trimA, "a"], [el.trimB, "b"]]) {
  grip.addEventListener("pointerdown", (e) => {
    e.preventDefault();
    grip.setPointerCapture(e.pointerId);
    const rect = el.trimWave.getBoundingClientRect();
    const move = (ev) => moveEdge(which, atT(ev.clientX - rect.left));
    const up = (ev) => {
      grip.releasePointerCapture(ev.pointerId);
      grip.removeEventListener("pointermove", move);
      grip.removeEventListener("pointerup", up);
      saveTrim();
    };
    grip.addEventListener("pointermove", move);
    grip.addEventListener("pointerup", up);
  });
  grip.addEventListener("keydown", (e) => {
    const step = (e.shiftKey ? FINE_S : NUDGE_S) *
      (e.key === "ArrowLeft" ? -1 : e.key === "ArrowRight" ? 1 : 0);
    if (!step) return;
    e.preventDefault();
    moveEdge(which, (which === "a" ? T.a : T.b) + step);
    saveTrim();
  });
}

el.trim.addEventListener("click", (e) => {
  const nudge = e.target.closest("[data-nudge]");
  if (!nudge) return;
  const [which, sign] = nudge.dataset.nudge.split("");
  // "Cut more" means outwards on both sides, so the start goes back and the
  // end goes forward. The arrows read as directions on the timeline either way.
  const step = NUDGE_S * (sign === "-" ? -1 : 1);
  moveEdge(which, (which === "a" ? T.a : T.b) + step);
  saveTrim();
});

el.trimHear.onclick = async () => {
  await saveTrim();
  // No `through`, so playback skips what is being removed: what he hears is
  // the join itself, with a run-up and a run-out either side of it.
  playFrom(Math.max(0, T.a - 0.8), { until: T.b + 0.8 });
};

el.trimAuto.onclick = async () => {
  if (!T.cut) return;
  const id = T.cut.id;
  try {
    await refreshPlan(post(`${P()}/cuts/${id}/edges`, { reset: true }));
    const fresh = (S.plan.cuts || []).find((c) => c.id === id);
    if (fresh) await openTrim(fresh);
  } catch (e) { say(e.message); }
};

el.trimClose.onclick = closeTrim;
window.addEventListener("resize", () => { if (T.cut) drawTrim(); });

// ======================================================================
// The editor view: the finished episode as clips on a timeline
// ======================================================================
//
// The transcript is the main view and stays his dad's default. This is the
// other handle on the same edit, for the two jobs words cannot do:
//
//   * cutting by ear rather than by word -- a breath, a bump, a laugh that
//     ran on, anything the transcript has no entry for;
//   * putting audio IN. An intro or an ad break is not a word range, and no
//     amount of transcript editing will produce one.
//
// Both views write to the same EDL through the same history, so an edit made
// here is undone there and vice versa. There is one edit, shown two ways.
//
// The thing to keep straight is WHICH TIME anything is in. The timeline is
// laid out in finished time -- what you would hear -- but a cut is a span of
// the original recording, and the two only agree until the first cut. Every
// conversion goes through `toSource` and `toFinished` below, which read the
// clip list rather than guessing, so there is one answer and it is the
// renderer's answer.

const TL = {
  clips: [], inserts: [], length: 0, original: 0,
  pxPerSec: 20,
  levels: null,              // whole-episode levels, for zoomed-out drawing
  detail: null,              // {start, end, levels} for the visible window
  sel: null,                 // {from, to} in finished time
  picked: null,              // id of the insert clip being worked on
  open: false,
};

const MIN_PPS = 0.3, MAX_PPS = 400;

const tlX = (t) => t * TL.pxPerSec;
const tlT = (x) => x / TL.pxPerSec;

/** Finished time -> time in the original recording. Null inside an insert. */
function toSource(t) {
  for (const c of TL.clips) {
    if (t >= c.at && t <= c.at + c.length) {
      if (c.kind !== "episode") return null;
      return c.start + (t - c.at);
    }
  }
  return null;
}

/** The episode clip covering a finished time, if any. */
function clipAt(t) {
  return TL.clips.find((c) => t >= c.at && t <= c.at + c.length) || null;
}

async function loadTimeline() {
  const t = await api(`${P()}/timeline`);
  TL.clips = t.clips || [];
  TL.inserts = t.inserts || [];
  TL.length = t.length || 0;
  TL.original = t.original_seconds || 0;
  if (!TL.levels) {
    // One coarse pass over the whole episode, enough for any zoomed-out
    // view. Zooming in asks for detail, below.
    try {
      const w = await api(`${P()}/waveform?start=0&end=${TL.original}&n=3000`);
      TL.levels = w.levels || [];
    } catch { TL.levels = []; }
  }
  for (const ins of TL.inserts) {
    if (ins.levels) continue;
    try {
      const w = await api(
        `${P()}/waveform?file=${encodeURIComponent(ins.file)}&n=600`);
      ins.levels = w.levels || [];
    } catch { ins.levels = []; }
  }
}

function fitTimeline() {
  const width = el.tlScroll.clientWidth - 24;
  TL.pxPerSec = Math.max(MIN_PPS, Math.min(MAX_PPS, width / (TL.length || 1)));
  drawTimeline();
}

function zoomTimeline(factor) {
  // Zoom about the middle of what is on screen, not about zero: zooming out
  // and finding yourself somewhere else is the thing that makes a timeline
  // feel slippery.
  const middle = tlT(el.tlScroll.scrollLeft + el.tlScroll.clientWidth / 2);
  TL.pxPerSec = Math.max(MIN_PPS, Math.min(MAX_PPS, TL.pxPerSec * factor));
  drawTimeline();
  el.tlScroll.scrollLeft = tlX(middle) - el.tlScroll.clientWidth / 2;
}

let waveWanted = 0;
function wantDetail() {
  // Ask for a closer look at the visible window only when the coarse pass
  // is actually coarser than the screen. One request, debounced.
  const seconds = tlT(el.tlScroll.clientWidth);
  const have = (TL.levels || []).length / (TL.original || 1);   // points/second
  if (!TL.original || have >= el.tlScroll.clientWidth / Math.max(seconds, 0.01)) {
    TL.detail = null;
    return;
  }
  const from = Math.max(0, tlT(el.tlScroll.scrollLeft) - seconds * 0.25);
  const to = Math.min(TL.original, from + seconds * 1.5);
  const mine = ++waveWanted;
  clearTimeout(wantDetail.timer);
  wantDetail.timer = setTimeout(async () => {
    try {
      const w = await api(
        `${P()}/waveform?start=${from}&end=${to}&n=${Math.round(el.tlScroll.clientWidth)}`);
      if (mine !== waveWanted) return;        // a later scroll won
      TL.detail = { start: w.start, end: w.end, levels: w.levels || [] };
      drawTimeline();
    } catch { /* the coarse pass still draws */ }
  }, 110);
}

/** Loudest point between two times in the ORIGINAL recording, 0..1.
 *
 * A span, not an instant. One pixel of a zoomed-out timeline covers many
 * readings, and picking one of them at random -- which is what sampling the
 * middle does -- draws a waveform made of whichever readings happened to
 * land under a pixel. It looks like grass, it changes shape as you scroll,
 * and it hides the quiet gaps that are the whole point of looking.
 */
function levelSpan(t0, t1) {
  const d = TL.detail;
  const [src, lo, hi] =
    (d && d.levels.length && t0 >= d.start && t1 <= d.end)
      ? [d.levels, d.start, d.end]
      : [TL.levels || [], 0, TL.original || 1];
  if (!src.length || hi <= lo) return 0;
  const at = (t) => Math.min(src.length - 1, Math.max(0,
    Math.round(((t - lo) / (hi - lo)) * (src.length - 1))));
  let a = at(t0), b = at(t1);
  if (b < a) [a, b] = [b, a];
  let peak = 0;
  for (let i = a; i <= b; i++) if (src[i] > peak) peak = src[i];
  return peak;
}

function drawTimeline() {
  if (!TL.open) return;
  const width = Math.max(1, Math.round(tlX(TL.length)));
  el.tlInner.style.width = width + "px";

  // The canvas covers the visible window only. At 70 minutes and any useful
  // zoom the whole thing is far wider than a canvas is allowed to be, so it
  // is drawn where the eye is and moved as the view scrolls.
  const view = el.tlScroll.clientWidth;
  const left = el.tlScroll.scrollLeft;
  const h = el.tlCanvas.parentElement.clientHeight || 150;
  const dpr = window.devicePixelRatio || 1;
  el.tlCanvas.style.left = left + "px";
  el.tlCanvas.style.width = view + "px";
  el.tlCanvas.style.height = h + "px";
  el.tlCanvas.width = Math.max(1, Math.round(view * dpr));
  el.tlCanvas.height = Math.max(1, Math.round(h * dpr));

  const g = el.tlCanvas.getContext("2d");
  g.setTransform(dpr, 0, 0, dpr, 0, 0);
  g.clearRect(0, 0, view, h);

  const css = getComputedStyle(document.body);
  const ink = css.getPropertyValue("--ink-soft").trim();
  const sugg = css.getPropertyValue("--sugg").trim();
  const mid = h / 2;

  const perPx = tlT(1);
  for (let px = 0; px < view; px++) {
    const t = tlT(left + px);
    const clip = clipAt(t);
    if (!clip) continue;
    let level, colour;
    if (clip.kind === "episode") {
      const from = clip.start + (t - clip.at);
      level = levelSpan(from, from + perPx);
      colour = ink;
    } else {
      const ins = TL.inserts.find((i) => i.id === clip.insert_id);
      const ls = (ins && ins.levels) || [];
      const frac = clip.length ? (t - clip.at) / clip.length : 0;
      level = ls.length ? ls[Math.min(ls.length - 1, Math.round(frac * (ls.length - 1)))] : 0.5;
      colour = sugg;
    }
    const tall = Math.max(1, level * (h - 62));
    g.fillStyle = colour;
    g.globalAlpha = clip.kind === "episode" ? 0.5 : 0.75;
    g.fillRect(px, mid - tall / 2, 1, tall);
  }
  g.globalAlpha = 1;

  drawRuler(g, left, view, h, css);
  layoutClips();
  placeBand();
  placeHead();
}

function drawRuler(g, left, view, h, css) {
  // A tick every so-many seconds, picked so they never crowd: the point of
  // the ruler is to say where you are, and a wall of numbers does not.
  const steps = [1, 2, 5, 10, 15, 30, 60, 120, 300, 600, 900, 1800];
  const step = steps.find((sec) => tlX(sec) > 70) || 3600;
  const g0 = Math.floor(tlT(left) / step) * step;
  g.fillStyle = css.getPropertyValue("--ink-soft").trim();
  g.globalAlpha = 0.55;
  g.font = "10px ui-sans-serif, system-ui, sans-serif";
  for (let t = g0; t <= tlT(left + view); t += step) {
    const px = tlX(t) - left;
    if (px < 0) continue;
    g.fillRect(px, 0, 1, 7);
    g.fillText(fmt(t), px + 3, 11);
  }
  g.globalAlpha = 1;
}

/** The blocks sitting on the timeline: one per piece of added audio. */
function layoutClips() {
  el.tlClips.innerHTML = "";
  for (const clip of TL.clips) {
    if (clip.kind === "episode") continue;
    const ins = TL.inserts.find((i) => i.id === clip.insert_id) || {};
    const box = document.createElement("div");
    box.className = "tlclip" + (TL.picked === clip.insert_id ? " picked" : "");
    box.style.left = tlX(clip.at) + "px";
    box.style.width = Math.max(3, tlX(clip.length)) + "px";
    box.dataset.id = clip.insert_id;
    box.innerHTML =
      `<span class="tlgrip l"></span><span class="tllabel"></span>` +
      `<span class="tlgrip r"></span>`;
    box.querySelector(".tllabel").textContent =
      `${clip.label || "audio"} · ${fmt(clip.length)}`;
    box.title = `${clip.label || "audio"} — drag to move, edges to trim`;
    el.tlClips.appendChild(box);
  }
}

function placeBand() {
  if (!TL.sel) { el.tlBand.classList.add("hidden"); return; }
  const { from, to } = TL.sel;
  el.tlBand.classList.remove("hidden");
  el.tlBand.style.left = tlX(Math.min(from, to)) + "px";
  el.tlBand.style.width = Math.max(1, tlX(Math.abs(to - from))) + "px";
}

function placeHead() {
  const t = S.playing ? (el.audio.currentTime || 0) : (TL.head || 0);
  el.tlHead.style.left = tlX(finishedNow(t)) + "px";
}

/** The episode's own clips, timed as if one insert were not there.
 *
 * Needed while dragging that insert: the pointer is over a layout that still
 * contains it, but it is about to leave the place it is in, and everything
 * after that place slides back by its length. Without this the block follows
 * the pointer and then lands somewhere else, which feels like a bug even
 * though the final position is right.
 */
function layoutWithout(insertId) {
  const out = [];
  let at = 0;
  for (const c of TL.clips) {
    if (c.insert_id === insertId) continue;
    out.push({ start: c.start, end: c.end, at, kind: c.kind, length: c.length });
    at += c.length;
  }
  return out;
}

/** Where a time in the original recording lands in a given layout. */
function finishedIn(layout, sourceTime) {
  let last = 0;
  for (const c of layout) {
    if (c.kind !== "episode") continue;
    if (sourceTime <= c.start) return c.at;
    if (sourceTime <= c.end) return c.at + (sourceTime - c.start);
    last = c.at + c.length;
  }
  return last;
}

/** Where the player is, in finished time. The player runs on the original
    recording and skips removals, so its clock is in source time. */
function finishedNow(sourceTime) {
  for (const c of TL.clips) {
    if (c.kind !== "episode") continue;
    if (sourceTime >= c.start && sourceTime <= c.end) {
      return c.at + (sourceTime - c.start);
    }
  }
  return 0;
}

// ------------------------------------------------- working on the timeline

/** The word a finished time belongs in front of, for anchoring an insert. */
function wordNear(sourceTime) {
  const words = (S.transcript && S.transcript.words) || [];
  if (!words.length) return -1;
  for (const w of words) if (w.start >= sourceTime) return w.id;
  return -1;        // past the last word: the very end
}

function selectionInfo() {
  if (!TL.sel) return null;
  const from = Math.min(TL.sel.from, TL.sel.to);
  const to = Math.max(TL.sel.from, TL.sel.to);
  const a = toSource(from), b = toSource(to);
  return (a === null || b === null || b <= a) ? null : { from, to, a, b };
}

function paintSelection() {
  placeBand();
  const sel = selectionInfo();
  el.tlCut.disabled = !sel;
  el.tlSel.textContent = sel
    ? `${fmt(sel.from)}–${fmt(sel.to)} · ${(sel.to - sel.from).toFixed(1)}s selected`
    : "";
}

// Drag on the waveform to select; drag a block to move it; its edges to trim.
el.tlInner.addEventListener("pointerdown", (e) => {
  const box = e.target.closest(".tlclip");
  const rect = el.tlInner.getBoundingClientRect();
  const at = (ev) => tlT(ev.clientX - rect.left);

  if (box) {
    e.preventDefault();
    const id = box.dataset.id;
    TL.picked = id;
    const grip = e.target.closest(".tlgrip");
    const clip = TL.clips.find((c) => c.insert_id === id);
    const ins = TL.inserts.find((i) => i.id === id);
    if (!clip || !ins) return;
    const grabbed = at(e);
    const without = layoutWithout(id);
    let moved = false, last = null;

    const move = (ev) => {
      const d = at(ev) - grabbed;
      if (Math.abs(d) > 0.02) moved = true;
      if (grip) {
        // Trimming: the edges move inside the added file.
        const from = grip.classList.contains("l");
        const a = from ? Math.max(0, (ins.start_at || 0) + d) : (ins.start_at || 0);
        const b = from ? (ins.end_at ?? ins.duration)
                       : Math.min(ins.duration, (ins.end_at ?? ins.duration) + d);
        if (b - a < 0.05) return;
        last = { start_at: a, end_at: b };
        box.style.left = tlX(clip.at + (from ? d : 0)) + "px";
        box.style.width = Math.max(3, tlX(Math.max(0.05, b - a))) + "px";
      } else {
        // Snap to the word it will actually be anchored to, and show the
        // block where it will actually end up -- in the layout it is about
        // to create, not the one it is leaving.
        const over = toSource(Math.max(0, clip.at + d));
        const wid = over === null ? -1 : wordNear(over);
        const words = (S.transcript && S.transcript.words) || [];
        const w = words.find((x) => x.id === wid);
        const lands = w ? finishedIn(without, w.start)
                        : (without.length ? without[without.length - 1].at
                                            + without[without.length - 1].length : 0);
        last = { before_word_id: wid };
        box.style.left = tlX(lands) + "px";
      }
    };
    const up = async (ev) => {
      el.tlInner.removeEventListener("pointermove", move);
      el.tlInner.removeEventListener("pointerup", up);
      if (!moved || !last) { drawTimeline(); showInsert(id); return; }
      try {
        if (grip) {
          await refreshPlan(post(`${P()}/inserts/${id}`,
                                 { start_at: last.start_at, end_at: last.end_at }));
        } else {
          await refreshPlan(post(`${P()}/inserts/${id}`,
                                 { before_word_id: last.before_word_id }));
        }
        await refreshTimeline();
        showInsert(id);
      } catch (err) { say(err.message); await refreshTimeline(); }
    };
    el.tlInner.setPointerCapture(e.pointerId);
    el.tlInner.addEventListener("pointermove", move);
    el.tlInner.addEventListener("pointerup", up);
    return;
  }

  // Empty timeline: drag out a selection, or click to put the playhead.
  e.preventDefault();
  TL.picked = null;
  const from = at(e);
  TL.sel = { from, to: from };
  let dragged = false;
  const move = (ev) => {
    TL.sel.to = Math.max(0, Math.min(TL.length, at(ev)));
    if (Math.abs(TL.sel.to - from) > 0.05) dragged = true;
    paintSelection();
  };
  const up = (ev) => {
    el.tlInner.removeEventListener("pointermove", move);
    el.tlInner.removeEventListener("pointerup", up);
    if (!dragged) {
      TL.sel = null;
      TL.head = from;
      const src = toSource(from);
      // Seek, do not play: a click is "I want to be here", and a timeline
      // that starts talking every time you touch it is exhausting.
      if (src !== null) { stopAudio(); el.audio.currentTime = Math.max(0, src); }
      paintSelection();
      drawTimeline();
      return;
    }
    paintSelection();
  };
  el.tlInner.setPointerCapture(e.pointerId);
  el.tlInner.addEventListener("pointermove", move);
  el.tlInner.addEventListener("pointerup", up);
  paintSelection();
});

el.tlCut.onclick = async () => {
  const sel = selectionInfo();
  if (!sel) return;
  try {
    applyPlan(await post(`${P()}/cuts/time`, { start: sel.a, end: sel.b }));
    TL.sel = null;
    await refreshTimeline();
    // What he selected, which is what the episode actually got shorter by.
    // The span in the original recording can be longer -- part of it may
    // already have been cut -- and quoting that number reads as a mistake.
    say(`Cut ${(sel.to - sel.from).toFixed(1)}s.`, true);
  } catch (e) { say(e.message); }
};

/** The panel for one piece of added audio. */
function showInsert(id) {
  const ins = TL.inserts.find((i) => i.id === id);
  if (!ins) { el.tlInfo.textContent = ""; return; }
  el.tlInfo.innerHTML = "";
  const row = document.createElement("span");
  row.className = "tlrow";
  row.innerHTML =
    `<strong class="tlname"></strong>` +
    `<button data-act="play">▶ Hear it</button>` +
    `<button data-act="rename">Rename</button>` +
    `<label>Level <input type="range" min="-20" max="6" step="1"></label>` +
    `<span class="tldb"></span>` +
    `<button data-act="remove">Take it out</button>`;
  row.querySelector(".tlname").textContent = ins.label || ins.file;
  const slider = row.querySelector("input");
  slider.value = String(Math.round(ins.gain_db || 0));
  row.querySelector(".tldb").textContent = `${slider.value} dB`;
  slider.oninput = () => { row.querySelector(".tldb").textContent = `${slider.value} dB`; };
  slider.onchange = async () => {
    try {
      await refreshPlan(post(`${P()}/inserts/${id}`, { gain_db: Number(slider.value) }));
      await refreshTimeline();
    } catch (e) { say(e.message); }
  };
  row.onclick = async (e) => {
    const act = e.target.dataset && e.target.dataset.act;
    if (!act) return;
    if (act === "play") {
      el.audio.pause();
      const sound = new Audio(
        `${P()}/media/${encodeURIComponent(ins.file)}#t=${ins.start_at || 0}`);
      sound.play().catch(() => say("Could not play that."));
      return;
    }
    if (act === "rename") {
      modal("Rename this audio", "What should it be called on the timeline?",
        [{ label: "Save", primary: true, onClick: async () => {
             const name = el.ovInput.value.trim();
             modalClose();
             if (!name) return;
             try {
               await refreshPlan(post(`${P()}/inserts/${id}`, { label: name }));
               await refreshTimeline();
               showInsert(id);
             } catch (err) { say(err.message); }
           } },
         { label: "Cancel", onClick: modalClose }],
        { ask: true, value: ins.label || "" });
      return;
    }
    if (act === "remove") {
      modal(`Take out “${ins.label || ins.file}”?`,
        "It comes off the timeline. The audio file stays in the episode's " +
        "folder, so you can put it back.",
        [{ label: "Cancel", onClick: modalClose },
         { label: "Take it out", primary: true, onClick: async () => {
             modalClose();
             try {
               applyPlan(await del(`${P()}/inserts/${id}`));
               TL.picked = null;
               await refreshTimeline();
               el.tlInfo.textContent = "";
             } catch (err) { say(err.message); }
           } }]);
    }
  };
  el.tlInfo.appendChild(row);
}

el.tlAdd.onclick = () => {
  const picker = document.createElement("input");
  picker.type = "file";
  picker.accept = "audio/*";
  picker.onchange = async () => {
    const file = picker.files && picker.files[0];
    if (!file) return;
    modal("Adding the audio", file.name);
    modalProgress(0.3);
    try {
      const form = new FormData();
      form.append("file", file);
      const got = await api(`${P()}/media/upload`, { method: "POST", body: form });
      modalProgress(0.7);
      // It goes in where the playhead is, which is where he was listening.
      const src = toSource(TL.head || 0);
      applyPlan(await post(`${P()}/inserts`, {
        file: got.file,
        before_word_id: src === null ? -1 : wordNear(src),
      }));
      modalClose();
      await refreshTimeline();
      say(`Added “${got.file}”. Drag it on the timeline to move it.`, true);
    } catch (e) { modalClose(); say(e.message); }
  };
  picker.click();
};

el.tlZin.onclick = () => zoomTimeline(1.6);
el.tlZout.onclick = () => zoomTimeline(1 / 1.6);
el.tlFit.onclick = fitTimeline;
el.tlScroll.addEventListener("scroll", () => { drawTimeline(); wantDetail(); });
window.addEventListener("resize", () => { if (TL.open) drawTimeline(); });

async function refreshTimeline() {
  if (!TL.open) return;
  await loadTimeline();
  drawTimeline();
  paintSelection();
}

// ---------------------------------------------------------- the view switch

async function showView(which) {
  const editing = which === "editor";
  TL.open = editing;
  el.vdoc.classList.toggle("on", !editing);
  el.vedit.classList.toggle("on", editing);
  el.editor.classList.toggle("hidden", !editing);
  el.stage.classList.toggle("hidden", editing);
  if (!editing) return;
  try {
    await loadTimeline();
    if (!TL.pxPerSec || TL.pxPerSec === 20) fitTimeline();
    else drawTimeline();
    wantDetail();
  } catch (e) { say(e.message); }
}

el.vdoc.onclick = () => showView("doc");
el.vedit.onclick = () => showView("editor");
