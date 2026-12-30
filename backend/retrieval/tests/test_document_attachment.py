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
import outside_text  # noqa: E402
import chat_service as cs  # noqa: E402
import document_access  # noqa: E402
import document_store  # noqa: E402
import vision  # noqa: E402


async def _fake_for_model(user_email, ids):
    return {i: document_access.ForModel("ok", i, "/stored/doc.pdf") for i in ids}


def _resolve(content, doc_text, about=""):
    """Run the resolver with the document and its text stubbed."""
    orig = document_access.for_model, document_store.read_document

    async def fake(path):
        return doc_text if doc_text is None else (doc_text, about)

    document_access.for_model, document_store.read_document = _fake_for_model, fake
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
        document_access.for_model, document_store.read_document = orig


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
    assert len(joined) <= cs.MAX_DOC_INLINE_CHARS + 500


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
    blocks, attachments = _resolve(content, "", "no extractable text could be read from this file")
    joined = _text_of(blocks)
    assert "[Attached document: scan.pdf - no extractable text could be read from this file]" in joined
    assert len(attachments) == 1 and attachments[0]["document_id"] == "doc_scan"


def test_a_document_read_in_part_says_so():
    content = [{"type": "document", "document_id": "d", "filename": "long.pdf"}]
    blocks, _ = _resolve(content, "The first page.", "Only the first 2000 of 2400 pages were read.")
    assert _text_of(blocks) == ("[Attached document: long.pdf. Only the first 2000 of 2400 pages were read.]"
                                f"\n\n{outside_text.mark('The first page.')}")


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



def _resolve_persistent(content, doc_text, about=""):
    """As _resolve, but a saved chat (outlining applies), sandbox stubbed."""
    orig = (document_store.read_document, document_access.for_model,
            cs._attach_to_sandbox)

    async def fake_text(path):
        return doc_text if doc_text is None else (doc_text, about)

    async def fake_sandbox(*a, **k):
        return ""

    document_store.read_document = fake_text
    document_access.for_model = _fake_for_model
    cs._attach_to_sandbox = fake_sandbox
    try:
        return asyncio.run(cs._resolve_user_content_images(
            content=content, user_email="u@x", conversation_id="c1", ephemeral=False))
    finally:
        (document_store.read_document, document_access.for_model,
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


# ---------------------------------------------------------------------------
# Photos attached with the attach menu arrive as documents (review W50,
# uf-r2026W50_8): they must reach the model as images, not as "no text".
# ---------------------------------------------------------------------------

def _resolve_images(tmp_path, names, monkeypatch, sees=True, size=100):
    paths = {}
    for n in names:
        p = tmp_path / n
        p.write_bytes(b"\xff\xd8\xff" + b"0" * size)
        paths[n] = str(p)

    async def for_model(user, ids):
        return {i: document_access.ForModel("ok", i, paths[i]) for i in ids}

    monkeypatch.setattr(document_access, "for_model", for_model)

    async def no_text(path):
        raise AssertionError("an image must not go down the text path")

    async def no_sandbox(*a, **k):
        return ""

    monkeypatch.setattr(document_store, "read_document", no_text)
    monkeypatch.setattr(cs, "_attach_to_sandbox", no_sandbox)
    monkeypatch.setattr(vision, "model_sees_images", lambda: sees)
    content = [{"type": "text", "text": "what do these pages say?"}] + [
        {"type": "document", "document_id": n, "filename": n} for n in names]
    return asyncio.run(cs._resolve_user_content_images(
        content=content, user_email="u@x", conversation_id="c1", ephemeral=True))


def test_a_photo_attached_as_a_document_is_shown_as_an_image(tmp_path, monkeypatch):
    blocks, atts = _resolve_images(tmp_path, ["p1.jpg", "p2.JPG", "s.png"], monkeypatch)
    imgs = [b for b in blocks if b.get("type") == "image_url"]
    assert len(imgs) == 3
    assert imgs[0]["image_url"]["url"].startswith("data:image/jpeg;base64,")
    assert [a["content_type"] for a in atts] == ["image/jpeg", "image/jpeg", "image/png"]
    assert "no extractable text" not in _text_of(blocks)


def test_photos_over_the_cap_point_to_view_attachment(tmp_path, monkeypatch):
    names = ["a.jpg", "b.jpg", "c.jpg", "d.jpg"]
    blocks, atts = _resolve_images(tmp_path, names, monkeypatch)
    assert len([b for b in blocks if b.get("type") == "image_url"]) == vision.MAX_IMAGES_PER_TURN
    note = _text_of(blocks)
    assert 'view_attachment(document_id="d.jpg")' in note and "Not shown yet" in note
    assert len(atts) == 4, "the fourth stays re-viewable"


def test_a_photo_too_large_or_a_text_only_model_says_so(tmp_path, monkeypatch):
    blocks, _ = _resolve_images(tmp_path, ["big.jpg"], monkeypatch, size=vision.MAX_IMAGE_BYTES + 1)
    assert "could not be shown" in _text_of(blocks) and "Do not describe" in _text_of(blocks)
    blocks, _ = _resolve_images(tmp_path, ["p.jpg"], monkeypatch, sees=False)
    assert vision.NO_VISION_NOTE in _text_of(blocks)
    assert not [b for b in blocks if b.get("type") == "image_url"]


def test_old_photos_stored_as_text_plain_still_get_the_view_attachment_hint():
    msg = {"content": "here are the pages", "attachments": [
        {"document_id": "doc_1", "filename": "20261207_141734.jpg", "content_type": "text/plain", "source": "document"},
        {"document_id": "doc_2", "filename": "notes.txt", "content_type": "text/plain", "source": "document"},
    ]}
    out = cc._augment_with_attachments(msg)
    assert "doc_1 (20261207_141734.jpg, image/jpeg)" in out
    assert "doc_2" not in out
