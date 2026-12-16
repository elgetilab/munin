"""CPU text-to-speech benchmark: Piper voices (German + English) and Kokoro-82M
(English; fp32 and int8 ONNX). Per voice: time to first audio for the first
sentence (what a sentence-split voice call waits for), total real-time factor
over a short answer, and a WAV of the whole answer to listen to."""
import json, os, sys, time, wave
import numpy as np
import soundfile as sf

ROOT = sys.argv[1]
THREADS = int(os.environ.get("BENCH_THREADS", "8"))
OUT = f"{ROOT}/audio"; os.makedirs(OUT, exist_ok=True)

TEXT = {
    "de": ["Die Studie von 2021 zeigt, dass der Effekt bei höheren Temperaturen deutlich schwächer wird.",
           "In deinen hochgeladenen Daten liegt das Maximum bei etwa 340 Millitesla, also im erwarteten Bereich.",
           "Wenn du möchtest, kann ich die drei wichtigsten Arbeiten dazu zusammenfassen und die Unterschiede in den Methoden vergleichen."],
    "en": ["The 2021 study shows that the effect becomes much weaker at higher temperatures.",
           "In your uploaded data the maximum sits at about 340 millitesla, which is in the expected range.",
           "If you like, I can summarize the three most relevant papers and compare how their methods differ."],
}
results = {"threads": THREADS}


def bench(name, lang, synth, sr):
    """synth(sentence) -> float32 mono array."""
    synth("Warm up.")
    t = time.perf_counter(); first = synth(TEXT[lang][0]); ttfa = time.perf_counter() - t
    chunks, proc = [first], ttfa
    for s in TEXT[lang][1:]:
        t = time.perf_counter(); chunks.append(synth(s)); proc += time.perf_counter() - t
    audio = np.concatenate([np.concatenate([c, np.zeros(int(sr * 0.25), np.float32)]) for c in chunks])
    dur = len(audio) / sr
    sf.write(f"{OUT}/{name}.wav", audio, sr)
    results[name] = {"lang": lang, "first_sentence_s": round(ttfa, 3), "rtf": round(proc / dur, 4),
                     "audio_s": round(dur, 1)}
    print(f"{name:32s} {lang}: first sentence {ttfa:.2f}s  RTF {proc/dur:.3f}  ({dur:.1f}s audio)", flush=True)


# --- Piper ---
from piper import PiperVoice
from piper.config import SynthesisConfig
for rel, lang in [("de/de_DE/thorsten/high/de_DE-thorsten-high", "de"),
                  ("de/de_DE/thorsten/medium/de_DE-thorsten-medium", "de"),
                  ("de/de_DE/kerstin/low/de_DE-kerstin-low", "de"),
                  ("en/en_US/lessac/high/en_US-lessac-high", "en"),
                  ("en/en_GB/alba/medium/en_GB-alba-medium", "en")]:
    v = PiperVoice.load(f"{ROOT}/data/tts/piper/{rel}.onnx")
    sr = v.config.sample_rate

    def synth(text, v=v):
        return np.concatenate([c.audio_float_array for c in v.synthesize(text)]).astype(np.float32)
    bench("piper-" + os.path.basename(rel), lang, synth, sr)

# --- Kokoro ---
import onnxruntime as ort
from kokoro_onnx import Kokoro
for fn in ("kokoro-v1.0.onnx", "kokoro-v1.0.int8.onnx"):
    so = ort.SessionOptions(); so.intra_op_num_threads = THREADS
    sess = ort.InferenceSession(f"{ROOT}/data/tts/{fn}", so, providers=["CPUExecutionProvider"])
    k = Kokoro.from_session(sess, f"{ROOT}/data/tts/voices-v1.0.bin")
    for voice in ("af_heart", "bm_george"):
        def synth(text, k=k, voice=voice):
            a, _ = k.create(text, voice=voice, speed=1.0, lang="en-us" if voice.startswith("a") else "en-gb")
            return a.astype(np.float32)
        bench(f"kokoro-{'int8' if 'int8' in fn else 'fp32'}-{voice}", "en", synth, 24000)

json.dump(results, open(f"{ROOT}/tts_results.json", "w"), indent=1)
