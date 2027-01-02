"""Job mails under another name (docs/PRODUCT-NAME.md). The name is read once at the
start, hence a process of its own."""
import json
import os
import subprocess
import sys
from pathlib import Path

CODE = """
import json
from munin_jobs import mail
class Cfg:
    def job_url(self, id): return "https://example.org/jobs/" + id
states = [("done", None), ("cancelled", "admin"), *(("failed", r) for r in mail.REASON_WORDS)]
print(json.dumps([mail.end_mail(Cfg(), {"id": "1", "name": "fit", "state": s, "reason": r, "stats": {}, "runtime_s": 5}) for s, r in states]))
"""


def mails(name):
    r = subprocess.run([sys.executable, "-c", CODE], cwd=Path(__file__).resolve().parent.parent, capture_output=True, text=True,
                       env={"PATH": os.environ["PATH"], "HOME": os.environ.get("HOME", ""), "MUNIN_PRODUCT_NAME": name})
    assert r.returncode == 0, r.stderr[-2000:]
    return json.loads(r.stdout)


def test_every_mail_has_the_name():
    ada, munin = mails("Ada Lab"), mails("")
    assert len(ada) > 4 and all("Ada Lab" in subject and "Munin" not in subject + body for subject, body in ada)
    assert ada == [[t.replace("Munin", "Ada Lab") for t in m] for m in munin]
