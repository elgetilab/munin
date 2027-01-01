import { PRODUCT } from '../../lib/product';

// The example script the New job form offers ("Add an example script"), so a
// first-time user can submit something that works and see what a job gives
// back: printed lines in the log, a CSV and a plot among the results. Runs in
// either image (matplotlib is optional, the GPU line only when one is there).

export const EXAMPLE_NAME = 'example.py';

export const EXAMPLE_SCRIPT = `"""Example ${PRODUCT} Compute job.

Your uploads are in /in (read only). The job starts in /work, and anything
it saves there shows up under Results when it ends. Printed lines appear in
the log while it runs.
"""
import csv
import math
import platform

print("Python", platform.python_version())

# A damped oscillation, sampled at 200 points.
rows = []
for i in range(200):
    t = i * 0.05
    rows.append((round(t, 3), round(math.exp(-0.3 * t) * math.cos(2 * t), 5)))
print(f"computed {len(rows)} points, last value {rows[-1][1]}")

with open("oscillation.csv", "w", newline="") as f:
    w = csv.writer(f)
    w.writerow(["t", "y"])
    w.writerows(rows)
print("saved oscillation.csv")

try:
    import matplotlib
    matplotlib.use("Agg")
    import matplotlib.pyplot as plt

    fig, ax = plt.subplots(figsize=(6, 3.5))
    ax.plot([r[0] for r in rows], [r[1] for r in rows])
    ax.set_xlabel("t")
    ax.set_ylabel("y")
    ax.set_title("Damped oscillation")
    fig.tight_layout()
    fig.savefig("oscillation.png", dpi=120)
    print("saved oscillation.png")
except ImportError:
    print("matplotlib is not in this image, skipping the plot")

try:
    import torch

    if torch.cuda.is_available():
        print("GPU:", torch.cuda.get_device_name(0))
    else:
        print("no GPU requested for this job")
except ImportError:
    pass

print("done")
`;
