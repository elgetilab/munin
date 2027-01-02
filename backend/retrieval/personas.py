"""
Persona loading + serving.

Personas are defined as JSON files in PERSONAS_DIR (one per persona id). The
frontend expects a simplified public shape (id, name, description, icon_url,
tags, capabilities, prompt_suggestions). Internally we also keep the raw
vLLM sampling params and system prompt.

The general rules are the same for every persona and live once, in
core_prompt.txt beside this file. A persona file carries only its own part
(`params.domain`), which is joined into the core when the file is loaded. A file
with a complete `params.system` is used as it is.
"""

from __future__ import annotations

import json
import logging
import os
from typing import Any, Optional, Union

from pydantic import BaseModel, ConfigDict, Field, ValidationError, model_validator

import pack_texts
import site_config

logger = logging.getLogger(__name__)

PERSONAS_DIR = os.getenv("PERSONAS_DIR", "/app/personas")
# The base routing profile: supplies the (now shared Munin) frame and the
# router's fallback target. chat/code/research are INTERNAL routing profiles.
DEFAULT_PERSONA_ID = os.getenv("DEFAULT_PERSONA", "chat")
# The single USER-FACING identity. Selecting it (or omitting a persona) means
# "let the router decide" (auto-route, no pin). It is NOT a loaded persona id;
# the chat path maps it to no-pin. Power users still steer with /chat//code//research.
AUTO_PERSONA_ID = os.getenv("AUTO_PERSONA", "munin")

_personas: dict[str, dict] = {}


# ---------------------------------------------------------------------------
# Schema (P2 #20). The loaded `_personas` dict still stores raw dicts so
# accessors like `params.get("temperature")` keep working; the Pydantic
# model below is a validation gate only — `model_validate()` rejects
# typos and out-of-bounds values at load time, before any consumer sees
# the entry.
#
# `extra="forbid"` at every level is the whole point: it makes
# `params.temprature: 1.0` or `meta.profile_imag_url: ...` an error
# instead of a silent default.
# ---------------------------------------------------------------------------


class _PromptSuggestion(BaseModel):
    model_config = ConfigDict(extra="forbid")
    title: str
    subtitle: str
    content: str


class _TagDict(BaseModel):
    model_config = ConfigDict(extra="forbid")
    name: str


class _Params(BaseModel):
    """Sampling + tool-use parameters. Every field is optional — defaults
    are applied by the consumer (vLLM, personas.max_turns, ...) so a
    persona that doesn't set `top_k` still works."""
    model_config = ConfigDict(extra="forbid")

    # The prompt: either complete (`system`), or only this persona's own part
    # (`domain`), which load_personas() joins into the core prompt.
    system: Optional[str] = None
    domain: Optional[str] = Field(default=None, min_length=1)
    # Which of the backbone's sampling sets this persona uses (database.
    # SAMPLING_PROFILE: "default" or "code"). The five numeric keys below are
    # now an ESCAPE HATCH that overrides the model profile key-by-key; since
    # 2026-09-15 no shipped persona sets them, because they are model
    # recommendations, not persona traits, and the persona directory is
    # shared by every backbone instance.
    sampling_class: Optional[str] = Field(default=None, pattern="^(default|code)$")
    temperature: Optional[float] = Field(default=None, ge=0.0, le=2.0)
    top_p: Optional[float] = Field(default=None, ge=0.0, le=1.0)
    top_k: Optional[int] = Field(default=None, ge=0)
    min_p: Optional[float] = Field(default=None, ge=0.0, le=1.0)
    presence_penalty: Optional[float] = Field(default=None, ge=-2.0, le=2.0)
    max_tokens: Optional[int] = Field(default=None, gt=0)
    # Bounds match personas.max_turns clamp range below; reject out-of-bounds
    # rather than silently clamping so the operator sees the typo at boot.
    max_turns: Optional[int] = Field(default=None, ge=1, le=30)
    # A4b SOFT bias (replaces the retired hard `tool_allowlist`): the profile's
    # high-value deferred tools to SURFACE in the resident schema beyond CORE,
    # so the model calls them without a tool_search hop. Additive only — every
    # tool stays reachable via tool_search; nothing is rejected.
    resident_tools: Optional[list[str]] = None
    # P2 #24 Phase 2: list of MCP tool names that REQUIRE an approved
    # plan before they run. The preToolUse hook in
    # ``hooks/plan_approval.py`` checks this list per dispatch; when a
    # listed tool is called without an approval, the call short-circuits
    # and the UI shows Approve / Approve-all / Edit / Reject buttons.
    # Entries are cross-checked against MCP_TOOLS at startup via
    # ``load_personas`` so a typo (`delegate_to_persoona`) is caught
    # at boot rather than at first user gating attempt.
    plan_approval: Optional[list[str]] = None

    @model_validator(mode="after")
    def _one_prompt(self) -> "_Params":
        if self.domain is not None:
            if self.system is not None:
                raise ValueError("set either system (complete prompt) or domain, not both")
            for marker in (_FRAGMENT_START_AFTER, _FRAGMENT_END_BEFORE):
                if marker in self.domain:
                    raise ValueError(f"domain contains {marker!r}, which belongs to the core prompt")
        return self


class _Meta(BaseModel):
    model_config = ConfigDict(extra="forbid")
    description: Optional[str] = None
    profile_image_url: Optional[str] = None
    tags: Optional[list[Union[str, _TagDict]]] = None
    capabilities: Optional[dict[str, bool]] = None
    toolIds: Optional[list[str]] = None


class _Persona(BaseModel):
    model_config = ConfigDict(extra="forbid")
    id: str = Field(..., min_length=1)
    version: Optional[str] = None
    name: Optional[str] = None
    description: Optional[str] = None
    params: Optional[_Params] = None
    meta: Optional[_Meta] = None
    prompt_suggestions: Optional[list[_PromptSuggestion]] = None


def _tag_list(raw: Any) -> list[str]:
    """Normalize a persona's tag field into a plain list of strings."""
    if not raw:
        return []
    if isinstance(raw, list):
        out: list[str] = []
        for t in raw:
            if isinstance(t, str):
                out.append(t)
            elif isinstance(t, dict) and "name" in t:
                out.append(str(t["name"]))
        return out
    return []


def _icon_url_for(persona_id: str, meta: dict) -> str:
    """
    Pick an icon URL for a persona. Prefer an explicit path from the JSON,
    otherwise serve it through our own /api/personas/{id}/icon route.
    """
    explicit = meta.get("profile_image_url")
    if explicit:
        return str(explicit)
    return f"/api/personas/{persona_id}/icon"


def _public_view(raw: dict) -> dict:
    """Shape a raw persona JSON for the frontend."""
    persona_id = raw["id"]
    meta = raw.get("meta") or {}
    return {
        "id": persona_id,
        "name": raw.get("name") or persona_id,
        "description": raw.get("description") or meta.get("description") or "",
        "icon_url": _icon_url_for(persona_id, meta),
        "tags": _tag_list(meta.get("tags")),
        "capabilities": meta.get("capabilities") or {},
        "prompt_suggestions": raw.get("prompt_suggestions") or [],
    }


# Instance-specific text in the persona files is a placeholder, filled here
# from the environment (site_config), so one persona directory serves any
# deployment. With the reference env the rendered prompt is byte-identical to
# the one every published number was measured with
# (tests/test_persona_render.py pins that).
def persona_placeholders(cfg: Optional[dict] = None) -> dict[str, str]:
    cfg = cfg or site_config.resolve()
    public = cfg["public_url"] or "https://search.<your-domain>"
    return {
        "{{MUNIN_PRODUCT_NAME}}": cfg["product_name"],
        "{{MUNIN_CLUSTER_NAME}}": cfg["cluster_name"],
        "{{MUNIN_PUBLIC_URL}}": public,
        "{{MUNIN_PUBLIC_HOST}}": site_config.public_host({"public_url": public}),
    }


def render_persona_text(text: str, placeholders: Optional[dict] = None) -> str:
    """Fill the placeholders in raw persona JSON text. Values are JSON-escaped,
    because they land inside JSON string literals."""
    for key, value in (placeholders or persona_placeholders()).items():
        text = text.replace(key, json.dumps(value)[1:-1])
    return text


class CorePromptError(RuntimeError):
    """core_prompt.txt is missing or damaged. Stops the start: without it the
    model would run with half a prompt."""


# Beside the code, not in PERSONAS_DIR, so a deployment with its own persona
# directory gets the core rules, and fixes to them, with the image.
CORE_PROMPT_PATH = os.path.join(os.path.dirname(__file__), "core_prompt.txt")
_DOMAIN_SLOT = "{{DOMAIN}}"
# What a whole core prompt contains, each once and in this order. The last line
# is in the list so that a file cut off anywhere is noticed.
_CORE_LANDMARKS = (
    "=== CORE RULES ===",
    "=== END CORE RULES ===",
    "=== OUTPUT STYLE ===",
    "=== END OUTPUT STYLE ===",
    _DOMAIN_SLOT,
    "=== TASK PLANNING ===",
    "=== END TASK PLANNING ===",
    "=== DISCOVERING TOOLS ===",
    "=== DEEP RESEARCH (BACKGROUND REPORTS) ===",
    "=== END DEEP RESEARCH ===",
)


def load_core_prompt(placeholders: Optional[dict] = None) -> str:
    """Read, check and render the core prompt. Raises CorePromptError."""
    try:
        with open(CORE_PROMPT_PATH, "r", encoding="utf-8") as f:
            text = f.read()
    except (OSError, UnicodeDecodeError) as e:
        raise CorePromptError(f"Cannot read the core prompt {CORE_PROMPT_PATH}: {e}") from e
    pos = -1
    for landmark in _CORE_LANDMARKS:
        found = text.find(landmark)
        if text.count(landmark) != 1 or found < pos:
            raise CorePromptError(
                f"The core prompt {CORE_PROMPT_PATH} is damaged: {landmark!r} is "
                "missing, repeated or out of order. Restore the file from the release."
            )
        pos = found
    for key, value in (placeholders or persona_placeholders()).items():
        text = text.replace(key, value)
    return text


def join_core_prompt(data: dict, core: str) -> dict:
    """Turn `params.domain` into the complete `params.system`, in place, so the
    rest of the code only ever sees complete prompts."""
    params = data.get("params") or {}
    if params.get("domain") is not None:
        params["system"] = core.replace(_DOMAIN_SLOT, params.pop("domain"))
    return data


def _fit_to_packs(data: dict) -> None:
    """Leave out what belongs to a pack this installation does not have."""
    data.update(pack_texts.fit_all(data))


def load_personas() -> dict[str, dict]:
    """(Re)load all persona JSON files from disk. Returns the internal map.
    Raises CorePromptError when the core prompt is missing or damaged."""
    global _personas
    _personas = {}
    core = load_core_prompt()

    if not os.path.isdir(PERSONAS_DIR):
        logger.warning("Personas dir not found: %s", PERSONAS_DIR)
        return _personas

    for entry in sorted(os.listdir(PERSONAS_DIR)):
        if not entry.endswith(".json"):
            continue
        path = os.path.join(PERSONAS_DIR, entry)
        try:
            with open(path, "r", encoding="utf-8") as f:
                rendered = render_persona_text(f.read())
            if "{{MUNIN_" in rendered:
                # A placeholder this code does not know: the persona files are
                # newer than the service. Load it anyway, but say so, since
                # the model would otherwise see the raw placeholder.
                logger.error("Persona %s has an unrendered {{MUNIN_...}} "
                             "placeholder; deploy retrieval with the personas",
                             entry)
            data = json.loads(rendered)
        except Exception as e:
            logger.warning("Failed to load persona %s: %s", entry, e)
            continue
        # Fill in id from filename if the JSON omitted it, then validate.
        if isinstance(data, dict) and not data.get("id"):
            data["id"] = entry.removesuffix(".json")
        try:
            _Persona.model_validate(data)
        except ValidationError as e:
            logger.error("Persona %s failed validation, skipping: %s", entry, e)
            continue
        join_core_prompt(data, core)
        _fit_to_packs(data)
        # P2 #24 Phase 2: cross-check plan_approval entries against
        # the live MCP tool registry so a typo
        # ('delegate_to_persoona') surfaces at boot rather than at
        # first gating attempt. We do this AFTER schema validation
        # so the field shape is already known-good. Lazy import to
        # avoid a startup-time circular dep (mcp.schemas <- many
        # things during init).
        approval_list = ((data.get("params") or {})
                         .get("plan_approval") or [])
        if approval_list:
            try:
                from mcp.schemas import DISABLED_TOOLS, MCP_TOOLS
                unknown = [t for t in approval_list
                           if t not in MCP_TOOLS and t not in DISABLED_TOOLS]
                if unknown:
                    logger.error(
                        "Persona %s: plan_approval references unknown "
                        "tool(s) %r; skipping",
                        entry, unknown,
                    )
                    continue
            except Exception as e:
                logger.warning(
                    "Persona %s: could not cross-check plan_approval "
                    "(MCP registry unavailable): %s",
                    entry, e,
                )
        persona_id = data["id"]
        # A3: the per-turn router composes base[pin] + fragment[routed] using
        # the OUTPUT-STYLE/TASK-PLANNING markers. Warn (don't reject) if a
        # persona lacks them: it still loads, but the router falls back to
        # using it whole rather than as a layerable base/fragment.
        sys_prompt = ((data.get("params") or {}).get("system") or "")
        if sys_prompt and (
            _FRAGMENT_START_AFTER not in sys_prompt
            or _FRAGMENT_END_BEFORE not in sys_prompt
        ):
            logger.warning(
                "Persona %s lacks the A3 prompt-split markers "
                "(%r / %r); router layering will fall back to whole-prompt.",
                persona_id, _FRAGMENT_START_AFTER, _FRAGMENT_END_BEFORE,
            )
        _personas[persona_id] = data
        logger.info("Loaded persona: %s", persona_id)

    return _personas


def get_persona(persona_id: str) -> Optional[dict]:
    return _personas.get(persona_id)


def persona_ids() -> frozenset[str]:
    return frozenset(_personas)


def persona_display_name(persona_id: Optional[str]) -> str:
    """Short, human display name for a persona id (e.g. 'Turing').

    Mirrors the icon-path convention: the configured name is like
    'Turing - Code', so we take the part before the first dash. Falls
    back to the id when the persona is unknown.
    """
    if not persona_id:
        return "another persona"
    persona = get_persona(persona_id)
    raw_name = (persona.get("name") if persona else "") or ""
    short = raw_name.split("-")[0].strip()
    return short or persona_id


def persona_handoff_note(
    active_persona_id: Optional[str],
    prior_persona_ids,
    reason: Optional[str] = None,
) -> Optional[str]:
    """Build a system note telling the active persona that earlier turns
    in this same conversation were authored by a different persona.

    Returns ``None`` when there is no cross-persona history (so legacy
    chats with NULL persona, or single-persona chats, get no marker), and
    when the other profiles carry the active one's name: Munin's three are
    all "Munin", and "written by Munin, you are now Munin" says nothing.

    ``reason`` is set on the live delegation hop (phrased as a deliberate
    just-now handoff); left ``None`` for replayed history on later turns.
    """
    active_name = persona_display_name(active_persona_id)
    prior: list[str] = []
    for pid in prior_persona_ids or []:
        name = persona_display_name(pid) if pid and pid != active_persona_id else active_name
        if name != active_name and name not in prior:
            prior.append(name)
    if not prior:
        return None
    prior_names = ", ".join(prior)
    if reason:
        lead = (
            f"[persona handoff] You ({active_name}) have just taken over this "
            f"conversation from {prior_names} at the user's request "
            f"(reason: {reason})."
        )
    else:
        lead = (
            f"[persona handoff] Earlier turns in this conversation were authored "
            f"by {prior_names}; you are now {active_name}."
        )
    return (
        lead + " Those earlier turns appear above as ordinary history and are "
        "part of this same ongoing conversation, which you can read in full. "
        "Do not claim you authored them, and do not tell the user there was no "
        "switch or that you have no memory of this conversation. If the user "
        "asks, acknowledge the handoff plainly."
    )


def public_personas() -> dict:
    """Return the /api/personas payload: the SINGLE user-facing **Munin**
    identity.

    Post-consolidation (docs/paper-track/done/PERSONA-CONSOLIDATION-PLAN.md) chat/code/research
    are INTERNAL routing profiles the router selects per turn, not user-pickable
    models. The frontend shows one "Munin" and never sends a model choice; the
    chat path auto-routes. Slash commands (/chat //code //research) remain the
    power-user per-turn override. Prompt suggestions are merged across the three
    profiles so the starter prompts stay varied."""
    suggestions: list = []
    seen: set = set()
    for pid in ("chat", "research", "code"):
        p = _personas.get(pid) or {}
        for s in (p.get("prompt_suggestions") or []):
            key = (s.get("title") or s.get("content") or "").strip().lower()
            if key and key not in seen:
                seen.add(key)
                suggestions.append(s)
    munin = {
        "id": AUTO_PERSONA_ID,
        "name": site_config.PRODUCT_NAME,
        "description": (
            f"{site_config.PRODUCT_NAME} routes each question automatically. Use /research, /code, "
            "or /chat to steer a single turn explicitly."
        ),
        "icon_url": None,   # the frontend supplies the Munin brand logo
        "tags": [],
        "capabilities": {},
        "prompt_suggestions": suggestions[:8],
    }
    return {"personas": [munin], "default_persona": AUTO_PERSONA_ID}


def get_icon_path(persona_id: str) -> Optional[str]:
    """
    Resolve the on-disk path for a persona's icon SVG. The convention on the
    cluster is `personas/logos/<name>-<id>-inverted.svg`; we fall back to
    alternative filenames if that doesn't exist.
    """
    persona = get_persona(persona_id)
    if persona is None:
        return None

    logos_dir = os.path.join(PERSONAS_DIR, "logos")
    if not os.path.isdir(logos_dir):
        return None

    # Preferred: "<name>-<id>-inverted.svg"
    raw_name = (persona.get("name") or "").split("-")[0].strip().lower()
    candidates: list[str] = []
    if raw_name:
        candidates.append(f"{raw_name}-{persona_id}-inverted.svg")
        candidates.append(f"{raw_name}-{persona_id}.svg")
    candidates.append(f"logo-{persona_id}.svg")

    for name in candidates:
        path = os.path.join(logos_dir, name)
        if os.path.exists(path):
            return path
    return None


def build_system_prompt(persona: dict) -> str:
    """Return the system prompt text from a raw persona dict."""
    params = persona.get("params") or {}
    return params.get("system") or persona.get("description") or ""


# --- A3 layered prompt: base[pin] + fragment[routed] ------------------------
#
# The per-turn router (A3) composes a system prompt from the PINNED persona's
# voice/rules and the ROUTED profile's task guidance, so a (e.g.) research-
# pinned "plot those values" turn gets research voice + code task guidance
# (decision Q2 = option d). Every persona prompt factors at two markers into:
#   prefix   = CORE RULES + OUTPUT STYLE (voice/rules)  -> from the PIN
#   fragment = the task-guidance middle section         -> from the ROUTED profile
#   suffix   = TASK PLANNING + DISCOVERING TOOLS         -> from the PIN
# Composition = prefix(pin) + fragment(routed) + suffix(pin). When pin==routed
# this reconstructs the original prompt exactly (behavior-preserving on
# ordinary turns; see docs/paper-track/done/A3-PLAN.md §2a).
_FRAGMENT_START_AFTER = "=== END OUTPUT STYLE ==="
_FRAGMENT_END_BEFORE = "=== TASK PLANNING ==="


def split_system_prompt(persona: dict) -> tuple[str, str, str]:
    """Split a persona's system prompt into (prefix, fragment, suffix).

    `fragment` is the task-guidance middle (the part the router swaps per
    turn); `prefix`/`suffix` are the pin's voice/rules around it. The split is
    LOSSLESS: prefix + fragment + suffix == the original system prompt.

    If a persona lacks the boundary markers (malformed or non-standard), the
    whole prompt is returned as `fragment` with empty prefix/suffix, and
    `compose_system_prompt` falls back to the routed persona as-is.
    """
    s = build_system_prompt(persona)
    i = s.find(_FRAGMENT_START_AFTER)
    j = s.find(_FRAGMENT_END_BEFORE)
    if i < 0 or j < 0 or j < i:
        return "", s, ""
    frag_start = i + len(_FRAGMENT_START_AFTER)
    return s[:frag_start], s[frag_start:j], s[j:]


def compose_system_prompt(pin_persona: dict, routed_persona: dict) -> str:
    """Compose the layered system prompt: pin's frame + routed task fragment.

    `prefix(pin) + fragment(routed) + suffix(pin)`. When `pin is routed` (no
    re-route this turn) this equals the pin's original prompt. Degrades
    gracefully: if the PIN can't be split (no markers), returns the routed
    persona's full prompt unchanged."""
    prefix, _pin_fragment, suffix = split_system_prompt(pin_persona)
    _routed_prefix, routed_fragment, _routed_suffix = split_system_prompt(routed_persona)
    if not prefix and not suffix:
        # Pin wasn't splittable -> no clean frame to layer onto; use the
        # routed persona's full prompt rather than emit a fragment alone.
        return build_system_prompt(routed_persona)
    return prefix + routed_fragment + suffix


def sampling_params(persona: dict, profile: Optional[dict] = None) -> dict:
    """vLLM sampling parameters for a persona: the served backbone's profile
    for the persona's `sampling_class`, then any numeric key the persona sets
    itself (escape hatch), then `max_tokens`.

    `profile` exists so a test can pin the merge without touching the process
    environment; callers pass nothing and get database.SAMPLING_PROFILE.
    """
    import database as _db  # local: personas is imported by database's consumers
    params = persona.get("params") or {}
    out: dict[str, Any] = _db.model_sampling(params.get("sampling_class") or "default",
                                             profile)
    for key in (
        "temperature",
        "top_p",
        "top_k",
        "min_p",
        "presence_penalty",
        "max_tokens",
    ):
        if key in params:
            out[key] = params[key]
    return out


def resident_tools(persona: Optional[dict]) -> list[str]:
    """A4b SOFT bias: the profile's high-value deferred tools to surface in
    the resident schema beyond CORE (from ``params.resident_tools``). Returns
    a deduped list of strings, or [] if absent. Additive only — these tools
    are SHOWN by default so the model skips the tool_search hop; every other
    tool is still reachable via tool_search and nothing is rejected."""
    if not isinstance(persona, dict):
        return []
    raw = (persona.get("params") or {}).get("resident_tools")
    if not isinstance(raw, list):
        return []
    out: list[str] = []
    seen: set = set()
    for entry in raw:
        if isinstance(entry, str) and entry and entry not in seen:
            out.append(entry)
            seen.add(entry)
    return out


# Tool-use loop bounds (P1 #16). The default applies to any persona
# without an explicit ``params.max_turns``; the clamp guards a JSON
# typo from creating a runaway loop or a zero-turn deadlock.
_DEFAULT_MAX_TURNS = 10
_MIN_MAX_TURNS = 1
_MAX_MAX_TURNS = 30


def max_turns(persona: Optional[dict]) -> int:
    """Return the persona's tool-use turn budget.

    Reads ``params.max_turns``, defaulting to 10. A research persona
    doing deep multi-call exploration may want 15-20; a chat persona
    rarely needs more than a handful. The value is clamped to
    [1, 30] so a malformed persona JSON cannot uncap the loop.
    """
    if not isinstance(persona, dict):
        return _DEFAULT_MAX_TURNS
    raw = (persona.get("params") or {}).get("max_turns")
    if not isinstance(raw, int) or isinstance(raw, bool):
        return _DEFAULT_MAX_TURNS
    return max(_MIN_MAX_TURNS, min(_MAX_MAX_TURNS, raw))


def plan_approval_tools(persona: Optional[dict]) -> frozenset[str]:
    """Return the set of MCP tool names that require an approved
    plan for this persona (P2 #24 Phase 2). Empty frozenset when
    ``params.plan_approval`` is absent or empty — meaning no gating.

    Entries are cross-checked against ``MCP_TOOLS`` at load time
    (``load_personas``), so any value returned here is guaranteed
    to name a real tool."""
    if not isinstance(persona, dict):
        return frozenset()
    raw = (persona.get("params") or {}).get("plan_approval")
    if not isinstance(raw, list):
        return frozenset()
    return frozenset(t for t in raw if isinstance(t, str) and t)
