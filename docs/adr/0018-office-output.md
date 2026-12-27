# 0018: Check Office files with LibreOffice, deliver the original

- Status: **proposed**
- Date: 2026-12-27
- Slices: F3, F4

## Context

The sandbox can write Excel files but cannot recalculate or render them. openpyxl saves
formulas without values, so errors stay hidden. Skills can hold text only, not code.

## Decision

- `python-docx` and an `officekit` package with checks for Excel, Word and rendering go
  into the sandbox image.
- LibreOffice is a build option, like TeX. It is off in Lite, and the tools then say that
  rendering was not checked.
- LibreOffice's recalculated copy is used for checking only. The user gets the original,
  because a re-saved copy may lose styling.
- The sandbox's isolation is not loosened.

## Alternatives

- **No renderer.** Nobody would notice `#DIV/0!` before the user does.
- **A separate conversion service.** Another container for a rare task.

## Consequences

- About 356 MB on a 3 GB image, by package metadata.
- Not yet tried inside the sandbox's own limits. F3 starts with that.
- Editing existing files needs its own tests: openpyxl can drop content it does not know.
