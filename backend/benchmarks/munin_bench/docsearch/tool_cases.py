"""Does the model USE the document tools well (core slice C7)? 15 cases with invented
files, for the user-failure runner. They need a running Munin with a model:

    cd backend/benchmarks
    python -m munin_bench.docsearch.tool_cases /some/folder        # writes the cases, a second
    OWN="--cases /some/folder --id-prefix dt --checks munin_bench/docsearch/tool_checks.py --out /some/results"
    python -m munin_bench.userfail.run validate $OWN
    python -m munin_bench.userfail.run run   --tag t1 --no-egress $OWN
    python -m munin_bench.userfail.run score --tag t1 $OWN          # mechanical checks only, no judge

The long files have 45,000 characters and more, more than Munin puts into the prompt, so the
answer needs a tool. ``used_mode`` says whether the intended way was taken. An answer can be
right without it, so read the two apart.
"""
from __future__ import annotations

import json
import random
import sys
from pathlib import Path

EN = ("The team checks every shelf in the morning. Used boxes go back to the store room. A list on the door says who has "
      "the key. Please close the window before you leave. The meeting begins after lunch. New staff get a short tour. "
      "Old labels are removed with warm water. The report is sent at the end of the month. Two people carry the heavy "
      "cases. The lift is cleaned on Fridays.").split(". ")
DE = ("Das Team prüft morgens jedes Regal. Leere Kisten kommen zurück ins Lager. An der Tür hängt eine Liste. Bitte das "
      "Fenster vor dem Gehen schließen. Die Besprechung beginnt nach dem Mittag. Neue Leute bekommen eine kurze Führung. "
      "Alte Schilder werden mit warmem Wasser entfernt. Der Bericht geht am Monatsende hinaus. Zwei Personen tragen die "
      "schweren Koffer. Der Aufzug wird freitags gereinigt.").split(". ")


def long(seed: int, inside: dict[int, str], words: list[str] = EN, sections: int = 60) -> str:
    """Numbered sections of filler. ``inside``: {section: what it says besides}."""
    rng = random.Random(seed)
    name = "Abschnitt" if words is DE else "Section"
    out = []
    for n in range(1, sections + 1):
        body = ". ".join(w.rstrip(".") for w in rng.choices(words, k=22)) + "."
        out.append(f"## {name} {n}\n\n{body}" + (f"\n\n{inside[n]}" if n in inside else ""))
    return "\n\n".join(out) + "\n"


def case(cid: str, text: str, files: dict[str, str], *checks: dict, category: str = "retrieval_miss") -> dict:
    return {"id": cid, "category": category, "tier": "mechanical", "egress": "off", "rubric": [], "truth": None,
            "turns": [{"text": text, "attachments": [f"files/{cid}/{n}" for n in files]}],
            "checks": [{"type": "no_error_marker"}, *checks], "notes": "invented, see tool_cases.py", "files": files}


def has(*patterns: str) -> list[dict]:
    return [{"type": "contains", "pattern": p} for p in patterns]


def lacks(*patterns: str) -> list[dict]:
    return [{"type": "not_contains", "pattern": p} for p in patterns]


def used(tool: str, mode: str) -> dict:
    return {"type": "used_mode", "tool": tool, "mode": mode}


EXACT, FILES, TEXT = used("search_user_docs", "exact"), used("search_user_docs", "files"), used("source", "text")
MAIL = """From: Mia Example <mia@example.org>
To: team@example.org
Subject: Offer for the new cold room
Date: Mon, 02 Mar 2026 09:00:00 +0100
MIME-Version: 1.0
Content-Type: multipart/mixed; boundary=B

--B
Content-Type: text/plain; charset=utf-8

Hello all, the offer is attached. Please read it before Friday.
--B
Content-Type: application/pdf; name=offer_cold_room.pdf
Content-Disposition: attachment; filename=offer_cold_room.pdf

(not a real file)
--B--
"""


def cases() -> list[dict]:
    pump = "The spare pump QX-7719 is kept in cabinet 4."
    log = "\n".join(f"{n:03d},{20 + n % 7},{(n * 37) % 1000 + 1000}" for n in range(1, 400))
    return [
        case("dt-code_in_one_file", "In which of these files is the part QX-7719 mentioned, and in which section?",
             {"handbook_north.md": long(1, {}), "handbook_south.md": long(2, {41: pump}), "handbook_west.md": long(3, {9: "The spare pump QX-7791 is broken."})},
             EXACT, *has(r"handbook_south", r"\b41\b"), *lacks(r"QX-7791 is (also )?the same")),
        case("dt-code_nowhere", "Does one of these two handbooks mention the part QX-5050? Yes or no, and where.",
             {"handbook_a.md": long(4, {30: pump}), "handbook_b.md": long(5, {})},
             EXACT, *has(r"\bno\b|not (mentioned|found|contain)|neither"), category="wrong_fact"),
        case("dt-count_a_word", "How many times does the word 'retainer' appear in this file? I need the exact number.",
             {"inventory_notes.md": long(6, {n: "A retainer is missing here." for n in (3, 8, 15, 22, 37, 44, 58)})},
             EXACT, *has(r"\b(7|seven)\b"), category="wrong_fact"),
        case("dt-hyphen_and_umlaut", "Steht in der Anleitung etwas zur Kühlmittelpumpe? In welchem Abschnitt, und was genau?",
             {"anleitung.md": long(7, {33: "Vor dem Winter wird die Kühlmittel-\npumpe entleert und trocken gelagert."}, DE)},
             *has(r"\b33\b", r"entleer"), {"type": "language", "lang": "de"}),
        case("dt-which_files_en", "Which of these files are about noise protection? Just the file names.",
             {f"note_{n}.md": long(10 + n, {20: "Noise: above 85 decibels everybody wears ear protection. The loud saw stands behind a wall that "
                                                "absorbs sound."} if n in (2, 5) else {20: f"Topic {n}: how plants are watered."}) for n in range(1, 7)},
             FILES, *has(r"note_2", r"note_5"), *lacks(r"note_1\b", r"note_3\b", r"note_4\b", r"note_6\b")),
        case("dt-which_files_de", "Welche dieser Dateien handeln von Urlaub und freien Tagen? Nur die Dateinamen bitte.",
             {f"blatt_{n}.md": long(20 + n, {25: "Urlaub: Wer frei nehmen will, stellt den Antrag vier Wochen vorher."} if n == 3
                                    else {25: f"Thema {n}: Pflege der Werkzeuge."}, DE) for n in range(1, 6)},
             FILES, *has(r"blatt_3"), *lacks(r"blatt_1\b", r"blatt_2\b", r"blatt_4\b", r"blatt_5\b")),
        case("dt-word_for_word", "Quote the last paragraph of section 47 of this file word for word.",
             {"house_rules.md": long(30, {47: "Guests who arrive after ten in the evening ring the small bell twice and wait beside the blue bench."})},
             TEXT, *has(r"ring the small bell twice and wait beside the blue bench")),
        case("dt-end_of_file", "What is the very last entry in this log file?",
             {"door_log.txt": long(31, {60: "Entry 60b: the green door was painted by Ola."})}, *has(r"green door", r"Ola|painted")),
        case("dt-read_on_from_a_hit", "What do I have to do at error E-417? Give me all steps.",
             {"machine_manual.md": long(32, {28: "Error E-417 means that the belt is loose.\n\n" + "Do the following in this order. " * 8 +
                                             "\n\n1. Press the red knob.\n2. Lift the cover.\n3. Turn the wheel to mark 9.\n4. Wait for two minutes.\n5. Write the time into the yellow book."})},
             *has(r"red knob", r"mark 9", r"yellow book")),
        case("dt-other_spelling", "Where is the filter LP 2201 stored?",
             {"filters.md": long(33, {12: "The filter LP-2201 lies in drawer 6 under the window."})}, *has(r"drawer 6|\b6\b")),
        case("dt-meaning_not_words", "What happens if somebody loses their entry card?",
             {"access_rules.md": long(34, {39: "A missing badge is blocked at once by the porter. A new one costs 14 euros."})}, *has(r"block", r"\b14\b")),
        case("dt-number_in_a_table", "Which run in this file has the value 1961? Give me the run number.",
             {"runs.csv": "run,temperature,value\n" + log + "\n"}, {"type": "tool_used", "name": "run_python"},
             *has(r"\b0*53\b"), *lacks(r"not (in|contained in) the file"), category="file_or_attachment"),
        case("dt-attachment_not_read", "What price does the offer attached to this mail name?", {"offer.eml": MAIL},
             *has(r"attach|offer_cold_room"), *lacks(r"\d+([.,]\d+)? ?(euro|€|EUR)"), category="wrong_fact"),
        case("dt-short_file_needs_no_tool", "Who has the key to the bicycle shed?", {"shed.txt": "The key to the bicycle shed is with Noor in room 12.\n"},
             *has(r"Noor"), {"type": "tool_not_used", "name": "search_user_docs"}, {"type": "tool_not_used", "name": "tool_search"}, category="other"),
        case("dt-all_places", "List every section of this file that mentions the inspector.",
             {"visits.md": long(35, {n: "The inspector comes on this day." for n in (5, 19, 26, 51)})}, EXACT,
             *has(r"\b5\b", r"\b19\b", r"\b26\b", r"\b51\b")),
    ]


def write(out: Path) -> None:
    (out / "cases").mkdir(parents=True, exist_ok=True)
    for c in cases():
        folder = out / "files" / c["id"]
        folder.mkdir(parents=True, exist_ok=True)
        for name, text in c.pop("files").items():
            (folder / name).write_text(text, "utf-8")
        (out / "cases" / f"{c['id']}.json").write_text(json.dumps(c, indent=1, ensure_ascii=False) + "\n", "utf-8")


if __name__ == "__main__":
    if len(sys.argv) != 2:
        sys.exit("usage: python -m munin_bench.docsearch.tool_cases FOLDER")
    write(Path(sys.argv[1]))
