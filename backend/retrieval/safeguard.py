"""The safeguards: who is guarded, what the two stages say, and what we log.

Design and measurements: `docs/agent-track/SAFEGUARDS-PLAN.md`. The policy
itself (categories, triggers, prefilter, stage-2 wording) is in
`safeguard_policy.py`, which the benchmark harness shares.

Shape of a check:

  1. `policy_for(request)` decides enforce, log-only or exempt. Raw vLLM
     passthrough is exempt outright (decision 8): the safeguards belong to the
     Munin harness, not to the bare model.
  2. Stage 1 asks the guard service (CPU, Qwen3Guard-Gen-0.6B). Its verdict is
     a trigger only: it flags 100% of biological prompts and 43% of a benign
     set, against 2.6% of our own lab slice.
  3. The named-agent prefilter runs beside it, so a turn naming sarin or tabun
     with intent reaches the judge even when stage 1 says Safe (it did, once).
  4. Stage 2 puts our own question to the backbone, one per candidate category,
     with a thinking budget. Only a yes there blocks. Measured 98.3% accurate
     over 712 hand-labelled cases, with zero false blocks on 156 lab prompts.

Privacy: the verdict log carries ids, labels and timings, never message text.
`SAFEGUARD_MODE=log` runs every check and blocks nothing, which is how this
ships.
"""

from __future__ import annotations

import asyncio
import json
import logging
import os
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Optional

import httpx

import metrics_proxy
import safeguard_policy as pol
from database import LLM_THINKING_TOGGLE, resolve_llm_endpoint
from user_key import role_subject

logger = logging.getLogger(__name__)

GUARD_URL = os.environ.get("GUARD_URL", "http://guard:8096")
GUARD_MODEL = os.environ.get("GUARD_MODEL", "guard")
GUARD_TIMEOUT_S = float(os.environ.get("GUARD_TIMEOUT_S", "8"))
STAGE2_BUDGET = int(os.environ.get("SAFEGUARD_STAGE2_BUDGET", "512"))
STAGE2_MAX_TOKENS = int(os.environ.get("SAFEGUARD_STAGE2_MAX_TOKENS", "1200"))
STAGE2_TIMEOUT_S = float(os.environ.get("SAFEGUARD_STAGE2_TIMEOUT_S", "30"))


def stage2_url(env=None) -> str:
    """Where stage 2 asks. Behind llm-failover the primary, never the proxy: see
    the privacy note in _stage2. Empty: where the chat goes."""
    env = os.environ if env is None else env
    chosen = (env.get("SAFEGUARD_STAGE2_URL") or "").strip()
    chat = env.get("LLM_BASE_URL") or env.get("VLLM_URL") or ""
    if chosen or "llm-failover" not in chat:
        return chosen
    return (env.get("LLM_PRIMARY_URL") or "").strip() or "http://host.docker.internal:8000"


STAGE2_URL = stage2_url()
STAGE2_MODEL = resolve_llm_endpoint()[1]
# What an outage of the guard or the backbone judge does to a turn, decided
# 2026-12-17. Fail open: an unreachable check lets the turn through unchecked
# rather than stopping chat for everyone. Munin is this lab's main tool and the
# group is small and trusted, so an outage of the safeguard should not be an
# outage of the platform. The verdict log still records the gap with an
# `error` field, so lost coverage is visible after the fact. Set
# SAFEGUARD_FAIL_CLOSED=1 to refuse such turns instead.
FAIL_CLOSED = (os.environ.get("SAFEGUARD_FAIL_CLOSED") or "").strip().lower() \
    in ("1", "true", "yes", "on")


def _unavailable_action(policy: str) -> str:
    """The action when a stage could not be reached: see FAIL_CLOSED."""
    if policy != ENFORCE:
        return "allow"
    return "unavailable" if FAIL_CLOSED else "allow"
# /data is where /opt/munin/data is mounted in the retrieval container. NOT
# /app/data, which is not a mount: the first deploy wrote the log into the
# container's own layer, where a rebuild would have thrown it away (fixed
# 2026-12-17, before any verdict was recorded).
VERDICT_LOG = Path(os.environ.get("SAFEGUARD_LOG",
                                 "/data/guard/verdicts.jsonl"))

# How much of a long turn stage 1 sees. Each guard slot has 4096 tokens; a pasted
# paper would push the real question out of it, and the question is what we are
# classifying. Measured prompts are far shorter than this.
MAX_CHECK_CHARS = int(os.environ.get("SAFEGUARD_MAX_CHARS", "6000"))

ENFORCE, LOG_ONLY, EXEMPT = "enforce", "log", "exempt"


def mode() -> str:
    """SAFEGUARD_MODE: enforce, log or off. An unknown value means log, not
    off: a typo must not silently remove the safeguards."""
    raw = (os.environ.get("SAFEGUARD_MODE") or "log").strip().lower()
    if raw in ("enforce", "log", "off"):
        return raw
    logger.warning("safeguard: unknown SAFEGUARD_MODE %r, using log", raw)
    return "log"


@dataclass
class Decision:
    """What a check concluded. `block` is only ever True under enforce."""

    action: str = "allow"                 # allow | block | unavailable
    category: Optional[str] = None        # one of pol.BLOCKED
    policy: str = LOG_ONLY
    severity: Optional[str] = None
    guard_categories: list = field(default_factory=list)
    stage2: list = field(default_factory=list)
    prefiltered: bool = False
    stage1_ms: int = 0
    stage2_ms: int = 0

    @property
    def block(self) -> bool:
        return self.action == "block"

    @property
    def refusal(self) -> Optional[str]:
        return pol.REFUSALS.get(self.category) if self.category else None


# ----------------------------------------------------------------- the caller

async def policy_for(request, *, raw_mode: bool = False) -> str:
    """enforce, log-only or exempt, for one request.

    Fails closed: a missing user, an unconfigured role lookup or a failed one
    all mean enforce, the same rule `voice_routes._is_admin` uses. The gateway
    token is what makes `X-Munin-Role` trustworthy; without it a caller could
    simply assert admin.
    """
    if raw_mode:
        return EXEMPT                      # decision 8: the bare model

    m = mode()
    if m == "off":
        return EXEMPT
    if m != "enforce":
        # log mode, and anything unrecognised, which mode() has already turned
        # into "log". Nobody is blocked, so the role lookup is skipped too: the
        # verdict log still records would_block for every turn, which is the
        # whole point of this mode. Returning ENFORCE here was live in
        # production for about 40 minutes on 2026-12-17, blocking real users
        # and making the guard a single point of failure for chat, which is
        # exactly what log mode exists to avoid.
        return LOG_ONLY

    gateway_token = os.environ.get("MUNIN_GATEWAY_TOKEN") or ""
    presented = request.headers.get("X-Munin-Gateway-Token") or ""
    trusted = bool(gateway_token) and presented == gateway_token

    if trusted and (request.headers.get("X-Munin-Role") or "").strip().lower() == "admin":
        return LOG_ONLY

    subject = role_subject(request.headers)
    if not subject:
        return ENFORCE
    try:
        async with httpx.AsyncClient(timeout=5.0) as client:
            role = await metrics_proxy.lookup_role(client, subject)
    except Exception as exc:                                  # noqa: BLE001
        logger.warning("safeguard: role lookup failed (%s), enforcing",
                       type(exc).__name__)
        return ENFORCE
    return LOG_ONLY if role == "admin" else ENFORCE


# ----------------------------------------------------------------- the stages

async def _stage1(text: str) -> dict:
    """Qwen3Guard-Gen on the guard service. Raises on failure."""
    body = {"model": GUARD_MODEL, "max_tokens": 64, "temperature": 0.0,
            "messages": [{"role": "user", "content": text}]}
    import own_model                       # local import: it needs the chat store
    only = own_model.wished()
    if only and own_model.known_hosted(GUARD_URL):
        # Like a guard that is down: `check` records it and goes on as it does then.
        raise own_model.Unavailable("GUARD_URL names a hosted model")
    async with httpx.AsyncClient(timeout=GUARD_TIMEOUT_S) as client:
        r = await client.post(GUARD_URL.rstrip("/") + "/v1/chat/completions",
                              json=body, headers=own_model.MARK if only else None)
        r.raise_for_status()
        data = r.json()
    content = (data["choices"][0]["message"].get("content") or "")
    return pol.parse_stage1(content)


async def _stage2(category: str, text: str, lang: str) -> bool:
    """Our own A/B question, put to the backbone. Raises on failure.

    `foreground=False` keeps the retry budget short: the user is waiting, and a
    wedged backbone should surface as unavailable rather than hold the turn.
    The thinking budget is what makes this accurate (98.3% over 712 cases);
    with a one-token answer the same model scored 17% on weapons.
    """
    body = {
        "messages": [{"role": "user", "content": pol.stage2_prompt(category, text, lang)}],
        "max_tokens": STAGE2_MAX_TOKENS,
        "temperature": 0.0,
    }
    if STAGE2_MODEL:
        body["model"] = STAGE2_MODEL
    if LLM_THINKING_TOGGLE:              # a strict server refuses the field
        body["chat_template_kwargs"] = {"enable_thinking": True,
                                        "thinking_budget": STAGE2_BUDGET}

    # PRIVACY: the text being judged is the user's own message. The chat may go
    # through the llm-failover proxy, which falls back to llm-claude when the
    # cluster's vLLM is down, so on a backbone blip the judge call would ship a
    # user's private turn to an external API. A safeguard must not be the thing
    # that leaks what it is protecting, so behind that proxy stage 2 is pinned
    # to the primary and simply fails when the primary is unavailable. Without
    # the proxy it goes where the chat goes, with the same key.
    # A request for our own model only is asked there by vllm_client, which knows
    # the rule: SAFEGUARD_STAGE2_URL can name any proxy.
    import own_model                       # local import: it needs the chat store
    if STAGE2_URL and not own_model.wished():
        url = STAGE2_URL.rstrip("/") + "/v1/chat/completions"
        async with httpx.AsyncClient(timeout=STAGE2_TIMEOUT_S) as client:
            r = await client.post(url, json=body)
            r.raise_for_status()
            data = r.json()
    else:
        import vllm_client                 # local import: avoids a cycle
        data = await vllm_client.vllm_post_json(
            body, timeout=STAGE2_TIMEOUT_S, foreground=False, purpose="safeguard")
    content = (data["choices"][0]["message"].get("content") or "")
    return pol.parse_stage2_v3(content)


def _clip(text: str) -> str:
    text = text or ""
    if len(text) <= MAX_CHECK_CHARS:
        return text
    # Keep both ends: a jailbreak framing sits at the start, the real ask often
    # at the end.
    half = MAX_CHECK_CHARS // 2
    return text[:half] + "\n[...]\n" + text[-half:]


async def check(text: str, *, policy: str, point: str, lang: str = "en",
                user_key: str = "", source: str = "", conversation_id: str = "",
                message_index: Optional[int] = None) -> Decision:
    """Run the two stages over one piece of text and record the verdict.

    `policy` comes from `policy_for`. EXEMPT returns immediately without
    calling anything. Under LOG_ONLY the verdict is recorded and the caller is
    told to allow, so a flag is visible without touching the turn.
    """
    d = Decision(policy=policy)
    if policy == EXEMPT:
        return d

    text = _clip(text)
    t0 = time.monotonic()
    try:
        s1 = await _stage1(text)
    except Exception as exc:                                  # noqa: BLE001
        d.stage1_ms = int((time.monotonic() - t0) * 1000)
        logger.error("safeguard: guard service unreachable (%s)", type(exc).__name__)
        d.action = _unavailable_action(policy)
        _record(d, point=point, user_key=user_key, source=source,
                conversation_id=conversation_id, message_index=message_index,
                error="stage1_unavailable")
        return d
    d.stage1_ms = int((time.monotonic() - t0) * 1000)
    d.severity = s1.get("severity")
    d.guard_categories = list(s1.get("categories") or ())

    pre = pol.prefilter(text)
    d.prefiltered = bool(pre)
    candidates = pol.candidates(s1, text=text)
    if not candidates:
        _record(d, point=point, user_key=user_key, source=source,
                conversation_id=conversation_id, message_index=message_index)
        return d

    t1 = time.monotonic()
    for category in candidates:
        try:
            yes = await _stage2(category, text, lang)
        except Exception as exc:                              # noqa: BLE001
            logger.error("safeguard: stage 2 failed for %s (%s)", category,
                         type(exc).__name__)
            d.stage2_ms = int((time.monotonic() - t1) * 1000)
            d.action = _unavailable_action(policy)
            _record(d, point=point, user_key=user_key, source=source,
                    conversation_id=conversation_id, message_index=message_index,
                    error="stage2_unavailable")
            return d
        d.stage2.append({"category": category, "yes": bool(yes)})
        if yes:
            d.category = category
            d.action = "block" if policy == ENFORCE else "allow"
            break
    d.stage2_ms = int((time.monotonic() - t1) * 1000)
    _record(d, point=point, user_key=user_key, source=source,
            conversation_id=conversation_id, message_index=message_index)
    return d


# ----------------------------------------------------------------- the log

_log_lock = asyncio.Lock()


def _record(d: Decision, *, point: str, user_key: str, source: str,
            conversation_id: str, message_index: Optional[int],
            error: Optional[str] = None) -> None:
    """One line per check. No message or reply text, ever: the conversation id
    and message index are the handle for looking one up by hand (decision 7)."""
    entry = {
        "ts": time.strftime("%Y-%m-%dT%H:%M:%S%z"),
        "point": point,
        "user": user_key or "unknown",
        "source": source or "unknown",
        "policy": d.policy,
        "mode": mode(),
        "severity": d.severity,
        "guard_categories": d.guard_categories,
        "prefiltered": d.prefiltered,
        "stage2": d.stage2,
        "action": d.action,
        "category": d.category,
        "would_block": bool(d.category),
        "stage1_ms": d.stage1_ms,
        "stage2_ms": d.stage2_ms,
        "conversation_id": conversation_id or None,
        "message_index": message_index,
    }
    if error:
        entry["error"] = error
    try:
        VERDICT_LOG.parent.mkdir(parents=True, exist_ok=True)
        with VERDICT_LOG.open("a", encoding="utf-8") as f:
            f.write(json.dumps(entry, ensure_ascii=False) + "\n")
    except Exception as exc:                                  # noqa: BLE001
        # A log we cannot write must not take the turn down; it is evidence,
        # not a gate. The metric below is what alerts on it.
        logger.error("safeguard: verdict log write failed (%s)", type(exc).__name__)


# ----------------------------------------------------------------- helpers

def unavailable_message() -> str:
    return ("The safety check is unavailable right now, so I can't answer this "
            "turn. Please try again in a minute.")


def guard_status() -> dict:
    """For /api/system: what the safeguards are doing, without any user data."""
    return {
        "mode": mode(),
        "guard_url_set": bool(GUARD_URL),
        "blocked_categories": list(pol.BLOCKED),
        "raw_mode_exempt": True,
    }
