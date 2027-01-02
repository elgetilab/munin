"""
Roles, not models (small-context harness, Phase 3.0).

Every LLM call names a ROLE; the deployment maps each role to a model
profile. A small group runs every role on its one backbone (the default, and
byte-identical to before this module); a larger deployment can put a stronger
model in the lead roles and keep the small one as the doer, e.g. Qwen3.8
Flash as orchestrator and Deep Research lead, Sage-A1.5 for reads, extraction
and repairs (SMALL-CONTEXT-HARNESS-PLAN.md, Phase 3).

Configuration, one variable per role that should differ from the default:

    MUNIN_ROLE_<ROLE>=<slug>@<base_url>     e.g. basalt@http://host.docker.internal:8003
    MUNIN_ROLE_<ROLE>=default               (or unset) the active backbone

``<slug>`` names a profile in ``config/roles/<slug>.env`` (role-only models,
such as one served by Basalt rather than vLLM; ``MUNIN_ROLE_PROFILES_PATH``)
or else ``config/models/<slug>.env`` (the backbones ``deploy.sh model`` can
activate), which supplies the served model name, how its
reasoning is switched off, its effort and thinking budget, its context window
and its sampling. The URL is separate because an instance's port is chosen at
deploy time. ``MUNIN_ROLE_<ROLE>_API_KEY`` sets a Bearer key for a hosted
endpoint; otherwise ``LLM_API_KEY`` applies as for the default. ``LLM_HOSTED=1``
or ``0`` in the profile file says whether somebody else runs that model. Without
it a role with a key of its own counts as hosted (own_model.py).

A misconfigured role (unknown role name, missing profile file, no URL) fails
at import, so a typo stops the boot instead of a turn. A role whose endpoint
is down at request time falls back to the default profile (``post_chat`` and
``vllm_client``), and the fallback is logged with the role.
"""
from __future__ import annotations

import contextvars
import logging
import os
import time
from dataclasses import dataclass, field
from typing import Mapping, Optional

import httpx

import database
import model_facts

logger = logging.getLogger(__name__)

# The roles the harness knows. A call site names one of these; an unknown name
# is a programming error, not a configuration one, so it raises.
ROLES = (
    "orchestrator",   # the main chat loop and its forced/wrap-up calls
    "dr_lead",        # Deep Research: decompose, screen, synthesise, TL;DR
    "compute_lead",   # compute: plan and write code
    "repair",         # bounded repair loops (compute today, run_python in 3.2)
    "gather",         # search(mode="gather"): proposes queries until target_n sources
    "worker",         # reads, extraction, query expansion, summaries, checks
)

DEFAULT = "default"

# Settings that exist for the orchestrator only (Phase 3.4): which routed
# profiles it serves, who decides delegation, and its overload guard (3.4d).
ORCH_SETTINGS = ("_PERSONAS", "_DECIDES", "_MAX_INFLIGHT", "_QUEUE_S", "_TTFT_S",
                 "_ATTEMPTS", "_COOLDOWN_S")
DECIDES = ("harness", "model")


@dataclass(frozen=True)
class Profile:
    """Everything a call site needs to address one model."""
    slug: str
    url: str
    model: str
    headers: dict = field(default_factory=dict)
    thinking_mode: str = "enable_thinking"
    reasoning_effort: str = ""
    thinking_budget: int = 0
    window: int = 65536
    sampling: dict = field(default_factory=dict)
    budget_field: str = "thinking_token_budget"   # database.BUDGET_FIELDS
    decode_tok_s: float = 0.0     # slowest decode rate to plan timeouts for; 0 = fixed timeouts
    hosted: bool = False           # somebody else runs it: no text of shared documents (own_model.py)
    unsure: bool = False           # nobody said who runs it: no key of its own, no LLM_HOSTED
    vision: Optional[bool] = None  # takes image input; None = the backbone's own setting (vision.py)

    @property
    def is_default(self) -> bool:
        return self.slug == DEFAULT

    def thinking_off(self) -> dict:
        """`database.thinking_off_fields` in this profile's mode."""
        return database.thinking_off_fields(mode=self.thinking_mode)

    def effort(self) -> dict:
        """`database.reasoning_effort_fields` with this profile's effort."""
        return database.reasoning_effort_fields(effort=self.reasoning_effort)

    def budget(self, max_tokens: Optional[int] = None) -> dict:
        """`database.thinking_budget_fields` with this profile's budget."""
        return database.thinking_budget_fields(budget=self.thinking_budget,
                                               max_tokens=max_tokens,
                                               field=self.budget_field)


def _window_from(env: Mapping[str, str], default: int = 65536) -> int:
    raw = (env.get("VLLM_MAX_MODEL_LEN") or "").strip()
    return int(raw) if raw.isdigit() else default


def default_profile() -> Profile:
    """The active backbone, from the same settings every call site read before."""
    return Profile(
        slug=DEFAULT,
        url=database.VLLM_URL,
        model=database.VLLM_MODEL_NAME,
        headers=dict(database.LLM_HEADERS),
        thinking_mode=database.LLM_THINKING_MODE,
        reasoning_effort=database.LLM_REASONING_EFFORT,
        thinking_budget=database.LLM_THINKING_BUDGET,
        window=int(os.getenv("VLLM_MAX_MODEL_LEN", "65536")),
        sampling=database.SAMPLING_PROFILE,
    )


def _vision_from(prof: Mapping[str, str]) -> bool:
    """Image input, read as model_facts does: LLM_VISION decides when set,
    otherwise a vLLM started with --language-model-only is text-only."""
    v = (prof.get("LLM_VISION") or "").strip().lower()
    if v in ("0", "false", "no", "off"):
        return False
    if v in ("1", "true", "yes", "on"):
        return True
    return "--language-model-only" not in (prof.get("VLLM_EXTRA_ARGS") or "")


def _decode_rate(slug: str, prof: Mapping[str, str]) -> float:
    raw = (prof.get("LLM_DECODE_TOK_S") or "").strip()
    try:
        val = float(raw) if raw else 0.0
    except ValueError:
        val = -1.0
    if val < 0:
        raise ValueError(f"model profile {slug!r}: LLM_DECODE_TOK_S={raw!r} is not a rate >= 0")
    return val


def profile_from(slug: str, url: str, prof: Mapping[str, str],
                 api_key: str = "") -> Profile:
    """A profile from a parsed config/{roles,models}/<slug>.env. Pure, for tests."""
    if not prof.get("MODEL_NAME"):
        raise ValueError(f"model profile {slug!r} has no MODEL_NAME")
    budget_field = (prof.get("LLM_THINKING_BUDGET_FIELD") or "").strip() or "thinking_token_budget"
    if budget_field not in database.BUDGET_FIELDS:
        raise ValueError(f"model profile {slug!r}: LLM_THINKING_BUDGET_FIELD={budget_field!r}; "
                         f"expected one of {database.BUDGET_FIELDS}")
    try:
        told = database.resolve_llm_hosted(prof)
    except ValueError as e:
        raise ValueError(f"model profile {slug!r}: {e}") from None
    return Profile(
        slug=slug,
        url=url.rstrip("/"),
        model=prof["MODEL_NAME"],
        headers={"Authorization": f"Bearer {api_key}"} if api_key else dict(database.LLM_HEADERS),
        thinking_mode=database.resolve_thinking_mode(prof),
        reasoning_effort=(prof.get("LLM_REASONING_EFFORT") or "").strip(),
        thinking_budget=database._env_int("LLM_THINKING_BUDGET", env=prof),
        window=_window_from(prof),
        sampling=database.resolve_sampling_profile(prof),
        budget_field=budget_field,
        decode_tok_s=_decode_rate(slug, prof),
        vision=_vision_from(prof),
        hosted="llm-claude" in url or (bool(api_key) if told is None else told),
        unsure=told is None and not api_key,
    )


def resolve_roles(env: Optional[Mapping[str, str]] = None,
                  profiles_dir: Optional[str] = None,
                  roles_dir: Optional[str] = None) -> dict[str, Profile]:
    """{role: Profile} from MUNIN_ROLE_* variables. Pure function of its inputs.

    A slug is looked up in ``roles_dir`` first, then ``profiles_dir``."""
    env = os.environ if env is None else env
    profiles_dir = profiles_dir or model_facts.PROFILES_DIR
    roles_dir = roles_dir or model_facts.ROLE_PROFILES_DIR
    known = ({f"MUNIN_ROLE_{r.upper()}" for r in ROLES}
             | {f"MUNIN_ROLE_{r.upper()}_API_KEY" for r in ROLES}
             | {f"MUNIN_ROLE_ORCHESTRATOR{s}" for s in ORCH_SETTINGS}
             | {"MUNIN_ROLE_PROFILES_PATH"})                       # read by model_facts
    stray = sorted(k for k in env if k.startswith("MUNIN_ROLE_") and k not in known)
    if stray:
        raise ValueError(f"unknown role variable(s) {stray}; roles are {list(ROLES)}, "
                         f"and {list(ORCH_SETTINGS)} exist for ORCHESTRATOR only")
    base = default_profile()
    out: dict[str, Profile] = {}
    for role in ROLES:
        spec = (env.get(f"MUNIN_ROLE_{role.upper()}") or "").strip()
        if not spec or spec == DEFAULT:
            out[role] = base
            continue
        slug, sep, url = spec.partition("@")
        if not sep or not slug or not url:
            raise ValueError(f"MUNIN_ROLE_{role.upper()}={spec!r}; expected <slug>@<base_url>")
        paths = [os.path.join(d, f"{slug}.env") for d in (roles_dir, profiles_dir)]
        prof = {}
        for path in paths:
            prof = model_facts.parse_env_file(path)
            if prof:
                break
        if not prof:
            raise ValueError(f"MUNIN_ROLE_{role.upper()}: no model profile at {' or '.join(paths)}")
        out[role] = profile_from(slug, url, prof,
                                 (env.get(f"MUNIN_ROLE_{role.upper()}_API_KEY") or "").strip())
    return out


@dataclass(frozen=True)
class OrchestratorConfig:
    """Where the orchestrator mapping applies, and its overload guard (Phase 3.4).

    The guard applies only to a non-default orchestrator profile:
    ``max_inflight`` main-loop calls at once per endpoint (the server's slot
    count), waiting at most ``queue_s`` for one before the call goes to the
    default backbone (``busy``); a stream must show its first token within
    ``ttft_s`` (``ttft``); ``attempts`` tries per call instead of 5; after a
    ``ttft``, ``transport`` or ``status`` fallback the profile is skipped for
    ``cooldown_s`` (``breaker``)."""
    personas: Optional[frozenset] = None    # routed profile ids; None = every one
    decides: str = "harness"                # who chooses delegation: harness | model
    max_inflight: int = 4
    queue_s: float = 2.0
    ttft_s: float = 60.0
    attempts: int = 2
    cooldown_s: float = 60.0


def _num(env: Mapping[str, str], suffix: str, default: float, *, whole: bool = False,
         minimum: float = 0.0) -> float:
    name = f"MUNIN_ROLE_ORCHESTRATOR{suffix}"
    raw = (env.get(name) or "").strip()
    if not raw:
        return default
    try:
        val = int(raw) if whole else float(raw)
    except ValueError:
        val = None
    if val is None or val < minimum:
        raise ValueError(f"{name}={raw!r}; expected a {'whole ' if whole else ''}number >= {minimum:g}")
    return val


def resolve_orchestrator(env: Optional[Mapping[str, str]] = None) -> OrchestratorConfig:
    """MUNIN_ROLE_ORCHESTRATOR_PERSONAS / _DECIDES. Pure function of ``env``.

    ``_DECIDES`` does not depend on the mapping, so "Sage with the model's tool
    descriptions" is a valid control arm."""
    env = os.environ if env is None else env
    raw = (env.get("MUNIN_ROLE_ORCHESTRATOR_PERSONAS") or "").strip()
    personas = frozenset(x.strip() for x in raw.split(",") if x.strip()) or None
    decides = (env.get("MUNIN_ROLE_ORCHESTRATOR_DECIDES") or "harness").strip()
    if decides not in DECIDES:
        raise ValueError(f"MUNIN_ROLE_ORCHESTRATOR_DECIDES={decides!r}; expected one of {DECIDES}")
    return OrchestratorConfig(
        personas=personas, decides=decides,
        max_inflight=int(_num(env, "_MAX_INFLIGHT", 4, whole=True, minimum=1)),
        queue_s=_num(env, "_QUEUE_S", 2.0),
        ttft_s=_num(env, "_TTFT_S", 60.0, minimum=1),
        attempts=int(_num(env, "_ATTEMPTS", 2, whole=True, minimum=1)),
        cooldown_s=_num(env, "_COOLDOWN_S", 60.0))


_DEFAULT_PROFILE = default_profile()
_ROLES = resolve_roles()
_ORCH = resolve_orchestrator()


def llm_for(role: Optional[str]) -> Profile:
    """The profile serving ``role`` (None = the default backbone)."""
    if role is None:
        return _DEFAULT_PROFILE
    try:
        return _ROLES[role]
    except KeyError:
        raise ValueError(f"unknown role {role!r}; roles are {list(ROLES)}") from None


@dataclass
class TurnModel:
    """The model serving one chat turn's main loop (Phase 3.4).

    Set once per turn after routing and mutated in place, so a fallback that
    ``vllm_client`` makes is seen by the rest of the turn: once a call falls
    back, the turn stays on the default backbone and never alternates."""
    profile: Profile
    decides: str = "harness"
    persona: Optional[dict] = None
    mapped: bool = False        # the turn started on a non-default profile
    calls: int = 0
    fallbacks: int = 0
    reason: str = ""
    downgraded: bool = False

    def downgrade(self, reason: str) -> None:
        self.fallbacks += 1
        self.reason = reason
        if not self.profile.is_default:
            self.profile = _DEFAULT_PROFILE
            self.downgraded = True

    def summary(self) -> dict:
        """For the turn's ``done`` event and the eval runners."""
        return {"slug": self.profile.slug if not self.downgraded else "default",
                "model": self.profile.model, "decides": self.decides,
                "mapped": self.mapped, "calls": self.calls, "fallbacks": self.fallbacks,
                "reason": self.reason, "downgraded": self.downgraded}


current_turn_model: contextvars.ContextVar[Optional[TurnModel]] = contextvars.ContextVar(
    "current_turn_model", default=None)


# Breaker: endpoint URL -> monotonic time until which it is skipped.
_down_until: dict[str, float] = {}


def mark_down(p: Profile, seconds: Optional[float] = None) -> None:
    """Skip ``p`` for new turns for the cooldown (after ttft/transport/status)."""
    _down_until[p.url] = time.monotonic() + (_ORCH.cooldown_s if seconds is None else seconds)


def is_down(p: Profile) -> bool:
    return _down_until.get(p.url, 0.0) > time.monotonic()


def observe_fallback(role: str, slug: str, reason: str) -> None:
    import metrics  # lazy: prometheus_client is a service dependency
    metrics.observe_role_fallback(role, slug, reason)


def orchestrator_for(persona_id: Optional[str], persona: Optional[dict] = None) -> TurnModel:
    """The main-loop model for a turn routed to ``persona_id``: the mapped
    orchestrator profile when that profile is in MUNIN_ROLE_ORCHESTRATOR_PERSONAS
    (unset = every profile) and its breaker is closed, else the default
    backbone. The first turn after the cooldown tries the mapped model again."""
    p = _ROLES["orchestrator"]
    if not p.is_default and _ORCH.personas is not None and persona_id not in _ORCH.personas:
        p = _DEFAULT_PROFILE
    if not p.is_default and is_down(p):
        observe_fallback("orchestrator", p.slug, "breaker")
        return TurnModel(profile=_DEFAULT_PROFILE, decides=_ORCH.decides, persona=persona,
                         fallbacks=1, reason="breaker")
    return TurnModel(profile=p, decides=_ORCH.decides, persona=persona, mapped=not p.is_default)


def orchestrator_config() -> OrchestratorConfig:
    return _ORCH


def main_loop_window() -> int:
    """The window every main-loop budget derives from: the smaller of the
    default backbone's and the orchestrator's, so a turn that falls back to
    the default mid-way still fits."""
    return min(_DEFAULT_PROFILE.window, _ROLES["orchestrator"].window)


def describe() -> dict:
    """{role: "slug (model) @ url"} for the startup banner (has the URL)."""
    return {r: f"{p.slug} ({p.model}) @ {p.url}" for r, p in _ROLES.items()}


def public_roles() -> dict:
    """{role: {slug, model}} plus the orchestrator scope, for /api/system and
    the eval runners. No URLs or keys."""
    import search_gather
    out: dict = {r: {"slug": p.slug, "model": p.model} for r, p in _ROLES.items()
                 if r != "gather" or search_gather.enabled()}   # listed with its flag on
    out["orchestrator"].update({
        "personas": sorted(_ORCH.personas) if _ORCH.personas else None,
        "decides": _ORCH.decides})
    return out


def with_model(body: dict, p: Profile) -> dict:
    """``body`` addressed to ``p`` (a copy with its model name)."""
    return {**body, "model": p.model}


def _retryable(exc: Optional[BaseException], status: Optional[int]) -> bool:
    return exc is not None or (status is not None and (status >= 500 or status == 429))


async def post_chat(role: str, body: dict, *, timeout: float) -> httpx.Response:
    """POST /v1/chat/completions for ``role``, once, as the direct call sites did.

    When the role is mapped away from the default and its endpoint fails
    (connection error, 5xx, 429), the request is sent once to the default
    backbone instead, with its model name; a 4xx other than 429 is the
    caller's to handle. On the default mapping this is a single POST, as
    before.
    """
    import own_model    # lazy: it needs the chat store, which scripts do without
    p, d = llm_for(role), _DEFAULT_PROFILE
    if await own_model.required():
        allowed = own_model.profiles([p, d])
        if not allowed:
            raise httpx.ConnectError(own_model.unavailable()[0])
        p, d = allowed[0], allowed[-1]
    exc: Optional[BaseException] = None
    resp: Optional[httpx.Response] = None
    async with httpx.AsyncClient(timeout=timeout) as client:
        try:
            resp = await client.post(f"{p.url}/v1/chat/completions",
                                     json=with_model(body, p), headers=p.headers)
        except httpx.RequestError as e:
            exc = e
        if p.slug == d.slug or not _retryable(exc, resp.status_code if resp is not None else None):
            if exc is not None:
                if own_model.wished() and not isinstance(exc, httpx.ReadTimeout):
                    raise httpx.ConnectError(own_model.unavailable()[0]) from exc
                raise exc
            return resp
        logger.warning("role %s: %s unavailable (%s); falling back to %s", role, p.slug,
                       exc or f"HTTP {resp.status_code}", d.model)
        return await client.post(f"{d.url}/v1/chat/completions",
                                 json=with_model(body, d), headers=d.headers)
