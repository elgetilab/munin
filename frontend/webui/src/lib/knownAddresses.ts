/**
 * Where an address in a reply comes from, so a link the model made up is not
 * opened with one click. The text of an answer can be steered by a file or a web
 * page, and an address can carry data in it.
 *
 * Same rule as the server's `_record_tool_result_urls` (chat_service.py): the
 * user's own messages and what tools found count. The assistant's prose, failed
 * calls, a call's own arguments and tools that return the model's own text do
 * not. Unknown is the safe answer: it only means the user is asked.
 */
import { EMBEDDED, isInsideApp } from './base';
import { SITE_HOME, AUTH_BASE, CHAT_URL, DOCS_URL, SEARCH_URL, UPLOAD_URL } from './urls';
import type { Message, ToolCall } from './types';
import type { ResearchEvent } from '../stores/deepResearchStore';

export type AddressOrigin = 'known' | 'file' | 'unknown';

// Keep in step with _MODEL_TEXT in backend/retrieval/tool_traits.py. An
// extension's tool marks its results with `model_text` instead.
const MODEL_TEXT_TOOLS = new Set([
  'run_python', 'edit_python', 'compute', 'calculate', 'compile_latex',
  'create_artifact', 'update_artifact', 'read_artifact', 'list_artifacts',
  'save_artifact_to_documents', 'llm_summarize', 'recall',
  'search_past_conversations', 'set_plan', 'update_plan_item',
]);
const FILE_TOOLS = new Set(['search_user_docs', 'view_attachment', 'transcribe_equation']);

// The address is an identifier here, so there is no room for anything else.
const PAPER_LINKS = [
  /^https?:\/\/(dx\.)?doi\.org\/10\.\d{4,9}\/[^?#]+$/i,
  /^https?:\/\/(www\.)?arxiv\.org\/(abs|pdf)\/[\w.\-/]{5,30}$/i,
  /^https?:\/\/pubmed\.ncbi\.nlm\.nih\.gov\/\d{1,9}\/?$/i,
  /^https?:\/\/(pmc\.ncbi\.nlm\.nih\.gov|www\.ncbi\.nlm\.nih\.gov\/pmc)\/articles\/PMC\d{1,9}\/?$/i,
];

/** One spelling per address: parsed, without a trailing slash. */
function normal(address: string): string | null {
  try {
    const url = new URL(address);
    return /^https?:$/.test(url.protocol) ? url.href.replace(/\/$/, '') : null;
  } catch {
    return null;
  }
}

function collect(value: unknown, into: Set<string>): void {
  if (typeof value === 'string') {
    const add = (s: string) => { const n = normal(s); if (n) into.add(n); };
    if (/^https?:\/\/\S+$/i.test(value)) add(value);   // a whole field, brackets and all
    for (const m of value.match(/https?:\/\/[^\s)<>"'\]]+/gi) ?? []) add(m.replace(/[.,;:!?]+$/, ''));
  } else if (Array.isArray(value)) {
    value.forEach(v => collect(v, into));
  } else if (value && typeof value === 'object') {
    Object.values(value).forEach(v => collect(v, into));
  }
}

/**
 * Munin's own pages, on whichever hosts this install uses. On an address shared with
 * a host application only what is under Munin's path: the rest of the site is the
 * host's, where a click or an image can do something in the user's name.
 */
export function isOwnAddress(address: string): boolean {
  if (EMBEDDED) return isInsideApp(address);
  try {
    const origin = new URL(address, window.location.origin).origin;
    return [window.location.origin, SITE_HOME, AUTH_BASE, CHAT_URL, DOCS_URL, SEARCH_URL, UPLOAD_URL]
      .some(own => { try { return new URL(own).origin === origin; } catch { return false; } });
  } catch {
    return false;
  }
}

/** Only this app's own server may be asked for an image without a click. The same rule in a host. */
export function isOwnImage(src: string): boolean {
  if (EMBEDDED) return isInsideApp(src);
  try {
    return new URL(src, window.location.origin).origin === window.location.origin;
  } catch {
    return false;
  }
}

export function addressOrigin(
  address: string,
  messages: Message[],
  toolCalls: ToolCall[] = [],
  researchEvents: ResearchEvent[] = [],
): AddressOrigin {
  const target = normal(address);
  if (!target) return 'unknown';
  if (isOwnAddress(address) || PAPER_LINKS.some(re => re.test(address))) return 'known';
  const found = new Set<string>();
  const inFiles = new Set<string>();
  const addCall = (call: ToolCall) => {
    const result = call.result as Record<string, unknown> | null | undefined;
    if (!result || MODEL_TEXT_TOOLS.has(call.name) || (typeof result === 'object' && (result.error || result.model_text === true))) return;
    const urls = new Set<string>();
    const asked = new Set<string>();
    collect(result, urls);
    collect(call.arguments, asked);
    const fromFile = FILE_TOOLS.has(call.name)
      || (call.name === 'source' && JSON.stringify(call.arguments ?? {}).includes('"document_id"'));
    urls.forEach(u => { if (!asked.has(u)) (fromFile ? inFiles : found).add(u); });
  };
  for (const m of messages) {
    if (m.role === 'user') collect(m.content, found);
    m.tool_calls?.forEach(addCall);
    collect(m.rag_context, found);
  }
  toolCalls.forEach(addCall);
  // Only the pages a research job read; its notes and plan are the model's text.
  for (const e of researchEvents) {
    if (e.type === 'tool_result' && e.outcome === 'resolved') collect((e.ref as { url?: unknown } | null)?.url, found);
  }
  return found.has(target) ? 'known' : inFiles.has(target) ? 'file' : 'unknown';
}
