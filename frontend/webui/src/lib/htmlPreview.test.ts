import { describe, expect, it } from 'vitest';
import pkg from '../../package.json';
import {
  BUNDLED_VERSIONS,
  PREVIEW_CSP,
  buildHtmlPreviewDocument,
  describeBlocked,
  findLibraries,
  openableLink,
  parsePreviewMessage,
  versionNotes,
} from './htmlPreview';

const cspAt = (doc: string) => doc.indexOf('Content-Security-Policy');

describe('buildHtmlPreviewDocument', () => {
  it('puts the policy before every byte of a full page', () => {
    const page = '<!DOCTYPE html><html><head><title>Pong</title><script>go()</script></head><body>x</body></html>';
    const doc = buildHtmlPreviewDocument(page);
    expect(cspAt(doc)).toBeGreaterThan(-1);
    expect(cspAt(doc)).toBeLessThan(doc.indexOf('<title>Pong'));
    expect(cspAt(doc)).toBeLessThan(doc.indexOf('go()'));
  });

  it('puts the policy before a script the page placed ahead of its own head', () => {
    const doc = buildHtmlPreviewDocument('<script>fetch("https://x.org")</script><html><head></head></html>');
    expect(cspAt(doc)).toBeLessThan(doc.indexOf('fetch('));
  });

  it('wraps a fragment and keeps the runtime ahead of the page', () => {
    const doc = buildHtmlPreviewDocument('<p>hi</p><script>run()</script>');
    expect(doc.startsWith('<!doctype html>')).toBe(true);
    expect(doc.indexOf("addEventListener('securitypolicyviolation'")).toBeLessThan(doc.indexOf('run()'));
  });

  it('allows no network source in the policy', () => {
    expect(PREVIEW_CSP).toContain("default-src 'none'");
    expect(PREVIEW_CSP).not.toMatch(/https?:|\*/);
    expect(PREVIEW_CSP).toContain("base-uri 'none'");
    expect(PREVIEW_CSP).toContain("form-action 'none'");
  });

  it('replaces a CDN tag with the bundled code, even when the code holds $& and $1', () => {
    const page = '<script src="https://cdn.jsdelivr.net/npm/chart.js"></script><canvas></canvas>';
    const code = 'var a = "$&"; var b = "$1"; var c = "</script>";';
    const doc = buildHtmlPreviewDocument(page, { 'chart.js': code });
    expect(doc).not.toContain('cdn.jsdelivr.net');
    expect(doc).toContain('var a = "$&"; var b = "$1";');
    // The library cannot end its own element early.
    expect(doc).toContain('var c = "<\\/script>";');
    expect(doc).toContain('data-munin-library="chart.js"');
  });

  it('leaves a tag alone when the library code is not loaded, and other CDNs always', () => {
    const page = '<script src="https://cdn.plot.ly/plotly-2.27.0.min.js"></script><script src="https://cdn.example.org/x.js"></script>';
    const doc = buildHtmlPreviewDocument(page, { 'chart.js': 'x' });
    expect(doc).toContain('cdn.plot.ly/plotly-2.27.0.min.js');
    expect(doc).toContain('cdn.example.org/x.js');
  });
});

describe('findLibraries', () => {
  it.each([
    ['https://cdn.jsdelivr.net/npm/chart.js', 'chart.js', null],
    ['https://cdn.jsdelivr.net/npm/chart.js@4.4.0/dist/chart.umd.min.js', 'chart.js', '4.4.0'],
    ['https://unpkg.com/chart.js@3.9.1', 'chart.js', '3.9.1'],
    ['https://cdnjs.cloudflare.com/ajax/libs/Chart.js/4.4.1/chart.umd.min.js', 'chart.js', '4.4.1'],
    ['https://cdn.plot.ly/plotly-2.27.0.min.js', 'plotly', '2.27.0'],
    ['https://cdn.plot.ly/plotly-latest.min.js', 'plotly', null],
    ['https://cdn.jsdelivr.net/npm/plotly.js-dist-min@2.35.2/plotly.min.js', 'plotly', '2.35.2'],
    ['https://cdnjs.cloudflare.com/ajax/libs/plotly.js/2.27.0/plotly.min.js', 'plotly', '2.27.0'],
  ])('%s', (url, library, requested) => {
    const uses = findLibraries(`<script defer src='${url}' crossorigin="anonymous"></script>`);
    expect(uses).toHaveLength(1);
    expect(uses[0].library).toBe(library);
    expect(uses[0].requested).toBe(requested);
  });

  it('ignores a plugin, an adapter and an unknown host', () => {
    const page = [
      'https://cdn.jsdelivr.net/npm/chartjs-adapter-date-fns',
      'https://cdn.jsdelivr.net/npm/chartjs-plugin-zoom@2',
      'https://d3js.org/d3.v7.min.js',
    ].map(u => `<script src="${u}"></script>`).join('');
    expect(findLibraries(page)).toEqual([]);
  });
});

describe('versionNotes', () => {
  it('names a different major version, once', () => {
    const uses = findLibraries([
      '<script src="https://unpkg.com/chart.js@3.9.1"></script>',
      '<script src="https://unpkg.com/chart.js@3.9.1"></script>',
      `<script src="https://unpkg.com/chart.js@${BUNDLED_VERSIONS['chart.js']}"></script>`,
    ].join(''));
    expect(versionNotes(uses)).toEqual([`Chart.js 3.9.1 requested, ${BUNDLED_VERSIONS['chart.js']} provided`]);
  });
});

describe('bundled versions', () => {
  it('match package.json', () => {
    const deps = pkg.dependencies as Record<string, string>;
    expect(deps['chart.js']).toBe(BUNDLED_VERSIONS['chart.js']);
    expect(deps['plotly.js-dist-min']).toBe(BUNDLED_VERSIONS.plotly);
  });
});

describe('messages and links', () => {
  it('parses only the runtime message shapes', () => {
    expect(parsePreviewMessage({ type: 'link', href: 'https://a.org' })).toEqual({ type: 'link', href: 'https://a.org' });
    expect(parsePreviewMessage({ type: 'link', href: 'https://a.org', written: '//a.org' })).toEqual({ type: 'link', href: 'https://a.org', written: '//a.org' });
    expect(parsePreviewMessage({ type: 'link', href: 'https://a.org', written: 1 })).toEqual({ type: 'link', href: 'https://a.org' });
    expect(parsePreviewMessage({ type: 'blocked', url: 'https://x' })).toEqual({ type: 'blocked', url: 'https://x', directive: '' });
    expect(parsePreviewMessage({ type: 'state' })).toBeNull();
    expect(parsePreviewMessage('link')).toBeNull();
  });

  it('opens web links only', () => {
    expect(openableLink('https://example.org/a?b=1')).toBe('https://example.org/a?b=1');
    expect(openableLink('javascript:alert(1)')).toBeNull();
    expect(openableLink('mailto:a@b.c')).toBeNull();
    expect(openableLink('about:srcdoc#x')).toBeNull();
  });

  it('describes a blocked address without its query string', () => {
    expect(describeBlocked('https://cdn.example.org/lib.js?token=secret')).toBe('cdn.example.org/lib.js');
    expect(describeBlocked('')).toBe('a resource');
  });
});
