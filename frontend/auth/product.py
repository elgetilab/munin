"""What this installation is called, and how it looks (docs/PRODUCT-NAME.md, ADR 0017).

The same file is in every service that shows any of it: retrieval, sandbox, jobs,
auth and gateway. scripts/tests/test_product_name.py fails when the copies differ.

  MUNIN_PRODUCT_NAME    default "Munin"
  MUNIN_LOGO            a file in MUNIN_BRAND_DIR, served as /brand/<file>
  MUNIN_ACCENT_DARK     the accent colour on dark pages, and
  MUNIN_ACCENT_LIGHT    the one on light pages. Both or neither
  MUNIN_CONTACT_URL     https:// or mailto:
  MUNIN_IMPRINT_URL     https://
  MUNIN_PRIVACY_URL     https://

Empty means Munin's own, or for a link: not shown. Values are checked here and
still escaped where they are shown.
"""
from __future__ import annotations

import os
import re
import unicodedata
from dataclasses import dataclass
from html import escape

DEFAULT_NAME = "Munin"
MAX_NAME = 40
_LOGO = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,99}\.(?:svg|png|webp|jpe?g)")
_COLOUR = re.compile(r"#[0-9A-Fa-f]{6}")
# What an address is made of, without the characters that end a string or a tag.
_URL_REST = r"[A-Za-z0-9._~:/?#\[\]@!&()*+,;=%-]{1,300}"
_WEB = re.compile(r"https?://" + _URL_REST)
_CONTACT = re.compile(r"(?:https?://|mailto:)" + _URL_REST)


@dataclass(frozen=True)
class Product:
    name: str = DEFAULT_NAME
    logo: str = ""
    accent_dark: str = ""
    accent_light: str = ""
    contact_url: str = ""
    imprint_url: str = ""
    privacy_url: str = ""

    @property
    def own_name(self) -> bool:
        return self.name != DEFAULT_NAME


def _check_name(name: str) -> None:
    # The name is also put into shell commands and mail headers, hence so few characters.
    ok = (len(name) <= MAX_NAME and name[0].isalnum() and "  " not in name
          and all(c in " .+-" or c.isalnum() or unicodedata.category(c)[0] == "M" for c in name))
    if not ok:
        raise ValueError(f"MUNIN_PRODUCT_NAME: {name!r} cannot be used. A name has at most {MAX_NAME} characters: "
                         "letters, digits, single spaces, dots, plus signs and hyphens, a letter or digit first.")


def resolve(env=None) -> Product:
    """The settings as they are in ``env``. ValueError, with a sentence, for a value that cannot be used."""
    env = os.environ if env is None else env

    def get(name: str) -> str:
        return (env.get(name) or "").strip()

    def checked(name: str, pattern: re.Pattern, rule: str) -> str:
        value = get(name)
        if value and not pattern.fullmatch(value):
            raise ValueError(f"{name}: {value!r} cannot be used. {rule}")
        return value

    name = get("MUNIN_PRODUCT_NAME") or DEFAULT_NAME
    _check_name(name)
    colour = "Write a colour as # and six hex digits, for example #0a5cb8."
    dark = checked("MUNIN_ACCENT_DARK", _COLOUR, colour)
    light = checked("MUNIN_ACCENT_LIGHT", _COLOUR, colour)
    if bool(dark) != bool(light):
        raise ValueError("MUNIN_ACCENT_DARK and MUNIN_ACCENT_LIGHT belong together: a colour that reads well "
                         "on dark pages does not on light ones. Set both or neither.")
    link = "Write a whole address that begins with https://, without spaces and quotes."
    return Product(
        name=name,
        logo=checked("MUNIN_LOGO", _LOGO, "Give the name of an svg, png, webp or jpg file in MUNIN_BRAND_DIR, "
                                          "without a folder, for example logo.svg."),
        accent_dark=dark, accent_light=light,
        contact_url=checked("MUNIN_CONTACT_URL", _CONTACT,
                            "Write a whole address that begins with https:// or mailto:, without spaces and quotes."),
        imprint_url=checked("MUNIN_IMPRINT_URL", _WEB, link),
        privacy_url=checked("MUNIN_PRIVACY_URL", _WEB, link))


def load() -> Product:
    """For the start of a service: a bad value ends it with the sentence alone."""
    try:
        return resolve()
    except ValueError as e:
        raise SystemExit(str(e)) from None


def head_html(product: Product, base: str = "/") -> str:
    """What a page gets before </head> for its own colours and logo. "" without any.
    webui/publish.sh and the static pages write the same."""
    out = ""
    if product.accent_dark:
        out += (f"<style>:root{{--brand-dark:{escape(product.accent_dark)};--brand-light:{escape(product.accent_light)}}}"
                f'</style><link rel="stylesheet" href="{base}shared/brand-colors.css">')
    if product.logo:
        out += (f'<style>:root{{--brand-logo:url("{base}brand/{escape(product.logo)}")}}'
                f'</style><link rel="stylesheet" href="{base}shared/brand-logo.css">')
    return out


PRODUCT = load()
