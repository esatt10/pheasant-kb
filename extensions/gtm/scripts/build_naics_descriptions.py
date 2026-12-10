"""Write ``naics_2022_descriptions.tsv`` from the Census Bureau's 2022 workbook.

usage: python build_naics_descriptions.py 2022_NAICS_Descriptions.xlsx

The workbook is https://www.census.gov/naics/2022NAICS/2022_NAICS_Descriptions.xlsx,
a work of the U.S. Government (public domain). Each code keeps the opening of
its definition (what the code comprises, and what it excludes when the
definition says so in its first paragraphs) and its illustrative examples,
because a judge choosing among sibling codes reads the boundary between them
there and not in the titles: Software Publishers "may publish and distribute
software through subscriptions"; Computing Infrastructure Providers is "except
software publishing". Codes the workbook leaves NULL (most industry groups)
are omitted; the reader describes those by their industries' titles.
Standard library only, so it runs anywhere the extension does.
"""

import re
import sys
import zipfile
from pathlib import Path
from xml.etree import ElementTree as ET

SOURCE = "https://www.census.gov/naics/2022NAICS/2022_NAICS_Descriptions.xlsx"
OUT = Path(__file__).resolve().parents[1] / "src" / "pheasant_gtm" / "naics_2022_descriptions.tsv"
MAIN = "{http://schemas.openxmlformats.org/spreadsheetml/2006/main}"
#: Characters of definition and of examples kept per code.
DEFINITION_CHARS = 520
EXAMPLE_CHARS = 220


def _rows(path: str) -> list[dict[str, str]]:
    book = zipfile.ZipFile(path)
    shared = [
        "".join(text.text or "" for text in item.iter(MAIN + "t"))
        for item in ET.fromstring(book.read("xl/sharedStrings.xml")).findall(MAIN + "si")
    ]
    rows = []
    for row in ET.fromstring(book.read("xl/worksheets/sheet1.xml")).iter(MAIN + "row"):
        values = {}
        for cell in row.findall(MAIN + "c"):
            column = re.match(r"[A-Z]+", cell.get("r") or "").group(0)
            value = cell.find(MAIN + "v")
            if cell.get("t") == "s" and value is not None:
                values[column] = shared[int(value.text)]
            else:
                inline = cell.find(MAIN + "is")
                values[column] = (
                    "".join(text.text or "" for text in inline.iter(MAIN + "t"))
                    if inline is not None
                    else (value.text if value is not None else "")
                ) or ""
        rows.append(values)
    return rows


def _clip(text: str, limit: int) -> str:
    if len(text) <= limit:
        return text
    cut = text[:limit]
    end = max(cut.rfind(". "), cut.rfind("; "))
    return (cut[: end + 1] if end > limit // 2 else cut.rsplit(" ", 1)[0] + " ...").strip()


def describe(text: str) -> str:
    text = (text or "").replace("\r", "")
    if not text.strip() or text.strip().upper() == "NULL":
        return ""
    text = re.sub(r"^\s*The Sector as a Whole\s*", "", text)
    body, _, rest = text.partition("Illustrative Examples:")
    body = body.split("Cross-References.")[0]
    examples = rest.split("Cross-References.")[0]
    definition = _clip(" ".join(body.split()), DEFINITION_CHARS)
    named = [" ".join(line.split()) for line in examples.splitlines() if line.strip()]
    if named:
        definition += " Examples: " + _clip("; ".join(named), EXAMPLE_CHARS)
    return definition.replace("\t", " ")


def main(path: str) -> None:
    lines = [f"# U.S. Census Bureau, 2022 NAICS Descriptions (public domain): {SOURCE}"]
    for row in _rows(path)[1:]:
        code = (row.get("A") or "").strip()
        if code and (text := describe(row.get("C") or "")):
            lines.append(f"{code}\t{text}")
    OUT.write_bytes(("\n".join(lines) + "\n").encode("utf-8"))
    print(f"{len(lines) - 1} descriptions -> {OUT}")


if __name__ == "__main__":
    main(sys.argv[1])
