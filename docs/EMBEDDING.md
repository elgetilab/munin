# Munin inside another application

For someone who has an application with its own login, and wants its people to use Munin
there without signing in a second time. The application is called the **host** here. How it
came to be this way: [ADR 0016](adr/0016-embedded-mode.md).

[`tests/sample_host/host.py`](../tests/sample_host/host.py) is a complete host in one file,
with Python's standard library only. CI runs it against a real Munin on every push, also in a
real browser.

**Munin then runs on your application's own address.** For the browser both are one site. So a
security flaw in one can reach into the other: a script that somebody smuggled into Munin could
act in your application as the person who is signed in, and the other way round. Munin locks
every file it hands out so that it cannot run as a page there. If that is not enough for what
your application holds, an address of its own (`munin.lab.example.edu`) separates the two
better. Munin does not support that yet.

## How it works

```
browser ──> host (its own login) ──/munin/...──> Munin's gateway ──> retrieval
                    └── its server registers and blocks users ──┘
```

- The host passes one path, for example `/munin/`, on to Munin's **gateway**, never to
  retrieval. To each request it adds a secret and the id of the person who is signed in.
  Munin's page comes that way too: in a frame of yours, or on its own.
- Everything else about a person (name, address, groups, admin rights) the host's server
  tells Munin beforehand. A request only says who it is from, never what that person may do.
- `munin-auth`, Munin's own login, does not run.

**Use a new installation.** Host users are stored as `h-<id>`, Munin's own accounts as
`u12`. If you switch an existing Munin over, nobody can sign in with the old accounts, and
everybody starts with an empty one. Nothing is deleted.

## Set it up, in this order

1. **Configure Munin.** What the machine needs is in [INSTALL.md](../INSTALL.md), except for
   the DNS records and the mail server, which nothing uses here. Then:

   ```bash
   scripts/configure.sh --mode all --embedded https://lab.example.edu/munin \
       --llm-url http://gpu01:8000 --llm-model <served-model-name>
   ```

   The address is your application's, plus the path you give Munin. The path may contain
   letters, digits and `_ . ~ -`, and no part of it may begin with a dot. Its first part must
   not be one that Munin uses itself: `api`, `assets`, `auth`, `c`, `compute`, `demo`, `host`,
   `icons`, `jobs`, `knowledge`, `paper`, `shared`, `vad`. This writes `.env`. These
   settings in it make the difference:

   | Setting | Value |
   |---|---|
   | `COMPOSE_FILE` | `frontend/embedded.yml` comes last: Munin's login, web server and paper uploads are not started, and the gateway serves the page |
   | `COMPOSE_PROFILES` | contains `webui`, which builds the page |
   | `MUNIN_EMBEDDED` | `1` |
   | `MUNIN_HOST_TOKEN` | the host's secret, made for you, at least 32 characters. **Give it to your application** |
   | `MUNIN_GATEWAY_TOKEN` | between gateway and retrieval |
   | `KB_GATE_TOKEN` | for the question who somebody is |
   | `MUNIN_HOST_ORIGIN` | address of the host's pages as the browser shows it, without a path: `https://lab.example.edu`. Several with commas |
   | `MUNIN_PUBLIC_URL` | the same with the path: `https://lab.example.edu/munin`. The page takes its path from it, and links to papers in answers begin with it |
   | `AUTH_CHECK_ROLE_URL` | the gateway as **retrieval** reaches it, plus `/host/check-role`. On one machine `http://host.docker.internal:8070/host/check-role` |
   | `CONTRIBUTORS_SYNC_URL` | empty |

   The three tokens have to be different. The simplest is everything on one machine. If gateway
   and retrieval are on two, set these by hand; each has to reach the other, and the tunnel of
   a split installation goes one way only.
2. **Start it:**

   ```bash
   docker compose up -d --build
   docker compose up -d --wait api-gateway
   ```

   The first command takes several minutes, because it also builds the page. Only then does
   anything start. The second command fails if the gateway does not run. If a setting is missing or wrong it
   does not start, and `docker compose logs api-gateway` says which. To you as the host that
   looks like "connection refused".

   The service `webui-build` then puts the page where the gateway finds it, and ends. If the
   gateway still answers 503, "Munin's page is not ready yet", look at
   `docker compose logs webui-build`: it has to say `chat UI published to /out`. The gateway
   needs no restart.

   This includes `pipeline-watcher`, which adds the PDFs you put into
   `.runtime/data/papers/pdf/` to the paper library. If you want none, take `pipeline` out of
   `COMPOSE_PROFILES`.
3. **Close the gateway's port.** In embedded mode it listens on port 8070 on every address of
   the machine; `MUNIN_GATEWAY_LISTEN` in `.env` takes one address instead, which then has to be
   one that retrieval's container and the host reach.
   Only the host and retrieval's container may reach it, see
   [What the host has to do](#what-the-host-has-to-do). A firewall that closes the port for
   everybody closes it for retrieval too, so let Docker's network in. With `ufw`, in this order:

   ```bash
   docker network inspect munin-network --format '{{(index .IPAM.Config 0).Subnet}}'
   sudo ufw allow from <that subnet> to any port 8070 proto tcp
   sudo ufw allow from <the host's address> to any port 8070 proto tcp   # if it is another machine
   sudo ufw deny 8070/tcp
   ```
4. **Register your users**, all of them, and again at each change.
5. **Switch on the proxy**, see [Pass requests on](#pass-requests-on).
6. **Show the page**, see [Show Munin](#show-munin).
7. **Check it**, as a signed-in person who is in a group:

   - Munin opens, and a question gets an answer that grows word by word. If it comes in one
     piece, your proxy collects it.
   - Sign out in a second tab, then send something in Munin. It says that your session has ended.
   - `GET /munin/api/profile` answers 200. The same request to the gateway without the secret
     answers 401 `host_required`.
   - `GET /munin/api/collections` shows `"can_share": true` and the person's groups. This is
     the only one of these that notices when retrieval cannot ask the gateway who somebody
     is. Then nobody is an admin and nobody can share. Look at `AUTH_CHECK_ROLE_URL`, at the
     firewall between retrieval's container and port 8070, and whether `KB_GATE_TOKEN` is the same on
     both sides. `docker compose logs retrieval` names the address it tried
     (`the auth service (...) did not say who ...`).

## Tell Munin about people

Calls of the host's server to the gateway. They need `X-Munin-Host-Token` and must **not**
carry `X-Munin-Host-User`: with it Munin takes them for a user's request that was passed on
by mistake, and answers 404.

**Ids.** 1 to 64 characters: `a-z`, `0-9`, `.`, `_`, `-`, the first a letter or a digit. No
capitals. Choose something that never changes, not a login name or an address, and **never
give an id to a second person**: they would get the chats and files of the first.

### Register or change somebody

```bash
curl -X PUT http://gateway:8070/host/users/p-1001 \
  -H "X-Munin-Host-Token: $MUNIN_HOST_TOKEN" -H "Content-Type: application/json" \
  -d '{"name": "Ada Example", "email": "ada@example.org", "admin": false,
       "groups": [{"id": "g-17", "name": "Bicycle workshop"}]}'
```

```json
{"id": "p-1001", "user_key": "h-p-1001", "name": "Ada Example", "email": "ada@example.org",
 "admin": false, "groups": [{"id": "g-17", "name": "Bicycle workshop"}], "blocked": false,
 "created_at": "2027-01-04T09:00:00.000000+00:00", "updated_at": "2027-01-04T09:00:00.000000+00:00"}
```

- **It replaces the whole entry.** What you leave out is empty or `false` afterwards. Only
  `name` is required. A field Munin does not know is refused.
- `name`: up to 200 characters, in any script.
- `email`: used to share with a single person and to send mail about compute jobs. It gives
  no rights. If two people have the same address, neither is found by it. ASCII only, at most
  254 characters. For somebody without one send `null` or leave it out; an empty string is
  refused.
- `admin`: an admin of Munin sees all users' statistics, can block people and share with
  everyone. Without one, nobody can. Being an admin of the host does not make one.
- `groups`: at most 100. People can share documents with their groups. Ids as above; the name
  is the last one you sent for that id, for all members. People see only the name, so make it
  distinct ("Office, Chemistry"). For somebody in no group send `[]` or leave it out, not `null`.
- **An entry that is refused** (400) changes nothing, and the message says why. When you send
  everybody, go on with the others, and send this person again without the address if that was
  the reason: whoever is not registered cannot use Munin.

`GET /host/users/p-1001` answers the same entry, or 404 `unknown_user`.

There is no route to delete somebody. Block whoever leaves. Their documents that they shared
stay visible to the others.

### Block somebody, and open it again

```bash
curl -X PUT http://gateway:8070/host/users/p-1001/block \
  -H "X-Munin-Host-Token: $MUNIN_HOST_TOKEN" -H "Content-Type: application/json" \
  -d '{"reason": "left the lab"}'

curl -X DELETE http://gateway:8070/host/users/p-1001/block -H "X-Munin-Host-Token: $MUNIN_HOST_TOKEN"
```

```json
{"user_key": "h-p-1001", "blocked": true, "reason": "left the lab", "by": "host",
 "at": "2027-01-04T09:00:00.000000+00:00", "confirmed": true, "waiting": []}
```

- The body is optional. The block may come before the person is registered.
- From this answer on Munin refuses the person, and running answers and Deep Research stop.
  Compute jobs that are running go on.
- `"confirmed": false` means that retrieval did not take it in time. Access is closed all
  the same, but work that was running may go on. Munin repeats it by itself; do not send it
  again.
- An answer other than 200, or none, means: **not blocked**. Try again.
- Munin's admins can block and unblock too. There is one state, and the last change wins.

## Pass requests on

`/munin/api/chats` at the host becomes `/api/chats` at the gateway, with two headers:

```
X-Munin-Host-Token: <the secret>
X-Munin-Host-User: p-1001
```

| Path at the gateway | What it is |
|---|---|
| `/`, `/c/...`, `/knowledge`, `/compute`, `/jobs/...`, `/demo` | Munin's page |
| `/assets/...`, `/shared/...`, `/vad/...`, `/icons/...`, `/demo/...` | its files. The same for everybody: the secret is enough, and a user header does no harm |
| `/auth/me` | who is signed in, for the page |
| `/api/...` | everything Munin does: [BACKEND-API.md](../shared/docs/BACKEND-API.md). What you can build on is listed there in section 1a |
| `/paper/<doi>/pdf`, `/paper/<doi>/pdf/exists`, `/paper/<doi>/enriched` | papers from the library |

Pass on everything below your path except `/host/`, and let Munin decide. Your page can call
the API as well. One question and its streamed answer:

```js
await fetch("/munin/api/chat/completions", {
  method: "POST", headers: {"Content-Type": "application/json"},
  body: JSON.stringify({persona: "munin", conversation_id: null, stream: true,
                        messages: [{role: "user", content: "What is EPR?"}]}),
});
```

The proxy has to:

- **stream**: pass each piece of an answer on at once, without collecting it. Munin sends
  a sign of life every 15 seconds; wait at least a minute before you give up.
- **break off when Munin breaks off.** A blocked person's answer ends in the middle. Do not
  finish it properly towards the browser, or half an answer looks like a whole one.
- **keep the path as the browser sent it.** A DOI can contain `%2F` and `%3F`.
- **pass on `Origin`**, `Accept`, `Content-Type`, `Range`, `If-None-Match` and `Last-Event-ID`.
  With the last one a page whose connection broke gets the rest of an answer, not all of it
  again ([BACKEND-API.md](../shared/docs/BACKEND-API.md) 4.8a).
- **pass Munin's answer headers back, unchanged**: `Content-Type`, `Content-Disposition`,
  `Content-Range`, `Cache-Control`, `ETag`, and above all `Content-Security-Policy` and
  `X-Content-Type-Options`. Those two keep a file that Munin hands out from running as a page of
  your application. Many web servers add such headers to everything. Switch that off below this
  path: a second `Content-Security-Policy` of yours applies on top and breaks the page, and
  `X-Frame-Options: DENY` keeps it out of your own frame.
- **send `/munin` to `/munin/`.**
- **answer 401 when nobody is signed in**, see [When the session ends](#when-the-session-ends).
- **let 100 MB through**, the largest upload.

### When the session ends

Somebody signs out in another tab, or your session runs out, while Munin is open. Munin's page
notices at its next request, and what you answer then matters:

- **`/munin/api/...` and everything else the page asks in the background: 401**, with any body.
  **Never a redirect to your login page**, and never the login page itself: the page may take it
  for an answer. On 401 it says that the session has ended, keeps the text that was not sent, and
  offers to reload.
- **An address that somebody opens** (`GET` with `text/html` in `Accept`, not below
  `/munin/api/`): redirect to your login, and afterwards back to that address. Lead back only to
  a path of your own.

Your login page can then appear inside the frame. `target="_top"` on its form brings the person
out of it.

### When Munin refuses

`{"error": {"code": "...", "message": "..."}}`, and for a page that somebody opens the message as
a sentence, with:

| Status | `code` | Meaning |
|---|---|---|
| 401 | `host_required` | the secret is missing or wrong |
| 400 | `invalid_request` | the id is missing or not allowed |
| 400 | `invalid_path` | the path has a `.` or `..` segment or a control character in it |
| 403 | `unknown_user` | not registered yet |
| 403 | `user_blocked` | blocked |
| 403 | `wrong_origin` | a change that did not come from a page in `MUNIN_HOST_ORIGIN` |
| 403 | `not_in_embedded_mode` | an API key, or a route that makes them or limits them |
| 503 | `page_not_ready` | the page is not built yet (step 2) |
| 503 | `directory_unavailable`, `block_state_unknown` | Munin cannot read its own database. It lets nobody in then |

Only `/health` and `/api/system` answer without the secret.

## Show Munin

In a tab of your application:

```html
<iframe src="/munin/" title="Munin" allow="microphone; clipboard-write; fullscreen"></iframe>
```

- `allow` is for voice, the copy buttons and full screen. The browser asks for it when the page
  around the frame is on another address than Munin, for example the second one in
  `MUNIN_HOST_ORIGIN`. If your application sends a `Permissions-Policy` header, it must not
  forbid these three. Microphone and clipboard also need HTTPS (or `localhost`).
- Give the frame as much room as you can. On a phone, link to `/munin/` instead.
- **On its own** works too, without a frame: `/munin/`, and `/munin/c/<id>` for one chat. Links to
  chats that people copy look like that.
- Only pages on your own address and on those in `MUNIN_HOST_ORIGIN` may show Munin in a frame.
  The page around the frame must also be on the same site as Munin's address, for example two
  subdomains of `lab.example.edu`. From another site the browser does not send your `SameSite`
  cookie along, and the frame shows your login.

What people see:

| | |
|---|---|
| As in Munin | chats, projects, files, previews, sharing, Deep Research, the knowledge page (with the `corpus` pack); compute and voice if they are switched on |
| From your application, only shown | name and address in the settings, groups where people share |
| Not there | sign-in and sign-out, nickname and picture, own e-mail addresses, API keys and Munin Code, the links to Munin's other sites, the support form |
| Munin's admins | a list of the people you registered, where they can block somebody, and the other admin pages. Groups and rights are changed in your application |

What is not there is refused by the server as well.

Munin keeps a few notes in the browser: the theme and the window layout, and for the person an
answer that is being written and a few choices. When another person signs in, Munin deletes the
notes of the one before. A page that was left open asks `/auth/me` when somebody comes back to it,
and starts again if it is somebody else. The theme is a cookie for your path only. Munin installs no service worker.

A name, logo and colours of your own: [PRODUCT-NAME.md](PRODUCT-NAME.md).

## What the host has to do

Munin trusts whoever has the secret. These things only the host can do:

- **Its own login**, and signing people out. Munin has no session of its own in this mode.
- **Protection against requests from other sites** (CSRF). Munin compares `Origin` for every
  change, as a second line. `SameSite` on your session cookie is the first.
- **Take the person's id from your session**, never from the browser.
- **Remove every `X-Munin-*` header and `Authorization` that a browser sends.** It is safest
  to pass on a list of headers that you allow, as the sample does. Your own cookies are
  not for Munin either.
- **Never pass `/host/` on.** Munin refuses it as well.
- **Keep the way to the gateway private.** Secret, questions and documents travel over it
  unencrypted: same machine, private network, or TLS or a VPN between the two. Nobody else
  may reach the gateway's port, or retrieval's.
- **Keep the secret on the server.** It opens everybody's account.
- **Tell Munin about changes**: a new name, another group, no longer an admin, gone. Munin
  does not ask. Sending everybody again once a night repairs what was missed.
- **End your own session** as well when you block somebody.

## Change the secret

Without a gap, and each step takes a restart of the gateway (`docker compose up -d api-gateway`):

1. Put the new secret into `MUNIN_HOST_TOKEN_NEXT`. Now both are accepted.
2. Switch the host to the new one.
3. Move it to `MUNIN_HOST_TOKEN` and empty `MUNIN_HOST_TOKEN_NEXT`. The old one is dead.

While `MUNIN_HOST_TOKEN_NEXT` is set, the gateway says so in its log at each start.

**If the secret got out**, put a new one into `MUNIN_HOST_TOKEN` and **empty
`MUNIN_HOST_TOKEN_NEXT` in the same step**. The leaked one may still be there from the last
change, and would stay valid. Then restart the gateway and switch the host over.

## Upgrade

As in [INSTALL.md](../INSTALL.md): check out the new release and run `scripts/upgrade.sh`. It
backs up the gateway's database and starts only what this mode needs, because `COMPOSE_FILE`
in `.env` contains `frontend/embedded.yml`. If you wrote `.env` by hand without it, or the new
gateway would refuse a setting, the script says so before it stops anything.

## Limits

- **Changed names, groups and admin rights** take up to 60 seconds. A block does not.
- **No API keys** and no Munin Code. `ADMIN_EMAILS` does nothing, and `overrides` in
  `frontend/config/quotas.yml` count by user key (`h-p-1001`), not by address.
- **No paper uploads, no search page and no documentation pages.** An admin of the server can
  still add papers there, through the folder that `pipeline-watcher` reads (step 2). Files in
  chats work.
- **If you call the API yourself:** addresses inside answers, for example of a generated file,
  begin with `/api/`, not with your path. Put the path in front. Munin's page does that by itself.
  Links to papers are complete, from `MUNIN_PUBLIC_URL`.
- **One path at a time.** `MUNIN_HOST_ORIGIN` can name several addresses, but the path is the same
  on all of them, and links to papers lead to the one in `MUNIN_PUBLIC_URL`.
- **Light and dark** do not follow your application. People choose in Munin; at first it follows
  their system.
- **Users and blocks are in the gateway's database** (volume `gateway_data`). Back it up. If you
  lose it or go back to an older copy, register and block everybody again.

## What comes next

- **D8:** the host tells Munin what the person is looking at.

Steps and state: [CORE-IMPLEMENTATION-PLAN.md](CORE-IMPLEMENTATION-PLAN.md).
