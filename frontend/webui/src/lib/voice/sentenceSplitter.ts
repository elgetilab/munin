/**
 * Cuts streamed markdown into sentences that can be spoken one at a time, so
 * the first sentence goes to text-to-speech while the rest is still arriving.
 *
 *   const splitter = new SentenceSplitter();
 *   for (const token of stream) for (const s of splitter.push(token)) speak(s);
 *   for (const s of splitter.flush()) speak(s);
 *
 * A sentence ends at . ! ? or ... followed by a space and a capital letter, or
 * at a line break. It does not end after abbreviations (z. B., d. h., usw.,
 * e.g., et al., Dr.), inside numbers (3.14), after a list number ("1. ") or a
 * German date ("3. Mai"). A code fence or a table is held back until it is
 * complete and then goes out as one piece, cut down to its first lines: the
 * server replaces code and tables with a line pointing to the chat, so only
 * enough of them to be recognised is sent.
 */

// Most a piece of text may hold before it is cut at a comma or space. The
// speak endpoint takes up to 1000 characters.
export const MAX_CHUNK = 600;

// Lowercase, without the final dot. Single letters ("z", "B", initials) and
// dotted forms ("e.g", "z.B") are recognised by shape instead.
const ABBREVIATIONS = new Set([
  // German
  'usw', 'bzw', 'ca', 'vgl', 'evtl', 'ggf', 'inkl', 'bzgl', 'sog', 'nr', 'abb', 'tab',
  'gl', 'hr', 'jh', 'mio', 'mrd', 'dt', 'engl', 'lat', 'str', 'ff',
  // English
  'al', 'dr', 'prof', 'mr', 'mrs', 'ms', 'st', 'jr', 'sr', 'vs', 'etc', 'no', 'fig', 'figs',
  'eq', 'eqs', 'approx', 'cf', 'vol', 'pp', 'resp', 'ref', 'refs', 'sp', 'spp', 'ed', 'eds',
]);

const GERMAN_MONTH = /^(januar|februar|märz|april|mai|juni|juli|august|september|oktober|november|dezember|jan|feb|mär|apr|jun|jul|aug|sep|sept|okt|nov|dez)\b/i;

// What may close a sentence after its punctuation: quotes, brackets, emphasis.
const CLOSERS = new Set([')', ']', '"', "'", '”', '’', '»', '*', '_', '`']);
const TERMINAL = new Set(['.', '!', '?', '…']);

const FENCE = /^ {0,3}(`{3,}|~{3,})/;
const TABLE_ROW = /^\s*\|/;

const WAIT = -1;
const NO = 0;

export class SentenceSplitter {
  private buffer = '';

  /** Adds streamed text; returns the sentences it completed. */
  push(text: string): string[] {
    this.buffer += text;
    return this.drain(false);
  }

  /** The stream ended: returns everything still held. */
  flush(): string[] {
    const out = this.drain(true);
    const rest = this.buffer;
    this.buffer = '';
    return [...out, ...finish(rest)];
  }

  reset(): void {
    this.buffer = '';
  }

  private drain(final: boolean): string[] {
    const out: string[] = [];
    for (;;) {
      const cut = findBoundary(this.buffer, final);
      if (cut <= 0) break;
      out.push(...finish(this.buffer.slice(0, cut)));
      this.buffer = this.buffer.slice(cut);
    }
    // A run-on with no end in sight is cut at a comma or space, so a long
    // sentence does not hold up speech.
    if (!final && this.buffer.length > MAX_CHUNK && !isBlockStart(this.buffer)) {
      const cut = softCut(this.buffer, MAX_CHUNK);
      out.push(...finish(this.buffer.slice(0, cut)));
      this.buffer = this.buffer.slice(cut);
    }
    return out;
  }
}

/** Splits a whole text at once (read aloud). */
export function splitSentences(text: string): string[] {
  const splitter = new SentenceSplitter();
  return [...splitter.push(text), ...splitter.flush()];
}

function isBlockStart(text: string): boolean {
  const first = text.replace(/^\s*\n/, '');
  return FENCE.test(first) || TABLE_ROW.test(first);
}

/** End index of the first complete piece in `buf`, or WAIT (-1) when there is none yet. */
function findBoundary(buf: string, final: boolean): number {
  let lineStart = 0;
  let tableRow = false;
  for (let i = 0; i < buf.length; i++) {
    if (i === lineStart) {
      const fence = FENCE.exec(buf.slice(i));
      if (fence) return fenceEnd(buf, i, fence[1], final);
      // Whether this line is a table row; wait to see its first character.
      const line = buf.slice(i).split('\n', 1)[0];
      const first = /\S/.exec(line);
      if (!first && i + line.length >= buf.length) return WAIT;
      tableRow = first !== null && line[first.index] === '|';
    }
    const c = buf[i];
    if (c === '\n') {
      if (tableRow) {
        // A table goes out whole: wait for the line after it.
        const next = buf.slice(i + 1);
        if (next.trim() === '' && !final && !next.includes('\n')) return WAIT;
        if (TABLE_ROW.test(next)) {
          lineStart = i + 1;
          continue;
        }
        return i + 1;
      }
      if (buf.slice(0, i).trim() === '') {
        lineStart = i + 1;
        continue;
      }
      return i + 1;
    }
    if (!tableRow && TERMINAL.has(c)) {
      const end = sentenceEnd(buf, i, final);
      if (end !== NO) return end;
    }
  }
  return WAIT;
}

/** The end of the fenced block opened at `start`, or WAIT while it is still open. */
function fenceEnd(buf: string, start: number, marker: string, final: boolean): number {
  const openEnd = buf.indexOf('\n', start);
  if (openEnd < 0) return final ? buf.length : WAIT;
  const close = new RegExp(`\\n {0,3}${marker[0]}{${marker.length},}[ \\t]*(\\n|$)`, 'g');
  close.lastIndex = openEnd;
  const m = close.exec(buf);
  if (!m) return final ? buf.length : WAIT;
  return m.index + m[0].length;
}

/** For the terminal mark at `i`: where its sentence ends, NO when it does not end one, or WAIT. */
function sentenceEnd(buf: string, i: number, final: boolean): number {
  let j = i + 1;
  while (j < buf.length && TERMINAL.has(buf[j])) j++;
  const marks = j;
  while (j < buf.length && CLOSERS.has(buf[j])) j++;
  if (j >= buf.length) return final ? j : WAIT;
  if (!/\s/.test(buf[j])) return NO;
  let k = j;
  while (k < buf.length && (buf[k] === ' ' || buf[k] === '\t')) k++;
  if (k >= buf.length) return final ? j : WAIT;
  if (buf[k] === '\n' || buf[k] === '\r') return j;

  if (buf[i] === '.' && marks === i + 1) {
    const tokenStart = lastSpace(buf, i) + 1;
    const token = buf.slice(tokenStart, i).replace(/^[("'„“«[*_]+/, '');
    if (isAbbreviation(token)) return NO;
    if (/^\d+$/.test(token)) {
      const lineBegin = buf.lastIndexOf('\n', tokenStart - 1) + 1;
      if (buf.slice(lineBegin, tokenStart).trim() === '') return NO; // "1. Item"
      if (token.length <= 2 && GERMAN_MONTH.test(buf.slice(k))) return NO; // "am 3. Mai"
    }
  }
  // Sentences start with a capital letter or a digit, so "z. B. die" and
  // "et al. showed" stay whole.
  if (/\p{Ll}/u.test(buf[k])) return NO;
  return j;
}

function lastSpace(buf: string, before: number): number {
  for (let p = before - 1; p >= 0; p--) if (/\s/.test(buf[p])) return p;
  return -1;
}

function isAbbreviation(token: string): boolean {
  const t = token.toLowerCase();
  if (/^\p{L}$/u.test(t)) return true; // initials, "z. B.", "d. h."
  if (/^(\p{L}{1,2}\.)+\p{L}{1,2}$/u.test(t)) return true; // "e.g", "i.e", "z.B", "u.a"
  return ABBREVIATIONS.has(t);
}

/** Where to cut a run-on: after the last comma, semicolon or colon, else the last space. */
function softCut(text: string, max: number): number {
  const window = text.slice(0, max);
  const punct = Math.max(window.lastIndexOf(', '), window.lastIndexOf('; '), window.lastIndexOf(': '));
  if (punct > max / 2) return punct + 1;
  const space = window.lastIndexOf(' ');
  return space > 0 ? space + 1 : max;
}

/** Tidies one cut piece; may return nothing (no letters) or several (too long). */
function finish(piece: string): string[] {
  let text = piece.trim();
  if (!text) return [];
  const lines = text.split('\n');
  if (FENCE.test(lines[0])) {
    // The opening line, one line of the body and the closing fence.
    const closed = lines.length > 1 && FENCE.test(lines[lines.length - 1]);
    const closing = closed ? lines[lines.length - 1].trim() : (FENCE.exec(lines[0])?.[1] ?? '```');
    const body = (closed ? lines.slice(1, -1) : lines.slice(1))[0]?.slice(0, 120) ?? '';
    return [`${lines[0]}\n${body}\n${closing}`];
  }
  if (TABLE_ROW.test(lines[0])) {
    // Header and separator are enough to recognise it as a table.
    return [lines.slice(0, 2).join('\n')];
  }
  if (!/[\p{L}\p{N}]/u.test(text)) return [];
  const out: string[] = [];
  while (text.length > MAX_CHUNK) {
    const cut = softCut(text, MAX_CHUNK);
    out.push(text.slice(0, cut).trim());
    text = text.slice(cut).trim();
  }
  if (text) out.push(text);
  return out;
}
