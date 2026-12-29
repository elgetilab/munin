"""The check that tool_cases.py needs, for the user-failure runner (--checks)."""
from munin_bench.userfail.checks import register_check


@register_check("used_mode", needs=("tool", "mode"))
def used_mode(params, record):
    """A call of the tool in this mode gave a result, in any turn."""
    mark = f'"mode": "{params["mode"]}"'
    used = [r["name"] + (" " + params["mode"] if mark in r["result"] else "")
            for t in record["turns"] for r in t.get("tool_results") or []]
    return f'{params["tool"]} {params["mode"]}' in used, f"results: {used}"
