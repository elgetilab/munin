// Munin in a tab of the sample host, in a real browser. run_sample_host.sh runs it:
//
//     node browser.mjs http://localhost:<port>
//
// One story after the other in the order people would live them, so a plain script
// and not test cases. Playwright comes from frontend/webui. SAMPLE_SHOTS=<folder>
// keeps a picture of every window when something fails.
import { createServer } from 'node:http';
import { createRequire } from 'node:module';
import { join } from 'node:path';

const require = createRequire(new URL('../../frontend/webui/package.json', import.meta.url));
const { chromium, expect: playwrightExpect } = require('@playwright/test');
const WAIT = 15_000;
const expect = playwrightExpect.configure({ timeout: WAIT });

const HOST = process.argv[2];
const MUNIN = `${HOST}/munin/`;
const QUESTION = 'Which saddle fits a tandem?';
const RUN = Date.now().toString(36);        // so that it can run again on the same Munin
let problems = 0;

async function check(what, run) {
  try {
    await run();
    console.log('ok  ', what);
  } catch (e) {
    problems += 1;
    console.log('FAIL', what, '->', String(e.message).replaceAll(/\u001b\[\d+m/g, '').split('\n').slice(0, 14).join('\n       '));
    for (const [i, page] of browser.contexts().flatMap(c => c.pages()).entries()) {
      if (process.env.SAMPLE_SHOTS) await page.screenshot({ path: join(process.env.SAMPLE_SHOTS, `${problems}-${i}.png`) }).catch(() => {});
    }
  }
}

// ── Every window is watched ────────────────────────────────────────────────

const outside = new Set();      // requests to anything but the host's address, also those the policy stopped
const broken = new Set();       // scripts that failed
// The answer of a Munin without compute jobs, not of embedded mode. What belongs to the packs
// that are off here (MUNIN_PACKS=none) the page does not ask for.
const NOT_HERE = ['GET /munin/api/jobs/options 403'];
const refused = new Set();      // requests of Munin's page that its server does not know or allow
let allowRefusals = false;      // while somebody is blocked or signed out

async function window_(context) {
  const page = await context.newPage();
  page.setDefaultTimeout(WAIT);
  page.on('request', r => {
    const url = new URL(r.url());
    if (/^(https?|wss?):$/.test(url.protocol) && url.origin !== HOST) outside.add(url.href);
  });
  // A request that the page's policy forbids is never made, so only the console tells.
  page.on('console', m => {
    if (m.type() === 'error' && /Content Security Policy/.test(m.text()) && m.location().url.startsWith(MUNIN)) outside.add(m.text());
  });
  page.on('pageerror', e => broken.add(`${new URL(page.url()).pathname}: ${e.message}`));
  page.on('response', r => {
    const url = new URL(r.url());
    if (!allowRefusals && url.origin === HOST && [401, 403, 404, 405].includes(r.status())) {
      refused.add(`${r.request().method()} ${url.pathname} ${r.status()}`);
    }
  });
  return page;
}

async function signIn(context, name) {
  const page = await window_(context);
  await page.goto(HOST);
  await page.getByPlaceholder('Name').fill(name);
  await page.getByPlaceholder('Password').fill(`${name}-sample`);
  await page.getByRole('button', { name: 'Sign in' }).click();
  await expect(page.getByRole('button', { name: 'Sign out' })).toBeVisible();
  return page;
}

/** The host's tab, and what is in its frame. */
async function openTab(page) {
  await page.getByRole('link', { name: 'Munin', exact: true }).click();
  const munin = page.frameLocator('iframe[title="Munin"]');
  await expect(munin.getByTestId('composer-textarea')).toBeVisible();
  return munin;
}

async function ask(munin, text) {
  await munin.getByTestId('composer-textarea').fill(text);
  await munin.getByTestId('composer-send').click();
}

/** An entry of the account menu, whose button shows the person's name and address. */
async function openFromMenu(munin, entry) {
  await munin.getByRole('button', { name: /@example\.org$/ }).click();
  await munin.getByRole('menuitem', { name: entry }).click();
}

async function openSettings(munin, tab) {
  await openFromMenu(munin, 'Settings');
  await munin.getByRole('tab', { name: tab }).click();
}

const muninFrame = page => page.frames().find(f => f.url().startsWith(MUNIN) && f.parentFrame() === page.mainFrame());
const words = text => text.match(/word\d+/g)?.length ?? 0;

// ── The story ──────────────────────────────────────────────────────────────

const browser = await chromium.launch();
try {
  const nikosBrowser = await browser.newContext();
  const adaBrowser = await browser.newContext();
  const nikos = await signIn(nikosBrowser, 'nikos');
  let munin;

  await check('Munin opens in a tab of the host, without a second login', async () => {
    munin = await openTab(nikos);
    await expect(nikos.getByRole('link', { name: 'Workshop' })).toBeVisible();      // the host is still around it
    await expect(munin.locator('input[type="password"], input[type="email"]')).toHaveCount(0);
  });

  await check('a question gets its answer in the frame', async () => {
    await ask(munin, QUESTION);
    await expect(munin.getByText('The stub answers.')).toBeVisible();
    await expect.poll(() => muninFrame(nikos)?.url()).toMatch(new RegExp(`^${MUNIN}c/`));
    if (nikos.url() !== `${HOST}/tab`) throw new Error(`the host's own page went to ${nikos.url()}`);
  });
  const chat = muninFrame(nikos)?.url() ?? MUNIN;

  await check('the answer grows while it is being written, and can be stopped', async () => {
    await ask(munin, 'Tell me slowly about bells.');
    await expect(munin.getByText(/word2\b/)).toBeVisible();
    await expect(munin.getByText(/word60\b/)).toHaveCount(0);
    await munin.getByTestId('composer-stop').click();
    await expect(munin.getByTestId('composer-send')).toBeVisible();
  });

  await check('a generated file opens, and its script reaches neither Munin nor the host', async () => {
    await ask(munin, 'Make a leaflet.');
    await expect(munin.frameLocator('[data-testid="html-preview-frame"]').locator('#out')).toHaveText('ran, closed');
  });

  await check('a chat opens on its own, by its address', async () => {
    const alone = await window_(nikosBrowser);
    await alone.goto(chat);
    await expect(alone.getByText(QUESTION).first()).toBeVisible();
    await expect(alone.getByText('The stub answers.').first()).toBeVisible();
    await alone.close();
  });

  await check('the copy button works in the frame', async () => {
    await nikosBrowser.grantPermissions(['clipboard-read', 'clipboard-write'], { origin: HOST });
    await munin.getByRole('button', { name: 'Copy reply' }).first().click();
    await expect.poll(() => muninFrame(nikos).evaluate(() => navigator.clipboard.readText())).toContain('The stub answers.');
    await nikosBrowser.clearPermissions();
  });

  // All three work without `allow` while the page around has Munin's address. The sample
  // has it because it is there to be copied.
  await check('the frame asks for microphone, clipboard and full screen, and no header forbids them', async () => {
    await expect(nikos.locator('iframe[title="Munin"]')).toHaveAttribute('allow', 'microphone; clipboard-write; fullscreen');
    const allowed = await muninFrame(nikos).evaluate(() => ['microphone', 'clipboard-write', 'fullscreen']
      .filter(f => document.featurePolicy.allowsFeature(f)));
    expect(allowed).toEqual(['microphone', 'clipboard-write', 'fullscreen']);
  });

  const ada = await signIn(adaBrowser, 'ada');
  await check('somebody shares a document with her group', async () => {
    const hers = await openTab(ada);
    await hers.locator('input[type="file"]').first().setInputFiles(
      { name: `spokes-${RUN}.txt`, mimeType: 'text/plain', buffer: Buffer.from('Spokes are in the cellar.\n') });
    await expect(hers.getByRole('button', { name: `Remove attachment spokes-${RUN}.txt` })).toBeVisible();
    await openSettings(hers, 'Documents');
    await hers.getByLabel('New collection').fill(`Wheels ${RUN}`);
    await hers.getByRole('button', { name: 'Create', exact: true }).click();
    await hers.getByLabel(`Collection of spokes-${RUN}.txt`).selectOption({ label: `Wheels ${RUN}` });
    await hers.getByRole('button', { name: `Sharing of Wheels ${RUN}` }).click();
    await hers.getByRole('button', { name: 'Bicycle workshop' }).click();
    await expect(hers.getByRole('button', { name: 'Stop sharing with Bicycle workshop' })).toBeVisible();
  });
  await check('and somebody in the group sees it, with her name', async () => {
    await openTab(nikos);
    await openSettings(munin, 'Documents');
    await expect(munin.getByText(`By Ada Example, in "Wheels ${RUN}"`)).toBeVisible();
    await expect(munin.getByText(`spokes-${RUN}.txt`)).toBeVisible();
  });

  await check('an admin sees the people of the host', async () => {
    const hers = await openTab(ada);
    await openFromMenu(hers, 'Admin');
    await hers.getByRole('button', { name: 'Users', exact: true }).click();
    const row = hers.getByRole('row').filter({ hasText: 'Νίκος Παράδειγμα' });
    await expect(row).toContainText('Bicycle workshop');
    await expect(hers.getByRole('button', { name: 'Groups', exact: true })).toHaveCount(0);
  });
  await check('every page of Munin opens, and none shows a stored key where there is a name', async () => {
    const hers = await openTab(ada);
    // Something that only this page or tab has, then time for its requests, which are looked at below.
    const look = async (where, own) => {
      await expect(own, where).toBeVisible();
      await ada.waitForTimeout(700);
      if (/\bhg?-[pg]-\d/.test(await hers.locator('body').innerText())) throw new Error(`a stored key in ${where}`);
    };
    const heading = name => hers.getByRole('heading', { name, exact: true });
    await openFromMenu(hers, 'Settings');
    const settings = { General: 'Account', Personalization: 'How Munin works with you', Documents: 'Your documents', Credit: 'Credit Munin in a paper' };
    await expect(hers.getByRole('tab')).toHaveText(Object.keys(settings));
    for (const [name, own] of Object.entries(settings)) {
      await hers.getByRole('tab', { name, exact: true }).click();
      await look(`Settings, ${name}`, heading(own));
    }
    await openTab(ada);
    await openFromMenu(hers, 'Admin');
    const admin = {
      Activity: heading('Tracked users'), Usage: heading('Per-user usage'), Metrics: hers.getByRole('group', { name: 'Time range' }),
      Review: hers.getByText('No review yet.'), Compute: heading('Compute jobs'), Users: hers.getByRole('table', { name: 'Users' }),
      Announcement: hers.getByLabel('Announcement message'),
    };
    for (const [name, own] of Object.entries(admin)) {
      await hers.getByRole('button', { name, exact: true }).last().click();
      await look(`Admin, ${name}`, own);
    }
    // No corpus here (MUNIN_PACKS), so this address leads to the chat.
    const pages = { knowledge: ada.getByText('This installation has no shared paper collection'), compute: ada.getByRole('heading', { name: 'Compute' }), demo: ada.getByTestId('demo-deck') };
    for (const [path, own] of Object.entries(pages)) {
      await ada.goto(MUNIN + path);
      await expect(own, path).toBeVisible();
      await ada.waitForTimeout(1000);
    }
    await ada.goto(`${MUNIN}knowledge`);
    await expect(ada).toHaveURL(MUNIN);
    await expect(ada.getByTestId('composer-hint')).toHaveText('Type / for a mode.');
    for (const name of ['Knowledge', 'Sources']) await expect(ada.getByText(name, { exact: true })).toHaveCount(0);
    await ada.goto(HOST);
  });

  await check('no part of the page asks for something its server refuses', async () => {
    expect([...refused].filter(r => !NOT_HERE.includes(r)).sort()).toEqual([]);
  });
  allowRefusals = true;

  const block = (what, name) => adaBrowser.request.post(`${HOST}/${what}`, { headers: { Origin: HOST }, form: { name } });
  await check('blocked during an answer: he is told, and gets nothing more', async () => {
    await openTab(nikos);
    await ask(munin, 'Tell me slowly about brakes.');
    await expect(munin.getByText(/word2\b/)).toBeVisible();
    expect((await block('block', 'nikos')).status()).toBe(200);
    await expect(munin.getByText(/access has been blocked/i).first()).toBeVisible();
    const before = words(await munin.locator('body').innerText());
    await nikos.waitForTimeout(3000);
    expect(words(await munin.locator('body').innerText())).toBe(before);
    expect(before).toBeLessThan(60);
  });
  await check('and when he opens it again he gets a sentence, not the page', async () => {
    await nikos.goto(`${HOST}/tab`);
    await expect(munin.getByText('Your access has been blocked by an admin.')).toBeVisible();
    await expect(munin.getByTestId('composer-textarea')).toHaveCount(0);
  });
  await check('after the unblock he goes on', async () => {
    expect((await block('unblock', 'nikos')).status()).toBe(200);
    await nikos.goto(HOST);
    await openTab(nikos);
  });

  const DRAFT = 'A long text that he has not sent yet.';
  await check('signed out at the host: Munin says so and keeps the text', async () => {
    await munin.getByTestId('composer-textarea').fill(DRAFT);
    const other = await window_(nikosBrowser);
    await other.goto(HOST);
    await other.getByRole('button', { name: 'Sign out' }).click();
    await expect(other.getByPlaceholder('Password')).toBeVisible();
    await other.close();
    // Sending makes the page ask. It may have noticed before, and then nothing can be sent.
    const notice = munin.getByText(/session has ended/i).first();
    await munin.getByTestId('composer-send').click({ timeout: 2000 }).catch(async e => {
      if (!await notice.isVisible()) throw e;
    });
    await expect(notice).toBeVisible();
    const kept = await munin.getByTestId('composer-textarea').inputValue() + await munin.locator('body').innerText();
    expect(kept).toContain(DRAFT);
    // Nothing goes anywhere by itself, and there is no way to a login of Munin's.
    await nikos.waitForTimeout(2000);
    expect(nikos.url()).toBe(`${HOST}/tab`);
    await expect(munin.locator('a[href*="/login"]')).toHaveCount(0);
  });
  await check('"Reload" leads to the login of the host', async () => {
    await munin.getByRole('button', { name: /reload/i }).first().click();
    await expect(munin.getByPlaceholder('Password')).toBeVisible();
  });
  await check('which leads out of the frame, and the text is still there afterwards', async () => {
    await munin.getByPlaceholder('Name').fill('nikos');
    await munin.getByPlaceholder('Password').fill('nikos-sample');
    await munin.getByRole('button', { name: 'Sign in' }).click();
    await expect(nikos).toHaveURL(`${HOST}/`);
    await openTab(nikos);
    await expect(munin.getByTestId('composer-textarea')).toHaveValue(DRAFT);
    await nikos.getByRole('button', { name: 'Sign out' }).click();
    await expect(nikos.getByPlaceholder('Password')).toBeVisible();
  });

  // As the host's own forms do it, without a window.
  const atHost = (what, name) => nikosBrowser.request.post(`${HOST}/${what}`, {
    headers: { Origin: HOST }, form: name ? { name, password: `${name}-sample` } : {} });
  await check('the text is also there when he comes back to the address of his chat', async () => {
    const alone = await window_(nikosBrowser);
    await atHost('login', 'nikos');
    await alone.goto(chat);
    await expect(alone.getByText('The stub answers.').first()).toBeVisible();      // not the question: the list of chats has that earlier
    await alone.getByTestId('composer-textarea').fill(DRAFT);
    await atHost('logout');
    await alone.getByTestId('composer-textarea').press('Enter');
    await alone.getByRole('button', { name: /reload/i }).first().click();
    await expect(alone.getByPlaceholder('Password')).toBeVisible();
    await atHost('login', 'nikos');
    await alone.goto(chat);
    await expect(alone.getByText('The stub answers.').first()).toBeVisible();
    await expect(alone.getByTestId('composer-textarea')).toHaveValue(DRAFT);
    await atHost('logout');
    await alone.close();
  });

  await check('the next person in the same browser sees nothing of the first', async () => {
    // In the same tab, which still has what the first one left in it.
    const cleo = nikos;
    await cleo.getByPlaceholder('Name').fill('cleo');
    await cleo.getByPlaceholder('Password').fill('cleo-sample');
    await cleo.getByRole('button', { name: 'Sign in' }).click();
    const listed = cleo.waitForResponse(r => new URL(r.url()).pathname === '/munin/api/chats');
    const hers = await openTab(cleo);
    await expect(hers.getByText('Cleo Sample').first()).toBeVisible();
    await listed;
    await cleo.waitForTimeout(500);
    await expect(hers.getByTestId('chat-row')).toHaveCount(0);
    expect(await hers.getByTestId('composer-textarea').inputValue()).toBe('');
    const stored = await muninFrame(cleo).evaluate(() => JSON.stringify([{ ...localStorage }, { ...sessionStorage }]));
    for (const his of ['h-p-1002', 'tandem', 'Νίκος', chat.split('/').pop(), DRAFT]) expect(stored).not.toContain(his);
  });

  await check('a page that she left open does nothing in the name of the one after her', async () => {
    const left = await window_(nikosBrowser);
    await left.goto(MUNIN);
    await expect(left.getByText('Cleo Sample').first()).toBeVisible();
    await left.getByTestId('composer-textarea').fill(`Only Cleo may ask this, ${RUN}.`);
    await atHost('logout');
    await atHost('login', 'nikos');
    await left.waitForTimeout(2100);      // it has only just asked who this is
    // Coming back to the window. Playwright's windows always have the focus.
    await left.evaluate(() => { window.dispatchEvent(new Event('focus')); });
    await left.getByTestId('composer-textarea').press('Enter', { timeout: 1000 }).catch(() => {});      // may be loading again
    await expect(left.getByText('Νίκος Παράδειγμα').first()).toBeVisible();
    await expect(left.getByTestId('composer-textarea')).toHaveValue('');
    const chats = await nikosBrowser.request.get(`${MUNIN}api/chats`);
    expect(await chats.text()).not.toContain(`Only Cleo may ask this, ${RUN}`);
    await left.close();
  });

  await check('a page of another origin cannot show Munin in a frame', async () => {
    // Another port is another origin but the same site, so the host's cookie goes
    // along: only the policy can be what refuses it.
    const frame = `<!doctype html><iframe src="${MUNIN}"></iframe>`;
    const other = createServer((_, r) => r.end(frame)).listen(0, '127.0.0.1');
    await new Promise(r => other.once('listening', r));
    try {
      const page = await adaBrowser.newPage();
      const said = [];
      page.on('console', m => said.push(m.text()));
      await page.goto(`http://localhost:${other.address().port}/`);
      await expect.poll(() => page.frames()[1]?.url()).toBe('chrome-error://chromewebdata/');
      expect(said.join('\n')).toContain('frame-ancestors');
    } finally {
      other.close();
      other.closeAllConnections();
    }
  });

  await check('nothing was asked outside the host\'s address, or tried', async () => {
    expect([...outside].sort()).toEqual([]);
  });
  await check('no script failed', async () => {
    expect([...broken].sort()).toEqual([]);
  });
} finally {
  await browser.close();
}
if (problems) {
  console.error(`${problems} failed`);
  process.exit(1);
}
