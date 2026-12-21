// The New job form, also the editor of a draft ("Run again with changes" opens
// the copy here). The draft is created on the server when the first file is
// dropped, or at Submit; the other fields go to it with Submit.

import { useEffect, useId, useRef, useState } from 'react';
import type { DragEvent, FormEvent } from 'react';
import {
  createJob, deleteJob, deleteJobFile, fetchJobFiles, JobsApiError, submitJob, updateJob, uploadJobFile,
} from '../../lib/jobsApi';
import {
  checkArgs, checkName, checkResources, crossesDrain, formatBytes, formatMinutes, formatTime,
  hasEntryExtension, joinArgs, parseArgs, safeFileName,
} from '../../lib/jobsFormat';
import type { Job, JobOptions, Resources } from '../../lib/jobsTypes';
import { ErrorNotice } from '../ui/ErrorNotice';
import { ConfirmDialog } from '../ui/ConfirmDialog';
import { EXAMPLE_NAME, EXAMPLE_SCRIPT } from './exampleScript';
import {
  CARD, DANGER, FIELD_ERROR, HINT, INPUT, INPUT_INVALID, LABEL, NOTE_INFO, NOTE_WARN, PRIMARY, SECONDARY,
} from './jobsUi';

interface UploadItem {
  path: string; // "in/fit.py"
  size: number;
  sent: number;
  status: 'waiting' | 'uploading' | 'done' | 'error';
  error?: string;
  file?: File;
}

type NumField = 'cpus' | 'mem_gb' | 'time_min';

export interface NewJobFormProps {
  options: JobOptions;
  /** An existing draft to edit; none for a new job. */
  draft?: Job;
  onSubmitted: (job: Job) => void;
  /** Closed without submitting. `removed`: the draft was deleted. */
  onClose: (removed: boolean) => void;
}

const RESOURCE_FIELDS: Record<string, keyof Resources> = {
  cpus: 'cpus', mem_gb: 'mem_gb', gpus: 'gpus', time_min: 'time_min',
  'resources.cpus': 'cpus', 'resources.mem_gb': 'mem_gb', 'resources.gpus': 'gpus', 'resources.time_min': 'time_min',
};

export function NewJobForm({ options, draft, onSubmitted, onClose }: NewJobFormProps) {
  const uid = useId();
  const { limits, images } = options;
  const [name, setName] = useState(draft?.name ?? '');
  const [imageId, setImageId] = useState(draft?.image ?? images[0]?.id ?? '');
  const [entry, setEntry] = useState<string | null>(draft?.entry ?? null);
  const [argsText, setArgsText] = useState(joinArgs(draft?.args ?? []));
  const initial = draft?.resources ?? options.defaults;
  const [nums, setNums] = useState<Record<NumField, string>>({
    cpus: String(initial.cpus), mem_gb: String(initial.mem_gb), time_min: String(initial.time_min),
  });
  const [gpu, setGpu] = useState(initial.gpus === 1);
  const [notify, setNotify] = useState(draft?.notify ?? true);
  const [files, setFiles] = useState<UploadItem[]>([]);
  const [filesLoaded, setFilesLoaded] = useState(!draft);
  const [dragging, setDragging] = useState(false);
  const [attempted, setAttempted] = useState(false);
  const [serverFieldErrors, setServerFieldErrors] = useState<Partial<Record<keyof Resources | 'name' | 'entry' | 'args', string>>>({});
  const [formError, setFormError] = useState<string | null>(null);
  const [submitting, setSubmitting] = useState(false);
  const [confirmDiscard, setConfirmDiscard] = useState(false);

  // The ref is for the upload queue, which must not wait for a render; the
  // state is what the buttons show.
  const draftId = useRef<string | null>(draft?.id ?? null);
  const [draftCreated, setDraftCreated] = useState(!!draft);
  const creating = useRef<Promise<string> | null>(null);
  const queue = useRef<Promise<void>>(Promise.resolve());
  const controllers = useRef(new Map<string, AbortController>());
  const fileInput = useRef<HTMLInputElement>(null);
  const dragDepth = useRef(0);

  // An existing draft's inputs, so a reload or a rerun shows what is there.
  useEffect(() => {
    if (!draft) return;
    let cancelled = false;
    fetchJobFiles(draft.id)
      .then(list => {
        if (cancelled) return;
        setFiles(list.files.filter(f => f.path.startsWith('in/')).map(f => ({
          path: f.path, size: f.size, sent: f.size, status: 'done' as const,
        })));
        setFilesLoaded(true);
      })
      .catch(() => { if (!cancelled) setFilesLoaded(true); });
    return () => { cancelled = true; };
  }, [draft]);

  // Uploads still running stop when the form goes away.
  useEffect(() => {
    const running = controllers.current;
    return () => { running.forEach(c => c.abort()); };
  }, []);

  const image = images.find(i => i.id === imageId);
  const resources: Resources = {
    cpus: Number(nums.cpus), mem_gb: Number(nums.mem_gb), time_min: Number(nums.time_min), gpus: gpu ? 1 : 0,
  };
  const resourceErrors = { ...checkResources(resources, limits, image) };
  for (const k of Object.keys(nums) as NumField[]) {
    if (nums[k].trim() === '') resourceErrors[k] = 'Enter a number.';
  }
  const args = parseArgs(argsText);
  const argsError = checkArgs(args);
  const nameError = checkName(name);
  const entryChoices = files.filter(f => f.status === 'done' && hasEntryExtension(f.path, options.entry_extensions));
  const entryError = !entry
    ? 'Choose the file to run.'
    : !files.some(f => f.path === `in/${entry}` && f.status === 'done') && filesLoaded
      ? 'Upload this file first.'
      : null;
  const inputBytes = files.reduce((sum, f) => sum + f.size, 0);
  const uploading = files.some(f => f.status === 'uploading' || f.status === 'waiting');
  const failedUploads = files.some(f => f.status === 'error');
  const atActiveLimit = options.usage.active >= limits.max_active;
  const atGpuLimit = gpu && options.usage.gpu_active >= limits.max_gpu_jobs;
  const blocked = options.paused
    ? 'An admin has paused your jobs. You can prepare a job but not submit it.'
    : !options.accepting
      ? (options.notice || 'Compute is closed for now.')
      : atActiveLimit
        ? `You already have ${options.usage.active} jobs queued or running, the most you can have (${limits.max_active}). Wait for one to end or cancel one.`
        : atGpuLimit
          ? `You already have a GPU job queued or running (at most ${limits.max_gpu_jobs}).`
          : null;
  const timeOk = !resourceErrors.time_min;
  const drainWarning = timeOk && crossesDrain(options.next_drain, resources.time_min);

  const fieldError = (key: keyof Resources | 'name' | 'entry' | 'args'): string | null => {
    const local = key === 'name' ? nameError
      : key === 'entry' ? entryError
        : key === 'args' ? argsError
          : resourceErrors[key] ?? null;
    // Resource limits show as soon as they are broken; the rest after a Submit.
    const showLocal = key in resourceErrors || key === 'args' || attempted;
    return (showLocal ? local : null) ?? serverFieldErrors[key] ?? null;
  };

  const setNum = (k: NumField, v: string) => {
    setNums(n => ({ ...n, [k]: v }));
    setServerFieldErrors(e => ({ ...e, [k]: undefined }));
  };

  const pickImage = (id: string) => {
    setImageId(id);
    const next = images.find(i => i.id === id);
    if (next && !next.gpu) setGpu(false);
  };

  // ── Draft and uploads ──────────────────────────────────────────────────────

  const ensureDraft = (): Promise<string> => {
    if (draftId.current) return Promise.resolve(draftId.current);
    if (!creating.current) {
      creating.current = createJob({ name: name.trim() || 'Untitled job', image: imageId || undefined })
        .then(job => {
          draftId.current = job.id;
          setDraftCreated(true);
          return job.id;
        })
        .finally(() => { creating.current = null; });
    }
    return creating.current;
  };

  const patchFile = (path: string, patch: Partial<UploadItem>) => {
    setFiles(list => list.map(f => (f.path === path ? { ...f, ...patch } : f)));
  };

  const runUpload = (item: UploadItem, startOffset = 0) => {
    const controller = new AbortController();
    controllers.current.get(item.path)?.abort();
    controllers.current.set(item.path, controller);
    queue.current = queue.current.then(async () => {
      if (controller.signal.aborted) return;
      patchFile(item.path, { status: 'uploading', error: undefined });
      try {
        const id = await ensureDraft();
        await uploadJobFile(id, item.path, item.file as File, {
          startOffset,
          signal: controller.signal,
          onProgress: sent => patchFile(item.path, { sent }),
        });
        patchFile(item.path, { status: 'done', sent: item.size });
        const rel = item.path.slice(3);
        setEntry(current => current ?? (hasEntryExtension(rel, options.entry_extensions) ? rel : null));
      } catch (e) {
        if (e instanceof DOMException && e.name === 'AbortError') return;
        patchFile(item.path, { status: 'error', error: e instanceof Error ? e.message : 'The upload failed.' });
      } finally {
        if (controllers.current.get(item.path) === controller) controllers.current.delete(item.path);
      }
    });
  };

  const addFiles = (list: FileList | File[]) => {
    const incoming = Array.from(list);
    if (incoming.length === 0) return;
    setFormError(null);
    let total = inputBytes;
    let count = files.length;
    const accepted: UploadItem[] = [];
    const refused: string[] = [];
    for (const file of incoming) {
      const path = `in/${safeFileName(file.name)}`;
      const existing = files.find(f => f.path === path) ?? accepted.find(f => f.path === path);
      const nextTotal = total - (existing?.size ?? 0) + file.size;
      const nextCount = count + (existing ? 0 : 1);
      if (nextTotal > limits.max_input_bytes) {
        refused.push(`${file.name} would take the inputs past ${formatBytes(limits.max_input_bytes)}.`);
        continue;
      }
      if (nextCount > limits.max_files) {
        refused.push(`A job can have at most ${limits.max_files} input files.`);
        break;
      }
      total = nextTotal;
      count = nextCount;
      const item: UploadItem = { path, size: file.size, sent: 0, status: 'waiting', file };
      const at = accepted.findIndex(f => f.path === path);
      if (at >= 0) accepted[at] = item;
      else accepted.push(item);
    }
    if (refused.length) setFormError(refused.join(' '));
    if (accepted.length === 0) return;
    setFiles(current => {
      const kept = current.filter(f => !accepted.some(a => a.path === f.path));
      return [...kept, ...accepted];
    });
    accepted.forEach(item => runUpload(item));
  };

  const addExample = () => {
    addFiles([new File([EXAMPLE_SCRIPT], EXAMPLE_NAME, { type: 'text/x-python' })]);
    if (!name.trim()) setName('example');
  };

  const retryUpload = (item: UploadItem) => {
    if (!item.file) return;
    runUpload(item, item.sent < item.size ? item.sent : 0);
  };

  const removeFile = async (item: UploadItem) => {
    controllers.current.get(item.path)?.abort();
    setFiles(list => list.filter(f => f.path !== item.path));
    if (entry === item.path.slice(3)) setEntry(null);
    if (item.status === 'done' && draftId.current) {
      try {
        await deleteJobFile(draftId.current, item.path);
      } catch (e) {
        setFormError(e instanceof Error ? e.message : 'Could not remove the file.');
      }
    }
  };

  const onDragEnter = (e: DragEvent) => {
    if (!e.dataTransfer?.types?.includes('Files')) return;
    e.preventDefault();
    dragDepth.current += 1;
    setDragging(true);
  };
  const onDragLeave = () => {
    dragDepth.current = Math.max(0, dragDepth.current - 1);
    if (dragDepth.current === 0) setDragging(false);
  };
  const onDrop = (e: DragEvent) => {
    e.preventDefault();
    dragDepth.current = 0;
    setDragging(false);
    if (e.dataTransfer?.files?.length) addFiles(e.dataTransfer.files);
  };

  // ── Submit ─────────────────────────────────────────────────────────────────

  const submit = async (e: FormEvent) => {
    e.preventDefault();
    setAttempted(true);
    setFormError(null);
    setServerFieldErrors({});
    if (nameError || entryError || argsError || Object.keys(resourceErrors).length > 0) {
      setFormError('Check the fields marked below.');
      return;
    }
    if (uploading) {
      setFormError('Wait for the uploads to finish.');
      return;
    }
    if (failedUploads) {
      setFormError('Some files did not upload. Retry or remove them.');
      return;
    }
    if (blocked) {
      setFormError(blocked);
      return;
    }
    setSubmitting(true);
    try {
      const id = await ensureDraft();
      await updateJob(id, { name: name.trim(), image: imageId, entry, args, resources, notify });
      const job = await submitJob(id);
      onSubmitted(job);
    } catch (err) {
      if (err instanceof JobsApiError && err.field) {
        const key = RESOURCE_FIELDS[err.field] ?? (['name', 'entry', 'args'].includes(err.field) ? err.field : null);
        if (key) setServerFieldErrors({ [key]: err.message });
      }
      if (err instanceof JobsApiError && err.code === 'entry_missing') {
        setServerFieldErrors({ entry: err.message });
      }
      setFormError(err instanceof Error ? err.message : 'Could not submit the job.');
    } finally {
      setSubmitting(false);
    }
  };

  const discard = async () => {
    controllers.current.forEach(c => c.abort());
    const id = draftId.current;
    if (id) {
      try {
        await deleteJob(id);
      } catch (e) {
        setConfirmDiscard(false);
        setFormError(e instanceof Error ? e.message : 'Could not discard the draft.');
        return;
      }
    }
    setConfirmDiscard(false);
    onClose(!!id);
  };

  const ids = {
    name: `${uid}-name`, args: `${uid}-args`, entry: `${uid}-entry`, files: `${uid}-files`,
    cpus: `${uid}-cpus`, mem_gb: `${uid}-mem`, time_min: `${uid}-time`, gpus: `${uid}-gpu`,
  };
  const describe = (id: string, error: string | null) => (error ? `${id}-hint ${id}-error` : `${id}-hint`);

  return (
    <form onSubmit={submit} noValidate className={`${CARD} p-5 space-y-6`} aria-labelledby={`${uid}-title`}>
      <div className="flex items-start justify-between gap-3">
        <div>
          <h3 id={`${uid}-title`} className="text-lg font-semibold text-text-primary">
            {draft?.rerun_of ? 'Run again with changes' : draft ? 'Draft job' : 'New job'}
          </h3>
          {draft && <p className={HINT}>Drafts are removed {formatTime(draft.expires_at)} if not submitted.</p>}
        </div>
      </div>

      {/* What a job can and cannot do. */}
      <div className={NOTE_INFO}>
        <p className="font-medium mb-1">What a job can do</p>
        <ul className="list-disc pl-5 space-y-0.5 text-text-secondary">
          <li>It runs your script or notebook on the cluster, in the image you pick, with the files you upload.</li>
          <li>It has no network: it cannot download data or install packages. Upload everything it needs.</li>
          <li>Inputs up to {formatBytes(limits.max_input_bytes)}, results up to {formatBytes(limits.max_output_bytes)}. Results are kept {limits.retention_days} days after the job ends, then deleted.</li>
          <li>Do not upload personal or confidential data.</li>
        </ul>
      </div>

      {blocked && <div role="status" className={NOTE_WARN}>{blocked}</div>}

      {/* Name */}
      <div>
        <label htmlFor={ids.name} className={LABEL}>Name</label>
        <input
          id={ids.name}
          type="text"
          value={name}
          maxLength={80}
          onChange={e => setName(e.target.value)}
          placeholder="e.g. fit spectra"
          aria-invalid={!!fieldError('name')}
          aria-describedby={fieldError('name') ? `${ids.name}-error` : undefined}
          className={`${INPUT} ${fieldError('name') ? INPUT_INVALID : ''}`}
        />
        {fieldError('name') && <p id={`${ids.name}-error`} className={FIELD_ERROR}>{fieldError('name')}</p>}
      </div>

      {/* Image */}
      <fieldset>
        <legend className={LABEL}>Image</legend>
        <div className="grid gap-2 md:grid-cols-2">
          {images.map(img => (
            <label
              key={img.id}
              className={`block p-3 rounded-lg border cursor-pointer transition-colors ${
                imageId === img.id ? 'border-accent bg-accent/10' : 'border-border bg-bg-tertiary hover:border-text-secondary'
              }`}
            >
              <span className="flex items-center gap-2">
                <input
                  type="radio"
                  name={`${uid}-image`}
                  value={img.id}
                  checked={imageId === img.id}
                  onChange={() => pickImage(img.id)}
                  className="accent-[var(--color-accent)]"
                />
                <span className="text-sm font-medium text-text-primary">{img.label}</span>
                {img.gpu && <span className="text-[11px] px-1.5 py-0.5 rounded bg-bg-primary border border-border text-text-secondary">GPU</span>}
              </span>
              <span className="block text-xs text-text-secondary mt-1">{img.description}</span>
              <span className="block text-xs text-text-secondary mt-1">Contains: {img.packages.join(', ')}</span>
            </label>
          ))}
        </div>
      </fieldset>

      {/* Inputs */}
      <div>
        <span id={ids.files} className={LABEL}>Input files</span>
        <div
          role="group"
          aria-labelledby={ids.files}
          data-testid="jobs-dropzone"
          onDragEnter={onDragEnter}
          onDragOver={e => { if (e.dataTransfer?.types?.includes('Files')) e.preventDefault(); }}
          onDragLeave={onDragLeave}
          onDrop={onDrop}
          className={`rounded-lg border-2 border-dashed px-4 py-6 text-center transition-colors ${
            dragging ? 'border-accent bg-accent/10' : 'border-border bg-bg-tertiary/40'
          }`}
        >
          <p className="text-sm text-text-secondary">
            Drop your script, notebook and data here, or{' '}
            <button type="button" onClick={() => fileInput.current?.click()} className="text-accent hover:underline cursor-pointer">
              choose files
            </button>.
          </p>
          {!files.some(f => f.path === `in/${EXAMPLE_NAME}`) && (
            <p className="mt-1 text-sm text-text-secondary">
              First time?{' '}
              <button type="button" onClick={addExample} className="text-accent hover:underline cursor-pointer">
                Add an example script
              </button>{' '}
              that prints to the log and saves a CSV and a plot.
            </p>
          )}
          <details className="mt-2 text-left">
            <summary className="text-center text-xs text-text-secondary hover:text-text-primary cursor-pointer">Show the example</summary>
            <pre className="mt-2 max-h-72 overflow-auto rounded-lg border border-border bg-bg-primary p-3 text-xs font-mono text-text-primary whitespace-pre">{EXAMPLE_SCRIPT}</pre>
          </details>
          <p className={HINT}>{formatBytes(inputBytes)} of {formatBytes(limits.max_input_bytes)} used. Files go to /in, read only; the job writes its results to /work.</p>
          <input
            ref={fileInput}
            type="file"
            multiple
            aria-label="Choose input files"
            className="sr-only"
            tabIndex={-1}
            onChange={e => { if (e.target.files) addFiles(e.target.files); e.target.value = ''; }}
          />
        </div>
        {files.length > 0 && (
          <ul aria-label="Input files" className="mt-2 divide-y divide-border border border-border rounded-lg">
            {files.map(f => (
              <li key={f.path} className="flex flex-wrap items-center gap-x-3 gap-y-1 px-3 py-2 text-sm">
                <span className="flex-1 min-w-0 truncate text-text-primary font-mono text-xs">{f.path.slice(3)}</span>
                <span className="text-xs text-text-secondary tabular-nums">{formatBytes(f.size)}</span>
                {(f.status === 'uploading' || f.status === 'waiting') && (
                  <span className="w-28 flex items-center gap-2">
                    <span
                      role="progressbar"
                      aria-label={`Uploading ${f.path.slice(3)}`}
                      aria-valuemin={0}
                      aria-valuemax={100}
                      aria-valuenow={f.size ? Math.round((f.sent / f.size) * 100) : 0}
                      className="flex-1 h-1.5 rounded bg-bg-primary overflow-hidden"
                    >
                      <span className="block h-full bg-accent" style={{ width: `${f.size ? (f.sent / f.size) * 100 : 0}%` }} />
                    </span>
                    <span className="text-xs text-text-secondary tabular-nums">{f.size ? Math.round((f.sent / f.size) * 100) : 0}%</span>
                  </span>
                )}
                {f.status === 'done' && <span className="text-xs text-success">Uploaded</span>}
                {f.status === 'error' && (
                  <span className="text-xs text-error">
                    {f.error}{' '}
                    {f.file && <button type="button" onClick={() => retryUpload(f)} className="underline cursor-pointer">Retry</button>}
                  </span>
                )}
                <button
                  type="button"
                  onClick={() => void removeFile(f)}
                  aria-label={`Remove ${f.path.slice(3)}`}
                  className="text-xs text-text-secondary hover:text-error cursor-pointer"
                >Remove</button>
              </li>
            ))}
          </ul>
        )}
      </div>

      {/* Entry */}
      <div>
        <label htmlFor={ids.entry} className={LABEL}>File to run</label>
        <select
          id={ids.entry}
          value={entry ?? ''}
          onChange={e => { setEntry(e.target.value || null); setServerFieldErrors(s => ({ ...s, entry: undefined })); }}
          aria-invalid={!!fieldError('entry')}
          aria-describedby={describe(ids.entry, fieldError('entry'))}
          className={`${INPUT} cursor-pointer ${fieldError('entry') ? INPUT_INVALID : ''}`}
        >
          <option value="">{entryChoices.length ? 'Choose a file' : 'Upload a .py, .sh or .ipynb file first'}</option>
          {entry && !entryChoices.some(f => f.path === `in/${entry}`) && <option value={entry}>{entry}</option>}
          {entryChoices.map(f => <option key={f.path} value={f.path.slice(3)}>{f.path.slice(3)}</option>)}
        </select>
        <p id={`${ids.entry}-hint`} className={HINT}>
          A Python script runs with python, a shell script with bash, a notebook with papermill (its run copy lands in the results).
        </p>
        {fieldError('entry') && <p id={`${ids.entry}-error`} className={FIELD_ERROR}>{fieldError('entry')}</p>}
      </div>

      {/* Arguments */}
      <div>
        <label htmlFor={ids.args} className={LABEL}>Arguments <span className="text-text-secondary">(optional)</span></label>
        <input
          id={ids.args}
          type="text"
          value={argsText}
          onChange={e => setArgsText(e.target.value)}
          placeholder="e.g. --n 100 data.csv"
          aria-invalid={!!fieldError('args')}
          aria-describedby={describe(ids.args, fieldError('args'))}
          className={`${INPUT} font-mono ${fieldError('args') ? INPUT_INVALID : ''}`}
        />
        <p id={`${ids.args}-hint`} className={HINT}>Passed to the script after its name. Quote an argument that has spaces. Notebooks take none.</p>
        {fieldError('args') && <p id={`${ids.args}-error`} className={FIELD_ERROR}>{fieldError('args')}</p>}
      </div>

      {/* Resources */}
      <fieldset>
        <legend className="text-sm font-medium text-text-primary mb-2">Resources</legend>
        <div className="grid gap-4 sm:grid-cols-3">
          <NumberField id={ids.cpus} label="CPUs" value={nums.cpus} min={1} max={limits.max_cpus}
            hint={`1 to ${limits.max_cpus}`} error={fieldError('cpus')} onChange={v => setNum('cpus', v)} />
          <NumberField id={ids.mem_gb} label="Memory (GB)" value={nums.mem_gb} min={1} max={limits.max_mem_gb}
            hint={`1 to ${limits.max_mem_gb} GB`} error={fieldError('mem_gb')} onChange={v => setNum('mem_gb', v)} />
          <NumberField id={ids.time_min} label="Time limit (minutes)" value={nums.time_min} min={1} max={limits.max_time_min}
            hint={`Up to ${formatMinutes(limits.max_time_min)}. The job is stopped when it runs out.`}
            error={fieldError('time_min')} onChange={v => setNum('time_min', v)} />
        </div>
        <div className="mt-3">
          <label className="inline-flex items-center gap-2 text-sm text-text-primary cursor-pointer">
            <input
              id={ids.gpus}
              type="checkbox"
              checked={gpu}
              disabled={!image?.gpu || limits.max_gpu_jobs < 1}
              onChange={e => { setGpu(e.target.checked); setServerFieldErrors(s => ({ ...s, gpus: undefined })); }}
              aria-describedby={`${ids.gpus}-hint`}
              className="accent-[var(--color-accent)]"
            />
            Use a GPU
          </label>
          <p id={`${ids.gpus}-hint`} className={HINT}>
            {limits.max_gpu_jobs < 1
              ? 'Your jobs cannot use a GPU.'
              : image?.gpu
                ? `One GPU. You can have ${limits.max_gpu_jobs} GPU job${limits.max_gpu_jobs === 1 ? '' : 's'} queued or running.`
                : `Pick an image with GPU support (${images.filter(i => i.gpu).map(i => i.label).join(', ') || 'none offered'}) to use one.`}
          </p>
          {fieldError('gpus') && <p className={FIELD_ERROR}>{fieldError('gpus')}</p>}
        </div>
        {drainWarning && (
          <p role="status" className={`${NOTE_WARN} mt-3`}>
            The cluster has its weekly maintenance from {formatTime(options.next_drain)}. A job whose time limit runs into it waits until after it, so a shorter limit may start sooner.
          </p>
        )}
      </fieldset>

      {/* Notify */}
      <label className="flex items-center gap-2 text-sm text-text-primary cursor-pointer">
        <input type="checkbox" checked={notify} onChange={e => setNotify(e.target.checked)} className="accent-[var(--color-accent)]" />
        Email me when it ends
      </label>

      {formError && <ErrorNotice message={formError} onDismiss={() => setFormError(null)} />}

      <div className="flex flex-wrap items-center gap-3">
        <button type="submit" disabled={submitting} className={PRIMARY}>
          {submitting ? 'Submitting...' : 'Submit job'}
        </button>
        <button type="button" onClick={() => onClose(false)} className={SECONDARY}>
          {draftCreated ? 'Keep as draft' : 'Cancel'}
        </button>
        {draftCreated && (
          <button type="button" onClick={() => setConfirmDiscard(true)} className={DANGER}>Discard draft</button>
        )}
        <span className="text-xs text-text-secondary">
          {options.usage.active} of {limits.max_active} jobs queued or running
        </span>
      </div>

      {confirmDiscard && (
        <ConfirmDialog
          title="Discard this draft?"
          confirmLabel="Discard draft"
          busyLabel="Discarding..."
          onConfirm={discard}
          onCancel={() => setConfirmDiscard(false)}
        >
          Its uploaded files are deleted.
        </ConfirmDialog>
      )}
    </form>
  );
}

function NumberField({ id, label, value, min, max, hint, error, onChange }: {
  id: string;
  label: string;
  value: string;
  min: number;
  max: number;
  hint: string;
  error: string | null;
  onChange: (v: string) => void;
}) {
  return (
    <div>
      <label htmlFor={id} className={LABEL}>{label}</label>
      <input
        id={id}
        type="number"
        inputMode="numeric"
        min={min}
        max={max}
        step={1}
        value={value}
        onChange={e => onChange(e.target.value)}
        aria-invalid={!!error}
        aria-describedby={error ? `${id}-hint ${id}-error` : `${id}-hint`}
        className={`${INPUT} tabular-nums ${error ? INPUT_INVALID : ''}`}
      />
      <p id={`${id}-hint`} className={HINT}>{hint}</p>
      {error && <p id={`${id}-error`} className={FIELD_ERROR}>{error}</p>}
    </div>
  );
}
