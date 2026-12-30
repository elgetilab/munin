"""Extension of the sample edition, an invented bicycle workshop. It may import
munin_ext and nothing else from Munin."""
import munin_ext

MUNIN_EXT_API = "1.0"

PRICES = {"brake service": 45, "wheel truing": 30}      # EUR


async def repair_price(args: dict) -> dict:
    job = args["job"].lower()
    if job not in PRICES:
        return {"error": f"no such job; known jobs: {', '.join(PRICES)}"}
    return {"job": job, "price_eur": PRICES[job]}


def register() -> None:
    munin_ext.register_tool(
        name="repair_price",
        description="Look up what a repair costs in the workshop. Use it for any question about a price.",
        input_schema={
            "type": "object",
            "required": ["job"],
            "properties": {"job": {"type": "string", "description": "For example: brake service"}},
        },
        handler=repair_price,
        effect="read", timeout_s=10, max_output=2000,
        resident=True, backs_claims=["read"],
    )
