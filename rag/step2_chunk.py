"""Step 2: turn blocks into chunks.

Rules, in order:
  1. A chunk never crosses a section heading or a table edge.
  2. Graded recommendations are split so that one chunk holds one recommendation.
  3. Short paragraphs in a section are joined until the chunk reaches TARGET_CHARS.
  4. Only a paragraph longer than TARGET_CHARS is cut, at a sentence end, and only
     then do we repeat one sentence (overlap) so no thought is lost at the cut.
  5. A table is split between rows, and every piece repeats the table header.

Run: python -m rag.step2_chunk          build all chunks and print a report
     python -m rag.step2_chunk S02      print the chunks of one document
"""

import json
import re
import sys
from collections import Counter

from .lexicon import find_tags, normalize
from .settings import CHARS_PER_TOKEN, CHUNKS_FILE, DERIVED_DIR, OVERLAP_SENTENCES, TARGET_CHARS
from .step1_parse import load_documents

# "...(Grade 1C).We recommend" / "...evidence).3.The initiation": the end of one
# recommendation glued to the start of the next.
RECOMMENDATION_END = re.compile(
    r"(?<=\))\s*\.\s*(?=(?:\d{1,2}\.)?\s*[A-Z])"
)
GRADE = re.compile(r"\((?:Grade \d[A-D]|expert opinion)[^)]*\)", re.I)
SENTENCE_END = re.compile(r"(?<=[.!?])\s+(?=[A-Z])")

# Citation numbers glued to a word: "years.1,2", "MASLD.97 SGLT".
# Needs two letters or ")" before the dot, so 1.73, 0.61 and p0050 are left alone.
GLUED_CITATION = re.compile(
    r"(?<!\bvs)(?<!\bapprox)(?<!\bFig)(?<!\bNo)(?<=[a-zA-Z)][a-z)])([.,])\d{1,6}(?:[,\u2013-] ?\d{1,3})*(?=\s|$)"
)


def clean_for_index(text):
    """Text used for searching. The original is always kept next to it."""
    return normalize(GLUED_CITATION.sub(r"\1", text))


# ---------- text ----------


def split_recommendations(text):
    """Return one string per graded recommendation, or [text] if there are not several."""
    if len(GRADE.findall(text)) < 2:
        return [text]
    pieces, current = [], ""
    for part in RECOMMENDATION_END.split(text):
        current = f"{current}. {part}" if current else part
        if GRADE.search(part):  # a piece is complete once it carries its grade
            pieces.append(current)
            current = ""
    if current:
        pieces.append(current)
    return pieces


def hard_wrap(text, limit):
    """Last resort for a "sentence" longer than a whole chunk: cut at a space."""
    pieces = []
    while len(text) > limit:
        cut = text.rfind(" ", 0, limit)
        cut = cut if cut > 0 else limit
        pieces.append(text[:cut])
        text = text[cut:].lstrip()
    return pieces + [text]


def split_long(text, limit=TARGET_CHARS):
    """Cut a long paragraph at sentence ends, repeating OVERLAP_SENTENCES each time."""
    if len(text) <= limit:
        return [text]
    pieces, current = [], []
    sentences = [p for s in SENTENCE_END.split(text) for p in hard_wrap(s, limit)]
    for sentence in sentences:
        if current and sum(map(len, current)) + len(sentence) > limit:
            pieces.append(" ".join(current))
            tail = current[-OVERLAP_SENTENCES:] if OVERLAP_SENTENCES else []
            # Do not repeat a sentence so long that it fills the next chunk.
            current = [s for s in tail if len(s) < limit // 4]
        current.append(sentence)
    pieces.append(" ".join(current))
    return pieces


# ---------- tables ----------


def cells(row):
    return [c.strip() for c in row.strip().strip("|").split("|")]


def split_long_row(row, limit):
    """Cut an oversized row at its bullets; each piece keeps the row's first cell."""
    if len(row) <= limit:
        return [row]
    label = cells(row)[0] if len(cells(row)[0]) < 200 and "\u2022" not in cells(row)[0] else ""
    start = f"| {label} |" if label else ""
    pieces, current = [], ""
    room = limit - len(label) - 4
    for part in (p for bullet in re.split(r"(?=\u2022)", row) for p in hard_wrap(bullet, room)):
        if current and len(current) + len(part) > limit:
            pieces.append(current)
            current = start
        current += part
    pieces.append(current)
    return pieces


def split_table(rows, limit=TARGET_CHARS):
    """Yield (group, row_numbers, text). `group` is the table's own sub-heading.

    Merged cells were expanded in the source, so a sub-heading such as
    "SGLT-2 inhibitors" appears as a row whose cells are all the same.
    """
    group, header = "", ""
    current, numbers = [], []
    header_used = True  # has the current header (or sub-heading) been printed with a row yet?

    def emit():
        if current:
            yield group, list(numbers), "\n".join(([header] if header else []) + current)
        current.clear()
        numbers.clear()

    for number, row in enumerate(rows, 1):
        values = cells(row)
        if not any(values):
            continue
        if len(values) > 1 and len(set(values)) == 1:  # sub-heading
            yield from emit()
            # Two sub-headings in a row (e.g. "Medication", "Insulin"): keep both.
            group = values[0] if header_used or not group else f"{group} > {values[0]}"
            header_used = False
            continue
        if not header:
            header, header_used = row, False
            continue
        old = cells(header.splitlines()[-1])
        repeats = any(a and a == b for a, b in zip(values[1:], old[1:]))
        if values[0] == old[0] and repeats:  # a new header in the middle of the table
            yield from emit()
            # Two header rows in a row belong together ("Placebo | Placebo" over "n | %").
            if header_used:
                header = row
            elif row not in header.splitlines():
                header = f"{header}\n{row}"
            header_used = False
            continue
        header_used = True
        room = max(limit - len(header) - len(group), limit // 2)
        for piece in split_long_row(row, room):
            if current and sum(map(len, current)) + len(piece) > room:
                yield from emit()
            current.append(piece)
            numbers.append(number)
    if not current and not header_used:  # the table ends on a header or sub-heading
        current.append("| (no rows) |" if header else f"| {group} |")
        numbers.append(len(rows))
    yield from emit()


# ---------- putting it together ----------


def make_chunk(doc, section, kind, paragraph_ids, text, group="", row_ids=()):
    drugs, classes, conditions = find_tags(f"{group}\n{text}")
    # Normally: title > section > table sub-heading. But one table can cover many drugs
    # and sit under the heading of just one (S02 Table 3 lists SGLT2 doses under
    # "Metformin"), so a sub-heading that names a drug replaces the section heading.
    heading = "" if any(find_tags(group)[:2]) else section
    context = " > ".join(p for p in (doc.title, heading, group) if p)
    return {
        "doc_id": doc.doc_id,
        "title": doc.title,
        "doc_type": doc.doc_type,
        "section": section,
        "table_group": group,
        "kind": kind,
        "paragraph_ids": list(dict.fromkeys(paragraph_ids)),
        "row_ids": list(dict.fromkeys(row_ids)),
        "drugs": drugs,
        "drug_classes": classes,
        "conditions": conditions,
        "text": text,  # verbatim, shown to the LLM and to people
        "context": clean_for_index(context),
        "index_text": clean_for_index(text),
    }


def chunk_document(doc):
    chunks, buffer, section = [], [], None  # buffer: (paragraph_id, text)
    tables_after = Counter()  # paragraph ID -> tables seen after it

    def flush():
        if buffer:
            ids, texts = zip(*buffer)
            chunks.append(make_chunk(doc, section, "text", ids, "\n".join(texts)))
            buffer.clear()

    for i, block in enumerate(doc.blocks):
        if block.section != section:
            flush()
            section = block.section

        if block.kind == "table":
            # Keep the caption ("Table 3 / Action to be taken...") with the table.
            caption = ""
            while buffer and len(buffer[-1][1]) < 300 and i and not buffer[-1][1].startswith("Table notes"):
                pid, line = buffer.pop()
                caption = f"{line}\n{caption}"
                if re.match(r"(Appendix )?Table\b", line):
                    break
            else:
                # No "Table N" line found: put everything back.
                if caption:
                    buffer.extend((block.paragraph_id, x) for x in caption.strip().split("\n"))
                    caption = ""
            flush()
            tables_after[block.paragraph_id] += 1
            prefix = f"{block.paragraph_id}:t{tables_after[block.paragraph_id]}"
            for group, numbers, text in split_table(block.rows, TARGET_CHARS - len(caption)):
                body = "\n".join(p for p in (caption.strip(), group, text) if p)
                chunks.append(
                    make_chunk(doc, section, "table", [block.paragraph_id], body, group,
                               [f"{prefix}:r{n}" for n in numbers])
                )
            continue

        recommendations = split_recommendations(block.text)
        if len(recommendations) > 1:
            flush()
            for piece in recommendations:
                for part in split_long(piece):
                    chunks.append(make_chunk(doc, section, "recommendation", [block.paragraph_id], part))
            continue

        pieces = split_long(block.text)
        for piece in pieces:
            if buffer and sum(len(t) for _, t in buffer) + len(piece) > TARGET_CHARS:
                flush()
            buffer.append((block.paragraph_id, piece))
            if len(pieces) > 1:
                flush()
    flush()
    for n, chunk in enumerate(chunks, 1):
        chunk["chunk_id"] = f"{doc.doc_id}-c{n:04d}"
    return chunks


def check_nothing_lost(docs, chunks):
    """Every word of every kept paragraph and table row must be in some chunk of its document."""
    words = lambda s: re.findall(r"\w+", s)
    problems = []
    by_doc = {}
    for c in chunks:
        by_doc.setdefault(c["doc_id"], Counter()).update(words(c["text"]))
    for doc in docs:
        source = Counter()
        for b in doc.blocks:
            source.update(words(b.text))
            for row in b.rows:
                values = cells(row)
                # sub-headings are repeated cells: count them once
                source.update(words(values[0] if len(set(values)) == 1 else row))
        missing = source - by_doc.get(doc.doc_id, Counter())
        if missing:
            problems.append((doc.doc_id, sum(missing.values()), missing.most_common(6)))
    return problems


def build_chunks():
    docs = load_documents()
    return docs, [c for d in docs for c in chunk_document(d)]


def main():
    docs, chunks = build_chunks()
    if len(sys.argv) > 1:
        for c in chunks:
            if c["doc_id"] == sys.argv[1]:
                print(f"--- {c['chunk_id']} [{c['kind']}] {c['paragraph_ids']} {c['drug_classes']}")
                print(f"{c['context']}\n{c['text']}\n")
        return

    DERIVED_DIR.mkdir(parents=True, exist_ok=True)
    with CHUNKS_FILE.open("w", encoding="utf-8") as f:
        for c in chunks:
            f.write(json.dumps(c, ensure_ascii=False) + "\n")

    sizes = sorted(len(c["context"] + c["text"]) // CHARS_PER_TOKEN for c in chunks)
    at = lambda q: sizes[int(q * (len(sizes) - 1))]
    print(f"{len(chunks):,} chunks -> {CHUNKS_FILE}")
    print(f"kinds: {dict(Counter(c['kind'] for c in chunks))}")
    print(f"size in tokens (approx, with context line): median {at(.5)}, p95 {at(.95)}, max {sizes[-1]}")
    print(f"chunks over 512 tokens (approx): {sum(s > 512 for s in sizes)}")
    problems = check_nothing_lost(docs, chunks)
    print(f"documents with lost words: {len(problems)}")
    for p in problems[:10]:
        print("  ", p)


if __name__ == "__main__":
    main()
