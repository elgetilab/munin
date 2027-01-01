"""The support mail shows what somebody wrote, never as markup in the reader's mailbox."""
from tests.conftest import make_user, session_cookie


def test_the_senders_text_is_no_markup(client, auth_env, monkeypatch):
    sent = []

    async def keep(msg, **_):
        sent.append(msg)

    monkeypatch.setattr(auth_env.aiosmtplib, "send", keep)
    make_user(auth_env, "a@example.org", "Ada <i>x</i>")
    client.cookies.set("munin_session", session_cookie(auth_env, "a@example.org", "Ada <i>x</i>"))
    r = client.post("/support/contact", json={"subject": "<b>s</b>", "message": '<a href="https://evil.example">x</a> & more'})
    assert r.status_code == 200, r.text
    plain, page = [p.get_payload(decode=True).decode() for p in sent[0].walk() if not p.is_multipart()]
    assert '<a href="https://evil.example">x</a> & more' in plain
    for raw in ("<a href", "<b>s", "<i>x"):
        assert raw not in page
    assert "&lt;a href=" in page and "&amp; more" in page
