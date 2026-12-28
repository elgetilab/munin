"""An extension with an external tool: it changes a stock list that stands for a
system outside Munin. The user approves each change (docs/EXTENSIONS.md).

The tests also use it to make handlers and previews misbehave, see ``behave``."""
import asyncio

import munin_ext

MUNIN_EXT_API = "1.0"

STOCK: dict = {}
CALLS: list = []          # (arguments, action id) of every handler call
behave: dict = {}         # "handler" / "preview": an async function used instead


def reset() -> None:
    STOCK.clear()
    STOCK.update({"A-100": 3, "B-200": 0})
    CALLS.clear()
    behave.clear()


async def preview(args: dict) -> dict:
    if "preview" in behave:
        return await behave["preview"](args)
    part = args["part_no"]
    if part not in STOCK:
        return {"error": f"no part {part}"}
    return {"target": f"Stock list, part {part}", "old": STOCK[part], "new": args["stock"]}


async def update(args: dict) -> dict:
    CALLS.append((args, munin_ext.caller().action_id))
    if "handler" in behave:
        return await behave["handler"](args)
    await asyncio.sleep(0)
    STOCK[args["part_no"]] = args["stock"]
    return {"part": args["part_no"], "stock": args["stock"], "receipt": "https://stock.example/r/1"}


def register() -> None:
    reset()
    for name, repeats in (("update_stock", False), ("update_stock_keyed", True)):
        munin_ext.register_tool(
            name=name,
            description="Set the stock of a part.",
            input_schema={
                "type": "object",
                "required": ["part_no", "stock"],
                "properties": {"part_no": {"type": "string"}, "stock": {"type": "integer"},
                               "note": {}},
            },
            handler=update, preview=preview, recognises_repeats=repeats,
            effect="external", timeout_s=0.5, max_output=8000, resident=True,
            backs_claims=["artifact"],
        )


reset()
