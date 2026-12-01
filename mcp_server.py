"""
LWNTL MCP server (stdio).

Lets an agent in Antigravity, or any MCP client the user signs in to with their
own subscription, translate LWNTL chapters: LWNTL supplies each chapter with its
rules, glossary and story context, checks what comes back, and stores it as if
the app had translated it. See core/mcp_bridge.py for the workflow and
Settings → Antigravity (MCP) in the app for the client configuration.

Run:  venv\\Scripts\\python.exe mcp_server.py
"""

import contextlib
import os
import sys
from typing import Dict, List, Optional

ROOT = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, ROOT)

# Core modules print diagnostics; before the server claims stdout that would
# corrupt the protocol stream, so imports print to stderr.
with contextlib.redirect_stdout(sys.stderr):
    from mcp.server.mcpserver import MCPServer
    from mcp.server.mcpserver.exceptions import ToolError
    from core import mcp_bridge as bridge


def _log(msg: str) -> None:
    print(msg, file=sys.stderr)


def _call(fn, *args, **kwargs):
    """Run a bridge call; a refusal reaches the agent as a readable tool error."""
    try:
        return fn(*args, **kwargs)
    except ToolError:
        raise
    except Exception as e:
        raise ToolError(f"{type(e).__name__}: {e}") from e


server = MCPServer(
    name="lwntl",
    instructions=(
        "LWNTL is the user's light-novel translation workbench. Translate chapter by chapter: begin_series once, "
        "then repeat next_chapter → translate → submit_translation until no chapter is left, then the QA pass "
        "(qa_report, apply_safe_fixes, read_paragraphs, edit_paragraph). Never print translations in chat."
    ),
)


@server.tool()
def list_series() -> dict:
    """List the series in the LWNTL profile that is active in the app, with chapters done and remaining."""
    return _call(bridge.list_series, )


@server.tool()
def begin_series(series_id: str) -> dict:
    """Start or resume work on a series. Returns the translation rules, the LWNTL output contract and the
    chapter queue. Read `rules` and `contract` in full before the first chapter; they apply to every chapter."""
    return _call(bridge.begin_series, series_id)


@server.tool()
def next_chapter(series_id: str, chapter_id: str = "", retranslate: bool = False) -> dict:
    """Get the next chapter (or the next part of an oversized chapter) to translate: SOURCE text, the glossary
    entries it uses, the story so far, and what the checks expect (illustrations, scene markers, dialogue lines).
    Leave chapter_id empty to continue in reading order; set it (with retranslate=true) to redo a finished one."""
    return _call(bridge.next_chapter, series_id, chapter_id, retranslate)


@server.tool()
def submit_translation(series_id: str, chapter_id: str, part: int, text: str,
                       new_terms: Optional[List[Dict[str, str]]] = None, summary: str = "",
                       override_reason: str = "") -> dict:
    """Submit the translation of one part. `text` is the translated part only, paragraphs separated by a blank
    line, illustration lines kept as received. `new_terms`: [{"source": original script, "translation": the
    rendering used, "note": role/gender}] for names and terms missing from the glossary. On the last part also
    send `summary` (3-6 sentences, target language). If accepted=false, fix the listed problems and submit the
    same part again; use override_reason only for a genuine false alarm."""
    return _call(bridge.submit_translation, series_id, chapter_id, part, text, new_terms, summary, override_reason, log=_log)


@server.tool()
def glossary_lookup(series_id: str, query: str = "") -> dict:
    """Search the series glossary (source term, translation, notes, aliases). Empty query lists entries."""
    return _call(bridge.glossary_lookup, series_id, query)


@server.tool()
def progress(series_id: str) -> dict:
    """Chapters done and still to translate, including parts already submitted for an unfinished chapter."""
    return _call(bridge.progress, series_id)


@server.tool()
def find_docx_paragraphs(series_id: str, indices: List[int]) -> dict:
    """Map paragraph numbers of the exported volume .docx (0-based, as an external reviewer counts them, e.g.
    "#3254") to LWNTL chapter paragraphs. Use it to apply a reviewer's correction list with edit_paragraph."""
    return _call(bridge.find_docx_paragraphs, series_id, indices)


@server.tool()
def qa_report(series_id: str, chapter_id: str = "", include_low: bool = False) -> dict:
    """Run LWNTL's QA scan over finished chapters (no AI): per-chapter findings with paragraph numbers and a
    volume summary (name variants, quote style, frequency). Use after all chapters are translated."""
    return _call(bridge.qa_report, series_id, chapter_id, include_low)


@server.tool()
def apply_safe_fixes(series_id: str, categories: Optional[List[str]] = None) -> dict:
    """Apply LWNTL's mechanical safe fixes to every finished chapter (typography, source punctuation, macrons,
    bold, italics spacing...). Each changed chapter is archived to its version history first."""
    return _call(bridge.apply_safe_fixes, series_id, categories)


@server.tool()
def read_paragraphs(series_id: str, chapter_id: str, start: int = 0, count: int = 20) -> dict:
    """Read translated paragraphs (index from 0) with the source lines each one most likely came from."""
    return _call(bridge.read_paragraphs, series_id, chapter_id, start, count)


@server.tool()
def edit_paragraph(series_id: str, chapter_id: str, index: int, current_text: str, new_text: str) -> dict:
    """Replace one translated paragraph. `current_text` must equal the paragraph as read (guards against stale
    indices). Blank lines in new_text split it; empty new_text deletes it. Illustration lines cannot be edited."""
    return _call(bridge.edit_paragraph, series_id, chapter_id, index, current_text, new_text)


def main() -> None:
    """Serve on the real stdout; everything else that writes to fd 1 goes to stderr.

    Core modules print() progress, and a single stray line on stdout breaks the
    JSON-RPC stream, so the protocol gets a private duplicate of fd 1 and fd 1
    itself is pointed at stderr for the life of the process.
    """
    import io
    import anyio
    from mcp.server.stdio import stdio_server

    proto = os.dup(1)
    os.dup2(2, 1)
    sys.stdout = sys.stderr
    out = io.TextIOWrapper(os.fdopen(proto, "wb"), encoding="utf-8", newline="\n", write_through=True)
    inp = io.TextIOWrapper(sys.stdin.buffer, encoding="utf-8", errors="replace", newline="\n")
    low = server._lowlevel_server

    async def serve():
        async with stdio_server(anyio.wrap_file(inp), anyio.wrap_file(out)) as (read, write):
            await low.run(read, write, low.create_initialization_options())

    anyio.run(serve)


if __name__ == "__main__":
    main()
