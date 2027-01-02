/** Nothing people read says "Munin" by hand (docs/PRODUCT-NAME.md): it would stay under
 *  an installation's own name. Comments, names in code and addresses are not text. */
import { readdirSync, readFileSync } from 'node:fs';
import { join } from 'node:path';
import * as ts from 'typescript';
import { describe, expect, it } from 'vitest';
import { productFrom } from './lib/product';

// Where "Munin" is the software itself. Each entry has to be needed.
const ALLOWED: [file: string, text: RegExp, why: string][] = [
  ['components/AboutMunin.tsx', /Based on Munin,|MuninAI: A Self-Hosted/, 'where the software comes from'],
  ['components/CreditMunin.tsx', /^Cite Munin$/, 'the page about citing the software'],
  ['components/DemoDeck.tsx', /MuninAI paper, arXiv:/, 'the source of the figures'],
  ['lib/product.ts', /^Munin$/, 'the default'],
];
const TOOL = /Munin Code\b/g;       // the tool keeps its name, and so do its settings

const files = (dir: string): string[] => readdirSync(dir, { withFileTypes: true }).flatMap(f =>
  f.isDirectory() ? (f.name === 'test' ? [] : files(join(dir, f.name)))
    : /\.tsx?$/.test(f.name) && !/\.test\./.test(f.name) ? [join(dir, f.name)] : []);

function texts(file: string): string[] {
  const source = ts.createSourceFile(file, readFileSync(file, 'utf-8'), ts.ScriptTarget.Latest, true);
  const found: string[] = [];
  const visit = (n: ts.Node) => {
    if (ts.isJsxText(n) || ts.isStringLiteralLike(n) || ts.isTemplateHead(n) || ts.isTemplateMiddleOrTemplateTail(n)) found.push(n.text.trim());
    ts.forEachChild(n, visit);
  };
  visit(source);
  return found.filter(t => /\bMunin(?:AI)?\b/.test(t.replace(TOOL, '')));
}

describe('the name of the installation', () => {
  it('is the only name people read', () => {
    const used = new Set<number>();
    const wrong = files('src').flatMap(f => texts(f).filter(t => {
      const i = ALLOWED.findIndex(([file, text]) => f === join('src', file) && text.test(t));
      if (i >= 0) used.add(i);
      return i < 0;
    }).map(t => `${f}: ${t}`));
    expect(wrong).toEqual([]);
    expect([...used].sort()).toEqual(ALLOWED.map((_, i) => i));
  });

  const meta = (values: Record<string, string>) => (name: string) => values[name] ?? '';

  it('comes from the tags, and is Munin without them', () => {
    expect(productFrom(meta({}))).toEqual({ name: 'Munin', logo: null, links: [] });
    expect(productFrom(meta({
      'munin-product': 'Ada', 'munin-logo': 'ada.svg', 'munin-contact': 'mailto:a@example.org', 'munin-privacy': 'https://example.org/p',
    }))).toEqual({
      name: 'Ada', logo: '/brand/ada.svg',
      links: [{ label: 'Contact', url: 'mailto:a@example.org' }, { label: 'Privacy', url: 'https://example.org/p' }],
    });
  });

  it('takes no address that runs something, and no file elsewhere', () => {
    expect(productFrom(meta({ 'munin-logo': '../x.svg', 'munin-imprint': 'javascript:alert(1)' })))
      .toEqual({ name: 'Munin', logo: null, links: [] });
  });
});
