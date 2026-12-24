"""Step 1: turn each Markdown file into a list of blocks (paragraphs and tables).

A block keeps the section it came from and its paragraph ID, e.g. S01:p0050.
Nothing is cut here; this step only recovers the structure the files already have.

Run: python -m rag.step1_parse
"""

import re
from collections import Counter
from dataclasses import dataclass, field

from .settings import DOCUMENTS_DIR

PARAGRAPH = re.compile(r"\[(\w+:p\d+)\]\s?(.*)")

# Sections with no clinical content. They only add noise to search.
SKIP_SECTION = re.compile(
    r"^(associated data|references|declarations|footnotes|abbreviations"
    r"|authors?['\u2019]? contributions?|acknowledge?ments?|funding.*|role of the funding source"
    r"|data (?:availability|sharing).*|availability of data.*"
    r"|supplementa(?:ry|l) (?:information|materials?|data)|supporting information"
    r"|(?:conflicts?|declaration of competing|competing) (?:of )?interests?.*|disclosures?"
    r"|contributor information|consent for publication|informed consent statement"
    r"|institutional review board statement|ethics approval and consent to participate"
    r"|generative ai statement|online content|reporting summary)$",
    re.I,
)


@dataclass
class Block:
    kind: str  # "text" or "table"
    section: str
    paragraph_id: str  # for a table: the paragraph just before it
    text: str = ""
    rows: list = field(default_factory=list)  # tables only: raw "| a | b |" lines


@dataclass
class Document:
    doc_id: str
    title: str
    doc_type: str
    blocks: list
    skipped: Counter  # section name -> characters left out


# Titles that fool the rules below, checked by hand.
DOC_TYPE_OVERRIDES = {
    "Managing Hypertension in Chronic Kidney Disease: The Role of Diet and Guideline Recommendations": "review",
}


def guess_doc_type(title):
    if title in DOC_TYPE_OVERRIDES:
        return DOC_TYPE_OVERRIDES[title]
    t = title.lower()
    if "author correction" in t:
        return "correction"
    # A trial that *mentions* a guideline is still a study.
    if re.search(r"trial|cohort|prospective study|retrospective|crossover|randomi[sz]ed", t):
        return "study"
    if re.search(r"guideline|consensus|recommendations|guidance|delphi|criteria", t):
        return "guideline"
    return "study"


def is_skipped(section):
    return any(SKIP_SECTION.match(part.strip()) for part in section.split(" / "))


def parse_document(path):
    lines = path.read_text(encoding="utf-8").splitlines()
    doc_id = path.stem.split("-")[0]
    title = lines[0].lstrip("# ").strip()
    blocks, skipped = [], Counter()
    section, last_id = "", None
    for line in lines[1:]:
        line = line.strip()
        if not line:
            continue
        if line.startswith("#"):
            section = line.lstrip("#").strip()
            continue
        match = PARAGRAPH.match(line)
        if match:
            last_id = match[1]
        if last_id is None:  # file header: authors, DOI, license
            continue
        if is_skipped(section):
            skipped[section] += len(line)
        elif match:
            blocks.append(Block("text", section, last_id, match[2]))
        elif line.startswith("|"):
            if not (blocks and blocks[-1].kind == "table"):
                blocks.append(Block("table", section, last_id))
            blocks[-1].rows.append(line)
        else:  # table titles and notes have no ID of their own
            blocks.append(Block("text", section, last_id, line))
    return Document(doc_id, title, guess_doc_type(title), blocks, skipped)


def load_documents():
    paths = sorted(DOCUMENTS_DIR.glob("*.md"))
    if not paths:
        raise SystemExit(f"No .md files in {DOCUMENTS_DIR}")
    return [parse_document(p) for p in paths]


def main():
    docs = load_documents()
    kinds = Counter(b.kind for d in docs for b in d.blocks)
    print(f"documents: {len(docs)}  types: {dict(Counter(d.doc_type for d in docs))}")
    print(f"blocks:    {dict(kinds)}")
    skipped = sum((d.skipped for d in docs), Counter())
    print(f"\nskipped {sum(skipped.values()):,} characters in these sections:")
    for name, size in skipped.most_common(15):
        print(f"  {size:>7,}  {name[:80]}")


if __name__ == "__main__":
    main()
