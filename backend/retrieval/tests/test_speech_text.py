"""speech_text: chat replies made speakable for voice mode, German and English
(docs/agent-track/VOICE-MODE-PLAN.md, "Interfaces").

    python -m pytest backend/retrieval/tests/test_speech_text.py
"""
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from speech_text import clean, detect_lang  # noqa: E402

# (input, lang, expected output)
CLEAN_CASES = [
    # Citations: ledger-rendered links, raw ledger ids, numeric, footnotes.
    ("The g-factor is 2.0023 [1].", "en", "The g-factor is 2.0023."),
    ("Shown before [1,2] and later [1-3].", "en", "Shown before and later."),
    ("Shown before [1–3].", "en", "Shown before."),
    ("A footnote[^1] here.\n\n[^1]: The note.", "en", "A footnote here."),
    ("Proven [[1]](https://doi.org/10.1/x), [[2]](https://doi.org/10.2/y).", "en", "Proven."),
    ("Per [S1, A2] and 【S3】 it holds.", "en", "Per and it holds."),
    ("Siehe [S4](https://example.org/x) dazu.", "de", "Siehe dazu."),
    # Links, URLs, DOIs, identifiers.
    ("Read [the docs](https://example.org/docs) first.", "en", "Read the docs first."),
    ("More at https://example.org/a?b=1 today.", "en", "More at today."),
    ("The paper (doi:10.1021/jacs.5b01234) shows it.", "en", "The paper shows it."),
    # A URL or DOI at the end of a sentence keeps the full stop.
    ("See https://example.org/paper. Then more.", "en", "See. Then more."),
    ("Mehr in der Literatur (doi:10.1234/abc).", "de", "Mehr in der Literatur."),
    ("Shown in 10.1021/jacs.5b01234, and more.", "en", "Shown in, and more."),
    ("Link https://example.org/a_(b) here.", "en", "Link here."),
    ("DOI: 10.1038/s41586-020-2649-2", "en", ""),
    ("Die Studie 10.1002/anie.201912345 zeigt das.", "de", "Die Studie zeigt das."),
    ("Indexed as PMID 23274277 and PMC2098716.", "en", "Indexed as and."),
    # Markdown structure.
    ("## Results\nIt works.", "en", "Results. It works."),
    ("- first point\n- second point", "en", "first point. second point."),
    ("1. Erstens\n2. Zweitens", "de", "Erstens. Zweitens."),
    ("**Bold** and *italic* and __strong__ and ~~gone~~.", "en", "Bold and italic and strong and gone."),
    ("Call `run_python` now.", "en", "Call run python now."),
    ("> Quoted wisdom.", "en", "Quoted wisdom."),
    ("Above\n\n---\n\nBelow", "en", "Above\n\nBelow"),
    ("snake_case_name stays readable.", "en", "snake case name stays readable."),
    ("<answer>Yes, it does.</answer>", "en", "Yes, it does."),
    # Code and tables.
    ("Use this:\n```python\nimport numpy\n```", "en", "Use this:\n\nThe code is in the chat."),
    ("Hier:\n```\nx = 1\n```\nFertig.", "de", "Hier:\n\nDen Code habe ich in den Chat geschrieben.\n\nFertig."),
    ("```\nunterminated", "en", "The code is in the chat."),
    ("| a | b |\n|---|---|\n| 1 | 2 |", "en", "The table is in the chat."),
    ("Werte:\n\n| a | b |\n|---|---|\n| 1 | 2 |\n\nSoweit.", "de", "Werte:\n\nDie Tabelle steht im Chat.\n\nSoweit."),
    ("a | b is a pipe.", "en", "a b is a pipe."),
    # Math.
    ("So $x^2$ grows.", "en", "So x squared grows."),
    ("So $x^2$ wächst.", "de", "So x Quadrat wächst."),
    ("Energy $E = mc^2$ here.", "en", "Energy E equals mc squared here."),
    ("Then $x^{10}$.", "en", "Then x to the power of 10."),
    ("Width $\\Delta B$ here.", "en", "Width delta B here."),
    ("The $\\int_0^\\infty f(x)\\,dx$ part.", "en", "The (see the chat) part."),
    ("Formel:\n$$\\sum_i a_i$$", "de", "Formel: (siehe Chat)"),
    ("It costs $5 and $10.", "en", "It costs $5 and $10."),
    # Units and symbols, English.
    ("The field was 340 mT at 9.5 GHz.", "en", "The field was 340 millitesla at 9.5 gigahertz."),
    ("Add 5 µL of 10 uM stock.", "en", "Add 5 microliters of 10 micromolar stock."),
    ("Use 1 mL.", "en", "Use 1 milliliter."),
    ("Yield 80 ± 5 %.", "en", "Yield 80 plus or minus 5 percent."),
    ("Yield 80+/-5%.", "en", "Yield 80 plus or minus 5 percent."),
    ("Heat to 25 °C, then 77°F.", "en", "Heat to 25 degrees Celsius, then 77 degrees Fahrenheit."),
    ("Measured at 300 K and 5 T.", "en", "Measured at 300 kelvin and 5 tesla."),
    ("We have 5K users.", "en", "We have 5K users."),
    ("Takes 3-5 min, ~10 runs.", "en", "Takes 3 to 5 min, about 10 runs."),
    ("Between 10-20% of cases.", "en", "Between 10 to 20 percent of cases."),
    ("Rotated by 90°.", "en", "Rotated by 90 degrees."),
    ("A 3 x 4 grid, ≈ 12 cells.", "en", "A 3 times 4 grid, approximately 12 cells."),
    ("Run on 2026-12-16 please.", "en", "Run on 2026-12-16 please."),
    ("COVID-19 and 1.2.3 stay.", "en", "COVID-19 and 1.2.3 stay."),
    ("Spin labels, e.g. MTSL, i.e. nitroxides.", "en", "Spin labels, for example MTSL, that is nitroxides."),
    ("A -> B", "en", "A to B"),
    # Units and symbols, German.
    ("Bei 9.5 GHz und 340 mT.", "de", "Bei 9,5 Gigahertz und 340 Millitesla."),
    ("Wir nehmen 3-5 µL bei ~10 µM.", "de", "Wir nehmen 3 bis 5 Mikroliter bei etwa 10 mikromolar."),
    ("Ausbeute 80 ± 5 %.", "de", "Ausbeute 80 plus minus 5 Prozent."),
    ("Bei 25 °C rühren.", "de", "Bei 25 Grad Celsius rühren."),
    ("Die Linienbreite beträgt ca. 0.5 mT, d.h. sehr schmal.", "de",
     "Die Linienbreite beträgt circa 0,5 Millitesla, das heißt sehr schmal."),
    ("Puffer, z.B. 50 mM Tris, usw.", "de", "Puffer, zum Beispiel 50 millimolar Tris, und so weiter."),
    ("Zwischen 10-20 % der Proben.", "de", "Zwischen 10 bis 20 Prozent der Proben."),
    ("Wir sehen uns um 5 Uhr.", "de", "Wir sehen uns um 5 Uhr."),
    # Mixed jargon.
    ("Das **DEER**-Signal [S2] bei 34 GHz (Q-Band) zeigt 3.5 nm Abstand.", "de",
     "Das DEER-Signal bei 34 Gigahertz (Q-Band) zeigt 3,5 Nanometer Abstand."),
    ("The `cw-EPR` spectrum [[1]](https://doi.org/10.1/x) at 100 K shows hyperfine splitting.", "en",
     "The cw-EPR spectrum at 100 kelvin shows hyperfine splitting."),
    # Emoji.
    ("Great job! 🎉👍🏽", "en", "Great job!"),
    ("✅ Erledigt", "de", "Erledigt"),
    # Nothing speakable.
    ("", "en", ""),
    ("   ", "de", ""),
    ("[1]", "en", ""),
    ("https://example.org", "en", ""),
    ("🎉", "en", ""),
    ("**References**\n\n1. Smith (2020). https://doi.org/10.1/x", "en", ""),
    # A trailing References list (source_ledger.render) is not read.
    ("Answer here.\n\n**References**\n\n1. Smith. (2020). Title. https://doi.org/10.1/x", "en", "Answer here."),
    ("Antwort.\n\n## Quellen\n- Müller 2021", "de", "Antwort."),
]


@pytest.mark.parametrize("text,lang,expected", CLEAN_CASES)
def test_clean(text, lang, expected):
    assert clean(text, lang) == expected


def test_clean_auto_lang_uses_detection():
    assert clean("Der Puffer hat 50 mM und die Probe ist klar.", "auto") == \
        "Der Puffer hat 50 millimolar und die Probe ist klar."
    assert clean("```\nx\n```\nDas ist der Code für die Analyse.", None).startswith(
        "Den Code habe ich")
    assert clean("The buffer is 50 mM.", "auto") == "The buffer is 50 millimolar."


DETECT_CASES = [
    ("Hello there, how are you?", "en"),
    ("What is the g-factor of this radical?", "en"),
    ("Wie geht es dir?", "de"),
    ("Kannst du mir das Spektrum bitte erklären?", "de"),
    ("Die EPR Messung mit dem Bruker Spektrometer", "de"),
    ("Größe", "de"),
    ("Was ist der Unterschied zwischen cw-EPR und pulsed EPR?", "de"),
    ("Please fit the DEER trace with DeerLab and report the distance.", "en"),
    ("", "en"),
    ("EPR DEER HYSCORE", "en"),   # no evidence: English
    ("ok", "en"),
    ("die the", "en"),            # tie: English
]


@pytest.mark.parametrize("text,expected", DETECT_CASES)
def test_detect_lang(text, expected):
    assert detect_lang(text) == expected


if __name__ == "__main__":
    sys.exit(pytest.main([__file__, "-q"]))
