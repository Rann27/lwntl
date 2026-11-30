"""
Translator Module - Smart Iteration + Streaming
Implements anti-truncation translation with real-time streaming per Section 8.4-8.5
"""

import threading
import json
import re
import time
from typing import Dict, List, Any, Optional, Callable
from .llm_client import LLMClient
from .storage.series import get_series
from .storage.chapters import (
    update_chapter_status, update_chapter_translation,
    update_chapter_summary, update_translation_log, get_chapter,
    archive_current_translation, update_chapter_fields,
)
from .prompt_builder import build_system_prompt, build_user_prompt
from .extractor import extract_glossary_terms, parse_glossary_from_translation, strip_glossary_table
from .context_window import build_context_window, generate_chapter_summary
from .placeholder import wrap_placeholders, unwrap_placeholders, reinsert_missing_placeholders

# Source languages whose glossary source terms must be written in the original
# script. A Latin-only source term for these is an extraction fault: it can never
# match the raw chapter text, so the glossary pre-filter drops it and the term is
# effectively invisible to the model.
_CJK_SOURCE_LANGS = ("japanese", "chinese", "korean")
# ｦ-ﾟ: half-width katakana (ｱﾘｽ) is Japanese too.
_CJK_CHAR_RE = re.compile(r'[぀-ゟ゠-ヿ一-鿿가-힯㐀-䶿ｦ-ﾟ]')
# Share of parsed source terms that may lack CJK before the table is considered
# unusable. Healthy chapters sit near zero; a corrupted table sits near 1.0.
_MAX_LATIN_SOURCE_RATIO = 0.5


def _is_cjk_source(language: str) -> bool:
    return (language or "").strip().lower() in _CJK_SOURCE_LANGS


# finish_reason values that mean the provider withheld content rather than the
# model choosing to stop. Providers spell these differently, so match loosely.
_BLOCKED_FINISH_MARKERS = ("content_filter", "safety", "prohibited", "blocklist", "recitation")


def _is_blocked_finish(reason: str) -> bool:
    r = (reason or "").strip().lower()
    return any(m in r for m in _BLOCKED_FINISH_MARKERS)


def _is_length_finish(reason: str) -> bool:
    """The output stopped at the token cap ("length", "max_tokens", "max_output_tokens")."""
    r = (reason or "").strip().lower()
    return r == "length" or "max_tokens" in r or "max_output" in r


def _latin_source_ratio(entries: List[Dict[str, Any]]) -> float:
    """Fraction of entries whose sourceTerm contains no CJK character."""
    if not entries:
        return 0.0
    bad = sum(1 for e in entries if not _CJK_CHAR_RE.search(e.get("sourceTerm") or ""))
    return bad / len(entries)


def _verify_extracted(entries: List[Dict[str, Any]], glossary: List[Dict[str, Any]],
                      body: str) -> List[Dict[str, Any]]:
    """
    Keep only fallback-extracted terms whose rendering the text actually uses.

    The fallback extraction is a second model call that reads source and
    translation and may answer from its own idea of a term instead of from the
    text ("Hero Summoning" where the chapter says "Pemanggilan Hero"). Such a
    row reports a false inconsistency for a known term and would lock a word the
    translation never used for a new one.

    A known term is kept only when its rendering differs from the glossary AND
    occurs in the text — that is a real deviation the QA scan should point at
    (auto-apply never adds a known term). Matching the glossary, it adds nothing.
    """
    from .glossary_guard import name_tokens
    from .term_match import SAME, find_duplicate, rendering_key

    low = body.lower()
    kept = []
    for e in entries:
        src, tgt = (e.get("sourceTerm") or "").strip(), (e.get("translatedTerm") or "").strip()
        if not src or not tgt:
            continue
        dup = find_duplicate(src, tgt, glossary)
        if dup and dup[0] == SAME:
            locked = dup[1].get("translatedTerm", "")
            # Hosono-san over Hosono is an honorific, not a different rendering.
            if (rendering_key(tgt) == rendering_key(locked) or tgt.lower() not in low
                    or set(name_tokens(tgt)) <= set(name_tokens(locked))):
                continue
        else:
            words = [w for w in re.findall(r"[A-Za-zÀ-ɏ'\-]{3,}", tgt) if w[:1].isupper()]
            # A full name is mostly used by one of its words (Funasaka Touma → Touma).
            if tgt.lower() not in low and not any(re.search(r"\b" + re.escape(w) + r"\b", body) for w in words):
                continue
        kept.append({**e, "origin": "extracted"})
    return kept


class Translator:
    """
    Handles chapter translation with smart iteration and streaming
    """
    
    def __init__(
        self,
        llm_client: LLMClient,
        window_eval: Optional[Callable] = None,
        job_id: str = "",
        worker_id: str = "",
        worker_label: str = "",
        log_callback: Optional[Callable[[str], None]] = None,
    ):
        """
        Initialize translator
        
        Args:
            llm_client: LLMClient instance
            window_eval: PyWebView window.evaluate_js callback for streaming
        """
        self.client = llm_client
        self.window_eval = window_eval
        self.job_id = job_id
        self.worker_id = worker_id
        self.worker_label = worker_label
        self._log_callback = log_callback
        self._current_series_id = ""
        self._current_chapter_id = ""
        self._cancelled = False
        self._translation_thread = None
        self._total_tokens = 0
        self._iteration = 0
        self._batch_active = False
        self._batch_total = 0
        self._batch_completed = 0
        self._glossary_pre_filter = True
        # Instructions for this worker's model only (Settings → Worker), sent with the chapter.
        self._worker_addendum = ""
        # Rewrite dash overuse in the finished translation (Settings → Worker).
        self._dash_cleanup = False
        # Turn copied source commas in stammers ("Fe, Fento") into hyphens (Settings → Worker).
        self._stutter_cleanup = False
        # Text streamed so far in the current iteration — lets the error handler
        # rescue a partial translation when the provider drops the connection.
        self._partial_text = ""
        # Last finish_reason seen, so a provider-side content block can be reported
        # as such instead of looking like an ordinary empty response.
        self._last_finish_reason = ""
    
    def is_running(self) -> bool:
        """Return True if a translation or batch is currently active."""
        if self._batch_active:
            return True
        if self._translation_thread and self._translation_thread.is_alive():
            return True
        return False

    def cancel(self) -> bool:
        """
        Cancel ongoing translation (including batch)

        Returns:
            bool: True if cancellation was successful
        """
        self._cancelled = True
        self._batch_active = False
        return True
    
    def start_batch_translation(
        self,
        series_id: str,
        chapter_ids: List[str],
        progress_callback: Optional[Callable] = None,
        force: bool = False,
        archive_previous: bool = False,
    ) -> threading.Thread:
        """
        Start batch translation for multiple chapters in sequence.
        force=False: skip non-pending chapters (Translate All behaviour).
        force=True:  translate regardless of status (Translate Selected behaviour).
        archive_previous: archive existing translation before overwriting.
        """
        self._cancelled = False
        self._batch_active = True
        self._batch_total = len(chapter_ids)
        self._batch_completed = 0

        thread = threading.Thread(
            target=self._batch_translate,
            args=(series_id, chapter_ids, progress_callback, force, archive_previous),
            daemon=True
        )
        thread.start()
        return thread

    def _batch_translate(
        self,
        series_id: str,
        chapter_ids: List[str],
        progress_callback: Optional[Callable] = None,
        force: bool = False,
        archive_previous: bool = False,
    ):
        """
        Translate chapters sequentially.
        force=False: skip non-pending (Translate All).
        force=True:  translate regardless of status (Translate Selected).
        archive_previous: archive existing translation before overwriting.
        After each chapter, auto-apply new glossary terms to the series glossary
        so subsequent chapters benefit from them immediately.
        """
        for i, chapter_id in enumerate(chapter_ids):
            if not self._batch_active or self._cancelled:
                self._emit_js("onBatchStatus", self._with_meta({'status': 'cancelled', 'seriesId': series_id, 'completed': self._batch_completed, 'total': self._batch_total}))
                break

            chapter = get_chapter(series_id, chapter_id)

            if not chapter:
                self._batch_completed += 1
                continue

            # Skip non-pending chapters unless force=True
            if not force and chapter.get("status") != "pending":
                self._batch_completed += 1
                continue

            # Send batch progress
            self._emit_js("onBatchStatus", self._with_meta({'status': 'translating', 'seriesId': series_id, 'current': i + 1, 'completed': self._batch_completed, 'total': self._batch_total, 'chapterId': chapter_id, 'chapterNumber': chapter.get('chapterNumber', '?'), 'chapterTitle': chapter.get('title', '')}))

            # Translate this chapter
            self._translate(series_id, chapter_id, progress_callback, archive_previous=archive_previous)

            # Auto-apply extracted glossary terms to series (cross-chapter awareness)
            self._auto_apply_glossary(series_id, chapter_id)

            self._batch_completed += 1

            # Small pause between chapters
            if self._batch_active and not self._cancelled and i < len(chapter_ids) - 1:
                time.sleep(1)

        # Batch complete
        if self._batch_active and not self._cancelled:
            self._emit_js("onBatchStatus", self._with_meta({'status': 'done', 'seriesId': series_id, 'completed': self._batch_completed, 'total': self._batch_total}))

        self._batch_active = False

    def _auto_apply_glossary(self, series_id: str, chapter_id: str):
        """
        After a chapter is translated, auto-apply its extracted glossary terms
        to the series glossary. This gives the next chapter in the batch
        up-to-date context.

        A proposed term that is already in the glossary under any spelling
        (term_match.find_duplicate) is never added again. One with a new source
        spelling but exactly the rendering of an existing name or proper term
        is recorded as an alias of that entry instead of a second row.
        """
        from .storage.series import get_series, add_glossary_entry, add_glossary_alias
        from .glossary_guard import find_conflict
        from .term_match import ALIAS, find_duplicate, rendering_key
        try:
            chapter = get_chapter(series_id, chapter_id)
            if not chapter or chapter.get("status") != "done":
                return
            glossary_updates = chapter.get("glossaryUpdates") or {}
            new_entries = glossary_updates.get("entries", [])
            if not new_entries:
                return

            series = get_series(series_id)
            current = list(series.get("glossary", [])) if series else []

            source_lang = (series.get("sourceLanguage") or "") if series else ""
            cjk_source = _is_cjk_source(source_lang)

            # Lock only what recurs. A term that appears in a single chapter of the
            # imported volume gains nothing from being locked (that chapter is
            # already done) and buries the entries that matter. Characters are
            # always kept — a name mentioned once still needs a fixed spelling.
            from .glossary_audit import count_source, is_character
            from .glossary_guard import looks_like_full_name
            from .storage.chapters import get_chapters as _all_chapters
            raws = [c.get("rawContent") or "" for c in _all_chapters(series_id)]
            one_offs = 0

            added = aliased = 0
            for entry in new_entries:
                src = (entry.get("sourceTerm") or "").strip()
                translated = entry.get("translatedTerm", "")
                if not src:
                    continue
                dup = find_duplicate(src, translated, current)
                if dup:
                    kind, hit = dup
                    if kind == ALIAS:
                        if (cjk_source and not _CJK_CHAR_RE.search(src)) or not hit.get("id"):
                            continue
                        try:
                            add_glossary_alias(series_id, hit["id"], src)
                            hit.setdefault("aliases", []).append(src)
                            aliased += 1
                            self._log(f"[Glossary] '{src}' recorded as another spelling of "
                                      f"'{hit.get('sourceTerm')}' = {hit.get('translatedTerm')}")
                        except ValueError as e:
                            print(f"[Glossary] Alias '{src}' not recorded: {e}")
                    elif rendering_key(translated) != rendering_key(hit.get("translatedTerm", "")):
                        # The glossary already had this term and the chapter used
                        # something else — the glossary wins; the chapter needs a look.
                        self._log(f"[Glossary] Kept '{hit.get('sourceTerm')} = {hit.get('translatedTerm')}': "
                                  f"this chapter's table proposed '{src} = {translated}' — check the chapter")
                    continue
                if cjk_source and not _CJK_CHAR_RE.search(src):
                    print(f"[Glossary] Skipped '{src}': sourceTerm has no CJK (Latin leak for {source_lang} source)")
                    continue
                if _CJK_CHAR_RE.search(translated):
                    print(f"[Glossary] Skipped '{src}': translatedTerm contains CJK (model bias)")
                    continue
                if not is_character(entry):
                    seen = count_source(src, raws, name_parts=looks_like_full_name(translated))
                    if seen["chapters"] < 2:
                        one_offs += 1
                        continue
                conflict = find_conflict(src, translated, current)
                if conflict:
                    self._log(f"[Glossary] Skipped '{src} = {translated}': contradicts "
                              f"'{conflict.get('sourceTerm')} = {conflict.get('translatedTerm')}'")
                    continue
                try:
                    current.append(add_glossary_entry(
                        series_id,
                        src,
                        translated,
                        entry.get("notes", ""),
                    ))
                except ValueError as e:
                    print(f"[Glossary] Skipped '{src}': {e}")
                    continue
                added += 1

            if added or aliased:
                print(f"[Glossary] Auto-applied {added} new term(s), {aliased} alias(es) from chapter {chapter_id}")
            if one_offs:
                self._log(f"[Glossary] Not locked: {one_offs} term(s) that appear in only one chapter of the volume")
        except Exception as e:
            print(f"[Glossary] Auto-apply error: {e}")
    
    def start_translation(
        self,
        series_id: str,
        chapter_id: str,
        progress_callback: Optional[Callable] = None,
        archive_previous: bool = False,
    ) -> threading.Thread:
        """
        Start translation in a separate thread.
        archive_previous=True: archive existing translation before overwriting.
        """
        self._cancelled = False
        self._translation_thread = threading.Thread(
            target=self._translate,
            args=(series_id, chapter_id, progress_callback, archive_previous),
            daemon=True
        )
        self._translation_thread.start()
        return self._translation_thread

    def _translate(
        self,
        series_id: str,
        chapter_id: str,
        progress_callback: Optional[Callable] = None,
        archive_previous: bool = False,
    ):
        """
        Internal translation method (runs in separate thread)
        
        Args:
            series_id: Series UUID
            chapter_id: Chapter UUID
            progress_callback: Optional callback for progress updates
        """
        try:
            self._current_series_id = series_id
            self._current_chapter_id = chapter_id
            # Reset counters (cancelled flag is set by caller before thread starts)
            self._total_tokens = 0
            self._iteration = 0
            self._partial_text = ""
            self._last_finish_reason = ""

            # Get chapter data
            chapter = get_chapter(series_id, chapter_id)
            if chapter is None:
                self._send_error(f"Chapter {chapter_id} not found")
                return
            
            # Get series data for context
            series = get_series(series_id)
            if series is None:
                self._send_error(f"Series {series_id} not found")
                return
            
            raw_content = chapter.get("rawContent", "")

            # Archive existing translation before overwriting (versioning)
            if archive_previous and chapter.get("translatedContent", "").strip():
                try:
                    archive_current_translation(series_id, chapter_id)
                except Exception as e:
                    print(f"[Version] Archive failed (non-fatal): {e}")

            # Update status to processing
            update_chapter_status(series_id, chapter_id, "processing")
            self._send_status("processing")
            
            # Build context window (Layer 1 + 2 + 3 + current content)
            context = build_context_window(
                series_id, chapter_id,
                llm_client=self.client,
                window_eval=self.window_eval
            )
            
            if context:
                # Use layered context in prompt
                # NOTE: context['system_context'] already includes rolling + memory
                # because build_context_window calls build_system_prompt(series) with them
                # But we need to rebuild with rolling+memory if they exist
                system_prompt = build_system_prompt(
                    series,
                    rolling_context=context.get("rolling_context", ""),
                    memory_context=context.get("memory_context", ""),
                    raw_content=raw_content,
                    pre_filter=self._glossary_pre_filter,
                    lookup_context=context.get("lookup_context", ""),
                )
                # Use the raw content from context (in case of future pre-processing)
                user_prompt = build_user_prompt(
                    wrap_placeholders(context.get("current_content", raw_content)),
                    chapter,
                    series.get("targetLanguage", "Indonesian")
                )
                self._log(f"[Translator] Context window: {context['total_tokens']} tokens "
                      f"(system={context['tokens_breakdown']['system']}, "
                      f"rolling={context['tokens_breakdown']['rolling']}, "
                      f"memory={context['tokens_breakdown']['memory']}, "
                      f"current={context['tokens_breakdown']['current']})"
                      f"{' [COMPACTED]' if context.get('compacted') else ''}")
            else:
                # Fallback: build prompts without context window
                system_prompt = build_system_prompt(series, raw_content=raw_content, pre_filter=self._glossary_pre_filter)
                user_prompt = build_user_prompt(wrap_placeholders(raw_content), chapter, series.get("targetLanguage", "Indonesian"))
            
            if self._worker_addendum:
                # Placed right before the chapter: rules here were followed in testing,
                # the same rules at the end of the long system prompt were not.
                user_prompt = ("WORKER-SPECIFIC RULES (they take priority over habits from the source text):\n"
                               + self._worker_addendum + "\n\n" + user_prompt)

            # Smart iteration - translate in chunks if needed
            full_translation = ""
            remaining_content = raw_content

            self._iteration = 0
            # iterationLock=True (default) caps at 1 iteration — safe for chapters that
            # fit within max_tokens in one pass, and prevents runaway continuation loops.
            iteration_lock = series.get("iterationLock", True)
            max_iterations = 1 if iteration_lock else 10

            while remaining_content and not self._cancelled and self._iteration < max_iterations:
                self._iteration += 1
                
                # Progress callback
                if progress_callback:
                    progress_callback({
                        "status": "processing",
                        "iteration": self._iteration,
                        "message": f"Translation iteration {self._iteration}..."
                    })
                
                # Prepare messages for this iteration
                is_continuation = self._iteration > 1
                
                target_lang = series.get("targetLanguage", "Indonesian")
                if is_continuation:
                    messages = []
                    if system_prompt.strip():
                        messages.append({"role": "system", "content": system_prompt})
                    messages.append({"role": "user", "content": f"Continue translating to {target_lang}. Start immediately:\n\n{wrap_placeholders(remaining_content)}"})
                else:
                    messages = []
                    if system_prompt.strip():
                        messages.append({"role": "system", "content": system_prompt})
                    messages.append({"role": "user", "content": user_prompt})
                
                # Stream translation
                chunk_text = self._stream_completion(
                    series_id,
                    chapter_id,
                    messages
                )

                # Empty stream output — retry with non-stream fallback.
                # Thinking-mode models (GLM-5.1 coding, etc.) can consume the entire
                # token budget on reasoning and produce 0 content chars.
                if not chunk_text:
                    self._log(f"[Translator] Empty stream output (iteration {self._iteration}), trying non-stream fallback...")
                    chunk_text = self._sync_completion(
                        messages,
                        max_tokens=min(self.client.max_tokens, 16000)
                    )
                    if chunk_text:
                        self._log(f"[Translator] Fallback succeeded: {len(chunk_text)} chars")
                        self._total_tokens += max(1, len(chunk_text) // 4)
                        self._send_chunk({
                            "chunk": chunk_text,
                            "iteration": self._iteration,
                        })
                    else:
                        self._log("[Translator] Fallback also returned empty")
                
                if not chunk_text:
                    # Empty response, break
                    break
                
                # Append to full translation
                full_translation += chunk_text
                
                # Check if translation is complete.
                # Note: stop markers are already stripped mid-stream by _stream_completion,
                # so chunk_text won't contain them. These checks are a safety fallback.
                _stop_markers = ("<LWNTL_DONE/>", "[DONE]", "[SELESAI]", "[END]", "[DONE")
                if any(m in chunk_text for m in _stop_markers) or self._is_translation_complete(chunk_text):
                    # Strip any marker that slipped through (e.g. from sync fallback path)
                    for m in _stop_markers:
                        if m in full_translation:
                            idx = full_translation.index(m)
                            full_translation = full_translation[:idx].rstrip()
                            break
                    break
                
                # Estimate remaining content (simple heuristic)
                # This is approximate - in production would use semantic matching
                remaining_content = self._estimate_remaining(raw_content, full_translation)
                
                # Update chapter with partial translation
                update_chapter_translation(series_id, chapter_id, full_translation)
            
            if self._cancelled:
                # Keep what streamed before the user cancelled — cancelling a long
                # run (e.g. after a silent stall) should not throw the work away.
                try:
                    partial = (full_translation or "") or (self._partial_text or "")
                    if partial.strip():
                        update_chapter_translation(series_id, chapter_id, partial)
                        self._log(f"[Recovery] Saved {len(partial.strip())} chars from cancelled run")
                except Exception as e:
                    self._log(f"[Recovery] Could not save partial on cancel: {e}")
                self._mark_cancelled(series_id, chapter_id)
                self._send_status("cancelled")
                return

            # The output stopped at max_tokens before the chapter (and its glossary table)
            # was finished. Reasoning models spend part of that budget thinking, so a long
            # think can cut the translation short. Keep what was written, but do not let a
            # cut-off chapter pass as done.
            if _is_length_finish(self._last_finish_reason) and full_translation.strip():
                update_chapter_translation(series_id, chapter_id, full_translation)
                msg = (f"Output terpotong: batas output {self.client.max_tokens} token tercapai sebelum bab selesai "
                       f"(finish_reason={self._last_finish_reason}). Model reasoning ikut memakai jatah ini untuk berpikir: "
                       "turunkan reasoning effort, naikkan Max tokens, atau matikan Iteration Lock agar dilanjutkan otomatis. "
                       "Teks yang sudah jadi tetap disimpan.")
                self._log(f"[Translator] {msg}")
                update_chapter_status(series_id, chapter_id, "error")
                self._send_error(msg)
                return

            if self._dash_cleanup and full_translation.strip():
                from .dash_cleanup import clean_dashes
                full_translation, n_dash = clean_dashes(full_translation)
                if n_dash:
                    self._log(f"[Dash] Dirapikan: {n_dash} dash diganti tanda baca biasa")
            if self._stutter_cleanup and full_translation.strip():
                from .stutter_cleanup import clean_stutter
                full_translation, n_st = clean_stutter(full_translation, series.get("targetLanguage", "Indonesian"))
                if n_st:
                    self._log(f"[Gagap] Dirapikan: {n_st} koma gagap diganti tanda hubung")

            # Final safety: strip any completion marker that survived (e.g. sync fallback path).
            for _m in ("<LWNTL_DONE/>", "[DONE]", "[SELESAI]", "[END]", "[DONE"):
                if _m in full_translation:
                    full_translation = full_translation[:full_translation.index(_m)].rstrip()
                    break

            # Option A clean-up: strip LWNTL_PRESERVE tags the AI may have kept verbatim.
            # Option B guard: reinsert any placeholder the AI dropped entirely.
            full_translation = unwrap_placeholders(full_translation)
            full_translation, n_reinserted = reinsert_missing_placeholders(
                full_translation, raw_content, client=self.client, log=self._log)
            if n_reinserted > 0:
                self._log(f"[Placeholder] {n_reinserted} placeholder yang hilang dikembalikan ke posisinya")

            # Do not continue with summary/extraction if main translation is empty
            # or suspiciously short compared to raw content (thinking-mode models
            # can return near-empty output after minutes of reasoning).
            raw_len = len(raw_content.strip()) if raw_content else 0
            trans_len = len(full_translation.strip())
            if trans_len == 0:
                if _is_blocked_finish(self._last_finish_reason):
                    err = (
                        "Provider blocked this chapter (safety filter, "
                        f"finish_reason={self._last_finish_reason}). "
                        "For Gemini, try Settings -> Google Gemini -> Safety Filter: OFF."
                    )
                else:
                    err = "Translation returned empty output from provider"
                self._log(f"[Translator] {err}")
                update_chapter_status(series_id, chapter_id, "error")
                self._send_error(err)
                return
            if raw_len > 500 and trans_len < raw_len * 0.05:
                self._log(f"[Translator] WARNING: Translation suspiciously short ({trans_len} chars vs {raw_len} chars raw). Possible thinking-mode output.")
                # Still continue — might be valid short translation

            # Revision pass — optional per-series second look at the finished draft.
            # Runs BEFORE AutoFix CJK on purpose: this pass is shown the Japanese
            # source (to guard against meaning drift) and could echo a character
            # from it, so AutoFix has to be the last thing that touches the text.
            if series.get("revisionPass", False):
                self._send_status("revising")
                try:
                    from .reviser import revise_translation
                    full_translation = revise_translation(
                        self.client,
                        raw_content,
                        full_translation,
                        series,
                        log=self._log,
                    )
                except Exception as e:
                    self._log(f"[Revision] Failed (non-fatal, keeping draft): {e}")

            # AutoFix CJK — optional per-series post-processing. Repairs untranslated
            # CJK leakage line-by-line BEFORE the translation is saved, so the summary,
            # glossary extraction, and exports are all built from clean text.
            #
            # The trailing glossary table is deliberately EXCLUDED: its "Source Term"
            # column is supposed to hold the original CJK term. Running AutoFix over it
            # would "repair" those source terms into their English translation, leaving
            # rows like "| Clarisse | Clarisse |" and destroying cross-chapter
            # consistency (the source term is the lookup key).
            if series.get("autoFixCjk", False):
                self._send_status("cjk_autofix")
                try:
                    from .cjk_autofix import autofix_cjk_text
                    from .extractor import strip_glossary_table

                    body = strip_glossary_table(full_translation)
                    if body and full_translation.startswith(body) and len(body) < len(full_translation):
                        table_tail = full_translation[len(body):]
                    else:
                        body, table_tail = full_translation, ""

                    fixed_text, n_fixed = autofix_cjk_text(
                        self.client,
                        body,
                        series.get("targetLanguage", "English"),
                        log=self._log,
                    )
                    if n_fixed > 0 and fixed_text.strip():
                        full_translation = fixed_text + table_tail
                        self._log(f"[AutoFix CJK] Replaced {n_fixed} CJK occurrence(s)")
                    else:
                        self._log("[AutoFix CJK] No CJK leakage repaired")
                except Exception as e:
                    self._log(f"[AutoFix CJK] Failed (non-fatal): {e}")

            # Translation complete!
            update_chapter_status(series_id, chapter_id, "done")
            update_chapter_translation(series_id, chapter_id, full_translation)
            # A fresh translation has not been through an agent review yet.
            update_chapter_fields(series_id, chapter_id, agentReview=None)
            update_translation_log(series_id, chapter_id, self._iteration, self._total_tokens)
            
            # Generate chapter summary for rolling context (Layer 2)
            self._send_status("summarizing")
            self._log("[Summary] Generating chapter summary...")
            try:
                summary = generate_chapter_summary(
                    self.client,
                    full_translation,
                    chapter.get("chapterNumber", 1),
                    chapter.get("title", ""),
                    series.get("targetLanguage", "English")
                )
                if summary:
                    update_chapter_summary(series_id, chapter_id, summary)
                    self._log(f"[Translator] Summary generated: {len(summary)} chars")
            except Exception as e:
                self._log(f"[Translator] Summary generation failed: {e}")
            
            # Glossary extraction — parse table from translation output first.
            # Models instructed to append a markdown glossary table incur zero
            # extra API calls this way.  Fall back to a separate LLM extraction
            # call only when the table is absent (custom prompt without that rule)
            # or when its source-term column came back unusable.
            self._send_status("extracting")
            try:
                glossary_updates = parse_glossary_from_translation(full_translation)
                parsed_entries = glossary_updates.get("entries") or []
                source_lang = series.get("sourceLanguage", "")

                # A table whose source terms are mostly Latin for a CJK source is
                # unusable: those terms can never match the raw text, so the
                # pre-filter drops them and they are silently lost. Re-extract
                # instead of discarding — extract_glossary_terms() prompts
                # explicitly for the original-script term.
                needs_reextract = (
                    parsed_entries
                    and _is_cjk_source(source_lang)
                    and _latin_source_ratio(parsed_entries) > _MAX_LATIN_SOURCE_RATIO
                )

                # Settings -> series: the separate extraction call can be switched off.
                # It sees only the raw and the translation, never the series glossary,
                # so its renderings can drift from the locked ones.
                extraction_call = series.get("glossaryExtraction", True)
                if not parsed_entries and not extraction_call:
                    self._log("[Glossary] No table in the translation; extraction call is off for this series")
                elif needs_reextract and not extraction_call:
                    self._log("[Glossary] Table source terms are not in the source script; "
                              "extraction call is off, keeping the table as is")
                elif not parsed_entries:
                    self._log("[Glossary] No table found in translation - falling back to LLM extraction...")
                    glossary_updates = extract_glossary_terms(
                        self.client, raw_content, full_translation, series.get("targetLanguage", "")
                    )
                    got = glossary_updates.get("entries") or []
                    verified = _verify_extracted(got, series.get("glossary") or [],
                                                 strip_glossary_table(full_translation))
                    if len(verified) < len(got):
                        self._log(f"[Glossary] Fallback extraction: kept {len(verified)} of {len(got)} term(s) "
                                  "(dropped renderings the text does not use, and known terms that match the glossary)")
                    glossary_updates["entries"] = verified
                elif needs_reextract:
                    pct = int(_latin_source_ratio(parsed_entries) * 100)
                    self._log(
                        f"[Glossary] {pct}% of parsed source terms have no {source_lang} "
                        f"characters - re-extracting to recover them..."
                    )
                    recovered = extract_glossary_terms(
                        self.client, raw_content, full_translation
                    )
                    rec_entries = _verify_extracted(recovered.get("entries") or [], series.get("glossary") or [],
                                                    strip_glossary_table(full_translation))
                    recovered["entries"] = rec_entries
                    # Keep the re-extraction only if it actually improved things.
                    if rec_entries and _latin_source_ratio(rec_entries) < _latin_source_ratio(parsed_entries):
                        glossary_updates = recovered
                        self._log(f"[Glossary] Recovered {len(rec_entries)} term(s) via re-extraction")
                    else:
                        self._log("[Glossary] Re-extraction did not improve source terms - keeping parsed table")
                else:
                    self._log(f"[Glossary] {len(parsed_entries)} term(s) parsed from translation table (no extra API call)")

                from .storage.chapters import update_glossary_updates
                update_glossary_updates(series_id, chapter_id, glossary_updates)
            except Exception as e:
                self._log(f"[Glossary] Extraction failed: {e}")
                glossary_updates = {"extractedAt": None, "entries": []}

            term_count = len(glossary_updates.get("entries", []))
            self._log(f"[Glossary] Extracted {term_count} term(s)")

            # Final status update
            raw_len = len(raw_content) if raw_content else 0
            trans_len = len(full_translation)
            self._log(f"[OK] Translation complete - {self._iteration} iteration(s) | ~{self._total_tokens} tokens | {raw_len} -> {trans_len} chars")
            self._send_status("done")
            self._send_result({
                "status": "done",
                "translation": full_translation,
                "iterations": self._iteration,
                "tokens": self._total_tokens,
                "glossaryUpdates": glossary_updates
            })
            
        except Exception as e:
            error_msg = str(e)
            self._log(f"Translation error: {error_msg}")

            # Rescue whatever streamed before the failure. A dropped connection on a
            # long generation used to discard everything, because the translation is
            # normally only written once the whole pipeline completes.
            try:
                salvaged = (self._partial_text or "").strip()
                if salvaged:
                    update_chapter_translation(series_id, chapter_id, self._partial_text)
                    self._log(
                        f"[Recovery] Saved {len(salvaged)} chars of partial translation "
                        "— open the chapter to review or copy it before re-translating."
                    )
            except Exception as save_err:
                self._log(f"[Recovery] Could not save partial translation: {save_err}")

            # If cancel was requested at the same time as the exception, report cancelled
            # so the chapter status doesn't get stuck as "error" after a user-initiated cancel.
            if self._cancelled:
                self._mark_cancelled(series_id, chapter_id)
                self._send_status("cancelled")
                return
            # Status first: the UI reloads the chapter list when the event arrives.
            try:
                update_chapter_status(series_id, chapter_id, "error")
            except Exception:
                pass
            self._send_error(error_msg)
    
    def _stream_completion(
        self,
        series_id: str,
        chapter_id: str,
        messages: List[Dict[str, str]]
    ) -> str:
        """
        Stream completion from LLM with real-time updates to frontend
        
        Args:
            series_id: Series UUID
            chapter_id: Chapter UUID
            messages: Chat messages
            
        Returns:
            str: Complete streamed text
        """
        full_text = ""

        # Get stream from client
        stream = self.client.complete(messages, stream=True, max_tokens=self.client.max_tokens)

        # Batch settings: flush to frontend every ~80 chars OR every 120ms.
        # Without batching, every single token triggers a synchronous Control.Invoke()
        # on the Windows Forms UI thread, which saturates it and causes the app to freeze.
        BATCH_CHARS = 80
        BATCH_SECS  = 0.12
        _buf = ""
        _last_flush = time.time()

        t0 = time.time()
        first_token_at = None
        thinking_chars = 0
        # Per call: a "length" stop in an earlier iteration must not mark a later,
        # complete one as cut off.
        self._last_finish_reason = ""
        # Completion markers — when any appear in the output, stop streaming immediately.
        # Primary: <LWNTL_DONE/> — XML tag is harder to mangle than bracket markers.
        # Legacy fallbacks kept for backward compatibility with in-progress chapters.
        # "[DONE" (no bracket) is a fuzzy fallback for high-temperature models that
        # emit "[DONE" without the closing "]".
        STOP_MARKERS = ("<LWNTL_DONE/>", "[DONE]", "[SELESAI]", "[END]", "[DONE")

        # Periodically persist what has streamed so far. Providers can close a long
        # response mid-flight ("peer closed connection without sending complete
        # message body"); without checkpoints the entire generation is lost, since
        # the normal save only happens once the whole pipeline finishes.
        CHECKPOINT_SECS = 30
        _last_checkpoint = time.time()

        for chunk in stream:
            if self._cancelled:
                break

            # Remember why generation stopped; providers report a content block here.
            try:
                if getattr(chunk, 'choices', None):
                    fr = getattr(chunk.choices[0], 'finish_reason', None)
                    if fr:
                        self._last_finish_reason = str(fr)
            except Exception:
                pass

            # Track thinking tokens (models with reasoning mode)
            if hasattr(chunk, 'choices') and len(chunk.choices) > 0:
                delta = chunk.choices[0].delta
                rc = getattr(delta, 'reasoning_content', None)
                if rc:
                    thinking_chars += len(rc)
                    if first_token_at is None:
                        first_token_at = time.time()
                        self._log(f"[API ←] TTFT (thinking): {first_token_at - t0:.2f}s")

            chunk_text = self._extract_chunk_text(chunk)

            if chunk_text:
                if first_token_at is None:
                    first_token_at = time.time()
                    self._log(f"[API ←] TTFT: {first_token_at - t0:.2f}s")

                # Check for completion markers in the combined text BEFORE appending.
                # This handles markers that span two chunks (e.g. "[DO" + "NE]").
                candidate = full_text + chunk_text
                should_stop = False
                for marker in STOP_MARKERS:
                    if marker in candidate:
                        idx = candidate.index(marker)
                        safe_text = candidate[:idx].rstrip()
                        new_safe = safe_text[len(full_text):]  # part from this chunk only
                        full_text = safe_text
                        if new_safe:
                            _buf += new_safe
                        should_stop = True
                        self._log(f"[Translator] Stop marker '{marker}' detected — truncating stream")
                        break

                if not should_stop:
                    full_text += chunk_text
                    self._total_tokens += 1
                    _buf += chunk_text

                now = time.time()
                if len(_buf) >= BATCH_CHARS or (now - _last_flush) >= BATCH_SECS or should_stop:
                    if _buf:
                        # Only the delta is sent. Including the accumulated text here
                        # would make streaming O(n^2) — every flush would serialise the
                        # whole translation into a JS string — which stalls the app on
                        # long outputs. The frontend appends chunks itself.
                        self._send_chunk({
                            "chunk": _buf,
                            "iteration": self._iteration,
                        })
                        _buf = ""
                        _last_flush = now

                # Keep the running text reachable from the error handler, which can
                # then persist a partial result instead of discarding the whole run.
                self._partial_text = full_text

                if now - _last_checkpoint >= CHECKPOINT_SECS and full_text.strip():
                    try:
                        update_chapter_translation(series_id, chapter_id, full_text)
                        _last_checkpoint = now
                    except Exception as e:
                        self._log(f"[Checkpoint] Failed to persist partial: {e}")
                        _last_checkpoint = now

                if should_stop:
                    break

        # Flush remaining buffer
        if _buf:
            self._send_chunk({
                "chunk": _buf,
                "iteration": self._iteration,
            })

        elapsed = time.time() - t0
        if first_token_at is None:
            self._log("[API ←] stream ended without output tokens")
        if thinking_chars > 0:
            self._log(f"[API ←] thinking: {thinking_chars} chars | content: {len(full_text)} chars")
        self._log(f"[API ←] stream done in {elapsed:.1f}s | ~{len(full_text)} chars output")
        if _is_blocked_finish(self._last_finish_reason):
            self._log(
                f"[API ←] BLOCKED by provider safety filter (finish_reason={self._last_finish_reason})"
            )

        return full_text

    def _sync_completion(self, messages: List[Dict[str, str]], max_tokens: int) -> str:
        """Fallback completion path (non-stream) for providers that return empty streams."""
        try:
            # Inject a direct-output instruction to bypass thinking mode
            fallback_messages = list(messages)
            if fallback_messages:
                last = fallback_messages[-1]
                fallback_messages[-1] = {
                    "role": last["role"],
                    "content": (
                        "IMPORTANT: Output your translation directly. "
                        "Do NOT think, reason, or explain. Just translate.\n\n"
                        + last.get("content", "")
                    ),
                }

            response = self.client.complete(
                fallback_messages,
                stream=False,
                max_tokens=max_tokens,
            )
            text = self._extract_response_text(response)
            if text:
                print(f"[Translator] Non-stream fallback returned {len(text)} chars")
            else:
                # Check if response had reasoning but no content (thinking mode)
                if hasattr(response, 'choices') and response.choices:
                    msg = response.choices[0].message if hasattr(response.choices[0], 'message') else None
                    if msg:
                        rc = getattr(msg, 'reasoning_content', None)
                        if rc:
                            print(f"[Translator] Non-stream fallback: model produced {len(rc)} chars of reasoning but 0 chars of content")
            return text
        except Exception as e:
            print(f"[Translator] Non-stream fallback failed: {e}")
            return ""

    def _extract_response_text(self, response: Any) -> str:
        """Extract text from non-stream completion response."""
        try:
            if not (hasattr(response, "choices") and response.choices):
                return ""

            choice = response.choices[0]
            fr = getattr(choice, 'finish_reason', None)
            if fr:
                self._last_finish_reason = str(fr)
            if not hasattr(choice, "message"):
                return ""

            content = getattr(choice.message, "content", "")
            if isinstance(content, str):
                return content

            # Some OpenAI-compatible servers can return content parts.
            if isinstance(content, list):
                parts: List[str] = []
                for item in content:
                    if isinstance(item, str):
                        parts.append(item)
                    elif isinstance(item, dict):
                        text = item.get("text") or item.get("content") or ""
                        if text:
                            parts.append(str(text))
                return "".join(parts)

        except Exception as e:
            print(f"[Translator] Failed to extract non-stream response text: {e}")

        return ""
    
    # Debug: log raw chunk structure once for empty extractions
    _chunk_debug_logged = False

    def _extract_chunk_text(self, chunk: Any) -> str:
        """
        Extract text from stream chunk

        Args:
            chunk: Stream chunk (varies by provider)

        Returns:
            str: Extracted text
        """
        try:
            # Handle ZhipuAI format
            if hasattr(chunk, 'choices') and len(chunk.choices) > 0:
                delta = chunk.choices[0].delta
                if hasattr(delta, 'content') and delta.content:
                    return delta.content
                if hasattr(delta, 'content') and delta.content is None:
                    # Content is None — likely a thinking-mode chunk
                    return ""

            # Handle Qwen format
            if hasattr(chunk, 'choices') and len(chunk.choices) > 0:
                delta = chunk.choices[0].delta
                if isinstance(delta, dict):
                    return delta.get('content', '') or ""

            # Debug: if we got here, standard extraction failed.
            # Log the raw chunk structure ONCE to help diagnose format mismatches.
            if not Translator._chunk_debug_logged:
                Translator._chunk_debug_logged = True
                try:
                    attrs = {k: type(v).__name__ for k, v in vars(chunk).items()} if hasattr(chunk, '__dict__') else str(type(chunk))
                    print(f"[DEBUG] Unhandled chunk format: {attrs}")
                    if hasattr(chunk, 'choices') and chunk.choices:
                        c0 = chunk.choices[0]
                        if hasattr(c0, 'delta'):
                            d = c0.delta
                            d_attrs = {k: (repr(v)[:80] if v else str(v)) for k, v in vars(d).items()} if hasattr(d, '__dict__') else str(type(d))
                            print(f"[DEBUG] delta fields: {d_attrs}")
                except Exception:
                    pass

        except Exception as e:
            print(f"Error extracting chunk: {e}")

        return ""
    
    def _is_translation_complete(self, text: str) -> bool:
        """
        Check if translation appears complete

        Args:
            text: Translated text

        Returns:
            bool: True if translation appears complete
        """
        stripped = text.strip()
        if not stripped:
            return False

        # Check for common ending punctuation
        endings = ('.', '!', '?', '。', '！', '？')
        if stripped[-1] in endings:
            return True

        # The system prompt instructs the model to append a glossary table after
        # the translation and end with [DONE]. If [DONE] was stripped mid-stream but
        # the glossary table IS present, the translation is complete.
        # Pattern: table header line always contains "| Source Term" and "| Translated Term"
        if "| Source Term" in text and "| Translated Term" in text:
            return True

        return False

    def _estimate_remaining(self, raw: str, translated: str) -> str:
        """
        Estimate remaining content to translate

        Args:
            raw: Original raw content
            translated: Current translation

        Returns:
            str: Estimated remaining content
        """
        # The translated output may include a glossary table appended after the
        # translation body (separated by "---"). Strip the table before computing
        # the length ratio, otherwise the table overhead makes the ratio look smaller
        # than it really is and incorrectly triggers an extra iteration.
        trans_body = translated
        for sep in ("\n---\n", "\n\n---\n\n"):
            if sep in translated:
                trans_body = translated[:translated.index(sep)]
                break

        ratio = len(trans_body) / max(len(raw), 1)

        if ratio >= 0.95:
            return ""  # Nearly complete

        # Estimate remaining portion
        remaining_chars = len(raw) - int(len(raw) * ratio * 0.8)
        return raw[-remaining_chars:] if remaining_chars > 0 else ""
    
    def _send_chunk(self, data: Dict[str, Any]):
        """Send chunk to frontend via evaluate_js"""
        self._emit_js("onTranslationChunk", self._with_meta(data))
    
    def _mark_cancelled(self, series_id: str, chapter_id: str):
        """A cancelled chapter is unfinished again, not stuck as "processing"."""
        try:
            update_chapter_status(series_id, chapter_id, "pending")
        except Exception as e:
            self._log(f"[Translator] Could not reset status after cancel: {e}")

    def _send_status(self, status: str):
        """Send status update to frontend"""
        self._emit_js("onTranslationStatus", self._with_meta({"status": status}))
    
    def _send_result(self, result: Dict[str, Any]):
        """Send final result to frontend"""
        self._emit_js("onTranslationDone", self._with_meta(result))
    
    def _send_error(self, error: str):
        """Send error to frontend"""
        self._emit_js("onTranslationError", self._with_meta({"error": True, "message": error}))

    def _emit_js(self, callback_name: str, data: Dict[str, Any]):
        if not self.window_eval:
            return
        js_code = (
            f"if (typeof window.{callback_name} === 'function') "
            f"window.{callback_name}({json.dumps(data)});"
        )
        try:
            self.window_eval(js_code)
        except Exception as e:
            self._log(f"Error sending {callback_name}: {e}")

    def _log(self, message: str):
        prefix = f"[{self.worker_label}] " if self.worker_label else ""
        line = prefix + message
        print(line)
        if callable(self._log_callback):
            try:
                self._log_callback(line)
            except Exception:
                pass

    def _with_meta(self, data: Dict[str, Any]) -> Dict[str, Any]:
        """Attach job metadata to frontend events for concurrent workers."""
        enriched = dict(data)
        if self.job_id:
            enriched.setdefault("jobId", self.job_id)
        if self.worker_id:
            enriched.setdefault("workerId", self.worker_id)
        if self.worker_label:
            enriched.setdefault("workerLabel", self.worker_label)
        if self._current_series_id:
            enriched.setdefault("seriesId", self._current_series_id)
        if self._current_chapter_id:
            enriched.setdefault("chapterId", self._current_chapter_id)
        return enriched
