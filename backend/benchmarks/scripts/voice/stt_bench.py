"""CPU speech-to-text benchmark: Parakeet TDT 0.6B v3 (int8 ONNX) vs faster-whisper
large-v3-turbo (int8), German + English FLEURS dev clips. Language auto-detected
(as a real call would). Prints per-model WER and latency; writes results JSON."""
import csv, json, os, re, sys, time, unicodedata
import soundfile as sf
import jiwer

ROOT = sys.argv[1]
N = int(sys.argv[2]) if len(sys.argv) > 2 else 30
THREADS = int(os.environ.get("BENCH_THREADS", "8"))


def norm(s):
    s = unicodedata.normalize("NFC", s.lower())
    s = re.sub(r"[^\w\s']", " ", s)
    return re.sub(r"\s+", " ", s).strip()


def clips(lang):
    rows = list(csv.reader(open(f"{ROOT}/data/fleurs/data/{lang}/dev.tsv"), delimiter="\t",
                           quoting=csv.QUOTE_NONE))
    out, seen = [], set()
    for r in rows:
        wav = f"{ROOT}/data/clips_{lang}/dev/{r[1]}"
        if r[1] in seen or not os.path.exists(wav):
            continue
        seen.add(r[1]); out.append((wav, r[3]))
        if len(out) == N:
            break
    return out


def run(name, fn, data):
    res = {}
    for lang, items in data.items():
        refs, hyps, proc, audio = [], [], [], []
        for i, (wav, ref) in enumerate(items):
            dur = sf.info(wav).duration
            t = time.perf_counter(); hyp = fn(wav); dt = time.perf_counter() - t
            if i == 0:  # first call includes warm-up; time it again
                t = time.perf_counter(); hyp = fn(wav); dt = time.perf_counter() - t
            refs.append(norm(ref)); hyps.append(norm(hyp)); proc.append(dt); audio.append(dur)
        ps = sorted(proc)
        res[lang] = {"n": len(items), "wer": round(jiwer.wer(refs, hyps), 4),
                     "rtf": round(sum(proc) / sum(audio), 4),
                     "mean_audio_s": round(sum(audio) / len(audio), 1),
                     "p50_s": round(ps[len(ps) // 2], 3), "p90_s": round(ps[int(len(ps) * 0.9)], 3),
                     "example": hyps[0][:120]}
        print(f"{name:28s} {lang}: WER {res[lang]['wer']:.3f}  RTF {res[lang]['rtf']:.3f}  "
              f"p50 {res[lang]['p50_s']}s p90 {res[lang]['p90_s']}s (clips ~{res[lang]['mean_audio_s']}s)",
              flush=True)
    return res


data = {l: clips(l) for l in ("de_de", "en_us")}
results = {"threads": THREADS}

SKIP_PK = os.environ.get("SKIP_PK") == "1"
import onnx_asr, onnxruntime as ort
so = ort.SessionOptions(); so.intra_op_num_threads = THREADS; so.inter_op_num_threads = 1
if not SKIP_PK:
  t = time.perf_counter()
  pk = onnx_asr.load_model("nemo-parakeet-tdt-0.6b-v3", quantization="int8", sess_options=so)
  print(f"parakeet load {time.perf_counter()-t:.1f}s", flush=True)
  results["parakeet-v3-int8"] = run("parakeet-tdt-0.6b-v3 int8", lambda w: pk.recognize(sf.read(w, dtype="float32")[0], sample_rate=sf.info(w).samplerate), data)
  del pk

from faster_whisper import WhisperModel
t = time.perf_counter()
wm = WhisperModel("large-v3-turbo", device="cpu", compute_type="int8", cpu_threads=THREADS)
print(f"whisper turbo load {time.perf_counter()-t:.1f}s", flush=True)
results["whisper-large-v3-turbo-int8"] = run(
    "whisper large-v3-turbo int8",
    lambda w: " ".join(s.text for s in wm.transcribe(sf.read(w, dtype="float32")[0], beam_size=1, vad_filter=False)[0]), data)

json.dump(results, open(f"{ROOT}/stt_results{'_w' if SKIP_PK else ''}.json", "w"), indent=1)
