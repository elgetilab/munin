# Your own name

An installation can have a name, a logo, colours and links of its own. They are settings in
`.env`. Nothing is built for a name: the ready-made images and one build of the chat page fit
all of them. Without these settings Munin looks and speaks as it always did. Why it works this
way: [ADR 0017](adr/0017-product-name.md).

## Set it

| Setting | What it does | What is allowed |
|---|---|---|
| `MUNIN_PRODUCT_NAME` | The name everywhere people see it, and what the assistant calls itself | up to 40 letters, digits, single spaces, `.`, `+`, `-`; a letter or digit first |
| `MUNIN_LOGO` | The file name of a logo, for pages, browser tabs, the installed app and mails | svg, png, webp, jpg |
| `MUNIN_BRAND_DIR` | The folder on this machine the logo is in | |
| `MUNIN_ACCENT_DARK`, `MUNIN_ACCENT_LIGHT` | The colour of links and buttons, on dark and on light pages | `'#rrggbb'`, both or neither |
| `MUNIN_CONTACT_URL` | A "Contact" link | `https://` or `mailto:` |
| `MUNIN_IMPRINT_URL`, `MUNIN_PRIVACY_URL` | "Imprint" and "Privacy" links | `https://` |
| `MUNIN_BOT_NAME` | How requests to other sites sign themselves (User-Agent). Empty: `MuninBot`, and in the ingest scripts the names they always had (`MuninCluster`, `MuninCrawler`, `MuninCleanup`) | up to 40 letters without accents, digits, `.`, `-` |
| `MUNIN_HOST_LINE`, `MUNIN_ACK_LINE` | Who hosts it, and a sentence of thanks, in the statement for a paper (Settings, Credit) | text |

```bash
MUNIN_PRODUCT_NAME="Ada Lab"
MUNIN_LOGO=ada.svg
MUNIN_BRAND_DIR=/srv/ada/brand
MUNIN_ACCENT_DARK='#8ab4ff'
MUNIN_ACCENT_LIGHT='#1a4fb4'
MUNIN_IMPRINT_URL=https://example.org/imprint
```

Quote a name with a space and every colour. Then start the changed services, which also
publishes the page again:

```bash
docker compose up -d
```

- **A split install** has two `.env` files. The backend's needs `MUNIN_PRODUCT_NAME` and
  `MUNIN_BOT_NAME`, the frontend's all the others and the name too. On the reference cluster
  the backend's file is `cluster.env`. The jobs broker reads the name there; restart it.
- **Update first, name second.** The personas and the FAQ hold a placeholder for the name, which
  an older retrieval image would show as it is. So the image has to be from the same release.
- **A page you build by hand** (`npm run build`, then copy `static/chat`) is not named. Let
  `webui-build` publish it, or run `frontend/webui/publish.sh` with the settings, `DIST`, `OUT`
  and `BRAND`.
- **The logo** is shown as it is, on dark and on light pages, so choose one that can be seen on
  both. Munin's own changes its colour. Most mail programs do not show svg, so a mail then has the
  name only.
- **The colours** are yours to check: text in the accent colour needs a contrast of 4.5 to 1
  against the page.

A value that is not allowed stops the service with a sentence that names the setting: see
`docker compose logs munin-auth api-gateway webui-build retrieval`. Caddy goes on with such a value:
it escapes what it shows, leaves out a link that does not begin with `https://` (or `mailto:` for the
contact), and serves no logo whose file name is not allowed.

Inside another application ([EMBEDDING.md](EMBEDDING.md)) the same settings hold. The gateway
writes them into the page, so there a changed or removed setting needs only a restart of the gateway.

## What keeps the name Munin

- **About** (Settings, Credit): "Based on Munin", the licence, the source and the paper. No
  setting removes it, and an edition must not. The page footers and the statement for a paper
  say it too, and the page "Cite Munin" stays about Munin.
- **Munin Code**, the command line tool, and its command `munin-code`. Its texts name your
  installation as the place it connects to.
- **The figures on the landing page**, which were measured with Munin.
- **Internal names**: settings (`MUNIN_*`), headers (`X-Munin-*`), cookies, containers, files,
  `munin_ext`, log lines and what is said only to whoever runs it.

## For an edition

Put the settings into your `.env`, as [tests/sample_edition](../tests/sample_edition/README.md)
does, and the logo into a folder of your repo. Your own persona files and FAQ can say
`{{MUNIN_PRODUCT_NAME}}`, or simply your name.

If you change Munin: text that people or the model read takes the name from `product.py` (Python),
`src/lib/product.ts` (chat page), `{{$name}}` (static pages) or `{{ product.name }}` (sign-in
pages). These tests fail for a "Munin" written by hand, and hold the list of exceptions with the
reason for each: `scripts/tests/test_product_name.py`, `scripts/tests/test_product_name_static.py`,
`frontend/webui/src/productName.test.ts`. `product.py` is the same file in five services; change
`backend/retrieval/product.py` and copy it.
