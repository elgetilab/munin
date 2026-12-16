"""
Make a chat reply speakable for text-to-speech (voice mode).

Piper reads whatever it is given through espeak's phonemizer, so markdown,
citation links, DOIs, code and unit symbols come out as noise ("open bracket
one close bracket", "ten dot one zero zero two slash ..."). `clean` turns a
reply sentence or paragraph into plain spoken prose in German or English;
`detect_lang` picks the language when the caller does not know it.

Pure functions, no I/O. The voice service does no cleanup of its own
(docs/agent-track/VOICE-MODE-PLAN.md, "Interfaces").
"""

from __future__ import annotations

import re

LANGS = ("de", "en")

_PHRASES = {
    "code": {"de": "Den Code habe ich in den Chat geschrieben.", "en": "The code is in the chat."},
    "table": {"de": "Die Tabelle steht im Chat.", "en": "The table is in the chat."},
    "math": {"de": "siehe Chat", "en": "see the chat"},
}

# ---------------------------------------------------------------------------
# Language detection
# ---------------------------------------------------------------------------

_DE_WORDS = frozenset("""
der die das den dem des ein eine einen einem einer eines und oder aber nicht
ist sind war waren wird werden wurde hat haben hatte ich du er sie es wir ihr
mit von zu zum zur auf für fuer bei aus nach über ueber unter auch noch nur
schon wie was wer wo warum wenn dass weil kann können muss sehr hier dort
diese dieser dieses kein keine man sich mein dein sein bitte danke ja nein
im am vom ins gibt mal doch etwa also oft wieder
""".split())

_EN_WORDS = frozenset("""
the a an and or but not is are was were be been being has have had do does
did i you he she it we they me my your his her its our their of to in on at
for with from by about as into over under also only just this that these
those what which who where why how when if because can could should would
will shall may might must very here there please thanks yes no than then
some any
""".split())

_WORD_RE = re.compile(r"[^\W\d_]+", re.UNICODE)


def detect_lang(text: str) -> str:
    """"de" or "en" by stop-word ratio. Umlauts and ß count towards German;
    a tie (including no evidence at all) is English."""
    words = [w.lower() for w in _WORD_RE.findall(text or "")]
    de = sum(1 for w in words if w in _DE_WORDS)
    en = sum(1 for w in words if w in _EN_WORDS)
    de += sum(1 for w in words if any(c in w for c in "äöüß"))
    return "de" if de > en else "en"


# ---------------------------------------------------------------------------
# Block-level markdown: references, code, tables, display math
# ---------------------------------------------------------------------------

# The References list source_ledger.render appends, and the headings the model
# writes for its own source lists. Everything from there on is not read.
_REFS_HEAD_RE = re.compile(
    r"^[ \t]*(?:#{1,6}[ \t]*)?(?:\*\*|__)?[ \t]*(?:References|Sources|Bibliography|"
    r"Quellen|Literatur|Referenzen|Quellenangaben)[ \t]*:?[ \t]*(?:\*\*|__)?[ \t]*:?[ \t]*$",
    re.IGNORECASE | re.MULTILINE,
)
_FENCE_RE = re.compile(r"(```|~~~)[^\n]*\n?[\s\S]*?(?:\1|$)")
_DISPLAY_MATH_RE = re.compile(r"\$\$[\s\S]*?\$\$|\\\[[\s\S]*?\\\]")
_TABLE_LINE_RE = re.compile(r"^[ \t]*\|.*\|[ \t]*$")
_FOOTNOTE_DEF_RE = re.compile(r"^[ \t]*\[\^[^\]]+\]:.*$", re.MULTILINE)


def _replace_tables(text: str, phrase: str) -> str:
    """A run of two or more pipe-delimited lines is a table."""
    out: list[str] = []
    run: list[str] = []

    def flush() -> None:
        if len(run) >= 2:
            out.append(phrase)
        else:
            out.extend(run)
        run.clear()

    for line in text.split("\n"):
        if _TABLE_LINE_RE.match(line):
            run.append(line)
            continue
        flush()
        out.append(line)
    flush()
    return "\n".join(out)


# ---------------------------------------------------------------------------
# Inline math
# ---------------------------------------------------------------------------

_INLINE_MATH_RE = re.compile(r"(?<![\\\w$])\$(?!\s)([^$\n]{1,80}?)(?<!\s)\$(?![\w$])|\\\((.{1,80}?)\\\)")

_GREEK = ("alpha beta gamma delta epsilon zeta eta theta iota kappa lambda mu nu xi "
          "pi rho sigma tau upsilon phi chi psi omega").split()

_MATH_WORDS = {
    "en": {r"\times": " times ", r"\cdot": " times ", r"\pm": " plus or minus ",
           r"\approx": " approximately ", r"\leq": " less than or equal to ",
           r"\geq": " greater than or equal to ", r"\le": " less than or equal to ",
           r"\ge": " greater than or equal to ", r"\infty": " infinity ",
           "=": " equals ", "<": " less than ", ">": " greater than ", "+": " plus ",
           "/": " over "},
    "de": {r"\times": " mal ", r"\cdot": " mal ", r"\pm": " plus minus ",
           r"\approx": " ungefähr ", r"\leq": " kleiner gleich ", r"\geq": " größer gleich ",
           r"\le": " kleiner gleich ", r"\ge": " größer gleich ", r"\infty": " unendlich ",
           "=": " gleich ", "<": " kleiner als ", ">": " größer als ", "+": " plus ",
           "/": " durch "},
}
_POWERS = {
    "en": {"2": " squared", "3": " cubed"},
    "de": {"2": " Quadrat", "3": " hoch drei"},
}
_POWER_WORD = {"en": " to the power of ", "de": " hoch "}
_SPEAKABLE_MATH_RE = re.compile(r"^[\w\s.,()\-]*$", re.UNICODE)


def _math_to_words(expr: str, lang: str) -> str:
    """Simple TeX to words ($x^2$ -> "x squared"); anything harder points to the chat."""
    s = expr.strip()
    s = re.sub(r"\\(?:mathrm|text|mathit|mathbf|operatorname)\{([^{}]*)\}", r"\1", s)
    for name in _GREEK:
        s = re.sub(rf"\\{name}(?![a-zA-Z])", f" {name} ", s, flags=re.IGNORECASE)
    # Longest first so \leq is not eaten by \le.
    for sym, word in sorted(_MATH_WORDS[lang].items(), key=lambda kv: -len(kv[0])):
        s = s.replace(sym, word)

    def power(m: re.Match) -> str:
        exp = m.group(1) or m.group(2)
        if exp in _POWERS[lang]:
            return _POWERS[lang][exp]
        return _POWER_WORD[lang] + exp.replace("-", " minus ")

    s = re.sub(r"\^\{(-?\w{1,3})\}|\^(-?\w)", power, s)
    s = re.sub(r"_\{(\w{1,4})\}|_(\w)", r" \1\2", s)
    s = re.sub(r"(?<=\s)-(?=\s*\w)", " minus ", s)
    if not _SPEAKABLE_MATH_RE.match(s) or "\\" in s:
        return f"({_PHRASES['math'][lang]})"
    return re.sub(r"\s+", " ", s).strip()


# ---------------------------------------------------------------------------
# Inline markdown, citations, links, identifiers
# ---------------------------------------------------------------------------

_INLINE_SUBS: list[tuple[re.Pattern, str]] = [
    # <answer> wrappers and other HTML-ish tags.
    (re.compile(r"</?[a-zA-Z][^<>\n]{0,200}>"), " "),
    # Images: nothing to say.
    (re.compile(r"!\[[^\]]*\]\([^)]*\)"), " "),
    # Rendered ledger citations [[1]](https://doi.org/...), possibly chained.
    (re.compile(r"[ \t]*\[\[\d{1,3}\]\]\([^)\s]*\)(?:\s*,\s*\[\[\d{1,3}\]\]\([^)\s]*\))*"), ""),
    # Raw ledger ids [S1], [S1, A2], 【S3】, with an optional link.
    (re.compile(r"[ \t]*[\[【]\s*[SA]\d{1,4}(?:\s*[,;]\s*[SA]\d{1,4})*\s*[\]】](?:\(\s*https?://[^\s)]*\s*\))?"), ""),
    # Numeric citations [1], [1,2], [1-3], [1–3], [^1].
    (re.compile(r"[ \t]*\[\^?\d{1,3}(?:\s*[,;\-–]\s*\d{1,3})*\^?\]"), ""),
    (re.compile(r"[ \t]*\[\^[\w-]{1,20}\]"), ""),
    # Markdown links keep their text.
    (re.compile(r"\[([^\]\n]+)\]\([^)\s]*(?:\s+\"[^\"]*\")?\)"), r"\1"),
    (re.compile(r"<(https?://[^>\s]+)>"), " "),
    # Identifiers: DOIs (bare, doi: or doi.org), PMIDs, arXiv ids, URLs.
    # A URL or DOI never ends in sentence punctuation, so "see https://x." keeps its full stop.
    (re.compile(r"\(?\s*(?:DOI|doi)\s*:?\s*10\.\d{4,9}/[^\s\"'<>\[\]]*[^\s\"'<>\[\].,;:!?)]\)?"), " "),
    (re.compile(r"https?://(?:[^\s<>\"()]|\([^\s<>\"()]*\))*(?:\([^\s<>\"()]*\)|[^\s<>\".,;:!?()\]'])"), " "),
    (re.compile(r"\b(?:www\.)[\w.-]+\.[a-z]{2,}\S*"), " "),
    (re.compile(r"\b10\.\d{4,9}/[^\s\"'<>\[\]]*[^\s\"'<>\[\].,;:!?)]"), " "),
    (re.compile(r"\b(?:DOI|doi)\s*:?\s*(?=$|[\s.,;)])"), " "),
    (re.compile(r"\bPMID:?\s*\d{4,9}\b|\bPMC\d{5,9}\b|\barXiv:\s*\d{4}\.\d{4,5}(?:v\d+)?", re.IGNORECASE), " "),
    # Emphasis and inline code.
    (re.compile(r"(\*\*|__)(?=\S)(.+?)(?<=\S)\1"), r"\2"),
    (re.compile(r"(?<![*\w])\*(?=\S)([^*\n]+?)(?<=\S)\*(?![*\w])"), r"\1"),
    (re.compile(r"(?<![_\w])_(?=\S)([^_\n]+?)(?<=\S)_(?![_\w])"), r"\1"),
    (re.compile(r"~~(.+?)~~"), r"\1"),
    (re.compile(r"`+([^`\n]*)`+"), r"\1"),
]

# Emoji and pictographs (plus the joiners and variation selectors around them).
_EMOJI_RE = re.compile(
    "[\U0001F000-\U0001FAFF\U00002600-\U000027BF\U0001F1E6-\U0001F1FF"
    "\u2B00-\u2BFF\u2300-\u23FF\uFE0F\u200D\u20E3]"
)

# ---------------------------------------------------------------------------
# Units and symbols
# ---------------------------------------------------------------------------

# symbol -> (en singular, en plural, de). German unit names do not inflect
# after a number the way it matters for speech ("5 Meter", "5 Gramm").
_UNITS: dict[str, tuple[str, str, str]] = {
    "mT": ("millitesla", "millitesla", "Millitesla"),
    "µT": ("microtesla", "microtesla", "Mikrotesla"),
    "T": ("tesla", "tesla", "Tesla"),
    "GHz": ("gigahertz", "gigahertz", "Gigahertz"),
    "MHz": ("megahertz", "megahertz", "Megahertz"),
    "kHz": ("kilohertz", "kilohertz", "Kilohertz"),
    "Hz": ("hertz", "hertz", "Hertz"),
    "nm": ("nanometer", "nanometers", "Nanometer"),
    "µm": ("micrometer", "micrometers", "Mikrometer"),
    "mm": ("millimeter", "millimeters", "Millimeter"),
    "cm": ("centimeter", "centimeters", "Zentimeter"),
    "km": ("kilometer", "kilometers", "Kilometer"),
    "µL": ("microliter", "microliters", "Mikroliter"),
    "µl": ("microliter", "microliters", "Mikroliter"),
    "mL": ("milliliter", "milliliters", "Milliliter"),
    "ml": ("milliliter", "milliliters", "Milliliter"),
    "µM": ("micromolar", "micromolar", "mikromolar"),
    "mM": ("millimolar", "millimolar", "millimolar"),
    "nM": ("nanomolar", "nanomolar", "nanomolar"),
    "µmol": ("micromole", "micromoles", "Mikromol"),
    "mmol": ("millimole", "millimoles", "Millimol"),
    "µg": ("microgram", "micrograms", "Mikrogramm"),
    "mg": ("milligram", "milligrams", "Milligramm"),
    "kg": ("kilogram", "kilograms", "Kilogramm"),
    "µs": ("microsecond", "microseconds", "Mikrosekunden"),
    "ms": ("millisecond", "milliseconds", "Millisekunden"),
    "ns": ("nanosecond", "nanoseconds", "Nanosekunden"),
    "ps": ("picosecond", "picoseconds", "Pikosekunden"),
    "µW": ("microwatt", "microwatts", "Mikrowatt"),
    "mW": ("milliwatt", "milliwatts", "Milliwatt"),
    "kW": ("kilowatt", "kilowatts", "Kilowatt"),
    "mV": ("millivolt", "millivolts", "Millivolt"),
    "kV": ("kilovolt", "kilovolts", "Kilovolt"),
    "kDa": ("kilodalton", "kilodaltons", "Kilodalton"),
    "Da": ("dalton", "daltons", "Dalton"),
    "K": ("kelvin", "kelvin", "Kelvin"),
    "°C": ("degree Celsius", "degrees Celsius", "Grad Celsius"),
    "°F": ("degree Fahrenheit", "degrees Fahrenheit", "Grad Fahrenheit"),
    "°": ("degree", "degrees", "Grad"),
    "%": ("percent", "percent", "Prozent"),
}
_MICRO = "µμu"
_NUM = r"(\d+(?:[.,]\d+)?)"
# Longest symbol first so "mT" wins over "T" and "°C" over "°".
_UNIT_ALT = "|".join(re.escape(u).replace("µ", f"[{_MICRO}]")
                     for u in sorted(_UNITS, key=len, reverse=True))
# Units that are words on their own must be spaced off ("300 K", not "5K" = 5000).
_UNIT_RE = re.compile(rf"{_NUM}(\s?)({_UNIT_ALT})(?![\w°])")


def _unit_key(sym: str) -> str:
    if sym and sym[0] in _MICRO and sym not in _UNITS:
        sym = "µ" + sym[1:]
    return sym


def _say_units(text: str, lang: str) -> str:
    def repl(m: re.Match) -> str:
        num, space, sym = m.group(1), m.group(2), m.group(3)
        key = _unit_key(sym)
        if key not in _UNITS:
            return m.group(0)
        if key in ("K", "T", "Da") and not space:
            return m.group(0)
        sing, plural, de = _UNITS[key]
        if lang == "de":
            name = de
        else:
            name = sing if num in ("1", "1.0") else plural
        return f"{num} {name}"

    return _UNIT_RE.sub(repl, text)


_WORDY = {
    "en": [
        (r"±|\+/-|\+-(?=\s*\d)", " plus or minus "),
        (r"≈", " approximately "),
        (r"(?<![\w~])~\s*(?=\d)", "about "),
        (r"×", " times "),
        (r"(?<=\d)\s*x\s*(?=\d)", " times "),
        (r"→|->|=>", " to "),
        (r"≤", " less than or equal to "),
        (r"≥", " greater than or equal to "),
        (r"(?<=\s)&(?=\s)", "and"),
        (r"\be\.g\.,?", "for example"),
        (r"\bi\.e\.,?", "that is"),
        (r"\betc\.", "et cetera."),
        (r"\bvs\.?(?=\s)", "versus"),
        (r"\bapprox\.(?=\s)", "approximately"),
        (r"\bca\.(?=\s)", "about"),
    ],
    "de": [
        (r"±|\+/-|\+-(?=\s*\d)", " plus minus "),
        (r"≈", " ungefähr "),
        (r"(?<![\w~])~\s*(?=\d)", "etwa "),
        (r"×", " mal "),
        (r"(?<=\d)\s*x\s*(?=\d)", " mal "),
        (r"→|->|=>", " zu "),
        (r"≤", " kleiner gleich "),
        (r"≥", " größer gleich "),
        (r"(?<=\s)&(?=\s)", "und"),
        (r"\bz\.\s?B\.", "zum Beispiel"),
        (r"\bd\.\s?h\.", "das heißt"),
        (r"\bu\.\s?a\.", "unter anderem"),
        (r"\bbzw\.", "beziehungsweise"),
        (r"\busw\.", "und so weiter."),
        (r"\bca\.(?=\s)", "circa"),
        (r"\bvgl\.", "vergleiche"),
        (r"\bggf\.", "gegebenenfalls"),
        (r"\bvs\.?(?=\s)", "versus"),
        (r"\be\.g\.,?", "zum Beispiel"),
    ],
}
_WORDY_RE = {lang: [(re.compile(p), w) for p, w in rules] for lang, rules in _WORDY.items()}

# 3-5 and 3–5 between plain numbers; not ISO dates, not inside longer
# dash-joined runs like phone numbers or ids.
_RANGE_RE = re.compile(r"(?<![\w.\-–])(\d+(?:[.,]\d+)?)\s?[-–]\s?(\d+(?:[.,]\d+)?)(?![\w\-–]|\.\d)")
_RANGE_WORD = {"en": " to ", "de": " bis "}


# ---------------------------------------------------------------------------
# Line structure
# ---------------------------------------------------------------------------

_HEADING_RE = re.compile(r"^[ \t]*#{1,6}[ \t]+")
_BULLET_RE = re.compile(r"^[ \t]*(?:[-*+•]|\d{1,3}[.)])[ \t]+")
_QUOTE_RE = re.compile(r"^[ \t]*>+[ \t]?")
_HRULE_RE = re.compile(r"^[ \t]*([-*_])(?:[ \t]*\1){2,}[ \t]*$")


def _end_line(line: str) -> str:
    """A heading or list item becomes its own sentence, so the voice pauses."""
    line = line.rstrip()
    if line and line[-1] not in ".!?:;,":
        line += "."
    return line


def _resolve_lang(text: str, lang: str | None) -> str:
    return lang if lang in LANGS else detect_lang(text)


def clean(text: str, lang: str | None = "en") -> str:
    """Plain speakable prose from a reply sentence or paragraph, or "" when
    nothing speakable is left. `lang` is "de" or "en"; anything else
    (e.g. "auto") is detected from the text."""
    if not text or not text.strip():
        return ""
    lang = _resolve_lang(text, lang)
    s = text.replace("\r\n", "\n").replace("\r", "\n")

    m = _REFS_HEAD_RE.search(s)
    if m:
        s = s[: m.start()]
    s = _FENCE_RE.sub(f"\n{_PHRASES['code'][lang]}\n", s)
    s = _DISPLAY_MATH_RE.sub(f" ({_PHRASES['math'][lang]}) ", s)
    s = _replace_tables(s, _PHRASES["table"][lang])
    s = _FOOTNOTE_DEF_RE.sub("", s)
    s = _INLINE_MATH_RE.sub(lambda m: _math_to_words(m.group(1) or m.group(2), lang), s)

    out_lines: list[str] = []
    for line in s.split("\n"):
        if _HRULE_RE.match(line):
            out_lines.append("")
            continue
        line = _QUOTE_RE.sub("", line)
        structural = bool(_HEADING_RE.match(line) or _BULLET_RE.match(line))
        line = _BULLET_RE.sub("", _HEADING_RE.sub("", line))
        for rx, rep in _INLINE_SUBS:
            line = rx.sub(rep, line)
        line = re.sub(r"[ \t]+", " ", _EMOJI_RE.sub("", line)).strip()
        out_lines.append(_end_line(line) if structural and line else line)
    s = "\n".join(out_lines)

    s = _say_units(s, lang)
    for rx, rep in _WORDY_RE[lang]:
        s = rx.sub(rep, s)
    s = _RANGE_RE.sub(lambda m: f"{m.group(1)}{_RANGE_WORD[lang]}{m.group(2)}", s)
    if lang == "de":
        # Decimal comma: espeak's German voice reads "3.5" as a date or ordinal.
        s = re.sub(r"(?<![\d.,])(\d+)\.(\d+)(?![\d.,]*\d)", r"\1,\2", s)
    # Leftover markdown punctuation that would be read out or confuse espeak.
    s = re.sub(r"[*_#|`<>\\{}\[\]]", " ", s)
    s = re.sub(r"\(\s*[,;]?\s*\)", " ", s)

    # Lines inside a paragraph join with spaces; paragraphs stay apart.
    paragraphs = (re.sub(r"\s+", " ", p).strip() for p in re.split(r"\n\s*\n", s))
    s = "\n\n".join(p for p in paragraphs if p)
    s = re.sub(r"\s+([.,;:!?)])", r"\1", s)
    s = re.sub(r"([(])\s+", r"\1", s)
    s = re.sub(r"([.,;:!?])\1+", r"\1", s)
    s = re.sub(r"[ \t]{2,}", " ", s).strip()
    if not re.search(r"[^\W_]", s):
        return ""
    return s
