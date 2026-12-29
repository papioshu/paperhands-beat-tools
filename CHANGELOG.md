# Changelog

## 1.3.0
- **Now SOUNDANCE Beat Manager**, part of the SOUNDANCE Suite. Your library stays where it was
  (`Documents\Paperhand Beat Manager`) and the installer upgrades the old copy in place.
- The default stem model (htdemucs) ships with the installer, so the first split works offline.
- Updates come from the shared SOUNDANCE update list, and every download is checked against its
  SHA-256 before it runs (no hash, no install).
- The installer is one screen with one Install button. It still isn't code-signed, so Windows
  SmartScreen warns on first run (More info → Run anyway).

## 1.2.9
- Tag stretch/BPM-match preview no longer freezes the UI: the phase-vocoder
  render runs off the UI thread (preview, place-on-click, and live playback) and
  plays when ready; unchanged/already-rendered tags play instantly.
- Fixed tags sounding slightly slowed/warbled at "1.00×": stretches within 2% of
  1.0 are inaudible as tempo but warbled through the vocoder — now treated as
  no-ops everywhere (preview, export, save).
- **Half-Time / Double-Time are now literal speeds**: Double-Time plays the tag
  ~2× faster, Half-Time ~2× slower (previously inverted). The out-of-range
  suggestion flips to match. Tags placed in these modes before this version keep
  their old ratio until re-applied.

## 1.2.2
- Right-click menu on the library list: Remove from library, Mark / Unmark for
  Auto Tags.
- Row highlighting: selected rows are purple; rows with unsaved edits are green
  (purple overrides green while selected, green returns on deselect).
- Edits (metadata, tag placement/stretch, gain/layers, auto-tag marks) flag a
  beat as unsaved until written.
- New **Save Changes to JSON** toolbar button (💾): flushes pending edits to the
  per-folder `beats.json`; disabled when there are no unsaved changes.
- Single and batch tagged-preview exports both refresh `previews.json`.
- Non-destructive: Remove drops only the catalog entry; audio files stay on disk.

## 1.2.1
- Keep all AI assistant tooling/config/output out of the repo: ignore `.claude/`,
  `brag-output/`, and common assistant files; untrack the previously committed
  `.claude/settings.json` (stays local).

## 1.2.0

### Tempo-aware tag placement & stretching
- Producer tags can store a **native BPM**; tags are time-stretched to lock to
  the selected beat's BPM.
- **Tempo match** controls in the Tag library: Tag BPM, Match-beat toggle, Mode
  (Normal / Half-Time / Double-Time / Manual), Preserve-pitch toggle, a live
  stretch readout (with a half/double-time suggestion when out of range), and
  Preview.
- Safe stretch limits (0.85×–1.25×); pitch-preserving by default, with an
  optional tape mode where pitch tracks speed.
- Stretch is stored **per placement** and applied by click-placement, Auto-Place,
  and Batch Tag. New **Stretch editor** button fine-tunes each placed tag, with
  in-window help.
- Rendered into tagged previews and tag stems on export. Original tag files and
  the clean master are never modified.

### Library & metadata
- **Auto-detect genre**: reads the file's embedded genre tag, falling back to a
  BPM/key/feature heuristic.
- **Rescan Library (fill missing)** re-analyzes beats missing BPM/key/genre.
- Scans now pick up **embedded cover art** (never overwrites art you set).
- Per-folder **`beats.json`** sidecar written/updated after every scan and on any
  metadata change.
- Scan Folder gains an **Include subfolders** checkbox.

### Selection & duplicates
- **Checkboxes + Select all** in the library; batch actions act on checked beats.
- Duplicates window: **Select all** and a **Mark ignore** option (ignored beats
  stop being flagged as duplicates).

### Batch & exports
- **Batch Tag (manual times)**: place tags at up to 4 manual times (1 required)
  across many beats.
- A **`previews.json`** is written after a batch of tagged previews is generated.

### Fixes
- Auto-Place now defaults to placing a tag **every 30s** (was a single intro tag).
