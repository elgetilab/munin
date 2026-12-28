"""A complete extension: one tool and one hook. Used by test_extensions.py and
described in docs/EXTENSIONS.md. Copy it as a start."""
import munin_ext

MUNIN_EXT_API = "1.0"

STOCK = {"A-100": 3, "B-200": 0}


async def part_lookup(args: dict) -> dict:
    part = args["part_no"].upper()
    if part not in STOCK:
        return {"error": f"no part {part}; known parts look like A-100"}
    result = {"part": part, "stock": STOCK[part]}
    if args.get("save"):
        result["artifacts"] = [await munin_ext.save_artifact(f"Part {part}", f"Stock: {STOCK[part]}")]
    return result


async def add_source(ctx, tool, args, result, duration_ms):
    if result.get("error"):
        return None
    return {**result, "source": "sample stock list", "for_user": ctx.user_id}


def register() -> None:
    munin_ext.register_tool(
        name="part_lookup",
        description="Look up a part by its number and return the stock. Use it for any question about a part.",
        input_schema={
            "type": "object",
            "required": ["part_no"],
            "properties": {
                "part_no": {"type": "string", "description": "Part number, e.g. A-100"},
                "save": {"type": "boolean", "description": "Also save the answer as a document"},
            },
        },
        handler=part_lookup,
        effect="workspace", timeout_s=10, max_output=8000,
        resident=True, produces_artifact=True, backs_claims=["read"],
    )
    munin_ext.register_hook("postToolUse", add_source, match_tools=["part_lookup"])
    munin_ext.register_router_example("how many A-100 are in stock", "chat")
