import { useEffect, useMemo, useState } from 'react';
import {
  Bar, BarChart, CartesianGrid, Legend, Line, LineChart, ReferenceLine,
  ResponsiveContainer, Tooltip, XAxis, YAxis,
} from 'recharts';
import { fetchReviewWeek, fetchReviewWeeks, postReviewDecision } from '../../lib/api';
import type {
  ReviewAction, ReviewConversation, ReviewDecision, ReviewFailure, ReviewJudgeScore, ReviewTrend, ReviewTriage,
  ReviewFixNote, ReviewWeek, ReviewWeekSummary, ReviewWorkerStep,
} from '../../lib/api';
import { seriesColor } from '../../lib/chartPalette';
import { ErrorNotice } from '../ui/ErrorNotice';

/**
 * ReviewTab: the weekly chat review (docs/agent-track/REVIEW-LOOP-PLAN.md).
 *
 * The review job on the cluster counts each ISO week's failures; this tab
 * draws its metrics.json. Trends come from every reviewed week, the rest from
 * the selected one. Conversations are pointers (id prefix, pseudonym, signal
 * kinds): the chats themselves stay on the cluster. The Monday e-mail links
 * here with ?admin=review&week=YYYY-Www.
 *
 * Each judged failure takes a decision (plan 10d): a test case (the cluster's
 * decision worker drafts and replays it), a fix (phase 4), known / won't fix
 * (with a reason), or a wrong finding. The worker's latest step shows under
 * the row.
 */

const GRID = 'var(--color-border)';
const AXIS = 'var(--color-text-secondary)';
const TOOLTIP_STYLE = {
  background: 'var(--color-bg-secondary)',
  border: '1px solid var(--color-border)',
  borderRadius: 6,
  fontSize: 12,
};
const TOOLTIP_LABEL_STYLE = { color: 'var(--color-text-primary)' };
const LEGEND_STYLE = { fontSize: 11 };

const SIGNAL_LABELS: Record<string, string> = {
  report: 'reported',
  claimed_update: 'claimed edit',
  claimed_read: 'claimed read',
  abandoned: 'abandoned',
  no_output: 'no output',
  stream_error: 'stream error',
  empty_reply: 'empty reply',
  context_full: 'context full',
  invented_author: 'invented author',
  phantom_artifact_url: 'phantom file link',
  phantom_paper_url: 'phantom paper link',
  complaint_candidate: 'complaint?',
  wrong_language: 'wrong language',
  cjk_leak: 'CJK characters',
  tool_failure: 'tool failure',
  orphan: 'unanswered',
};

const pct = (v: number | null | undefined) => (v == null ? 'n/a' : `${(v * 100).toFixed(1)}%`);
const secs = (v: number | null | undefined) => (v == null ? 'n/a' : `${v.toFixed(1)} s`);
const num = (v: number | null | undefined) => (v == null ? 'n/a' : String(v));
// "2026-W50" -> "W50", for axis ticks.
const shortWeek = (w: string) => w.slice(5);

interface Tile {
  label: string;
  key: keyof ReviewTrend;
  format: (v: number | null | undefined) => string;
  // A rise is bad for these, good for none of them; volume tiles are neutral.
  badWhenUp: boolean;
}

const TILES: Tile[] = [
  { label: 'Users', key: 'users', format: num, badWhenUp: false },
  { label: 'User turns', key: 'user_turns', format: num, badWhenUp: false },
  { label: 'Error markers', key: 'marker_rate', format: pct, badWhenUp: true },
  { label: 'Tool failures', key: 'tool_fail_rate', format: pct, badWhenUp: true },
  { label: 'Turn time p50', key: 'latency_p50_s', format: secs, badWhenUp: true },
  { label: 'Turn time p90', key: 'latency_p90_s', format: secs, badWhenUp: true },
  { label: 'Claimed-action notes', key: 'claimed_action_notes', format: num, badWhenUp: true },
  { label: 'Complaint candidates', key: 'complaint_candidates', format: num, badWhenUp: true },
];

function Delta({ cur, prev, tile }: { cur: number | null | undefined; prev: number | null | undefined; tile: Tile }) {
  if (cur == null || prev == null || cur === prev) return null;
  const up = cur > prev;
  const diff = tile.format === pct ? `${((cur - prev) * 100).toFixed(1)} pts`
    : tile.format === secs ? `${(cur - prev).toFixed(1)} s` : String(cur - prev);
  const sign = up ? '+' : '';
  const tone = !tile.badWhenUp ? 'text-text-secondary' : up ? 'text-warning' : 'text-text-secondary';
  return <div className={`text-[11px] ${tone}`}>{sign}{diff} vs last week</div>;
}

function ChartCard({ title, children }: { title: string; children: React.ReactNode }) {
  return (
    <div className="bg-bg-secondary border border-border rounded-lg p-3">
      <h3 className="text-sm font-medium text-text-primary mb-2">{title}</h3>
      <div className="h-48">{children}</div>
    </div>
  );
}

function Chips({ signals }: { signals: Record<string, number> }) {
  return (
    <div className="flex flex-wrap gap-1">
      {Object.entries(signals).map(([kind, n]) => (
        <span key={kind} className="text-[11px] px-1.5 py-0.5 rounded bg-bg-tertiary border border-border text-text-primary">
          {SIGNAL_LABELS[kind] ?? kind}{n > 1 ? ` ×${n}` : ''}
        </span>
      ))}
    </div>
  );
}

function ConversationTable({ rows, label }: { rows: ReviewConversation[]; label: string }) {
  if (!rows.length) return <p className="text-sm text-text-secondary">None this week.</p>;
  return (
    <table className="w-full text-sm" aria-label={label}>
      <thead>
        <tr className="text-left text-xs text-text-secondary border-b border-border">
          <th className="py-1.5 pr-3 font-normal">Conversation</th>
          <th className="py-1.5 pr-3 font-normal">User</th>
          <th className="py-1.5 pr-3 font-normal">Signals</th>
          <th className="py-1.5 font-normal text-right">Weight</th>
        </tr>
      </thead>
      <tbody>
        {rows.map(r => (
          <tr key={r.conv} className="border-b border-border/60 align-top">
            <td className="py-1.5 pr-3 font-mono text-xs text-text-primary">{r.conv}</td>
            <td className="py-1.5 pr-3 text-text-primary">{r.user}</td>
            <td className="py-1.5 pr-3"><Chips signals={r.signals} /></td>
            <td className="py-1.5 text-right text-text-secondary">{r.score}</td>
          </tr>
        ))}
      </tbody>
    </table>
  );
}

const CATEGORY_LABELS: Record<string, string> = {
  wrong_fact: 'wrong fact',
  fabricated_citation: 'invented citation',
  claimed_action: 'claimed action',
  incomplete_or_truncated: 'incomplete',
  tool_failure: 'tool failure',
  code_error: 'code error',
  instruction_not_followed: 'ignored instruction',
  file_or_attachment: 'file not used',
  wrong_language: 'wrong language',
  over_refusal_or_abstain: 'needless refusal',
  retrieval_miss: 'retrieval miss',
  rendering_or_format: 'formatting',
  latency_or_timeout: 'slow or timed out',
  context_lost: 'lost context',
  other: 'other',
};

const SEVERITY_CLASS: Record<string, string> = {
  high: 'border-warning text-text-primary',
  medium: 'border-border text-text-primary',
  low: 'border-border text-text-secondary',
};

function judgesLabel(r: ReviewFailure): string {
  const who = r.judges.map(j => (j === 'qwen' ? 'Qwen4' : 'Claude')).join(' + ');
  if (r.agreed === null) return who;
  return r.agreed ? `${who}, agree` : `${who}, differ`;
}

const rowId = (r: ReviewFailure) => r.id ?? `${r.conv}:${r.turn}`;

const ACTIONS: { action: ReviewAction; label: string; hint: string }[] = [
  { action: 'case', label: 'Test case', hint: 'Keep this failure as a test case for the future' },
  { action: 'fix', label: 'Fix', hint: 'A test case, plus a note from Claude on the cause and a proposed change' },
  { action: 'known', label: "Known / won't fix", hint: 'Accept it, with a reason; any test case is retired' },
  { action: 'wrong', label: 'Wrong finding', hint: "The judge was wrong; any test case is retired" },
];

const DECIDED_LABEL: Record<ReviewAction, string> = {
  case: 'test case',
  fix: 'fix (with a test case)',
  known: "known / won't fix",
  wrong: 'wrong finding',
};

function statusLabel(r: ReviewFailure): string {
  const ref = r.status_ref ? ` (decided ${r.status_ref})` : '';
  if (r.status === 'KNOWN') return `known kind${ref}`;
  if (r.status === 'RECURRING') return `recurring kind${ref}`;
  return 'new kind';
}

// What the decision worker has done, in words. null: nothing to show.
function stepLabel(decision: ReviewDecision | undefined, step: ReviewWorkerStep | undefined): string | null {
  if (!decision) return null;
  const caseStep = step && (step.decision_at == null || step.decision_at <= decision.at || step.step === 'retired');
  if (decision.action !== 'case' && decision.action !== 'fix') {
    return step?.step === 'retired' ? `Case ${step.case_id ?? ''} retired.` : null;
  }
  if (!step || !caseStep || (step.step === 'retired' && step.decision_at !== decision.at)) {
    return 'Waiting for the worker to draft a test case.';
  }
  const id = step.case_id ?? 'case';
  switch (step.step) {
    case 'drafted':
      return `Case ${id} drafted; replays 3 times in the next window (19:00 to 01:30, weekends).`;
    case 'baseline_deferred':
      return `Case ${id}: the stack was unreachable, replays again in the next window.`;
    case 'promoted':
      return `Case ${id} is in the case set; baseline ${step.passes ?? 0} of ${step.graded ?? step.runs ?? 3} passed.`;
    case 'baseline_failed':
      return `Case ${id}: replay failed (${step.detail ?? 'no detail'}). Decide "Test case" again to redraft.`;
    case 'rejected':
      return `No case: ${step.detail ?? 'the drafter rejected it'}. Decide "Test case" again to retry.`;
    case 'needs_attachment':
      return `No case: ${step.detail ?? 'an attachment is gone'}.`;
    case 'draft_failed':
      return `Drafting failed: ${step.detail ?? 'no detail'}.`;
    case 'retired':
      return `Case ${id} retired.`;
    default:
      return null;
  }
}

// The fix note's progress (a Fix decision); null once the note is there.
function noteLabel(decision: ReviewDecision | undefined, note: ReviewWorkerStep | undefined): string | null {
  if (decision?.action !== 'fix') return null;
  const fresh = note && (note.decision_at == null || note.decision_at >= decision.at);
  if (!note || !fresh) return 'Fix note: waiting for Claude to look into it (next worker pass, about 15 minutes).';
  if (note.step === 'note_waiting') return `Fix note on hold: ${note.detail ?? 'weekly budget reached'}.`;
  if (note.step === 'note_failed') return `No fix note: ${note.detail ?? 'no detail'}. Decide "Fix" again to retry.`;
  return null;
}

function checkLabel(c: { type: string; [k: string]: unknown }): string {
  const params = Object.entries(c).filter(([k]) => k !== 'type').map(([k, v]) => `${k}=${String(v)}`);
  return params.length ? `${c.type} (${params.join(', ')})` : c.type;
}

function Decide({ ids, name, week, decisions, step, note, onDecided }: {
  ids: string[];          // one finding, or a group's findings (its first is the one a case is drafted from)
  name: string;           // accessible name: the finding id, or the group's
  week: string;
  decisions: Record<string, ReviewDecision>;
  step?: ReviewWorkerStep;
  note?: ReviewWorkerStep;
  onDecided: (d: ReviewDecision[]) => void;
}) {
  const [busy, setBusy] = useState(false);
  const [askReason, setAskReason] = useState(false);
  const [reason, setReason] = useState('');
  const [askFacts, setAskFacts] = useState(false);
  const [facts, setFacts] = useState('');
  const [err, setErr] = useState<string | null>(null);
  const id = name;
  const mine = ids.map(i => decisions[i]).filter((d): d is ReviewDecision => !!d);
  // The group's decision when every member has the same one; otherwise the
  // buttons stay unpressed and the count says how far it got.
  const decision = mine.length === ids.length && mine.every(d => d.action === mine[0].action) ? decisions[ids[0]] : undefined;

  const decide = (action: ReviewAction, why?: string, truth?: string) => {
    setBusy(true);
    setErr(null);
    postReviewDecision(week, ids.length === 1 ? ids[0] : ids, action, why, truth)
      .then(d => {
        setAskReason(false);
        setReason('');
        setAskFacts(false);
        setFacts('');
        onDecided(d);
      })
      .catch(e => setErr(e instanceof Error ? e.message : String(e)))
      .finally(() => setBusy(false));
  };
  const progress = stepLabel(decision, step);
  const showCase = step && (step.checks?.length || step.rubric?.length)
    && (decision?.action === 'case' || decision?.action === 'fix');
  const noteProgress = noteLabel(decision, note);
  const showNote = note?.step === 'noted' && note.note && decision?.action === 'fix'
    && (note.decision_at == null || note.decision_at >= decision.at);

  return (
    <div className="mt-1.5 space-y-1">
      <div className="flex flex-wrap items-center gap-1.5" role="group" aria-label={`Decision for ${id}`}>
        {ACTIONS.map(a => (
          <button
            key={a.action}
            type="button"
            disabled={busy}
            aria-pressed={decision?.action === a.action}
            title={a.hint}
            onClick={() => (a.action === 'known' ? setAskReason(v => !v) : decide(a.action))}
            className={`text-[11px] px-2 py-0.5 rounded border ${decision?.action === a.action
              ? 'border-accent bg-accent/15 text-text-primary'
              : 'border-border bg-bg-tertiary text-text-secondary hover:text-text-primary'} disabled:opacity-50`}
          >
            {a.label}
          </button>
        ))}
        <button
          type="button"
          disabled={busy}
          aria-expanded={askFacts}
          title="Facts you checked yourself (for example by running the software); the drafter treats them as established"
          onClick={() => {
            if (!askFacts) setFacts(decision?.truth ?? '');
            setAskFacts(v => !v);
          }}
          className="text-[11px] px-2 py-0.5 rounded border border-dashed border-border bg-bg-tertiary text-text-secondary hover:text-text-primary disabled:opacity-50"
        >
          Verified facts
        </button>
        {decision ? (
          <span className="text-[11px] text-text-secondary">
            Decided: {DECIDED_LABEL[decision.action]}{decision.reason ? ` (${decision.reason})` : ''}
            {decision.truth ? ', with verified facts' : ''}
            {ids.length > 1 ? `, all ${ids.length}` : ''}
          </span>
        ) : mine.length ? (
          <span className="text-[11px] text-text-secondary">{mine.length} of {ids.length} decided, differently</span>
        ) : null}
      </div>
      {askReason && (
        <form
          className="flex flex-wrap items-center gap-1.5"
          onSubmit={e => {
            e.preventDefault();
            if (reason.trim()) decide('known', reason.trim());
          }}
        >
          <input
            aria-label={`Reason for ${id}`}
            value={reason}
            maxLength={500}
            onChange={e => setReason(e.target.value)}
            placeholder="Why: already tracked, expected behaviour, ..."
            className="flex-1 min-w-[12rem] px-2 py-0.5 text-xs bg-bg-tertiary border border-border rounded text-text-primary"
          />
          <button type="submit" disabled={busy || !reason.trim()}
            className="text-[11px] px-2 py-0.5 rounded border border-border bg-bg-tertiary text-text-primary disabled:opacity-50">
            Save
          </button>
        </form>
      )}
      {askFacts && (
        <div className="space-y-1">
          <textarea
            aria-label={`Verified facts for ${id}`}
            value={facts}
            maxLength={8000}
            rows={6}
            onChange={e => setFacts(e.target.value)}
            placeholder="What you verified and how, the likely real cause, and any guidance on the case's shape (a shorter variant, rubric points)"
            className="w-full px-2 py-1 text-xs bg-bg-tertiary border border-border rounded text-text-primary"
          />
          <div className="flex flex-wrap items-center gap-1.5">
            {(['case', 'fix'] as const).map(action => (
              <button key={action} type="button" disabled={busy || !facts.trim()}
                onClick={() => decide(action, undefined, facts.trim())}
                className="text-[11px] px-2 py-0.5 rounded border border-border bg-bg-tertiary text-text-primary disabled:opacity-50">
                {action === 'case' ? 'Save as Test case' : 'Save as Fix'}
              </button>
            ))}
            <span className="text-[11px] text-text-secondary">
              {facts.length} / 8000. Saving redrafts the case. Deciding again without facts drops them.
            </span>
          </div>
        </div>
      )}
      {err && <p className="text-xs text-error" role="alert">{err}</p>}
      {progress && <p className="text-xs text-text-secondary" aria-label={`Progress for ${id}`}>{progress}</p>}
      {showCase ? (
        <details className="text-xs text-text-secondary">
          <summary className="cursor-pointer">Case {step.case_id}: {step.tier} {step.category}, checks and rubric</summary>
          {step.checks?.length ? <p>Checks: {step.checks.map(checkLabel).join('; ')}</p> : null}
          {step.rubric?.length ? (
            <ul className="list-disc pl-5">{step.rubric.map(c => <li key={c}>{c}</li>)}</ul>
          ) : null}
        </details>
      ) : null}
      {noteProgress && <p className="text-xs text-text-secondary" aria-label={`Fix note progress for ${id}`}>{noteProgress}</p>}
      {showNote && note?.note ? <FixNote note={note.note} step={note} name={id} /> : null}
    </div>
  );
}

const NOTE_KIND: Record<ReviewFixNote['kind'], string> = {
  harness_fix: 'harness fix',
  model_limit: "the model's own limit",
  not_a_bug: 'not a bug',
  unclear: 'unclear',
};

function FixNote({ note, step, name }: { note: ReviewFixNote; step: ReviewWorkerStep; name: string }) {
  return (
    <section className="mt-1 rounded border border-border bg-bg-tertiary p-2 text-xs text-text-secondary space-y-1"
      aria-label={`Fix note for ${name}`}>
      <p className="text-text-primary">
        <span className="font-medium">Claude's note</span> ({NOTE_KIND[note.kind]}, {note.confidence} confidence
        {note.hands_off ? ', in a hands-off area' : ''}{note.measurable_by_replay ? '' : ', not measurable by replay'}):{' '}
        {note.summary}
      </p>
      <details>
        <summary className="cursor-pointer">Cause, change, tests and risk</summary>
        <div className="space-y-1 mt-1">
          <p><span className="text-text-primary">Cause:</span> {note.cause}</p>
          {note.locations.length ? (
            <ul className="list-disc pl-5">
              {note.locations.map(l => (
                <li key={`${l.path}:${l.line}`}><span className="font-mono">{l.path}:{l.line}</span> {l.why}</li>
              ))}
            </ul>
          ) : null}
          {note.change ? <p><span className="text-text-primary">Change:</span> {note.change}</p> : null}
          {note.tests.length ? <p><span className="text-text-primary">Tests:</span> {note.tests.join('; ')}</p> : null}
          {note.cases.length ? <p><span className="text-text-primary">Cases that should then pass:</span> {note.cases.join(', ')}</p> : null}
          <p><span className="text-text-primary">Risk:</span> {note.risk}</p>
          <p>
            Read against commit <span className="font-mono">{step.commit ?? 'unknown'}</span>
            {step.cost_usd != null ? `, $${step.cost_usd.toFixed(2)}` : ''}{step.turns ? `, ${step.turns} steps` : ''}.
          </p>
        </div>
      </details>
    </section>
  );
}

function JudgeKept({ judges }: { judges: Record<string, ReviewJudgeScore> }) {
  const parts = Object.entries(judges)
    .filter(([, s]) => s.kept + s.wrong > 0)
    .map(([j, s]) => `${j === 'qwen' ? 'Qwen4' : j === 'claude' ? 'Claude' : j} ${s.kept} of ${s.kept + s.wrong}`);
  if (!parts.length) return null;
  return (
    <p className="text-xs text-text-secondary">
      Your decisions so far, findings kept (test case or fix) per judge: {parts.join(', ')}.
    </p>
  );
}

function justifiedLabel(j: ReviewFailure['justified']): string {
  return j === 'no_complaint' ? '' : j === 'yes' ? 'complaint justified' : j === 'partly' ? 'complaint partly justified' : 'complaint not justified';
}

// One conversation, one kind of failure: a long conversation repeats the same
// failure turn after turn, so the tab shows it once with one set of buttons.
// Rows come sorted worst first, so a group's first row is its worst and is
// the one a test case is drafted from.
function groupRows(rows: ReviewFailure[]): { key: string; rows: ReviewFailure[] }[] {
  const groups = new Map<string, ReviewFailure[]>();
  for (const r of rows) {
    const key = `${r.conv}/${r.category}`;
    groups.set(key, [...(groups.get(key) ?? []), r]);
  }
  return [...groups].map(([key, rs]) => ({ key, rows: rs }));
}

function FailureRow({ r, group }: { r: ReviewFailure; group?: ReviewFailure[] }) {
  const turns = group ? [...group.map(g => g.turn)].sort((a, b) => a - b) : null;
  return (
    <>
      <div className="flex flex-wrap items-center gap-x-2 gap-y-1 text-xs text-text-secondary">
        <span className="font-medium text-text-primary uppercase">{r.severity}</span>
        <span className="text-text-primary">{CATEGORY_LABELS[r.category] ?? r.category}</span>
        <span className="font-mono">{r.conv}</span>
        {turns ? (
          <span>{r.user}, {turns.length} turns ({turns.length > 8 ? `${turns.slice(0, 8).join(', ')}, ...` : turns.join(', ')})</span>
        ) : (
          <span>{r.user}, turn {r.turn}</span>
        )}
        <span>{judgesLabel(r)}</span>
        {justifiedLabel(r.justified) && <span>{justifiedLabel(r.justified)}</span>}
        <span>{statusLabel(r)}</span>
      </div>
      <p className="text-sm text-text-primary">{group ? `Worst (turn ${r.turn}): ` : ''}{r.summary}</p>
      <p className="text-xs text-text-secondary">Expected: {r.expected}</p>
    </>
  );
}

function TriageSection({ triage, week, decisions, actions, notes, judges, onDecided }: {
  triage: ReviewTriage | null | undefined;
  week: string | null;
  decisions: Record<string, ReviewDecision>;
  actions: Record<string, ReviewWorkerStep>;
  notes: Record<string, ReviewWorkerStep>;
  judges: Record<string, ReviewJudgeScore>;
  onDecided: (d: ReviewDecision[]) => void;
}) {
  const [undecidedOnly, setUndecidedOnly] = useState(false);
  if (!triage) {
    return <p className="text-sm text-text-secondary">This week was not judged (counted only).</p>;
  }
  if (triage.skipped) {
    return <p className="text-sm text-text-secondary">Judging was skipped: {triage.skipped}.</p>;
  }
  const cats = Object.entries(triage.by_category).sort((a, b) => b[1] - a[1]).map(([name, n]) => ({ name: CATEGORY_LABELS[name] ?? name, n }));
  const decided = triage.rows.filter(r => decisions[rowId(r)]).length;
  const shown = undecidedOnly ? triage.rows.filter(r => !decisions[rowId(r)]) : triage.rows;
  return (
    <div className="space-y-3">
      <p className="text-xs text-text-secondary">
        {triage.packets} flagged conversations judged by {triage.qwen_model ?? 'Qwen4'}; Claude judged {triage.claude_judged} again
        {triage.claude_available === false ? ' (second judge off: no key)' : ''}
        {triage.judge_agreement != null ? `, agreeing on ${Math.round(triage.judge_agreement * 100)}% of the failures both looked at` : ''}
        {triage.claude_cost_usd ? `, $${triage.claude_cost_usd.toFixed(2)}` : ''}. Paraphrases, never quotes.
      </p>
      {triage.rows.length ? (
        <>
          {cats.length > 1 && (
            <ChartCard title={`Failures by kind in ${week ?? ''}`}>
              <ResponsiveContainer width="100%" height="100%">
                <BarChart data={cats} layout="vertical" margin={{ left: 24 }}>
                  <CartesianGrid stroke={GRID} strokeDasharray="3 3" />
                  <XAxis type="number" stroke={AXIS} fontSize={11} allowDecimals={false} />
                  <YAxis type="category" dataKey="name" stroke={AXIS} fontSize={11} width={130} />
                  <Tooltip contentStyle={TOOLTIP_STYLE} labelStyle={TOOLTIP_LABEL_STYLE} />
                  <Bar dataKey="n" name="Failures" fill={seriesColor(7)} />
                </BarChart>
              </ResponsiveContainer>
            </ChartCard>
          )}
          <div className="flex flex-wrap items-center gap-3 text-xs text-text-secondary">
            <span>{decided} of {triage.rows.length} decided</span>
            <label className="flex items-center gap-1 cursor-pointer">
              <input type="checkbox" checked={undecidedOnly} onChange={e => setUndecidedOnly(e.target.checked)} />
              Undecided only
            </label>
          </div>
          <JudgeKept judges={judges} />
          {!shown.length && <p className="text-sm text-text-secondary">Every failure this week has a decision.</p>}
          <ul className="space-y-2" aria-label="Judged failures">
            {groupRows(shown).map(g => (g.rows.length === 1 ? (
              <li key={g.key} className={`border-l-2 pl-3 py-1 ${SEVERITY_CLASS[g.rows[0].severity] ?? ''}`}>
                <FailureRow r={g.rows[0]} />
                {week && (
                  <Decide ids={[rowId(g.rows[0])]} name={rowId(g.rows[0])} week={week} decisions={decisions}
                    step={actions[rowId(g.rows[0])]} note={notes[rowId(g.rows[0])]} onDecided={onDecided} />
                )}
              </li>
            ) : (
              <li key={g.key} className={`border-l-2 pl-3 py-1 ${SEVERITY_CLASS[g.rows[0].severity] ?? ''}`}
                aria-label={`${g.rows.length} failures: ${CATEGORY_LABELS[g.rows[0].category] ?? g.rows[0].category} in ${g.rows[0].conv}`}>
                <FailureRow r={g.rows[0]} group={g.rows} />
                {week && (
                  <Decide ids={g.rows.map(rowId)} name={g.key} week={week} decisions={decisions}
                    step={actions[rowId(g.rows[0])]} note={notes[rowId(g.rows[0])]} onDecided={onDecided} />
                )}
                <details className="mt-1 text-xs text-text-secondary">
                  <summary className="cursor-pointer">Each of the {g.rows.length} failures, to decide one alone</summary>
                  <ul className="space-y-2 mt-1">
                    {g.rows.map(r => (
                      <li key={rowId(r)} className="border-l border-border pl-3 py-1">
                        <FailureRow r={r} />
                        {week && (
                          <Decide ids={[rowId(r)]} name={rowId(r)} week={week} decisions={decisions}
                            step={actions[rowId(r)]} note={notes[rowId(r)]} onDecided={onDecided} />
                        )}
                      </li>
                    ))}
                  </ul>
                </details>
              </li>
            )))}
          </ul>
        </>
      ) : (
        <p className="text-sm text-text-secondary">The judges found no failures in this week's flagged conversations.</p>
      )}
    </div>
  );
}

export function ReviewTab({ initialWeek }: { initialWeek?: string }) {
  const [weeks, setWeeks] = useState<ReviewWeekSummary[] | null>(null);
  const [judges, setJudges] = useState<Record<string, ReviewJudgeScore>>({});
  const [selected, setSelected] = useState<string | null>(null);
  // Keyed by week, so a switch shows Loading until that week's data is here.
  const [loaded, setLoaded] = useState<ReviewWeek | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [reloadKey, setReloadKey] = useState(0);

  useEffect(() => {
    let alive = true;
    fetchReviewWeeks()
      .then(({ weeks: ws, judges: js }) => {
        if (!alive) return;
        setWeeks(ws);
        setJudges(js);
        setError(null);
        setSelected(prev => {
          if (prev && ws.some(w => w.week === prev)) return prev;
          if (initialWeek && ws.some(w => w.week === initialWeek)) return initialWeek;
          return ws.length ? ws[ws.length - 1].week : null;
        });
      })
      .catch(e => alive && setError(e instanceof Error ? e.message : String(e)));
    return () => { alive = false; };
  }, [initialWeek, reloadKey]);

  useEffect(() => {
    if (!selected) return;
    let alive = true;
    fetchReviewWeek(selected)
      .then(d => alive && setLoaded(d))
      .catch(e => alive && setError(e instanceof Error ? e.message : String(e)));
    return () => { alive = false; };
  }, [selected]);

  const detail = loaded && loaded.week === selected ? loaded : null;
  // A decision shows at once; the week list (undecided counts, per-judge
  // kept) is fetched again.
  const onDecided = (ds: ReviewDecision[]) => {
    const add = Object.fromEntries(ds.map(d => [d.finding, d]));
    setLoaded(cur => (cur ? { ...cur, decisions: { ...(cur.decisions ?? {}), ...add } } : cur));
    setReloadKey(k => k + 1);
  };
  const trend = useMemo(() => (weeks ?? []).map(w => ({ week: w.week, ...w.real, failures: w.failures ?? null })), [weeks]);
  const idx = weeks?.findIndex(w => w.week === selected) ?? -1;
  const prev = idx > 0 && weeks ? weeks[idx - 1].real : null;

  const tools = useMemo(() => {
    const t = detail?.real.tools ?? {};
    return Object.entries(t)
      .filter(([, s]) => s.failed > 0)
      .sort((a, b) => b[1].failed - a[1].failed)
      .slice(0, 10)
      .map(([name, s]) => ({ name, failed: s.failed, ok: s.calls - s.failed }));
  }, [detail]);
  const classes = useMemo(
    () => Object.entries(detail?.real.failure_classes ?? {}).map(([name, n]) => ({ name, n })),
    [detail],
  );
  const convs = detail?.conversations ?? [];

  if (error && !weeks) return <ErrorNotice message={error} onRetry={() => setReloadKey(k => k + 1)} className="my-8" />;
  if (!weeks) return <div className="text-center text-text-secondary text-sm py-12">Loading...</div>;
  if (!weeks.length) {
    return (
      <p className="text-sm text-text-secondary py-8">
        No review yet. The job runs on the cluster every Monday at 00:15 and covers the week just ended.
      </p>
    );
  }

  const cur = weeks[idx]?.real;
  return (
    <div className="space-y-6">
      <div className="flex flex-wrap items-center gap-3">
        <label className="text-sm text-text-secondary" htmlFor="review-week">Week</label>
        <select
          id="review-week"
          value={selected ?? ''}
          onChange={e => setSelected(e.target.value)}
          className="px-2 py-1 bg-bg-tertiary border border-border rounded text-sm text-text-primary"
        >
          {[...weeks].reverse().map(w => (
            <option key={w.week} value={w.week}>
              {w.week}{w.regressions.length ? ' (regressions)' : ''}{w.undecided ? ` (${w.undecided} undecided)` : ''}
            </option>
          ))}
        </select>
        {detail?.window && (
          <span className="text-xs text-text-secondary">
            {detail.window.start} to {detail.window.end}, Europe/Berlin. Real users; browser chats only.
          </span>
        )}
      </div>

      {error && <ErrorNotice message={error} onRetry={() => setReloadKey(k => k + 1)} />}

      {weeks[idx]?.regressions.length ? (
        <div className="border border-warning/50 bg-warning/10 rounded-lg px-4 py-3" role="status">
          <h3 className="text-sm font-medium text-text-primary mb-1">Regressions against last week</h3>
          <ul className="list-disc pl-5 text-sm text-text-primary">
            {weeks[idx].regressions.map(r => <li key={r}>{r}</li>)}
          </ul>
        </div>
      ) : null}

      {cur && (
        <div className="grid grid-cols-2 sm:grid-cols-4 gap-3">
          {TILES.map(t => (
            <div key={t.key} className="bg-bg-secondary border border-border rounded-lg px-3 py-2">
              <div className="text-xl font-semibold text-text-primary">{t.format(cur[t.key])}</div>
              <div className="text-xs text-text-secondary">{t.label}</div>
              <Delta cur={cur[t.key]} prev={prev?.[t.key]} tile={t} />
            </div>
          ))}
        </div>
      )}

      <section>
        <h2 className="text-base font-medium text-text-primary mb-3">Trends</h2>
        <div className="grid grid-cols-1 lg:grid-cols-2 gap-3">
          <ChartCard title="Activity per week">
            <ResponsiveContainer width="100%" height="100%">
              <BarChart data={trend}>
                <CartesianGrid stroke={GRID} strokeDasharray="3 3" />
                <XAxis dataKey="week" tickFormatter={shortWeek} stroke={AXIS} fontSize={11} />
                <YAxis stroke={AXIS} fontSize={11} allowDecimals={false} />
                <Tooltip contentStyle={TOOLTIP_STYLE} labelStyle={TOOLTIP_LABEL_STYLE} />
                <Legend wrapperStyle={LEGEND_STYLE} />
                {selected && <ReferenceLine x={selected} stroke={AXIS} strokeDasharray="4 2" />}
                <Bar dataKey="user_turns" name="User turns" fill={seriesColor(0)} />
                <Bar dataKey="users" name="Users" fill={seriesColor(1)} />
              </BarChart>
            </ResponsiveContainer>
          </ChartCard>
          <ChartCard title="Failure rates">
            <ResponsiveContainer width="100%" height="100%">
              <LineChart data={trend}>
                <CartesianGrid stroke={GRID} strokeDasharray="3 3" />
                <XAxis dataKey="week" tickFormatter={shortWeek} stroke={AXIS} fontSize={11} />
                <YAxis stroke={AXIS} fontSize={11} tickFormatter={v => `${Math.round(v * 100)}%`} />
                <Tooltip contentStyle={TOOLTIP_STYLE} labelStyle={TOOLTIP_LABEL_STYLE} formatter={v => pct(v as number)} />
                <Legend wrapperStyle={LEGEND_STYLE} />
                {selected && <ReferenceLine x={selected} stroke={AXIS} strokeDasharray="4 2" />}
                <Line dataKey="tool_fail_rate" name="Tool calls failed" stroke={seriesColor(2)} dot={false} connectNulls />
                <Line dataKey="marker_rate" name="Replies with an error marker" stroke={seriesColor(3)} dot={false} connectNulls />
              </LineChart>
            </ResponsiveContainer>
          </ChartCard>
          <ChartCard title="Turn time (seconds)">
            <ResponsiveContainer width="100%" height="100%">
              <LineChart data={trend}>
                <CartesianGrid stroke={GRID} strokeDasharray="3 3" />
                <XAxis dataKey="week" tickFormatter={shortWeek} stroke={AXIS} fontSize={11} />
                <YAxis stroke={AXIS} fontSize={11} />
                <Tooltip contentStyle={TOOLTIP_STYLE} labelStyle={TOOLTIP_LABEL_STYLE} formatter={v => secs(v as number)} />
                <Legend wrapperStyle={LEGEND_STYLE} />
                {selected && <ReferenceLine x={selected} stroke={AXIS} strokeDasharray="4 2" />}
                <Line dataKey="latency_p50_s" name="p50" stroke={seriesColor(4)} dot={false} connectNulls />
                <Line dataKey="latency_p90_s" name="p90" stroke={seriesColor(5)} dot={false} connectNulls />
              </LineChart>
            </ResponsiveContainer>
          </ChartCard>
          <ChartCard title="Quality signals per week">
            <ResponsiveContainer width="100%" height="100%">
              <BarChart data={trend}>
                <CartesianGrid stroke={GRID} strokeDasharray="3 3" />
                <XAxis dataKey="week" tickFormatter={shortWeek} stroke={AXIS} fontSize={11} />
                <YAxis stroke={AXIS} fontSize={11} allowDecimals={false} />
                <Tooltip contentStyle={TOOLTIP_STYLE} labelStyle={TOOLTIP_LABEL_STYLE} />
                <Legend wrapperStyle={LEGEND_STYLE} />
                {selected && <ReferenceLine x={selected} stroke={AXIS} strokeDasharray="4 2" />}
                <Bar dataKey="failures" name="Judged failures" fill={seriesColor(11)} />
                <Bar dataKey="complaint_candidates" name="Complaint candidates" stackId="q" fill={seriesColor(6)} />
                <Bar dataKey="claimed_action_notes" name="Claimed actions" stackId="q" fill={seriesColor(7)} />
                <Bar dataKey="wrong_language" name="Wrong language" stackId="q" fill={seriesColor(8)} />
                <Bar dataKey="cjk_leaks" name="CJK characters" stackId="q" fill={seriesColor(9)} />
                <Bar dataKey="abandoned_after_failure" name="Abandoned after a failure" stackId="q" fill={seriesColor(10)} />
              </BarChart>
            </ResponsiveContainer>
          </ChartCard>
        </div>
      </section>

      <section>
        <h2 className="text-base font-medium text-text-primary mb-3">Tools in {selected}</h2>
        {!detail ? (
          <div className="text-sm text-text-secondary">Loading...</div>
        ) : tools.length ? (
          <div className="grid grid-cols-1 lg:grid-cols-2 gap-3">
            <ChartCard title="Calls per tool, failed and succeeded">
              <ResponsiveContainer width="100%" height="100%">
                <BarChart data={tools} layout="vertical" margin={{ left: 24 }}>
                  <CartesianGrid stroke={GRID} strokeDasharray="3 3" />
                  <XAxis type="number" stroke={AXIS} fontSize={11} allowDecimals={false} />
                  <YAxis type="category" dataKey="name" stroke={AXIS} fontSize={11} width={110} />
                  <Tooltip contentStyle={TOOLTIP_STYLE} labelStyle={TOOLTIP_LABEL_STYLE} />
                  <Legend wrapperStyle={LEGEND_STYLE} />
                  <Bar dataKey="failed" name="Failed" stackId="t" fill={seriesColor(3)} />
                  <Bar dataKey="ok" name="Succeeded" stackId="t" fill={seriesColor(4)} />
                </BarChart>
              </ResponsiveContainer>
            </ChartCard>
            <ChartCard title="Why calls failed">
              <ResponsiveContainer width="100%" height="100%">
                <BarChart data={classes} layout="vertical" margin={{ left: 24 }}>
                  <CartesianGrid stroke={GRID} strokeDasharray="3 3" />
                  <XAxis type="number" stroke={AXIS} fontSize={11} allowDecimals={false} />
                  <YAxis type="category" dataKey="name" stroke={AXIS} fontSize={11} width={140} />
                  <Tooltip contentStyle={TOOLTIP_STYLE} labelStyle={TOOLTIP_LABEL_STYLE} />
                  <Bar dataKey="n" name="Calls" fill={seriesColor(2)} />
                </BarChart>
              </ResponsiveContainer>
            </ChartCard>
          </div>
        ) : (
          <p className="text-sm text-text-secondary">{detail.real.tool_calls ?? 0} tool calls, none failed.</p>
        )}
      </section>

      <section>
        <h2 className="text-base font-medium text-text-primary mb-1">Judged failures</h2>
        {detail ? (
          <TriageSection
            triage={detail.triage}
            week={selected}
            decisions={detail.decisions ?? {}}
            actions={detail.actions ?? {}}
            notes={detail.notes ?? {}}
            judges={judges}
            onDecided={onDecided}
          />
        ) : <div className="text-sm text-text-secondary">Loading...</div>}
      </section>

      <section>
        <h2 className="text-base font-medium text-text-primary mb-1">Conversations to look at</h2>
        <p className="text-xs text-text-secondary mb-3">
          Ranked by signal weight. Complaint candidates are word matches, not yet judged. The conversations
          themselves stay on the cluster (reviews/{selected}/packets).
        </p>
        {detail && <ConversationTable rows={convs.filter(c => c.stratum === 'real')} label="Conversations to look at" />}
      </section>

      {detail && (
        <details className="bg-bg-secondary border border-border rounded-lg px-4 py-3">
          <summary className="text-sm text-text-primary cursor-pointer">
            Admin accounts (test traffic, data quality unknown)
          </summary>
          <p className="text-xs text-text-secondary mt-2 mb-3">
            Not in the numbers above and never a regression. Listed only for hard signals.
            {' '}{detail.admin.conversations ?? 0} conversations, {detail.admin.replies ?? 0} replies,
            {' '}tool failures {pct(detail.admin.tool_fail_rate)}. Eval accounts excluded:
            {' '}{detail.harness.conversations ?? 0} conversations.
          </p>
          <ConversationTable rows={convs.filter(c => c.stratum === 'admin')} label="Admin conversations" />
        </details>
      )}
    </div>
  );
}
