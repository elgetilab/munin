# Extensions

An extension is a Python package that adds tools, hooks and router examples to Munin
without changing its code. It imports one Munin module, `munin_ext`. Everything else may
change in any release. Why it works this way: [ADR 0005](adr/0005-extension-loading.md).

**An extension is trusted code.** It runs inside the retrieval service and can read what
the service can read. Install only what you would also merge.

A name, a logo and colours of your own need no extension: [PRODUCT-NAME.md](PRODUCT-NAME.md).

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
| `register_document_check` | Decides which uploaded documents may be given to a language model. |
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

## Keep documents from language models

A host application can hold documents that a person may open, but whose content must not
reach a language model. A document check decides that for every uploaded document:

```python
async def may_go_to_model(user_id, documents):       # munin_ext.Document
    allowed = await ask_host(user_id, [d.id for d in documents])
    return {d.id: d.id in allowed for d in documents}

munin_ext.register_document_check(may_go_to_model)   # in register()
```

- **It can only withhold.** Munin asks about documents the user may read, never about
  others. Of a document that somebody shares with the user, `owner_id` is that person's key.
  The user still lists and deletes a withheld document, and the model is told that
  it is withheld.
- **Only `True` lets a document through.** An exception, a missing id, any other value or no
  answer within 3 seconds withholds. Several checks run at the same time and all must agree.
- **It is asked before every use** and the answer is not kept: attaching, search, `source`,
  `view_attachment`, `transcribe_equation`, and before code runs, because its output reaches
  the model. Withdrawn files are then removed from the sandbox and the kernel is restarted.
  Files that code made from them before stay, also the rows `compute` was given.
  So keep it fast, and do not block the event loop.
- **Text that is already in a chat stays there** and is sent again with that chat.
- `conversation_id` and `project_id` of a document are where it was uploaded, as the client
  said. Do not use them as proof of anything. `None` means outside a chat or project, or not
  known: images and data files uploaded before v1.1.0 have lost theirs. If the search index
  fails while Munin looks them up, it withholds the document without asking.
- Update the sandbox image together with retrieval. With an older one, code does not run
  while a check is registered.

[`withhold_ext.py`](../backend/retrieval/tests/sample_extension/withhold_ext.py) is an
example. Why it works this way: [ADR 0014](adr/0014-document-access.md).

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
MUNIN_PACKS=corpus,science             # optional: parts of Munin to keep, see below
MUNIN_DISABLED_TOOLS=calculate         # optional: single tools this install does not offer
```

The log says `Loaded extension my_extension`. If something is wrong with an extension,
retrieval does not start, and the log names the extension and the reason.
Removing it from `MUNIN_EXTENSIONS` starts Munin without it.

### Leave out the science parts

`MUNIN_PACKS` lists what this install has besides the general assistant. Not set means both.

| Pack | What it is |
|---|---|
| `corpus` | Our own collection of papers: search, citation graph, `#tags`, knowledge map, ingest |
| `science` | Semantic Scholar, DOI lookup and check, citation export, protein view, primers, hints for `labkit` |

An empty value or `none` switches both off. The log line `Packs: ...` and `packs` in
`/api/system` say what is on. Without a pack its tools are not offered, prompts do not mention
them, and its routes answer 404 with the code `pack_off`. `search`, `source` and Deep Research
stay and work with the web and uploaded documents: `source` also compares them (with `science` on,
`mode='compare'` takes papers only). Without `science` no literature service is
asked about the authors of a web hit either, and answers are not checked for wrong DOIs, authors
and paper links. Invented links to files and actions that did not happen are always checked.
Without the corpus, Neo4j and GROBID are not needed: put `backend/docker/no-corpus.yml` into
`COMPOSE_FILE` after Munin's compose file. Then they do not start, the paper pipeline and its
crawler are not mounted, and an image built here leaves out the Sci-Hub code
(`--build-arg WITH_SCIHUB=0` if you build it yourself).

The web page leaves out what is not there: without `corpus` the Knowledge page, the Sources panel,
`#` scopes and the links to paper search and upload. Old chats still open, and their links to our
own paper files lead to doi.org. The landing page and the documentation pages are not adapted.

Persona files of your own are not rewritten beyond the passages they share with Munin's, so do
not name tools there that you switched off.

[tests/sample_edition](../tests/sample_edition/README.md) is a whole small repo that builds on
Munin this way: settings, compose file, image, one extension and one test case.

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
