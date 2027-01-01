import { readdirSync, readFileSync } from 'node:fs';
import { join, relative, resolve } from 'node:path';
import ts from 'typescript';

/**
 * Every address goes through src/lib/base.ts, or the page breaks under a host
 * application's path: a request to /api/x there asks the host, not Munin. This reads
 * the source and fails on
 *   - a text that begins like an address of ours ("/api/chats", `/c/${id}`) and is not
 *     given straight to a function that puts the path in front,
 *   - an href, src, action or the like that is a rooted text,
 *   - a link to what conversationPath or newChatPath gives, without the path in front,
 *   - a rooted text given to fetch, window.open or the address bar,
 *   - window.location.pathname, and window.history.pushState or replaceState.
 * A new place that needs an exception goes into ALLOWED, with the reason.
 */
const SRC = resolve(process.cwd(), 'src');

const ALLOWED: Record<string, string> = {
  'lib/base.ts': 'the module itself',
  'hooks/useHistoryLayer.ts': 'keeps the address as it is (window.location.href)',
};
// Build an app path for the functions below.
const PATH_BUILDERS = new Set(['conversationPath', 'newChatPath']);
const OPENS_ADDRESS = /^(?:fetch|apiFetch|(?:window\.)?open|(?:.+\.)?location\.(?:assign|replace))$/;
const TAKES_APP_ADDRESS = new Set([
  'appUrl', 'storedUrl', 'pushUrl', 'replaceUrl', 'pushAppPath', 'syncChatPath', 'correctChatPath',
  // Puts the login service's address in front (lib/api.ts).
  'authJson',
]);
const OURS = /^\/(?:api|paper|shared|c|auth|knowledge|compute|jobs|demo|vad|assets|icons)(?:\/|$|\?|#)|^\/(?:sw\.js|manifest\.json)/;
const ADDRESS_ATTRIBUTES = new Set(['href', 'src', 'action', 'formAction', 'poster', 'data', 'srcSet']);

function problemsIn(name: string, text: string): string[] {
  const file = ts.createSourceFile(name, text, ts.ScriptTarget.Latest, true, name.endsWith('x') ? ts.ScriptKind.TSX : ts.ScriptKind.TS);
  const found: string[] = [];
  const report = (node: ts.Node) => {
    const { line } = file.getLineAndCharacterOfPosition(node.getStart());
    found.push(`${name}:${line + 1} ${node.getText().slice(0, 60)}`);
  };

  // Through `a ? b : c`, `a || b`, brackets and the templates a text is part of.
  const isHandedOver = (node: ts.Node): boolean => {
    let n = node;
    for (let up = n.parent; up; n = up, up = up.parent) {
      if (ts.isCallExpression(up)) return up.arguments.includes(n as ts.Expression) && TAKES_APP_ADDRESS.has(up.expression.getText());
      if (ts.isBinaryExpression(up) && /^[!=]==?$/.test(up.operatorToken.getText())) return true;
      if (ts.isReturnStatement(up) || ts.isBlock(up)) {
        let fn: ts.Node = up;
        while (fn && !ts.isFunctionLike(fn)) fn = fn.parent;
        return !!fn && ts.isFunctionDeclaration(fn) && PATH_BUILDERS.has(fn.name?.text ?? '');
      }
      if (!ts.isConditionalExpression(up) && !ts.isParenthesizedExpression(up) && !ts.isTemplateExpression(up)
        && !ts.isTemplateSpan(up) && !ts.isBinaryExpression(up)) return false;
    }
    return false;
  };

  const inAddressAttribute = (start: ts.Node) => {
    let n = start.parent;
    while (ts.isJsxExpression(n) || ts.isConditionalExpression(n) || ts.isParenthesizedExpression(n) || ts.isBinaryExpression(n)) n = n.parent;
    return ts.isJsxAttribute(n) && ADDRESS_ATTRIBUTES.has(n.name.getText());
  };
  // fetch('/x'), window.open('/x'), location.assign('/x'), location.href = '/x'
  const isOpened = (start: ts.Node) => {
    const up = start.parent;
    if (ts.isCallExpression(up)) return up.arguments[0] === start && OPENS_ADDRESS.test(up.expression.getText());
    return ts.isBinaryExpression(up) && up.right === start && up.operatorToken.kind === ts.SyntaxKind.EqualsToken
      && /(^|\.)location(\.href)?$/.test(up.left.getText());
  };

  const visit = (node: ts.Node) => {
    if (ts.isCallExpression(node) && PATH_BUILDERS.has(node.expression.getText()) && (inAddressAttribute(node) || isOpened(node))) report(node);
    const isText = ts.isStringLiteral(node) || ts.isNoSubstitutionTemplateLiteral(node) || ts.isTemplateHead(node);
    if (isText && !ts.isImportDeclaration(node.parent)) {
      const value = (node as ts.LiteralLikeNode).text;
      const start = ts.isTemplateHead(node) ? node.parent : node;
      if ((OURS.test(value) && !isHandedOver(start)) || ((inAddressAttribute(start) || isOpened(start)) && /^\/(?!\/)/.test(value))) report(node);
    }
    if (ts.isPropertyAccessExpression(node)) {
      const of = node.expression.getText();
      if (node.name.text === 'pathname' && /(^|\.)location$/.test(of)) report(node);
      if (/^(pushState|replaceState)$/.test(node.name.text) && /(^|\.)history$/.test(of)) report(node);
    }
    // const { pathname } = window.location
    if (ts.isVariableDeclaration(node) && ts.isObjectBindingPattern(node.name) && /(^|\.)(location|history)$/.test(node.initializer?.getText() ?? '')) {
      if (/\b(pathname|pushState|replaceState)\b/.test(node.name.getText())) report(node);
    }
    // const h = window.history, which the lines above would not recognise again
    if (ts.isVariableDeclaration(node) && ts.isIdentifier(node.name) && /^(window\.)?(location|history)$/.test(node.initializer?.getText() ?? '')) report(node);
    ts.forEachChild(node, visit);
  };
  visit(file);
  return found;
}

const files = (readdirSync(SRC, { recursive: true, encoding: 'utf8' }))
  .filter(f => /\.tsx?$/.test(f) && !/\.test\.tsx?$/.test(f) && !f.startsWith('test/'))
  .map(f => relative(SRC, join(SRC, f)));

it('no code goes around lib/base.ts', () => {
  expect(files.length).toBeGreaterThan(100);
  const found = files.filter(f => !ALLOWED[f]).flatMap(f => problemsIn(f, readFileSync(join(SRC, f), 'utf-8')));
  expect(found, 'use appUrl, storedUrl, pushUrl, replaceUrl or appLocation from src/lib/base.ts').toEqual([]);
});

it('the exceptions are still needed', () => {
  for (const f of Object.keys(ALLOWED)) expect(problemsIn(f, readFileSync(join(SRC, f), 'utf-8')), f).not.toEqual([]);
});

it.each([
  "fetch('/api/chats')", 'fetch(`/api/chats/${id}`)', "const API = '/api';", "xhr.open('POST', '/api/documents/upload')",
  'new EventSource(`/api/stream?id=${id}`)', "new Worker('/assets/w.js')", 'const a = <a href="/c/x">x</a>;',
  'const a = <a href="/">x</a>;', 'const a = <a href={on ? "/" : "#"}>x</a>;', 'const a = <img src="/shared/logo.svg" />;',
  'const a = <a href={`/compute/${id}`}>x</a>;', 'apiFetch(`/paper/${doi}`)', "window.open('/c/x')", 'function f() { return `/c/${id}`; }',
  'const p = window.location.pathname;', 'const p = location.pathname;', 'const { pathname } = window.location;',
  'const a = <a href={conversationPath(id)}>x</a>;', 'const a = <a href={newChatPath()}>x</a>;', "const a = <a href={id ? conversationPath(id) : '#'}>x</a>;",
  'window.open(conversationPath(id))', "window.location.href = '/';", "window.location.assign('/login');", "fetch('/v1/models');",
  'const h = window.history;', 'const loc = window.location;',
  "window.history.pushState(null, '', x)", "history.replaceState(null, '', x)", "navigator.serviceWorker.register('/sw.js')",
])('notices %s', (code) => {
  expect(problemsIn('new.tsx', code)).toHaveLength(1);
});

it.each([
  "fetch(appUrl('/api/chats'))", "const API = appUrl('/api');", "pushUrl(null, route ? `/knowledge/${route}` : '/knowledge')",
  "if (path === '/demo') x();", 'const a = <a href={appUrl(conversationPath(id))}>x</a>;', 'const a = <a href={appUrl(id ? conversationPath(id) : "/")}>x</a>;',
  'const p = conversationPath(id);', "s.replace('/', '');", 'const { hash } = window.location;', "const a = <a href={appUrl('/')}>x</a>;", 'const a = <a href="#x">x</a>;', "import x from '/shared/x';",
  // Not in one piece: Tailwind reads this file too, and would make a style of it.
  `const mask = '[mask:${'url'}(/shared/logo.svg)]';`, "const t = '/code';", 'const r = /^\\/api\\//;',
])('accepts %s', (code) => {
  expect(problemsIn('new.tsx', code)).toEqual([]);
});
