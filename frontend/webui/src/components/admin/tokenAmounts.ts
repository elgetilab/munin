// Token amounts as admins read and type them: 1.5M, 500K.

export function formatTokens(n: number): string {
  if (n >= 1_000_000) return `${(n / 1_000_000).toFixed(n % 1_000_000 === 0 ? 0 : 1)}M`;
  if (n >= 1_000) return `${(n / 1_000).toFixed(n % 1_000 === 0 ? 0 : 1)}K`;
  return String(n);
}

/** "500000", "500k", "1.5M", "2 000 000" -> a whole number of tokens, or null. */
export function parseTokens(text: string): number | null {
  const m = text.trim().replace(/[\s,_]/g, '').match(/^(\d+(?:\.\d+)?)([kKmM]?)$/);
  if (!m) return null;
  const scale = m[2].toLowerCase() === 'm' ? 1_000_000 : m[2].toLowerCase() === 'k' ? 1_000 : 1;
  const n = Math.round(parseFloat(m[1]) * scale);
  return n > 0 ? n : null;
}
