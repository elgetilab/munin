---
name: latex
description: Writing LaTeX (articles, Beamer decks, figures, equations) and compiling it with compile_latex.
# Source: backend/retrieval/mcp/schemas.py (compile_latex description), backend/retrieval/mcp/tools/latex.py,
# backend/retrieval/code_repair.py (LATEX_SYSTEM), shared/personas/*.json (**LaTeX.** rule).
triggers:
  extensions: [.tex, .bib, .cls, .sty, .bst]
  mime: [application/x-tex, text/x-tex, application/x-latex]
  keywords:
    - '\blatex\b|\bpdflatex\b|\bbiblatex\b'
    - '\bbeamer\b|\btikz\b|overleaf'
    - '\\documentclass|\\begin\{'
  tools: [compile_latex]
---
Never hand back LaTeX you have not compiled with `compile_latex` (wrap a lone
equation or figure in a minimal document); fix and recompile until it builds,
and link the PDF and .tex only through the tool's `external_url`.

Pick the cheapest input mode:
1. `source`: a brand-new document, the complete LaTeX (\documentclass, body,
   \end{document}).
2. `artifact_id` alone: recompile an existing .tex artifact unchanged (rare).
3. `artifact_id` + `edits`: almost every follow-up ("make it 16:9", "fix this
   typo"). Each edit is {"old_str", "new_str"}; old_str is copied verbatim
   from the current source and must appear EXACTLY ONCE, no line numbers or
   diff syntax. If an edit does not match, nothing is compiled and the error
   names it; if unsure of the exact text, call read_artifact first. `diff` is
   deprecated: use `edits`.

On failure read the `errors` list (file/line/message) or `log_tail`, fix the
source and compile again. Make the smallest edits that make it compile: a
missing package, a typo in a command, an unbalanced brace or environment, a
character that needs escaping. Do not rewrite or shorten the text, and do not
remove content to make an error go away.

What the sandbox has: texlive base, latex-extra, recommended, science,
bibtex-extra, fonts-recommended (amsmath, siunitx, physics, tikz/pgf, beamer,
biblatex). Shell-escape is disabled and there is no network.

Bibliography: pass the full .bib as `bibliography`; the tool runs pdflatex,
bibtex, pdflatex, pdflatex. Extra files (.cls/.sty/.bst, \includegraphics
targets) go in `extra_files` as filename -> content; binary files as
'base64:...'.

The .tex artifact is always returned, the .pdf only on success. When you
mention them, link with the artifact's `external_url`, never a URL you
construct. Unavailable in ephemeral chats.

A gated compile_latex may return status "awaiting_user_approval": it did not
run. Say you are waiting for approval and stop.
