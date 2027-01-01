"""Skills: domain procedure the harness selects in code (SMALL-CONTEXT-HARNESS
3.6, AGENT-SPECIALISATION-REVIEW section 4 point 2).

A skill is a folder under the skills store (``config/skills/<name>/``) with a
``SKILL.md``: front matter (name, a one-line description, triggers) and a body
of at most about 800 tokens. Other ``.md``/``.txt`` files in the folder are
detail the body names; ``guide(name, file=...)`` loads them.

The selector is pure code, no model call. From the turn's attachments, what
the user typed and the tools called so far in the turn it picks the matching
skills, at most MAX_MATCHES. A clear winner puts its body into the turn (once
per conversation); otherwise a one-line index names ``guide(name)``.

Off unless MUNIN_SKILLS is on (on/1/true). With it off nothing here runs and
the ``guide`` tool is not in the catalog.
"""
from __future__ import annotations

import logging
import os
import re
from collections import OrderedDict
from dataclasses import dataclass, field
from typing import Any, Iterable, Optional

import yaml

import packs

logger = logging.getLogger(__name__)

SKILL_FILE = "SKILL.md"
MAX_MATCHES = 3
# The index line stays near 150 tokens: three entries of a cut description.
DESC_CHARS = 90
DETAIL_EXTS = (".md", ".txt")
_NAME = re.compile(r"^[a-z0-9][a-z0-9_-]{0,40}$")
_FRONT = re.compile(r"\A---\s*\n(.*?)\n---\s*(?:\n|\Z)", re.S)

# Signal weights for ranking: an attached file is the strongest evidence, a
# tool the turn already called next, a word in the message the weakest.
_W_ATTACH, _W_TOOL, _W_KEYWORD = 3, 2, 1
# A body goes in only on corroborated evidence: two kinds of signal (a .csv
# alone or a word alone is not enough) and a lead of _LEAD over the next match.
_LEAD = 2


def enabled() -> bool:
    return (os.environ.get("MUNIN_SKILLS") or "off").strip().lower() in ("on", "1", "true")


def store_path() -> str:
    """MUNIN_SKILLS_PATH, else <MUNIN_CONFIG_DIR or /app/config>/skills (the
    read-only config mount, as model_facts resolves roles/)."""
    return os.environ.get("MUNIN_SKILLS_PATH") or os.path.join(
        os.environ.get("MUNIN_CONFIG_DIR", "/app/config"), "skills")


@dataclass(frozen=True)
class Skill:
    name: str
    description: str
    body: str
    folder: str = ""
    extensions: tuple = ()
    mimes: tuple = ()
    keywords: tuple = ()          # compiled, case-insensitive
    tools: tuple = ()
    files: tuple = ()             # detail files in the folder
    pack: str = ""                # only with this pack on (packs.py)


@dataclass
class Match:
    name: str
    score: int
    reasons: list = field(default_factory=list)


def _list(value: Any) -> list[str]:
    if value is None:
        return []
    if isinstance(value, str):
        return [value]
    if isinstance(value, (list, tuple)):
        return [str(v) for v in value if v is not None and str(v).strip()]
    raise ValueError(f"expected a list, got {type(value).__name__}")


def parse_skill(text: str, folder: str = "") -> Skill:
    """A Skill from SKILL.md text. Raises ValueError on a malformed file."""
    m = _FRONT.match(text or "")
    if not m:
        raise ValueError("no front matter (--- ... ---) at the top")
    meta = yaml.safe_load(m.group(1)) or {}
    if not isinstance(meta, dict):
        raise ValueError("front matter is not a mapping")
    name = str(meta.get("name") or "").strip()
    if not _NAME.match(name):
        raise ValueError(f"bad or missing name: {name!r}")
    desc = " ".join(str(meta.get("description") or "").split())
    if not desc:
        raise ValueError("missing description")
    trig = meta.get("triggers") or {}
    if not isinstance(trig, dict):
        raise ValueError("triggers is not a mapping")
    exts = tuple(e.lower() if e.startswith(".") else "." + e.lower()
                 for e in _list(trig.get("extensions")))
    try:
        keywords = tuple(re.compile(k, re.I) for k in _list(trig.get("keywords")))
    except re.error as e:
        raise ValueError(f"bad keyword regex: {e}") from e
    body = text[m.end():].strip()
    if not body:
        raise ValueError("empty body")
    files: tuple = ()
    if folder and os.path.isdir(folder):
        files = tuple(sorted(
            f for f in os.listdir(folder)
            if f != SKILL_FILE and f.lower().endswith(DETAIL_EXTS)
            and os.path.isfile(os.path.join(folder, f))))
    return Skill(
        name=name, description=desc, body=body, folder=folder,
        extensions=exts,
        mimes=tuple(x.lower() for x in _list(trig.get("mime"))),
        keywords=keywords,
        tools=tuple(_list(trig.get("tools"))),
        files=files,
        pack=str(meta.get("pack") or ""),
    )


_cache: dict[str, dict[str, Skill]] = {}


def load_skills(path: Optional[str] = None) -> dict[str, Skill]:
    """{name: Skill} from the store, cached per path. A broken skill is logged
    and left out; a missing store is empty."""
    path = path or store_path()
    if path in _cache:
        return _cache[path]
    out: dict[str, Skill] = {}
    try:
        entries = sorted(os.listdir(path))
    except OSError:
        logger.info("skills store not found at %s", path)
        entries = []
    for entry in entries:
        folder = os.path.join(path, entry)
        fn = os.path.join(folder, SKILL_FILE)
        if not os.path.isfile(fn):
            continue
        try:
            with open(fn, encoding="utf-8") as f:
                skill = parse_skill(f.read(), folder)
            if skill.pack and not packs.on(skill.pack):
                continue
        except Exception as e:  # one bad file must not take the others down
            logger.warning("skill %s skipped: %s", entry, e)
            continue
        if skill.name in out:
            logger.warning("skill %s duplicated in %s, skipped", skill.name, entry)
            continue
        out[skill.name] = skill
    _cache[path] = out
    return out


def _reset_cache() -> None:
    _cache.clear()


def _ext(filename: str) -> str:
    base = (filename or "").rsplit("/", 1)[-1].lower()
    return base[base.rfind("."):] if "." in base else ""


def select(skills: dict[str, Skill], attachments: Iterable[dict], user_text: str,
           tool_names: Iterable[str], cap: int = MAX_MATCHES) -> list[Match]:
    """The skills this turn's signals match, best first, at most `cap`."""
    atts = [a for a in attachments or [] if isinstance(a, dict)]
    exts = {_ext(a.get("filename") or "") for a in atts} - {""}
    mimes = {str(a.get("content_type") or "").split(";")[0].strip().lower() for a in atts} - {""}
    tools = set(tool_names or [])
    text = user_text if isinstance(user_text, str) else ""
    found: list[Match] = []
    for s in skills.values():
        m = Match(s.name, 0)
        if exts & set(s.extensions) or mimes & set(s.mimes):
            m.score += _W_ATTACH
            m.reasons.append("attachment")
        if tools & set(s.tools):
            m.score += _W_TOOL
            m.reasons.append("tool")
        if text and any(k.search(text) for k in s.keywords):
            m.score += _W_KEYWORD
            m.reasons.append("keyword")
        if m.score:
            found.append(m)
    found.sort(key=lambda m: (-m.score, m.name))
    return found[:cap]


def clear_winner(matches: list[Match]) -> Optional[Match]:
    """The top match if it is unambiguous enough for its body, else None."""
    if not matches:
        return None
    top = matches[0]
    runner_up = matches[1].score if len(matches) > 1 else 0
    if len(set(top.reasons)) >= 2 and top.score - runner_up >= _LEAD:
        return top
    return None


@dataclass
class TurnSkills:
    """One turn's skills bookkeeping: names shown (nothing repeats within the
    turn) and bodies injected, which count for the conversation only once the
    turn completes (commit), so a failed or stopped turn does not use them up."""
    shown: set = field(default_factory=set)
    bodies: set = field(default_factory=set)


class SkillState:
    """Which skill bodies each conversation has had in full; bounded."""

    def __init__(self, max_conversations: int = 2000) -> None:
        self._seen: "OrderedDict[str, set[str]]" = OrderedDict()
        self._max = max_conversations

    def _entry(self, conv_id: str) -> set[str]:
        entry = self._seen.pop(conv_id, None) or set()
        self._seen[conv_id] = entry
        while len(self._seen) > self._max:
            self._seen.popitem(last=False)
        return entry

    def has(self, conv_id: Optional[str], name: str) -> bool:
        return bool(conv_id) and name in self._entry(conv_id)

    def mark(self, conv_id: Optional[str], name: str) -> None:
        if conv_id:
            self._entry(conv_id).add(name)

    def forget(self, conv_id: Optional[str]) -> None:
        if conv_id:
            self._seen.pop(conv_id, None)


STATE = SkillState()


def _cut(text: str, n: int = DESC_CHARS) -> str:
    return text if len(text) <= n else text[: n - 3].rstrip() + "..."


def index_line(skills: list[Skill]) -> str:
    entries = "; ".join(f"{s.name}: {_cut(s.description)}" for s in skills)
    return (f"[Skills that may apply: {entries}. Load one with guide(name=...) "
            "before you start; it holds the procedure.]")


def body_block(skill: Skill) -> str:
    more = ""
    if skill.files:
        more = "\nMore detail: " + ", ".join(
            f'guide(name="{skill.name}", file="{f}")' for f in skill.files) + "."
    return f"[Skill: {skill.name}, selected for this message]\n{skill.body}{more}"


def turn_note(conv_id: Optional[str], attachments: Iterable[dict], user_text: str,
              tool_calls: Iterable[dict], turn: TurnSkills,
              state: SkillState = STATE, skills: Optional[dict] = None) -> Optional[str]:
    """The skills text to add to the turn now, or None.

    Nothing repeats within a turn (`turn.shown`). A body goes in when the top
    match is a clear winner (clear_winner) the conversation has not had, with
    an index line for any other new matches; else the new matches are listed
    in one index line."""
    skills = load_skills() if skills is None else skills
    if not skills:
        return None
    shown = turn.shown
    calls = [tc for tc in tool_calls or [] if isinstance(tc, dict)]
    for tc in calls:   # a skill the model loaded itself is not offered again
        if tc.get("name") == "guide" and isinstance(tc.get("arguments"), dict):
            shown.add(str(tc["arguments"].get("name") or ""))
    matches = select(skills, attachments, user_text, [tc.get("name") for tc in calls])
    new = [m for m in matches if m.name not in shown]
    if not new:
        return None
    shown.update(m.name for m in new)
    top = clear_winner(matches)
    if top is not None and top in new and not state.has(conv_id, top.name):
        turn.bodies.add(top.name)
        logger.info("skill body injected: %s (%s)", top.name, ",".join(top.reasons))
        rest = [skills[m.name] for m in new if m is not top]
        note = body_block(skills[top.name])
        return f"{note}\n{index_line(rest)}" if rest else note
    logger.info("skill index: %s", ",".join(m.name for m in new))
    return index_line([skills[m.name] for m in new])


def commit(turn: TurnSkills, conv_id: Optional[str], state: SkillState = STATE) -> None:
    """Count the turn's injected bodies for the conversation (turn completed)."""
    for name in turn.bodies:
        state.mark(conv_id, name)


def forget(conv_id: Optional[str], state: SkillState = STATE) -> None:
    """Retry and Edit drop turns, so the bodies they had may be needed again."""
    state.forget(conv_id)


def _append_text(content: Any, note: str) -> Any:
    if isinstance(content, list):
        return [*content, {"type": "text", "text": note}]
    return f"{content}\n\n{note}" if content else note


def apply_turn_start(new_msg: dict, conv_id: Optional[str], attachments: Iterable[dict],
                     user_text: str, turn: TurnSkills, unlocked: Optional[set]) -> dict:
    """The user message with the skills note for this turn, or the same dict
    unchanged (always so with the flag off). A note unlocks `guide`."""
    if not enabled():
        return new_msg
    try:
        note = turn_note(conv_id, attachments, user_text, [], turn)
    except Exception as e:  # never fail a turn over a hint
        logger.warning("skills selection failed: %s", e)
        return new_msg
    if not note:
        return new_msg
    if unlocked is not None:
        unlocked.add("guide")
    return {**new_msg, "content": _append_text(new_msg.get("content"), note)}


def apply_after_tools(messages: list, conv_id: Optional[str], attachments: Iterable[dict],
                      user_text: str, tool_calls: Iterable[dict], turn: TurnSkills,
                      unlocked: Optional[set]) -> Optional[str]:
    """Append the skills note a step's tool calls bring to the last tool
    result, where the other harness hints go. Returns the note or None."""
    if not enabled():
        return None
    try:
        note = turn_note(conv_id, attachments, user_text, tool_calls, turn)
    except Exception as e:  # never fail a turn over a hint
        logger.warning("skills selection failed: %s", e)
        return None
    if not note:
        return None
    for m in reversed(messages):
        if m.get("role") == "tool" and isinstance(m.get("content"), str):
            m["content"] = f"{m['content']}\n\n{note}"
            break
    else:
        return None
    if unlocked is not None:
        unlocked.add("guide")
    return note


def guide(name: Optional[str] = None, file: Optional[str] = None,
          conv_id: Optional[str] = None, skills: Optional[dict] = None) -> dict:
    """The body of skill `name`, or one of its detail files. An unknown name
    returns the valid names."""
    skills = load_skills() if skills is None else skills
    key = (name or "").strip()
    skill = skills.get(key)
    if skill is None:
        return {"error": f"unknown skill: {key!r}" if key else "name is required",
                "available": sorted(skills)}
    if file:
        fname = str(file).strip()
        if fname not in skill.files:
            return {"error": f"unknown file {fname!r} for skill {key!r}",
                    "files": list(skill.files)}
        try:
            with open(os.path.join(skill.folder, fname), encoding="utf-8") as f:
                content = f.read()
        except OSError as e:
            return {"error": f"cannot read {fname!r}: {e}"}
        return {"name": key, "file": fname, "content": content}
    STATE.mark(conv_id, key)
    out = {"name": key, "description": skill.description, "body": skill.body}
    if skill.files:
        out["files"] = list(skill.files)
    return out
