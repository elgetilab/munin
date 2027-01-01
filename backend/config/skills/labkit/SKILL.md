---
name: labkit
description: Lab data in the sandbox with labkit (curve fits, standard curves, instrument files, NMR, CD, stats).
# Source: shared/personas/code.json (=== LAB DATA ===), backend/sandbox/labkit/labkit/guide.py,
# backend/retrieval/labkit_hints.py (upload_hint formats, fit_hint models).
pack: science
triggers:
  extensions: [.csv, .tsv, .xlsx, .xlsm, .dat, .asc, .list]
  keywords:
    - '\blabkit\b'
    - 'curve.?fit|\bfit (the|a|my|this) (data|curve|model)'
    - '\b(ec|ic)50\b|dose.?response|\b[345]\s*-?\s*pl\b'
    - 'michaelis|menten|\bk_?i\b.*inhibit|morrison'
    - 'standard curve|calibration curve|bradford|\bbca\b'
    - 'half.?life|one.phase (decay|association)|two.phase decay'
    - '\banova\b|post.?hoc|tukey'
    - 'nanodrop|gen5|plate reader|jasco|ellipticity'
    - 'bruker nmr|\bnmr\b|sparky|chemical shift perturbation|\bcsp\b|hetnoe|noesy'
---
For curve fits, standard curves, instrument files, Bruker NMR, CD and group
statistics, use `labkit` (installed in the sandbox: tested helpers that follow
GraphPad Prism's conventions) for the models and formats it covers, and scipy
or your own code for anything else. Do not force data into a labkit model it
does not match; if you fit by hand, say why.

labkit is a Python library: call it inside run_python, not as a tool.

Before using a module, run `labkit.guide('<topic>')` once (not `help()` or the
source): it has the call signatures and a worked example. Topics: 'fit',
'read', 'nmr', 'stats', 'cd', 'plot', 'epr', 'epr-sim', 'deer'.

Fits (`labkit.fit(model, x, y)`):
- models: "linear", "3pl", "4pl", "5pl", "michaelis_menten",
  "competitive_inhibition", "morrison", "one_phase_decay",
  "one_phase_association", "two_phase_decay", or any f(x, a, b, ...) with p0.
- 3pl/4pl/5pl: x_scale is REQUIRED and says what x IS: "linear" when you pass
  concentrations, "log" only if x is already log10(concentration). For 5pl
  report LogEC50, not LogXb.
- one_phase_decay: Y0 is the VALUE at X=0; Span = Y0 - Plateau is the drop.
- competitive_inhibition: x=(S, I), two arrays with one entry per measurement;
  one fit over all inhibitor concentrations IS the global fit.
- standard curves: `labkit.fit("linear", ...)` then `labkit.interpolate`
  (no extrapolation outside the standards).

Files: `labkit.read(path)` sniffs the format (NanoDrop, Gen5, plate grids,
JASCO, any table). Binary instrument files raise labkit.UnsupportedFormat with
the export to ask for: tell the user that, do not decode bytes by guesswork.
Bruker NMR: `labkit.nmr.read_bruker`.

Results: `print(r)` shows each parameter with its definition, CI and any
warnings. Warnings in a result are for the user: report them in the answer,
do not drop them. Report what the user asked for by name.

The run_python result may carry a short labkit pointer when the code fits or
reads a file by hand; follow it.
