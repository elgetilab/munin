import { MAX_CHUNK, SentenceSplitter, splitSentences } from './sentenceSplitter';

/** Feeds `text` a few characters at a time, as a stream would. */
function streamed(text: string, step = 3): string[] {
  const s = new SentenceSplitter();
  const out: string[] = [];
  for (let i = 0; i < text.length; i += step) out.push(...s.push(text.slice(i, i + step)));
  return [...out, ...s.flush()];
}

describe('SentenceSplitter', () => {
  it('cuts plain sentences', () => {
    expect(splitSentences('Hello there. How are you? Fine!')).toEqual(['Hello there.', 'How are you?', 'Fine!']);
  });

  it('gives the same sentences however the text is streamed', () => {
    const text = 'Die Probe wurde bei 9,5 GHz gemessen. Das Signal ist z. B. bei 3.14 mT sichtbar. Danach kommt nichts mehr.';
    const whole = splitSentences(text);
    expect(whole).toEqual([
      'Die Probe wurde bei 9,5 GHz gemessen.',
      'Das Signal ist z. B. bei 3.14 mT sichtbar.',
      'Danach kommt nichts mehr.',
    ]);
    for (const step of [1, 2, 5, 17]) expect(streamed(text, step)).toEqual(whole);
  });

  it('holds a sentence back until it is known to be over', () => {
    const s = new SentenceSplitter();
    expect(s.push('It is 3.')).toEqual([]);
    expect(s.push('14 wide. Next')).toEqual(['It is 3.14 wide.']);
    expect(s.flush()).toEqual(['Next']);
  });

  it.each([
    ['German abbreviations', 'Das gilt z. B. für Proteine, d. h. für alle. Gut.', ['Das gilt z. B. für Proteine, d. h. für alle.', 'Gut.']],
    ['usw. and bzw.', 'Äpfel, Birnen usw. sind Obst bzw. Früchte. Ende.', ['Äpfel, Birnen usw. sind Obst bzw. Früchte.', 'Ende.']],
    ['e.g. and et al.', 'Some proteins, e.g. kinases, were shown by Smith et al. in 2020. Then more.', ['Some proteins, e.g. kinases, were shown by Smith et al. in 2020.', 'Then more.']],
    ['titles and initials', 'Dr. Smith and J. Doe agree. Prof. Weber does not.', ['Dr. Smith and J. Doe agree.', 'Prof. Weber does not.']],
    ['decimals', 'Der Wert ist 9,5 bzw. 3.14 bei pH 7.4. Fertig.', ['Der Wert ist 9,5 bzw. 3.14 bei pH 7.4.', 'Fertig.']],
    ['German dates', 'Das war am 3. Mai im Labor. Dann nicht mehr.', ['Das war am 3. Mai im Labor.', 'Dann nicht mehr.']],
    ['ellipsis and quotes', 'He said "stop." Then... Nothing.', ['He said "stop."', 'Then...', 'Nothing.']],
    ['emphasis after the stop', '**Note.** This matters.', ['**Note.**', 'This matters.']],
  ])('keeps %s together', (_name, text, expected) => {
    expect(splitSentences(text)).toEqual(expected);
  });

  it('reads numbered and bulleted lists item by item', () => {
    const text = 'Three steps:\n1. Mix the buffer.\n2. Heat it to 95 C.\n- Done\n';
    expect(streamed(text)).toEqual(['Three steps:', '1. Mix the buffer.', '2. Heat it to 95 C.', '- Done']);
  });

  it('never cuts inside a code fence and sends only its start', () => {
    const text = 'Run this. Then check.\n```python\nx = 1. Then y.\nprint(x)\n```\nThat is all.';
    for (const step of [1, 4, 50]) {
      expect(streamed(text, step)).toEqual([
        'Run this.',
        'Then check.',
        '```python\nx = 1. Then y.\n```',
        'That is all.',
      ]);
    }
  });

  it('waits for an open fence', () => {
    const s = new SentenceSplitter();
    expect(s.push('```js\nlet a = 1. B = 2.\n')).toEqual([]);
    expect(s.push('```\n')).toEqual(['```js\nlet a = 1. B = 2.\n```']);
  });

  it('flushes an unclosed fence at the end', () => {
    const s = new SentenceSplitter();
    s.push('```\ncode. More code.');
    expect(s.flush()).toEqual(['```\ncode. More code.\n```']);
  });

  it('sends a table as one piece cut to header and separator', () => {
    const text = 'See below.\n| a | b. B |\n|---|---|\n| 1. | 2 |\n| 3 | 4 |\nAfter it.';
    expect(streamed(text, 2)).toEqual(['See below.', '| a | b. B |\n|---|---|', 'After it.']);
  });

  it('drops pieces with nothing to say', () => {
    expect(splitSentences('---\n\n**\n\nReal text.')).toEqual(['Real text.']);
  });

  it('cuts a run-on sentence at a comma before it gets too long', () => {
    const clause = 'and this clause goes on, ';
    const text = 'It starts ' + clause.repeat(60) + 'and ends.';
    const parts = streamed(text, 7);
    expect(parts.length).toBeGreaterThan(1);
    for (const p of parts) expect(p.length).toBeLessThanOrEqual(MAX_CHUNK);
    expect(parts.join(' ').replace(/\s+/g, ' ')).toBe(text.replace(/\s+/g, ' '));
  });

  it('starts over after reset', () => {
    const s = new SentenceSplitter();
    s.push('Half a sent');
    s.reset();
    expect(s.push('New one. ')).toEqual([]);
    expect(s.flush()).toEqual(['New one.']);
  });
});
