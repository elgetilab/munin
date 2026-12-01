"""Tests for inlining an attached text document into the user turn.

Guards the fix for the CV-translation failure (2026-07-08): a PDF/DOCX
attached in the composer was uploaded + embedded but its text never reached
the model, because ``_resolve_user_content_images`` only understood image
blocks. It now resolves a ``{type:"document", document_id}`` block to the
document's extracted text as a ``text`` block.

Run standalone or under pytest:
    python backend/retrieval/tests/test_document_attachment.py
    pytest backend/retrieval/tests/test_document_attachment.py
"""
from __future__ import annotations

import asyncio
import sys
from pathlib import Path

sys.path.insert(0, "/app")
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import chat_context as cc  # noqa: E402
import chat_service as cs  # noqa: E402
import document_store  # noqa: E402
import vision  # noqa: E402


def _resolve(content, doc_text):
    """Run the resolver with document_store.get_document_text stubbed."""
    orig = document_store.get_document_text

    async def fake(user_email, document_id):
        return doc_text

    document_store.get_document_text = fake
    try:
        return asyncio.run(
            cs._resolve_user_content_images(
                content=content,
                user_email="u@x",
                conversation_id="c1",
                ephemeral=True,
            )
        )
    finally:
        document_store.get_document_text = orig


def _text_of(blocks):
    return "\n".join(
        b.get("text", "") for b in blocks
        if isinstance(b, dict) and b.get("type") == "text"
    )


def test_document_text_is_inlined_as_text_block():
    content = [
        {"type": "text", "text": "translate this"},
        {"type": "document", "document_id": "doc_abc", "filename": "CV.pdf"},
    ]
    blocks, attachments = _resolve(content, "Erika Mustermann\nCurriculum Vitae\n...")
    joined = _text_of(blocks)
    assert "translate this" in joined
    assert "Erika Mustermann" in joined          # the actual file contents reached the model
    assert "[Attached document: CV.pdf]" in joined
    assert attachments == [
        {
            "document_id": "doc_abc",
            "filename": "CV.pdf",
            "content_type": "text/plain",
            "source": "document",
        }
    ]


def test_oversized_document_is_truncated_with_note():
    big = "A" * (cs.MAX_DOC_INLINE_CHARS + 5_000)
    content = [{"type": "document", "document_id": "doc_big", "filename": "big.txt"}]
    blocks, _ = _resolve(content, big)
    joined = _text_of(blocks)
    assert "[document truncated to fit the context window" in joined
    assert "search_user_docs finds passages]" in joined
    # the injected text (minus the header/note) is capped near the limit
    assert len(joined) <= cs.MAX_DOC_INLINE_CHARS + 200


def test_missing_document_raises():
    content = [{"type": "document", "document_id": "doc_gone", "filename": "x.pdf"}]
    raised = False
    try:
        _resolve(content, None)  # get_document_text returns None -> not found
    except vision.VisionError:
        raised = True
    assert raised


def test_empty_document_records_attachment_with_note():
    content = [{"type": "document", "document_id": "doc_scan", "filename": "scan.pdf"}]
    blocks, attachments = _resolve(content, "")  # e.g. a scanned PDF, no text
    joined = _text_of(blocks)
    assert "no extractable text" in joined
    assert len(attachments) == 1 and attachments[0]["document_id"] == "doc_scan"


def test_reload_marker_skips_text_docs_but_keeps_images():
    # On reload, images (one-shot, not in the text) get a "call view_attachment"
    # re-view hint; text docs are already inlined into the content, so they must
    # NOT get the hint (view_attachment is image-only and would error).
    doc_msg = {
        "content": "translate this\n\n[Attached document: CV.pdf]\n\n...cv...",
        "attachments": [
            {"document_id": "doc_abc", "filename": "CV.pdf",
             "content_type": "text/plain", "source": "document"},
        ],
    }
    assert cc._augment_with_attachments(doc_msg) == doc_msg["content"]  # unchanged

    img_msg = {
        "content": "what is this?",
        "attachments": [
            {"document_id": "doc_img", "filename": "chart.png",
             "content_type": "image/png", "source": "inline"},
        ],
    }
    out = cc._augment_with_attachments(img_msg)
    assert "view_attachment" in out and "doc_img" in out

    mixed = {
        "content": "compare",
        "attachments": [
            {"document_id": "doc_txt", "filename": "notes.txt",
             "content_type": "text/plain", "source": "document"},
            {"document_id": "doc_png", "filename": "fig.png",
             "content_type": "image/png", "source": "inline"},
        ],
    }
    out = cc._augment_with_attachments(mixed)
    assert "doc_png" in out and "doc_txt" not in out  # only the image is re-viewable



def _resolve_persistent(content, doc_text):
    """As _resolve, but a saved chat (outlining applies), sandbox stubbed."""
    orig = (document_store.get_document_text, document_store.get_document_file_path,
            cs._attach_to_sandbox)

    async def fake_text(user_email, document_id):
        return doc_text

    async def fake_sandbox(*a, **k):
        return ""

    document_store.get_document_text = fake_text
    document_store.get_document_file_path = lambda u, d: None
    cs._attach_to_sandbox = fake_sandbox
    try:
        return asyncio.run(cs._resolve_user_content_images(
            content=content, user_email="u@x", conversation_id="c1", ephemeral=False))
    finally:
        (document_store.get_document_text, document_store.get_document_file_path,
         cs._attach_to_sandbox) = orig


_LONG = "\n".join(
    ["A Study of Things", "Abstract", "We measured things. " * 40]
    + [f"{i}. Section {i}\nFirst line of section {i}. " + "Body text here. " * 400
       for i in range(1, 8)]
    + ["References", "[1] Someone 2020."])


def test_long_document_is_outlined_not_inlined():
    content = [{"type": "text", "text": "what did they find in section 3?"},
               {"type": "document", "document_id": "doc_long", "filename": "study.pdf"}]
    blocks, attachments = _resolve_persistent(content, _LONG)
    joined = _text_of(blocks)
    assert "[Attached document: study.pdf]" in joined
    assert '{"document_id": "doc_long"}' in joined and "source(" in joined
    assert "- 3. Section 3: First line of section 3." in joined
    assert "Beginning:\nA Study of Things" in joined
    assert cc.approx_tokens(joined) < 3000 < cc.approx_tokens(_LONG)
    assert attachments[0]["document_id"] == "doc_long"


def test_long_document_is_inlined_for_a_whole_document_request():
    for ask in ("please translate this into German", "Bitte Korrektur lesen",
                "proofread the whole document"):
        content = [{"type": "text", "text": ask},
                   {"type": "document", "document_id": "doc_long", "filename": "study.pdf"}]
        joined = _text_of(_resolve_persistent(content, _LONG)[0])
        assert "Outline:" not in joined and "Section 5" in joined, ask


def test_short_document_and_off_switch_inline_as_before():
    import os
    short = "Short note.\n" * 20
    content = [{"type": "document", "document_id": "d", "filename": "n.txt"}]
    assert "Outline:" not in _text_of(_resolve_persistent(content, short)[0])
    os.environ["MUNIN_DOC_OUTLINE_TOKENS"] = "0"
    try:
        assert "Outline:" not in _text_of(_resolve_persistent(content, _LONG)[0])
    finally:
        del os.environ["MUNIN_DOC_OUTLINE_TOKENS"]


def test_outline_falls_back_to_positions_without_headings():
    import doc_outline
    head, body = doc_outline.outline("plain prose line.\n" * 3000)
    assert body.count("- at ") == 9 and head.startswith("plain prose")


if __name__ == "__main__":
    import types
    passed = 0
    for name, fn in sorted(globals().items()):
        if name.startswith("test_") and isinstance(fn, types.FunctionType):
            fn()
            print(f"  ok  {name}")
            passed += 1
    print(f"{passed} tests passed")
