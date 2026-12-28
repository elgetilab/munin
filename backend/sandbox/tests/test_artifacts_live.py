"""
S0 plumbing checks for artifacts, figure descriptions, inputs and bundles,
against a running sandbox service (docs/agent-track/LAB-ANALYSIS-PLAN.md).

What must hold:
- every file user code writes (also in subfolders) becomes an artifact with a
  sha256, and its link serves exactly those bytes forever, even after the
  file is overwritten (the overwrite becomes a new version);
- unchanged files are not re-surfaced; links planted by user code never are;
- saved and inline matplotlib figures carry a description that matches what
  was drawn (scales, error bars, bar heights, size, dpi, layout problems);
- uploaded inputs are readable by user code but cannot be altered by it, and
  zip uploads are extracted safely;
- a bundle verifies against its own SHA256SUMS, holds every version, the
  inputs and the code, and its analysis.py reproduces the outputs.

Runs INSIDE a standalone container of the sandbox image, never against
production (same setup as test_isolation_live.py):

    docker run -d --name sbx-art --network none --cap-add SYS_ADMIN \\
        --pids-limit 2048 munin-sandbox:<tag>
    docker cp tests/test_artifacts_live.py sbx-art:/tmp/
    docker exec sbx-art python /tmp/test_artifacts_live.py
"""

from __future__ import annotations

import hashlib
import io
import json
import os
import subprocess
import sys
import tempfile
import zipfile

import httpx

BASE = os.environ.get("SANDBOX_TEST_URL", "http://127.0.0.1:8090")
A = "aaaaaaaa-0000-4000-8000-0000000000a1"
C = "cccccccc-0000-4000-8000-0000000000c1"

c = httpx.Client(base_url=BASE, timeout=120)
results: list[bool] = []


def check(name: str, ok: bool, detail: str = "") -> None:
    results.append(bool(ok))
    print(f"[{'PASS' if ok else 'FAIL'}] {name}{(' - ' + str(detail)) if detail and not ok else ''}")


def run(cid: str, code: str, timeout_s: float = 60) -> dict:
    r = c.post(f"/exec/{cid}", json={"code": code, "timeout_s": timeout_s})
    r.raise_for_status()
    return r.json()


def by_name(resp: dict, name: str) -> list[dict]:
    return [a for a in resp["artifacts"] if a["filename"] == name]


def fetch(cid: str, aid: str) -> httpx.Response:
    return c.get(f"/artifacts/{cid}/{aid}")


def sha(b: bytes) -> str:
    return hashlib.sha256(b).hexdigest()


def full_entry(cid: str, aid: str) -> dict:
    r = c.get(f"/artifacts/{cid}", params={"include_figures": True})
    return next(e for e in r.json()["artifacts"] if e["id"] == aid)


# ---- versioned, immutable artifacts ----------------------------------------

r1 = run(A, "open('result.csv','w').write('x,y\\n1,2\\n')")
v1 = by_name(r1, "result.csv")
check("new file surfaces with sha256", len(v1) == 1 and len(v1[0].get("sha256", "")) == 64, r1)
check("exec reports seq and code hash", r1.get("exec_seq") == 1 and len(r1.get("code_sha") or "") == 64, r1)
body1 = fetch(A, v1[0]["id"]).content
check("link serves the recorded bytes", sha(body1) == v1[0]["sha256"] and body1 == b"x,y\n1,2\n")

r2 = run(A, "open('result.csv','w').write('x,y\\n1,3\\n')")
v2 = by_name(r2, "result.csv")
check("overwrite becomes a new version",
      len(v2) == 1 and v2[0]["id"] != v1[0]["id"] and v2[0]["version"] == 2
      and v2[0]["previous_id"] == v1[0]["id"], r2)
check("old link still serves the old bytes", fetch(A, v1[0]["id"]).content == b"x,y\n1,2\n")
check("new link serves the new bytes", fetch(A, v2[0]["id"]).content == b"x,y\n1,3\n")

r3 = run(A, "import os; open('result.csv','w').write('x,y\\n1,3\\n'); os.utime('result.csv')")
check("rewriting identical bytes surfaces nothing", not by_name(r3, "result.csv"), r3)

r4 = run(A, "print('nothing written')")
check("untouched files are not re-surfaced", r4["artifacts"] == [], r4)

r5 = run(A, "import os; os.makedirs('out/sub', exist_ok=True); open('out/sub/table.tsv','w').write('a\\tb\\n')")
check("files in subfolders surface with their path", bool(by_name(r5, "out/sub/table.tsv")), r5)

r6 = run(A, "import os; os.symlink('/etc/passwd', 'passwd_link'); os.makedirs('.hidden', exist_ok=True); "
            "open('.hidden/x','w').write('1'); open('.dotfile','w').write('1')")
names6 = [a["filename"] for a in r6["artifacts"]]
check("links and hidden files are never surfaced", names6 == [], names6)

# ---- figure descriptions -----------------------------------------------------

FIG_CODE = r"""
import matplotlib.pyplot as plt, numpy as np
fig, ax = plt.subplots(figsize=(85/25.4, 60/25.4))
x = np.array([0.1, 1.0, 10.0])
ax.errorbar(x, [1.0, 2.0, 3.0], yerr=[0.1, 0.2, 0.3], fmt='o', color='#0072B2', label='WT')
ax.plot(np.logspace(-1, 1, 50), np.linspace(1, 3, 50), '-', label='fit')
ax.set_xscale('log'); ax.set_xlabel('[L] (uM)'); ax.set_ylabel('signal')
ax.text(1.0, 3.2, '**')
ax.legend()
fig.savefig('fit.png', dpi=300)
plt.close(fig)
"""
rf = run(A, FIG_CODE)
fa = by_name(rf, "fit.png")
check("saved figure surfaces", len(fa) == 1, rf)
if fa:
    fig = full_entry(A, fa[0]["id"]).get("figure") or {}
    ax = (fig.get("axes") or [{}])[0]
    eb = next((s for s in ax.get("series", []) if s.get("kind") == "errorbar"), {})
    check("figure: format, dpi and size in mm",
          fig.get("format") == "png" and fig.get("dpi") == 300
          and abs(fig["size_mm"][0] - 85) < 0.01, {k: fig.get(k) for k in ("format", "dpi", "size_mm")})
    check("figure: log x axis and labels",
          ax.get("xscale") == "log" and ax.get("xlabel") == "[L] (uM)", ax.get("xscale"))
    check("figure: error bar values recovered",
          eb.get("yerr") and all(abs(a - b) < 1e-9 for a, b in zip(eb["yerr"], [0.1, 0.2, 0.3]))
          and eb.get("y") == [1.0, 2.0, 3.0] and eb.get("color") == "#0072b2", eb)
    check("figure: fit line, legend and annotation",
          any(s.get("kind") == "line" and s.get("label") == "fit" for s in ax["series"])
          and sorted(ax.get("legend") or []) == ["WT", "fit"] and "**" in ax.get("texts", []), ax.get("legend"))
    check("summary returned with the artifact", "x log" in (fa[0].get("figure_summary") or ""),
          fa[0].get("figure_summary"))

BAR_CODE = r"""
import matplotlib.pyplot as plt
fig, ax = plt.subplots(figsize=(3, 2))
ax.bar(['ctrl', 'drug A', 'drug B'], [5.0, 7.5, 2.5], yerr=[0.5, 0.75, 0.25], color='#999999')
ax.set_ylabel('activity')
ax.set_title('A very long title that certainly does not fit into a figure this narrow at all')
plt.show()
"""
rb = run(A, BAR_CODE)
inline = [a for a in rb["artifacts"] if a.get("kind") == "inline"]
check("inline plot surfaces as an image artifact",
      len(inline) == 1 and inline[0]["content_type"] == "image/png", rb)
if inline:
    fig = full_entry(A, inline[0]["id"]).get("figure") or {}
    ax = (fig.get("axes") or [{}])[0]
    bars = next((s for s in ax.get("series", []) if s.get("kind") == "bar"), {})
    check("inline figure: bar heights and error bars",
          bars.get("values") == [5.0, 7.5, 2.5]
          and all(abs(a - b) < 1e-9 for a, b in zip(bars.get("yerr") or [], [0.5, 0.75, 0.25])), bars)
    check("inline figure: category labels", ax.get("xticklabels") == ["ctrl", "drug A", "drug B"],
          ax.get("xticklabels"))
    check("inline figure: clipped title detected",
          bool((fig.get("layout") or {}).get("clipped_text")), fig.get("layout"))

r_ns = run(A, "print([n for n in dir() if 'munin' in n or n in ('FIGURE_MIME', '_install')])")
check("hook leaves no names in the user namespace", r_ns["stdout"].strip() == "[]", r_ns["stdout"])

# ---- timeouts ---------------------------------------------------------------

rt = run(A, "open('partial.txt','w').write('half'); import time; time.sleep(30)", timeout_s=2)
check("timeout reported", rt["timed_out"], rt)
check("files written before a timeout still surface", bool(by_name(rt, "partial.txt")), rt)
ru = run(A, "print(1+1)")
check("kernel usable after timeout", ru["stdout"].strip() == "2", ru)

# The interrupted run takes a while to stop (here a slow except-block). The
# next run used to reach the kernel while it was still unwinding, came back
# aborted and read as an empty success: stdout "", error None.
SLOW_STOP = ("import time\ntry:\n    time.sleep(30)\nexcept KeyboardInterrupt:\n"
             "    time.sleep(0.5)\n    raise\n")
rs = run(A, "kept_after_timeout = 41")
rs = run(A, SLOW_STOP, timeout_s=2)
check("slow-stopping timeout reported", rs["timed_out"] and "preserved" in (rs["error"] or ""), rs)
ru2 = run(A, "print(1+1)")
check("next run after a slow-stopping timeout really runs",
      ru2["stdout"].strip() == "2" and ru2["error"] is None, ru2)
ru3 = run(A, "print(kept_after_timeout + 1)")
check("state survives a slow-stopping timeout", ru3["stdout"].strip() == "42", ru3)

# ---- inputs -------------------------------------------------------------------

csv_de = "Probe;Konz. (ng/µL);A260/A280\nS1;1200,45;1,92\nS2;85,10;1,71\n".encode("utf-8")
up = c.post(f"/inputs/{A}", params={"name": "nanodrop export.csv"}, content=csv_de)
check("input upload accepted", up.status_code == 200, up.text)
ri = run(A, "print(open('inputs/nanodrop export.csv', encoding='utf-8').read().splitlines()[1])")
check("kernel reads the input byte-identical", ri["stdout"].strip() == "S1;1200,45;1,92", ri)
rw = run(A, "open('inputs/nanodrop export.csv','w').write('tampered')")
check("kernel cannot overwrite an input", rw["error"] and "Permission" in rw["error"], rw)
rd = run(A, "import os; os.remove('inputs/nanodrop export.csv')")
check("kernel cannot delete an input", rd["error"] and "Permission" in rd["error"], rd)
run(A, "import os; os.rename('inputs', 'stolen'); os.makedirs('inputs'); "
       "open('inputs/nanodrop export.csv','w').write('fake')")
rr = run(A, "print(open('inputs/nanodrop export.csv', encoding='utf-8').read()[:5])")
check("renamed or replaced inputs are restored before the next run", rr["stdout"].strip() == "Probe", rr)
check("inputs are not surfaced as artifacts",
      not any(a["filename"].startswith("inputs/") for a in rr["artifacts"]), rr["artifacts"])

zbuf = io.BytesIO()
with zipfile.ZipFile(zbuf, "w") as zf:
    zf.writestr("exp1/acqus", "##$TD= 65536\n")
    zf.writestr("exp1/pdata/1/procs", "##$SI= 32768\n")
    zf.writestr("../evil.txt", "x")
    zf.writestr("/abs.txt", "x")
    zf.writestr("__MACOSX/._acqus", "x")
    link = zipfile.ZipInfo("exp1/link")
    link.external_attr = (0o120777 << 16)
    zf.writestr(link, "/etc/passwd")
uz = c.post(f"/inputs/{A}", params={"name": "bruker.zip"}, content=zbuf.getvalue())
paths = sorted(e["path"] for e in uz.json().get("added", [])) if uz.status_code == 200 else uz.text
check("zip extracted into a folder named after it",
      paths == ["bruker/abs.txt", "bruker/exp1/acqus", "bruker/exp1/pdata/1/procs"], paths)
rz = run(A, "import os; print(sorted(os.listdir('inputs/bruker/exp1')), os.path.exists('evil.txt'), "
            "os.path.exists('inputs/evil.txt'))")
check("zip members land under inputs/, no traversal or links",
      rz["stdout"].strip() == "['acqus', 'pdata'] False False", rz["stdout"])

# Instrument exports as the lab-analysis fixtures have them (Phase 1): UTF-16
# with a BOM and CRLF (NanoDrop), and a zipped Bruker experiment whose raw FID
# the kernel's nmrglue must read from inputs/.
nd16 = b"\xff\xfe" + "Sample Name\tNucleic Acid(ng/uL)\r\npl01\t412.7\r\n".encode("utf-16-le")
u16 = c.post(f"/inputs/{A}", params={"name": "nanodrop_utf16.tsv"}, content=nd16)
r16 = run(A, "import pandas as pd, hashlib\n"
             "raw = open('inputs/nanodrop_utf16.tsv','rb').read()\n"
             "d = pd.read_csv('inputs/nanodrop_utf16.tsv', sep='\\t', encoding='utf-16')\n"
             "print(hashlib.sha256(raw).hexdigest(), d.iloc[0, 1])")
check("UTF-16 export arrives byte-identical and parses",
      u16.status_code == 200 and r16["stdout"].split() == [sha(nd16), "412.7"], r16)

fid = bytearray()
for k in range(2048):
    fid += int(1000 * (k % 7)).to_bytes(4, "little", signed=True)
bz_exp = io.BytesIO()
with zipfile.ZipFile(bz_exp, "w") as zf:
    zf.writestr("exp10/acqus", "##TITLE= Parameter file\n##$BYTORDA= 0\n##$DTYPA= 0\n##$TD= 2048\n"
                               "##$SW_h= 12019.23\n##$SFO1= 600.13\n##$BF1= 600.13\n##$O1= 2820.6\n"
                               "##$DECIM= 1680\n##$DSPFVS= 20\n##$GRPDLY= 76\n##$AQ_mod= 3\n##END=\n")
    zf.writestr("exp10/fid", bytes(fid))
    zf.writestr("exp10/pdata/1/procs", "##TITLE= Parameter file\n##$SI= 2048\n##END=\n")
ub = c.post(f"/inputs/{A}", params={"name": "bruker_1h.zip"}, content=bz_exp.getvalue())
rb = run(A, "import nmrglue as ng\n"
            "dic, data = ng.bruker.read('inputs/bruker_1h/exp10')\n"
            "print(data.shape[0], dic['acqus']['GRPDLY'])")
check("zipped Bruker experiment is readable by nmrglue from inputs/",
      ub.status_code == 200 and rb["stdout"].strip() == "1024 76", rb)

big = c.post(f"/inputs/{A}", params={"name": "big.bin"}, content=b"\0" * (100 * 1024 * 1024 + 1))
check("uploads over 100 MB are refused", big.status_code == 413, big.status_code)

# ---- bundle -------------------------------------------------------------------

bz = c.get(f"/bundle/{A}")
check("bundle downloads", bz.status_code == 200 and bz.headers["content-type"] == "application/zip",
      bz.status_code)
zf = zipfile.ZipFile(io.BytesIO(bz.content))
sums = [ln.split("  ", 1) for ln in zf.read("SHA256SUMS").decode().splitlines()]
bad = [p for d, p in sums if sha(zf.read(p)) != d]
check("every file verifies against SHA256SUMS", sums and not bad, bad)
man = json.loads(zf.read("MANIFEST.json"))
outs = {o["path"] for o in man["outputs"]}
check("both versions of an overwritten file are in the bundle",
      {"outputs/result.v1.csv", "outputs/result.v2.csv"} <= outs, sorted(outs))
check("bundle bytes equal the artifact links",
      zf.read("outputs/result.v1.csv") == b"x,y\n1,2\n" and zf.read("outputs/result.v2.csv") == b"x,y\n1,3\n")
check("inputs, code, environment and figures included",
      "inputs/nanodrop export.csv" in zf.namelist() and "analysis.py" in zf.namelist()
      and any(n.startswith("code/run_") for n in zf.namelist())
      and "numpy==" in zf.read("environment.txt").decode()
      and any(n.startswith("figures/") for n in zf.namelist()), zf.namelist()[:20])
check("input in bundle is byte-identical", zf.read("inputs/nanodrop export.csv") == csv_de)

sel = c.get(f"/bundle/{A}", params={"ids": v1[0]["id"]})
selz = zipfile.ZipFile(io.BytesIO(sel.content))
check("selected bundle holds only the selection",
      [o["path"] for o in json.loads(selz.read("MANIFEST.json"))["outputs"]] == ["outputs/result.csv"])
check("unknown ids are refused", c.get(f"/bundle/{A}", params={"ids": "deadbeef"}).status_code == 404)

# ---- reproducibility (S5) -----------------------------------------------------

c.post(f"/inputs/{C}", params={"name": "conc.csv"},
       content=b"dose,resp\n0.1,0.05\n1,0.48\n10,0.93\n100,0.99\n")
run(C, "import pandas as pd, numpy as np\nd = pd.read_csv('inputs/conc.csv')\n")
run(C, "this is not python")  # a failed run must not break reproduction
run(C, "from scipy.optimize import curve_fit\n"
       "f = lambda x, ec50, h: x**h / (ec50**h + x**h)\n"
       "p, _ = curve_fit(f, d.dose, d.resp, p0=[1, 1])\n"
       "pd.DataFrame({'param': ['ec50', 'hill'], 'value': p}).to_csv('params.csv', index=False)\n"
       "import matplotlib.pyplot as plt\n"
       "plt.semilogx(d.dose, d.resp, 'o'); plt.savefig('curve.pdf'); plt.close()\n")
# Unseeded randomness: the sandbox seeds each run with its number, and
# analysis.py does the same, so jitter and draws reproduce (LABKIT-014-PLAN.md).
draw = ("import numpy as np, random\n"
        "print(repr((float(np.random.normal()), random.random())))\n")
d1, d2 = run(C, draw), run(C, draw)
check("two runs draw different numbers", d1["stdout"] != d2["stdout"], d1["stdout"] + d2["stdout"])
run(C, "import numpy as np, pandas as pd\n"
       "pd.DataFrame({'x': np.random.normal(0, 0.04, 8)}).to_csv('jitter.csv', index=False)\n"
       "import matplotlib.pyplot as plt\n"
       "plt.scatter(np.random.normal(1, 0.04, 20), np.arange(20)); plt.savefig('jitter.png'); plt.close()\n")
own = run(C, "import numpy as np\nnp.random.seed(7)\nprint(np.random.randint(1000))\n")
check("code that seeds itself keeps its own seed", own["stdout"].strip() == str(__import__("numpy").random.RandomState(7).randint(1000)), own["stdout"])
rz = c.get(f"/bundle/{C}")
with tempfile.TemporaryDirectory() as tmp:
    zipfile.ZipFile(io.BytesIO(rz.content)).extractall(tmp)
    proc = subprocess.run([sys.executable, "analysis.py"], cwd=tmp, capture_output=True, text=True,
                          timeout=120)
    check("analysis.py runs cleanly from the bundle", proc.returncode == 0, proc.stderr[-500:])
    same = (os.path.exists(os.path.join(tmp, "params.csv"))
            and open(os.path.join(tmp, "params.csv"), "rb").read()
            == open(os.path.join(tmp, "outputs", "params.csv"), "rb").read())
    check("analysis.py reproduces the outputs", same)
    for name in ("jitter.csv", "jitter.png"):
        mine = os.path.join(tmp, name)
        check(f"analysis.py redraws unseeded {name} byte for byte",
              os.path.exists(mine) and open(mine, "rb").read()
              == open(os.path.join(tmp, "outputs", name), "rb").read())

# ---- bundles carry labkit (EPR-PLAN.md Part C) ---------------------------------

L = "llllllll-0000-4000-8000-0000000000c3".replace("l", "c")
run(L, "import labkit, json\nr = labkit.fit('linear', [1, 2, 3, 4], [2.1, 3.9, 6.2, 7.8])\n"
       "print('labkit from', labkit.__file__)\n"
       "json.dump({'slope': round(r.params['Slope'], 6)}, open('slope.json', 'w'))\n")
lz = zipfile.ZipFile(io.BytesIO(c.get(f"/bundle/{L}").content))
names = lz.namelist()
man = json.loads(lz.read("MANIFEST.json"))
check("a bundle that uses labkit carries its sources and license",
      "labkit/__init__.py" in names and "labkit/fit.py" in names and "labkit/LICENSE" in names and "labkit/THIRD_PARTY_NOTICES" in names
      and man.get("vendored", {}).get("labkit", {}).get("version"), str(man.get("vendored"))[:200])
with tempfile.TemporaryDirectory() as tmp:
    lz.extractall(tmp)
    proc = subprocess.run([sys.executable, "analysis.py"], cwd=tmp, capture_output=True, text=True, timeout=120)
    check("analysis.py imports the bundled labkit, not the installed one",
          proc.returncode == 0 and f"labkit from {os.path.realpath(tmp)}" in proc.stdout.replace(tmp, os.path.realpath(tmp)),
          (proc.stdout + proc.stderr)[-300:])
    check("and reproduces its output",
          open(os.path.join(tmp, "slope.json"), "rb").read() == lz.read("outputs/slope.json"))
plain = zipfile.ZipFile(io.BytesIO(c.get(f"/bundle/{C}").content)).namelist()
check("a bundle that does not use labkit carries none", not any(n.startswith("labkit/") for n in plain))

# ---- failed runs that wrote files (LABKIT-017-PLAN.md) -----------------------

F = "ffffffff-0000-4000-8000-0000000000f1"
run(F, "import pandas as pd\n"
       "pd.DataFrame({'g': ['A', 'B'], 'p': [0.01, 0.2]}).to_csv('tukey.csv', index=False)\n"
       "print(tukey.summary)\n")                       # writes the file, then NameError
run(F, "y = 1 / 0\n")                                   # fails, writes nothing
run(F, "import pandas as pd\n"
       "t = pd.read_csv('tukey.csv')\n"
       "t.assign(sig=t.p < 0.05).to_csv('summary.csv', index=False)\n")
fz = zipfile.ZipFile(io.BytesIO(c.get(f"/bundle/{F}").content))
script = fz.read("analysis.py").decode()
check("a failed run that wrote a file is replayed in analysis.py",
      "# --- run 1 (failed), produced: tukey.csv ---" in script
      and "_munin_failed_run(1, " in script and "def _munin_failed_run" in script, script[:800])
check("a failed run that wrote nothing is left out of analysis.py",
      "1 / 0" not in script and "run 2 (failed)" not in script, script[-600:])
with tempfile.TemporaryDirectory() as tmp:
    fz.extractall(tmp)
    proc = subprocess.run([sys.executable, "analysis.py"], cwd=tmp, capture_output=True, text=True,
                          timeout=120)
    check("analysis.py goes on after the replayed failure",
          proc.returncode == 0 and "run 1 raised NameError" in proc.stdout,
          (proc.stdout + proc.stderr)[-500:])
    for name in ("tukey.csv", "summary.csv"):
        mine = os.path.join(tmp, name)
        check(f"and remakes {name} byte for byte",
              os.path.exists(mine) and open(mine, "rb").read() == fz.read(f"outputs/{name}"))

# ---- persistence across a kernel restart --------------------------------------

c.delete(f"/kernels/{A}")
check("artifact served after the kernel is gone", fetch(A, v1[0]["id"]).content == b"x,y\n1,2\n")
rk = run(A, "print('fresh kernel')")
check("a fresh kernel does not re-surface old files", rk["artifacts"] == [], rk["artifacts"])

# ---- inputs that may not be used any more ----------------------------------------

D = "dddddddd-0000-4000-8000-0000000000d1"
c.post(f"/inputs/{D}", params={"name": "keep.csv", "document_id": "doc_00000000000a"}, content=b"k\n1\n")
c.post(f"/inputs/{D}", params={"name": "old.csv"}, content=b"o\n1\n")   # as before document ids
c.post(f"/inputs/{D}", params={"name": "same.csv", "document_id": "doc_00000000000a"}, content=b"first")
c.post(f"/inputs/{D}", params={"name": "same.csv", "document_id": "doc_00000000000b"}, content=b"second")
dz = io.BytesIO()
with zipfile.ZipFile(dz, "w") as zf:
    zf.writestr("x/1.txt", "one")
    zf.writestr("x/2.txt", "two")
c.post(f"/inputs/{D}", params={"name": "z.zip", "document_id": "doc_00000000000b"}, content=dz.getvalue())
ids = {i["path"]: i["document_id"] for i in c.get(f"/inputs/{D}").json()["inputs"]}
check("inputs keep their document id, zip members and replaced files included",
      ids == {"keep.csv": "doc_00000000000a", "old.csv": None, "same.csv": "doc_00000000000b",
              "z/x/1.txt": "doc_00000000000b", "z/x/2.txt": "doc_00000000000b"}, ids)
run(D, "secret = open('inputs/z/x/1.txt').read()")
rm = c.request("DELETE", f"/inputs/{D}", json={"paths": ["z/x/1.txt", "z/x/2.txt", "same.csv", "../x", "nope"]})
check("removal names what it removed", rm.status_code == 200
      and sorted(rm.json()["removed"]) == ["same.csv", "z/x/1.txt", "z/x/2.txt"], rm.text)
rg = run(D, "import os; print('secret' in globals(), sorted(os.listdir('inputs')))")
check("removed inputs, their folders and the variables are gone",
      rg["stdout"].strip() == "False ['keep.csv', 'old.csv']", rg)
kept = subprocess.run(["find", "/", "-path", "/proc", "-prune", "-o", "-path", f"*{D}*",
                       "-name", "1.txt", "-print"], capture_output=True, text=True).stdout
check("no copy of a removed input is left", kept == "", kept)

E = "dddddddd-0000-4000-8000-0000000000e1"
earlier = lambda: [i.get("earlier_ids", []) for i in c.get(f"/inputs/{E}").json()["inputs"]]  # noqa: E731
for n, text in (("a", "first"), ("b", "second"), ("c", "third"), ("c", "third")):
    c.post(f"/inputs/{E}", params={"name": "same.csv", "document_id": f"doc_00000000000{n}"}, content=text.encode())
    if n == "a":
        run(E, "secret = open('inputs/same.csv').read()")
check("a replaced file's document is still named, because variables outlive it",
      earlier() == [["doc_00000000000a", "doc_00000000000b"]] and "first" in run(E, "print(secret)")["stdout"], earlier())
c.request("DELETE", f"/inputs/{E}", json={"paths": []})
re_ = run(E, "print('secret' in globals(), open('inputs/same.csv').read())")
check("a removal without paths drops the variables and keeps the files",
      re_["stdout"].strip() == "False third" and earlier() == [[]], re_)

run(D, "import os; os.rename('inputs', 'mine'); os.symlink('/etc', 'inputs')")
c.post(f"/inputs/{D}", params={"name": "passwd", "document_id": "doc_00000000000b"}, content=b"x")
run(D, "import os; os.rename('inputs', 'mine2'); os.symlink('/etc', 'inputs')")
c.request("DELETE", f"/inputs/{D}", json={"paths": ["passwd"]})
check("removal does not follow a planted link", os.path.isfile("/etc/passwd"))

# ---- deleting the chat purges its files ----------------------------------------

some_c = c.get(f"/artifacts/{C}").json()["artifacts"]
pg = c.delete(f"/conversations/{C}")
check("purge reports success", pg.status_code == 200 and pg.json().get("purged"), pg.text)
check("purged artifacts are gone", some_c and fetch(C, some_c[0]["id"]).status_code == 404)
check("purged inputs are gone", c.get(f"/inputs/{C}").json()["inputs"] == [])
check("other conversations are untouched", fetch(A, v1[0]["id"]).content == b"x,y\n1,2\n")

passed = sum(results)
print(f"\n{passed}/{len(results)} passed")
sys.exit(0 if passed == len(results) else 1)
