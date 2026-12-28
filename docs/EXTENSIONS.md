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
| `caller` | The account key and the chat of the current call. |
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

What version 1.0 does not protect against:

- **Effect.** Nobody is asked before a tool marked `external` runs. Do not ship one that
  changes something outside Munin yet. Munin logs a warning for each.
- **Hooks are not a safety gate.** An exception in one is logged and the turn goes on.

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
