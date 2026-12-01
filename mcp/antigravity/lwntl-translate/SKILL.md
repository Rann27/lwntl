---
name: lwntl-translate
description: Translate a light-novel volume chapter by chapter through the LWNTL MCP server (rules, glossary, checks and storage live in LWNTL), then run the QA pass. Use when the user asks to translate a series or chapters from LWNTL.
---

# LWNTL translation run

LWNTL (MCP server `lwntl`) is the workbench. It holds the raw chapters, the translation rules, the glossary,
the story so far and the finished translations. You translate; LWNTL checks and stores every part. There are
no files to write: no docx, no scripts, no glossary.md, no side files. Exporting happens in the LWNTL app.

## Agent behaviour: autonomous loop
- Work without stopping to ask. One chapter at a time (one part at a time for oversized chapters), saved
  through `submit_translation` before the next one. Total volume size is never a reason to stop.
- Do not summarize, confirm, or ask "should I continue?" between chapters.
- Stop only for a real blocker: a tool error you cannot resolve, or LWNTL reporting the app is translating
  the same chapter. If the run is cut off, start again: LWNTL knows exactly where you were.
- Never print a translation in chat.

## 1. Start
1. If the user did not name a series, call `list_series` and pick the one they meant (ask only if unclear).
2. Call `begin_series(series_id)`. Read `rules` and `contract` IN FULL. They apply to every chapter. Where they
   disagree, `contract` wins (it replaces the rules' output format: no glossary table, no `---`, no end marker).

## 2. Loop: one part per step
Repeat until `next_chapter` answers `done`:
1. `next_chapter(series_id)`. You get `source` (the text to translate), `glossary` (the locked entries it
   uses), `storySoFar`, `expect` (illustrations, scene markers, dialogue lines) and, for part 2+,
   `previousPartEnd`.
2. Translate the WHOLE `source` per the rules:
   - The glossary is non-negotiable, including partial names (surname or given name alone).
   - Keep every `<LWNTL_PRESERVE>…</LWNTL_PRESERVE>` illustration line exactly, as its own paragraph, at the
     same position.
   - Keep every scene marker and every line of dialogue. One line of dialogue is one paragraph.
   - Paragraphs separated by one blank line. Italics with `*asterisks*`, never bold.
   - Part 2 and later: continue seamlessly from `previousPartEnd`. No heading, no recap, no "continued".
   - For any name or term you are unsure about, call `glossary_lookup` before inventing a rendering.
3. `submit_translation(series_id, chapter_id, part, text, new_terms, summary)`:
   - `new_terms`: names and world terms that are not in the glossary, with the rendering you used.
     Every named character counts (write the gender and address form in `note`).
   - `summary`, on the chapter's last part only: 3–6 sentences in the target language.
4. If the answer is `accepted: false`, fix exactly the listed `problems` in your translation and submit the
   SAME part again. Do not retranslate from scratch and never skip a part. Use `override_reason` only for a
   genuine false alarm, and say why.
5. Read the `warnings` of an accepted part. Fix real ones on the spot with `read_paragraphs` + `edit_paragraph`;
   leave the rest for the QA pass.
6. Post ONE short line in chat, e.g. `Done: 05 二章 (2 parts) → +3 terms`. Nothing else.

## 3. QA pass (after the last chapter)
Do not retranslate the book: find and repair. Work silently and announce one line when the pass is done.

**Step A: scan.** Call `qa_report(series_id)`. It lists per-chapter findings (type, paragraph, text) and a
volume summary: name variants, quote style, opener/length outliers, frequent phrases, glossary health.

**Step B: fix.**
1. `apply_safe_fixes(series_id)` first: it repairs the mechanical findings (typography, source punctuation,
   macrons, bold, italic spacing) in every chapter.
2. For each remaining finding: `read_paragraphs(series_id, chapter_id, start, count)` around it (each
   paragraph comes with the source lines it most likely came from), decide against the source, then
   `edit_paragraph(series_id, chapter_id, index, current_text, new_text)`. After an edit that splits or
   deletes a paragraph, read again before the next edit in that chapter: indices shift.
3. Name variants: use the form in the glossary and make every chapter agree with it.
4. Run `qa_report` again until no high finding is left and the medium ones are genuine.

**Step C: source cross-check.** The scan cannot see meaning. Compare with the source at these hotspots only:
- The end of each chapter and the start of the next: consistency breaks cluster at transitions. If you find
  one break (a name spelling, an honorific, punctuation style), look for others at the same spot.
- The seams of chapters translated in parts: each paragraph around a seam must appear exactly once.
- `correction_check` findings: a correction that corrects nothing is dead wordplay. Find what the joke does
  in the source and rebuild it per the rules' wordplay procedure.
- Long shout/moan runs (`long_letter_run`, `near_long_run`): confirm the surrounding sentences match the source.
- Names that read as real words: check against the source kana that the romanization did not drift.
- Single-character scenes: check pronouns and person against the source.
- Frequent phrases from the volume summary: same source word each time is a tic (leave it); different source
  words flattened into one is narrowed diction (restore the distinctions).
- Give the final third of the volume extra attention.

Then tell the user the volume is ready to export from LWNTL.

## Applying a reviewer's correction list
When the user pastes fixes that point at paragraph numbers of the exported .docx ("#3254", "298, 314, …",
0-based): call `find_docx_paragraphs(series_id, [numbers])`, then for each hit `read_paragraphs(series_id,
chapterId, paragraph, 1)` to see the text and its source lines, and `edit_paragraph` with exactly the change
asked for. Change nothing else. A number that is not found is reported back to the user, not guessed.

## Chat discipline
Short progress lines only. All output lives in LWNTL.
