#!/usr/bin/env node
// Build the favicon and app icons from the SVG raven
// (frontend/static/shared/munin_logo_without_script.svg).
//
// The raven itself is drawn in currentColor, which is black in a favicon (no
// page CSS reaches it), so it vanished on a dark tab bar. Every icon here puts
// the raven, light, on a tile of the site's ink instead: readable on any tab
// bar, in every browser, whatever the browser or OS theme.
//
//   static/shared/munin_favicon.svg        rounded tile, the tab icon
//   static/shared/munin_favicon_32.png     the same for browsers without SVG
//                                          favicons (Safari)
//   static/shared/munin_apple_touch_icon.png  180px, full-bleed (iOS rounds it)
//   webui/public/icons/munin-{192,512}.png full-bleed, raven inside the
//                                          maskable safe zone (manifest)
//
// Run from frontend/webui after changing the raven: node scripts/gen-icons.mjs
// Rendering uses the Playwright Chromium the e2e tests already install.

import { readFileSync, writeFileSync } from 'node:fs';
import { dirname, resolve } from 'node:path';
import { fileURLToPath } from 'node:url';
import { chromium } from 'playwright';

const FRONTEND = resolve(dirname(fileURLToPath(import.meta.url)), '../..');
const SHARED = resolve(FRONTEND, 'static/shared');
const ICONS = resolve(FRONTEND, 'webui/public/icons');

// The site's ink and its primary text colour in dark mode
// (webui/src/index.css --color-bg-primary / --color-text-primary).
const INK = '#0d1217';
const RAVEN = '#e6edf3';

const source = readFileSync(resolve(SHARED, 'munin_logo_without_script.svg'), 'utf8');
const d = source.match(/<path[^>]*\sd="([^"]+)"/)?.[1];
const viewBox = source.match(/viewBox="([^"]+)"/)?.[1].split(/\s+/).map(Number);
if (!d || !viewBox || viewBox.length !== 4) throw new Error('raven path or viewBox not found');
const [vx, vy, vw, vh] = viewBox;
const cx = vx + vw / 2;
const cy = vy + vh / 2;

/**
 * The raven centred on a square tile `side` units across (raven units: the
 * raven is `vw` wide). `radius` rounds the tile's corners, as a share of it.
 */
function tile(side, radius) {
  const x = cx - side / 2;
  const y = cy - side / 2;
  const r = (side * radius).toFixed(1);
  return [
    `<svg xmlns="http://www.w3.org/2000/svg" viewBox="${x} ${y} ${side} ${side}">`,
    '<title>Munin</title>',
    `<rect x="${x}" y="${y}" width="${side}" height="${side}" rx="${r}" fill="${INK}"/>`,
    `<path fill="${RAVEN}" fill-rule="evenodd" d="${d}"/>`,
    '</svg>\n',
  ].join('');
}

// Tab icon: the raven fills most of the tile, so it reads at 16px.
const favicon = tile(vw / 0.86, 0.2);
// App icons: full-bleed square. The raven's box fits inside the circle
// (40% of the side in radius) that Android keeps when it masks an icon.
const full = tile(Math.hypot(vw, vh) / 0.8, 0);

writeFileSync(resolve(SHARED, 'munin_favicon.svg'), favicon);

const outputs = [
  [favicon, 32, resolve(SHARED, 'munin_favicon_32.png')],
  [full, 180, resolve(SHARED, 'munin_apple_touch_icon.png')],
  [full, 192, resolve(ICONS, 'munin-192.png')],
  [full, 512, resolve(ICONS, 'munin-512.png')],
];

const browser = await chromium.launch();
try {
  for (const [svg, size, path] of outputs) {
    const page = await browser.newPage({ viewport: { width: size, height: size } });
    const html = `<html><body style="margin:0"><img src="data:image/svg+xml;base64,${Buffer.from(svg).toString('base64')}" width="${size}" height="${size}" style="display:block"></body></html>`;
    await page.setContent(html);
    await page.screenshot({ path, omitBackground: true, clip: { x: 0, y: 0, width: size, height: size } });
    await page.close();
    console.log(`${path} (${size}px)`);
  }
} finally {
  await browser.close();
}
console.log(resolve(SHARED, 'munin_favicon.svg'));
