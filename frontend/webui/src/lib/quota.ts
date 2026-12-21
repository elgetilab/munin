// The API quota counts WEIGHTED tokens: output in full, input at a share
// (input_weight, 0.1 by default), because repeated context is cached.

const SHARES: Record<number, string> = { 0.1: 'a tenth', 0.2: 'a fifth', 0.25: 'a quarter', 0.5: 'half' };

/** One plain sentence on how the limit counts, for wherever a user sees it. */
export function weightNote(weight: number): string {
  if (weight >= 1) return 'Input and output tokens count the same.';
  if (weight <= 0) return 'Only output tokens count; input tokens are free, because repeated context is cached.';
  return `Output tokens count fully, input tokens count at ${SHARES[weight] ?? weight}, because repeated context is cached.`;
}

/** "Input 9.8M (counted at 0.1) + output 220K". */
export function splitLine(input: number, output: number, weight: number, format: (n: number) => string): string {
  return `Input ${format(input)} (counted at ${weight}) + output ${format(output)}`;
}
