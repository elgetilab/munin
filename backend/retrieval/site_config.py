"""Where this Munin instance lives, read from the environment.

Every public URL, contact address and instance name used to be a literal
`muninai.org` default scattered across a dozen modules, which meant another
group's install quietly linked to, and identified itself as, the reference
deployment. They all derive from here now.

  MUNIN_DOMAIN         the instance's base domain (required by compose)
  MUNIN_PUBLIC_URL     paper links,           default https://search.<domain>;
                       in embedded mode the host's address with its path
  MUNIN_SITE_URL       the landing page,      default https://<domain>
  MUNIN_CONTACT_EMAIL  polite-pool mailto,    no default: omitted when unset
  MUNIN_CLUSTER_NAME   named in the prompt,   default "your group's research cluster"
  MUNIN_BOT_NAME       in the User-Agent,     default "MuninBot"

What the installation is called and how it looks is in product.py.

`resolve()` is a PURE function of the mapping it is given, for the same reason
as `database.resolve_llm_endpoint`: config read inline at import time cannot be
tested without reimporting, and reimporting does not reliably re-read the
environment.
"""

from __future__ import annotations

import os
import re
from urllib.parse import urlparse

import product

DEFAULT_CLUSTER_NAME = "your group's research cluster"
DEFAULT_BOT_NAME = "MuninBot"


def _get(env, name: str) -> str:
    return (env.get(name) or "").strip()


def _bot_name(env) -> str:
    name = _get(env, "MUNIN_BOT_NAME") or DEFAULT_BOT_NAME
    if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9.-]{0,39}", name):
        raise ValueError(f"MUNIN_BOT_NAME: {name!r} cannot be used. It has at most 40 characters: "
                         "letters without accents, digits, dots and hyphens.")
    return name


def resolve(env=None) -> dict:
    env = os.environ if env is None else env
    domain = _get(env, "MUNIN_DOMAIN")
    public_url = _get(env, "MUNIN_PUBLIC_URL") or (
        f"https://search.{domain}" if domain else "")
    site_url = _get(env, "MUNIN_SITE_URL") or (
        f"https://{domain}" if domain else "")
    return {
        "domain": domain,
        "public_url": public_url.rstrip("/"),
        "site_url": site_url.rstrip("/"),
        "contact_email": _get(env, "MUNIN_CONTACT_EMAIL"),
        "cluster_name": _get(env, "MUNIN_CLUSTER_NAME") or DEFAULT_CLUSTER_NAME,
        "product_name": _get(env, "MUNIN_PRODUCT_NAME") or product.DEFAULT_NAME,
        "bot_name": _bot_name(env),
    }


def auth_url(path: str, env=None) -> str:
    """https://auth.<domain><path>, or '' when no domain is configured."""
    domain = resolve(env)["domain"]
    return f"https://auth.{domain}{path}" if domain else ""


def bot_user_agent(cfg: dict | None = None, *, kind: str = "api") -> str:
    """The User-Agent Munin sends. MUNIN_BOT_NAME replaces "MuninBot".

      api      scholarly APIs: "MuninBot/1.0 (<site>; mailto:<contact>)".
               Crossref, Unpaywall and NCBI ask for a contact address; it is
               included only when MUNIN_CONTACT_EMAIL is set, never invented.
      web      plain web fetches: "MuninBot/1.0 (+<site>)"
      browser  sites that reject bots outright:
               "Mozilla/5.0 (compatible; MuninBot/1.0; +<site>)"
    """
    cfg = cfg or resolve()
    site = cfg["site_url"]
    bot = f"{cfg.get('bot_name') or DEFAULT_BOT_NAME}/1.0"
    if kind == "browser":
        return f"Mozilla/5.0 (compatible; {bot}{'; +' + site if site else ''})"
    if kind == "web":
        return f"{bot} (+{site})" if site else bot
    parts = [p for p in (site, f"mailto:{cfg['contact_email']}"
                         if cfg["contact_email"] else "") if p]
    return f"{bot} ({'; '.join(parts)})" if parts else bot


def public_host(cfg: dict | None = None) -> str:
    """MUNIN_PUBLIC_URL without the scheme: "search.<domain>", or in embedded
    mode with the path the host has for Munin, "lab.example.edu/munin"."""
    url = urlparse((cfg or resolve())["public_url"])
    return url.netloc + url.path if url.netloc else ""


def paper_url_pattern(cfg: dict | None = None) -> re.Pattern:
    """Matches a `<public_url>/paper/...` link anywhere in text.

    The citation audit uses this to spot paper links no tool returned. It used
    to be the literal `search.muninai.org`, which made the audit a silent no-op
    on every other domain.
    """
    host = public_host(cfg)
    if not host:
        # No public URL configured: match nothing rather than everything.
        return re.compile(r"(?!x)x")
    host = re.escape(host.removeprefix("www."))
    return re.compile(r"https?://(?:www\.)?" + host + r"/paper/[^\s)>\"\]]+")


def scihub_enabled(env=None) -> bool:
    """Whether paper tools may point at Sci-Hub when a PDF is not in the corpus.

    Off unless SCIHUB_ENABLED is set: whether that is legal, and acceptable to
    the institution running the instance, is the operator's call, not a
    default.
    """
    env = os.environ if env is None else env
    return (env.get("SCIHUB_ENABLED") or "").strip().lower() in ("1", "true", "yes")


try:
    _CFG = resolve()
except ValueError as e:
    raise SystemExit(str(e)) from None
DOMAIN = _CFG["domain"]
PUBLIC_URL = _CFG["public_url"]
SITE_URL = _CFG["site_url"]
CONTACT_EMAIL = _CFG["contact_email"]
CLUSTER_NAME = _CFG["cluster_name"]
# As shown to people and used by the assistant for itself.
PRODUCT_NAME = product.PRODUCT.name
SCIHUB_ENABLED = scihub_enabled()
