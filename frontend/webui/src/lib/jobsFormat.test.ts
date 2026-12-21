import {
  checkArgs, checkName, checkResources, crossesDrain, drainSoon, formatBytes, formatDuration, formatMinutes,
  hasEntryExtension, joinArgs, parseArgs, parseCsv, previewKind, reasonText, runtimeSeconds, safeFileName, waitText,
} from './jobsFormat';
import { MOCK_JOB_LIMITS, MOCK_JOB_OPTIONS } from '../test/jobsHandlers';

const [CPU_IMAGE, GPU_IMAGE] = MOCK_JOB_OPTIONS.images;
const ok = { cpus: 2, mem_gb: 8, gpus: 0, time_min: 60 };

describe('checkResources', () => {
  it('accepts resources within the limits', () => {
    expect(checkResources(ok, MOCK_JOB_LIMITS, CPU_IMAGE)).toEqual({});
    expect(checkResources({ cpus: 8, mem_gb: 32, gpus: 1, time_min: 240 }, MOCK_JOB_LIMITS, GPU_IMAGE)).toEqual({});
  });

  it('names each field over or under its limit', () => {
    const errors = checkResources({ cpus: 9, mem_gb: 33, gpus: 0, time_min: 241 }, MOCK_JOB_LIMITS, CPU_IMAGE);
    expect(errors.cpus).toBe('Choose 1 to 8 CPUs.');
    expect(errors.mem_gb).toBe('Choose 1 to 32 GB of memory.');
    expect(errors.time_min).toMatch(/1 to 240 minutes \(4 h\)/);
    expect(checkResources({ ...ok, cpus: 0 }, MOCK_JOB_LIMITS, CPU_IMAGE).cpus).toBeDefined();
    expect(checkResources({ ...ok, cpus: 1.5 }, MOCK_JOB_LIMITS, CPU_IMAGE).cpus).toBeDefined();
  });

  it('refuses a GPU on an image without one, or for a user with no GPU jobs', () => {
    expect(checkResources({ ...ok, gpus: 1 }, MOCK_JOB_LIMITS, CPU_IMAGE).gpus).toMatch(/no GPU support/);
    expect(checkResources({ ...ok, gpus: 1 }, { ...MOCK_JOB_LIMITS, max_gpu_jobs: 0 }, GPU_IMAGE).gpus).toMatch(/cannot use a GPU/);
    expect(checkResources({ ...ok, gpus: 2 }, MOCK_JOB_LIMITS, GPU_IMAGE).gpus).toMatch(/one GPU at most/);
  });

  it('follows a lowered per-user limit', () => {
    expect(checkResources({ ...ok, mem_gb: 20 }, { ...MOCK_JOB_LIMITS, max_mem_gb: 16 }, CPU_IMAGE).mem_gb).toBe('Choose 1 to 16 GB of memory.');
  });
});

describe('names, arguments and files', () => {
  it('checks the name', () => {
    expect(checkName('  ')).toMatch(/name/);
    expect(checkName('x'.repeat(81))).toMatch(/80/);
    expect(checkName('a\u0007b')).toMatch(/control/);
    expect(checkName(' fit spectra ')).toBeNull();
  });

  it('splits arguments like a shell for plain cases, and back', () => {
    expect(parseArgs('--n 100  "a b" \'c d\' ""')).toEqual(['--n', '100', 'a b', 'c d', '']);
    expect(parseArgs('')).toEqual([]);
    expect(joinArgs(['--n', '100', 'a b', ''])).toBe('--n 100 "a b" ""');
    expect(parseArgs(joinArgs(['say "hi"', 'x']))).toEqual(['say "hi"', 'x']);
    expect(checkArgs(Array(33).fill('a'))).toMatch(/32/);
    expect(checkArgs(['x'.repeat(257)])).toMatch(/256/);
    expect(checkArgs(['ok'])).toBeNull();
  });

  it('makes a file name one safe path segment', () => {
    expect(safeFileName('fit.py')).toBe('fit.py');
    expect(safeFileName('.hidden')).toBe('_.hidden');
    expect(safeFileName('-rf')).toBe('_-rf');
    expect(safeFileName('a/b\\c?.csv')).toBe('a_b_c_.csv');
    expect(safeFileName('Messung ä.csv')).toBe('Messung _.csv');
    expect(safeFileName('x'.repeat(300)).length).toBeLessThanOrEqual(128);
  });

  it('knows the entry extensions', () => {
    expect(hasEntryExtension('fit.PY', ['.py'])).toBe(true);
    expect(hasEntryExtension('data.csv', ['.py', '.sh', '.ipynb'])).toBe(false);
  });
});

describe('words and numbers', () => {
  it('formats sizes and durations', () => {
    expect(formatBytes(null)).toBe('-');
    expect(formatBytes(512)).toBe('512 B');
    expect(formatBytes(2048)).toBe('2 KB');
    expect(formatBytes(2147483648)).toBe('2 GB');
    expect(formatBytes(10737418240)).toBe('10 GB');
    expect(formatDuration(45)).toBe('45 s');
    expect(formatDuration(754)).toBe('12 min 34 s');
    expect(formatDuration(600)).toBe('10 min');
    expect(formatDuration(3900)).toBe('1 h 05 min');
    expect(formatMinutes(240)).toBe('4 h');
    expect(formatMinutes(90)).toBe('1 h 30 min');
  });

  it('computes the runtime from the start, to the end or now', () => {
    const job = { started_at: '2026-12-21T10:00:00Z', ended_at: null, usage: null };
    expect(runtimeSeconds(job, Date.parse('2026-12-21T10:01:30Z'))).toBe(90);
    expect(runtimeSeconds({ ...job, ended_at: '2026-12-21T10:00:10Z' })).toBe(10);
    expect(runtimeSeconds({ started_at: null, ended_at: null, usage: null })).toBeNull();
  });

  it('says why in plain words', () => {
    expect(reasonText({ reason: 'exit_nonzero', exit_code: 2 })).toBe('The program ended with exit code 2.');
    expect(reasonText({ reason: 'memory_limit', exit_code: null })).toMatch(/ran out of memory/);
    expect(reasonText({ reason: null, exit_code: 0 })).toBeNull();
    expect(waitText('maintenance')).toMatch(/maintenance/);
    expect(waitText(null)).toBeNull();
  });

  it('warns when a time limit runs into the drain', () => {
    const drain = '2026-12-28T03:00:00Z';
    const twoHoursBefore = Date.parse('2026-12-28T01:00:00Z');
    expect(crossesDrain(drain, 60, twoHoursBefore)).toBe(false);
    expect(crossesDrain(drain, 180, twoHoursBefore)).toBe(true);
    expect(crossesDrain(null, 180, twoHoursBefore)).toBe(false);
    expect(drainSoon(drain, 24, twoHoursBefore)).toBe(true);
    expect(drainSoon(drain, 24, Date.parse('2026-12-21T03:00:00Z'))).toBe(false);
  });
});

describe('previews', () => {
  it('picks what can be shown in place', () => {
    expect(previewKind({ path: 'work/a.csv', size: 10, mtime: null })).toBe('csv');
    expect(previewKind({ path: 'work/plot.PNG', size: 10, mtime: null })).toBe('image');
    expect(previewKind({ path: 'work/a.txt', size: 2 * 1024 * 1024, mtime: null })).toBeNull();
    expect(previewKind({ path: 'work/model.pt', size: 10, mtime: null })).toBeNull();
  });

  it('reads a CSV with quotes, to 200 rows', () => {
    expect(parseCsv('x,y\n1,"a, b"\n2,"say ""hi"""\n')).toEqual([['x', 'y'], ['1', 'a, b'], ['2', 'say "hi"']]);
    expect(parseCsv('a\tb\r\n1\t2', true)).toEqual([['a', 'b'], ['1', '2']]);
    const big = Array.from({ length: 500 }, (_, i) => String(i)).join('\n');
    expect(parseCsv(big)).toHaveLength(200);
  });
});
