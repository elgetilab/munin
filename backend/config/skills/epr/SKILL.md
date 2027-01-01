---
name: epr
description: CW-EPR and DEER data with labkit.epr (Bruker files, g, linewidths, spin counts, powder and isotropic fits, EasySpin units).
# Source: backend/sandbox/labkit/labkit/guide.py (epr, epr-sim, deer), backend/retrieval/labkit_hints.py
# (upload_hint, EPR hints), shared/personas/code.json (=== LAB DATA ===), docs/agent-track/EPR-PLAN.md,
# docs/agent-track/EASYSPIN-PORT-PLAN.md.
pack: science
triggers:
  extensions: [.dsc, .dta, .spc, .par]
  keywords:
    - '\bepr\b|\besr\b|electron (paramagnetic|spin) resonance'
    - 'easyspin|\bbes3t\b|\bxepr\b|winepr'
    - '\bdeer\b|\bpeldor\b|spin.?label|nitroxide|tempol'
    - '\bg.?(value|tensor|factor)s?\b|hyperfine|spin count|double integral'
---
Use `labkit.epr` inside run_python (field in mT, frequency in GHz, time in us
for pulse data). Run `labkit.guide('epr')` (CW), `labkit.guide('epr-sim')`
(powder and isotropic simulation, fitting, units) or `labkit.guide('deer')`
once before using it.

Files: `d = epr.load(path)` reads Bruker BES3T (.DSC+.DTA), ESP (.par+.spc)
and text exports (x_unit="G" if the header has none). `d.freq_GHz` is the
MEASURED frequency (MWFQ); never assume 9.5 GHz. Do not read the bytes by
hand.

CW:
- one line: `epr.fit_line(d.field_mT, d.real, shape=..., freq_GHz=d.freq_GHz)`
  gives g, dBpp_mT, fwhm_mT; not curve_fit by hand.
- spins: `epr.spin_count(sample, standard, ...)` normalises gain, power,
  modulation amplitude and scans; `epr.double_integral` needs a window of 20+
  linewidths.
- nitroxide (tumbling): `epr.nitroxide_hyperfine`, then `epr.kivelson_tau`.
- spikes: `epr.despike`; never mask by amplitude.

Frozen solution, powder or multi-nucleus spectra: peaks and zero crossings are
not g- or A-values. Fit with `epr.fit_spectrum(..., model="powder" | "iso")`
from an `epr.SpinSystem` with start values from `epr.powder_starts(...,
kind="cu" | "nitroxide" | "rhombic")`. Never report a typical or literature
value in place of a fitted one; if no fit converges, say so.

Units are in every keyword: `fwhm_mT`, `dBpp_mT`, `A_MHz`, `A_mT`. EasySpin's
Sys.lw is a FWHM and Sys.A is in MHz. `epr.convert` converts MHz, mT and
1e-4 cm-1 at the spectrum's g, never g_e.

DEER: `epr.fit_deer(d.t_us, V)` fits P(r), modulation depth and background in
one step. The background depends on the sample (frozen solution "hom3d",
membrane "strexp" with dim=2): if the question does not say, ask the user.
Never take |V| or subtract the background by hand.

Not covered yet: slow-motion spectra (EasySpin chili) and S > 1/2 (high-spin
Fe(III), Mn(II), triplets). Say so rather than fitting a powder or isotropic
model to them.

Warnings in a result are for the user: report them.
