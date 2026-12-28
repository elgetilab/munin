# Extensions

An extension is a Python package that adds tools, hooks and router examples to Munin
without changing its code. It imports one Munin module, `munin_ext`. Everything else may
change in any release. Why it works this way: [ADR 0005](adr/0005-extension-loading.md).

**An extension is trusted code.** It runs inside the retrieval service and can read what
the service can read. Install only what you would also merge.

## Write one

[`sample_ext.py`](../backend/retrieval/tests/sample_extension/sample_ext.py) is a complete
example with one tool, one hook and one router example. Every extension has two things:

- `MUNIN_EXT_API = "1.0"`: the version of the interface it was written for. Munin accepts
  the same major version with the same or a smaller minor version.
- `register()`: a plain function that calls `munin_ext`. Tools and hooks can be added only
  while it runs.

| Function | What it does |
|---|---|
| `register_tool` | Adds a tool. Arguments are checked against `input_schema` before the handler runs. |
| `register_hook` | Runs code before a tool, after a tool, or at the end of a turn. |
| `register_router_example` | Tells the router which profile a kind of question belongs to. |
| `caller` | The account key and the chat of the current call, and the action's id while an approved action runs. |
| `save_artifact` | Saves text as a document in the chat. Return the entry under `artifacts`. |

All parameters are described in
[`munin_ext.py`](../backend/retrieval/munin_ext.py). Worth knowing:

- **The model often does not search for tools.** Set `resident=True` for one or two tools
  that matter. Each costs prompt space in every message.
- **The first sentence of the description** is what the tool search and the capability
  list show.
- **State `backs_claims`.** Otherwise a reply that says "I read the manual" after your tool
  ran gets a note that nothing was read.
- **State `returns_model_text`** if your tool returns text the model wrote earlier. Web
  addresses in it then do not count as found, and the user is asked before opening them.

- **Do not block.** While a handler waits in blocking code, every chat stands still and
  `timeout_s` cannot stop it. Run such code with `asyncio.to_thread`.
- **After `timeout_s`** the call is cancelled and the model gets an error. A thread it
  started runs on, so give requests inside it their own limit.
- **A result above `max_output`** is shortened before it is stored. The model gets at most
  about 8,000 characters of any result.
- **Hooks are not a safety gate.** An exception in one is logged and the turn goes on.

## A tool that changes something outside Munin

Mark it `effect="external"`. Munin then asks the user before every single call, and the
server runs exactly what was approved, once. Such a tool only works in a saved chat of the
web UI: in a temporary chat, through the API or inside an agent the call is refused.
[`stock_ext.py`](../backend/retrieval/tests/sample_extension/stock_ext.py) is an example.
Why it works this way: [ADR 0006](adr/0006-tool-effects-and-gate.md) and
[ADR 0007](adr/0007-exact-action-approval.md).

```python
async def preview(args):
    part = await read_part(args["part_no"])
    if part is None:
        return {"error": "no such part"}      # refuses the call, the model gets the text
    return {"target": f"Stock list, part {part.no}", "old": part.stock, "new": args["stock"]}

munin_ext.register_tool(..., effect="external", preview=preview)
```

- **`preview` is required.** It only reads, and returns exactly `target` (text, up to 500
  characters), `old` and `new` (any JSON value or `None`, up to 20,000 characters each). It
  has 30 seconds. Without a usable preview the call is refused.
- **It runs twice**, when the model asks and after the user approved. If the two differ, the
  action is not run. So leave out anything that changes by itself, such as a time.
- **There is a short gap** between the second preview and your handler. If the target can
  refuse a write whose old value is outdated, use that.
- **Return `{"error": ...}` only if nothing was changed.** The user is told that it failed.
  When you cannot know, raise: the user is told that the outcome is unknown. A timeout
  counts as unknown too.
- **Hooks after the tool** have 30 seconds together. After that the result is stored as
  your handler returned it.
- **An unknown outcome is not tried again**, unless you set `recognises_repeats=True`. Do
  that only if the target makes one change of two identical requests with the same key, and
  send `munin_ext.caller().action_id` as that key. The handler is then called once more.
- **An action expires after 24 hours**, and is withdrawn when the user writes a new message.
  A call the model makes after that message, in a turn still running, asks nobody.

## Install one

The package must be importable in the retrieval container. Build an image on top of
Munin's:

```dockerfile
FROM munin-retrieval:latest
COPY my_extension /opt/extensions/my_extension
ENV PYTHONPATH=/opt/extensions
```

Then set in the environment file and restart retrieval:

```bash
MUNIN_EXTENSIONS=my_extension          # several: comma-separated, loaded in this order
MUNIN_DISABLED_TOOLS=calculate         # optional: tools this install does not offer
```

The log says `Loaded extension my_extension`. If something is wrong with an extension,
retrieval does not start, and the log names the extension and the reason.
Removing it from `MUNIN_EXTENSIONS` starts Munin without it.

Names of Munin's own tools cannot be taken, also not while they are switched off.
Munin's internal package is called `mcp`, like the official MCP SDK. An extension
therefore cannot import that SDK.

## Test one

`backend/retrieval/tests/test_extensions.py` loads the sample extension and calls its
tool. The same few lines work for yours: set `MUNIN_EXTENSIONS`, call
`extension_loader.load_all()`, then `execute_mcp_tool("your_tool", {...})`. Tests may
import those two; extensions may not.

For an external tool that call returns a refusal, because no user can be asked there. Test
its handler and its preview directly.
