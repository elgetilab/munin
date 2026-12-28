"""An extension that keeps some documents from language models. The user still
lists and opens them (docs/EXTENSIONS.md).

The tests also use it to make the check misbehave, see ``behave``."""
import munin_ext

MUNIN_EXT_API = "1.0"

WITHHELD: set = set()     # document ids
ASKED: list = []          # (user id, documents) of every question
behave: dict = {}         # "check": an async function used instead


def reset() -> None:
    WITHHELD.clear()
    ASKED.clear()
    behave.clear()


async def may_go_to_model(user_id: str, documents: list) -> dict:
    ASKED.append((user_id, documents))
    if "check" in behave:
        return await behave["check"](user_id, documents)
    return {d.id: d.id not in WITHHELD for d in documents}


def register() -> None:
    munin_ext.register_document_check(may_go_to_model)
