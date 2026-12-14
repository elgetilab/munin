# How Claude Code and Anthropic do agent specialisation, and what Munin should take

2026-12-03. Input to Phase 3 of SMALL-CONTEXT-HARNESS-PLAN.md and to its
"tool or agent" discussion. Sources were read in full (page text kept in the
session scratchpad); the three small-model papers were checked verbatim on
arXiv.

## 1. What Claude Code actually does

**Subagents** (code.claude.com/docs/en/sub-agents, agent-sdk/subagents):

- A subagent is a Markdown file: a `description` (when to delegate), a
  `tools` allowlist, a `model`, and a body that becomes its whole system
  prompt (not the Claude Code prompt).
- Built-ins are few:
  - Explore: read-only codebase search, with a thoroughness setting.
  - Plan: read-only research for plan mode.
  - general-purpose: all tools.
  - Narrow helpers on a cheaper model: claude-code-guide and web-fetch on
    Haiku, statusline-setup on Sonnet.
- **The model decides.** Claude delegates through the Agent tool, "based on
  the task description in your request, the description field in subagent
  configurations, and current context". The user can force a delegation by
  naming the agent.
- **Context in:** a subagent starts fresh. It gets its own prompt, the task
  text the parent writes, CLAUDE.md and git status. It does not get the
  parent's history or files. "The Agent prompt string is the only
  parent-to-subagent channel."
- **Context out:** only the final report comes back.
- **Limits:** subagents nest 3 deep by default and run concurrently (20 by
  default), often in the background. Tools and permissions are scoped per
  agent and enforced by the harness, not by prompt text.

**Skills** (code.claude.com/docs/en/skills; anthropic.com/engineering/equipping-agents-...):

- Skills are the other way Claude Code specialises, and they need no second
  agent. Disclosure is progressive:
  - name and description are always in context;
  - the SKILL.md body loads when relevant;
  - linked files load only as needed.
- One general agent becomes a specialist per task without a context switch.

**Costs, as Anthropic states them:**

- Agents use about 4x the tokens of chat; multi-agent systems use about 15x
  (multi-agent-research-system).
- Multi-agent uses "3-10x more tokens than single-agent approaches for
  equivalent tasks" and "often take[s] longer overall" (building-multi-agent-systems).
- A subagent gives "parallelism or a fresh pair of eyes ... but not a smarter
  answer" (Claude Code best practices).

## 2. Where Anthropic's own guidance has moved

- **2025: orchestrator plus workers for breadth.** The research system (Opus
  lead, Sonnet workers) beat a single Opus agent by 90.2% on breadth-first
  research.
  - Token use alone explained 80% of the variance.
  - Workers need "an objective, an output format, guidance on the tools and
    sources to use, and clear task boundaries".
  - Workers should store their output and pass back "lightweight references".
  - Not a fit: tasks with shared context or many dependencies, and most
    coding.
- **2026-01: default to one agent.**
  - Use several agents only "when context pollution degrades performance,
    when tasks can run in parallel, and when specialization improves tool
    selection".
  - Split by context, not by role. Planner, implementer and reviewer
    pipelines "spent more tokens on coordination than on actual work".
- **2026-10 ("When to fold subagents into your main agent loop"):** "a single
  agent with skills frequently outperformed both the one-prompt-for-everything
  design and the subagent design on quality, and often at a lower cost and
  latency".
  - Keep a subagent only for measurable context bloat, discardable parallel
    contexts, or tool-selection trouble.
  - "once you exceed 30-50 tool definitions ... tool choice tends to degrade".
  - Budgets and write gates belong in the harness, hard preconditions inside
    the tools.
- **Claude Code best practices (updated 2026-12-03):** dropped "use subagents
  to protect your context window" because "Running out of context is rarely
  the problem anymore". The reason given is 1M-token windows, which Sage
  does not have.

So Claude Code is not specialised the way it looks. It has three general
agents plus skills, and Anthropic's current advice is fewer subagents, not
more. The specialisation that remains is per task (skills) and per context
(isolated readers), all decided by a frontier model.

## 3. Small models: who should decide

- **Lost in Delegation** (arXiv 2611.16526; Sonnet 4.5, GPT-5,
  gpt-oss-120b, Qwen3-30B-A3B-Thinking):
  - "delegation provides no consistent accuracy improvement over
    non-delegated setups".
  - Optional delegation was worse than the single agent in 22 of 32
    combinations, better in 7.
  - "direct tool use with the same LLM performs much better" when the
    orchestrator lacks the knowledge.
- **SwarmBench** (2608.30661): "limited by model scale, Qwen3-30b-a3b
  performs noticeably weaker on delegation- and aggregation-related tasks".
- **Can Small Agents Collaborate** (2601.11327): "Overall system performance
  is driven primarily by orchestrator capacity rather than sub-agent
  capacity". An 8B team matches a 32B single agent only with thinking on in
  the orchestrator.
- **Tool count hurts small models more:**
  - LongFuncEval (2505.10570): accuracy drops 7% to 85% as tools are added.
  - Less-is-More (2411.15399): fewer tools give better function calling on
    edge models.
  - RAG-MCP (2505.03275): retrieving tools first gives 43% vs 14% selection
    accuracy.

**Munin's own record agrees:**

- **`invoke_agent`, the model-chosen sub-loop with a registry, was retired
  in 2026-10.** It was rarely picked, overlapped other tools and cost prefill.
- **Since the Sage cutover**, from the 2026-11-30 snapshot, 820 tool calls:
  - the agents that are used are those that replaced a plain tool: `search`
    179 calls, `source` 79;
  - the agent that competes with a plain tool is never chosen: `compute` 0,
    while `run_python` took 157;
  - where a plain tool stays next to an agent, Sage uses both: `web_search`
    165 next to `search`, `web_fetch` 83 next to `source`.
- **Hiding `web_search` was tried in 2026-08 and reverted the same day.**
  Sage reached it through `tool_search` anyway (`mcp/schemas.py`).

## 4. What Munin should take

Munin is already close to Anthropic's current recommendation:

- one loop;
- fat tools that are internally agents (`search`, `source`);
- a small core catalog with deferred tools (`tool_search`, like Anthropic's
  Tool Search Tool);
- code-triggered hints (labkit), which work like a skill that loads itself.

What to adopt, adapted to a 64k model with 2-4 vLLM slots:

1. **The harness decides, not the model.** Claude Code's model-chosen
   delegation assumes a frontier orchestrator. With Sage, routing and
   hand-offs are code: classifiers, thresholds, attachment types, the tool
   just used. A specialist is reached as a fat tool with a fixed schema, or
   is invoked by the harness. There is no `delegate` tool and no
   general-purpose agent. This repeats the Phase 3 decision with outside
   evidence behind it.
2. **Skills, not more agents, for domain procedure.** A uniform skill store
   follows the progressive-disclosure pattern:
   - Each skill has a name, a one-line description and a body, with linked
     detail behind it. Candidate skills: LaTeX documents, labkit fits, EPR
     and EasySpin, citation export, primer design, structures.
   - The harness puts the one-line index of matching skills into the turn,
     selected in code from attachments, keywords and recent tool calls.
   - The body loads through one tool, `guide(name)`, or is injected directly
     when the match is unambiguous.
   - The existing labkit hints and guide topics become the first skills.
3. **Isolation where 64k actually runs out.** A worker with its own context
   is worth it only when a step produces more than about 1k tokens of mostly
   irrelevant material and there is a clear criterion for what to extract:
   - literature gathers (19 search calls for one citation list);
   - full-text reads (this is `source` today);
   - LaTeX compile-fix loops.
   These stay inside the existing fat tools, with a bounded inner loop.
4. **Return references and verbatim spans, not summaries.** Anthropic ("each
   call still hands back a lossy summary") and Lost in Delegation ("failures
   to preserve and use information between agents") name the same failure as
   Munin's read_paper summarize-and-discard finding. Workers return ledger
   ids, quoted spans and handles in about 1-2k tokens.
5. **No overlapping entry points, enforced by behaviour, not by hiding.**
   Hiding did not work for `web_search`. Instead, make the agent strictly
   better at the overlapping job and route to it in code. One example:
   `web_search` followed by `web_fetch` on the same hit becomes a harness
   hint to call `source`. Then measure whether the plain calls fall.
6. **Not adopting:**
   - parallel subagents: 2-4 vLLM slots means they queue, at 3-10x the
     tokens;
   - role pipelines;
   - an LLM verifier agent (deterministic checks such as citecheck and bibref
     come first);
   - nesting.
   An optional escalate to Basalt stays as planned: the strong model as
   worker or reviewer, which is the configuration the evidence supports
   (Delegent, 2611.33098).

## 5. Measurement

The A/A run (2026-12-02) showed that the full userfail suite resolves only
about 8 passes. Every Phase 3 item is tested on the cases it can reach, with
5 to 10 replicates per arm, read at run level (`compare` `run_level`), plus
mechanical-tier and trace measures: calls per turn, turn tokens, plain-tool
vs agent share.
