"""How a transcript's text is laid out: the line numbers down its left margin, and its title page(s).

Shared by every reader of a transcript's text, whatever it came from (a PDF's text layer, OCR of a scan, an ASCII
.txt from the CAT software): extract_regex (the rules), extract_llm (what the AI is shown), takes (which pages are
the transcript's), ingest (whether a text file is a transcript) and runsheet. MARGIN, what may stand before a line
number in a transcript's pages, is defined here once, for the rules (strip_line_numbers(wide=True)) and the page
count (takes.has_line_numbers) alike.
"""
from __future__ import annotations

import re

# What stands before a line number at the left margin of a transcript's pages: none to 4 spaces in a PDF's text, 9 to
# 14 in the ASCII the CAT software exports ("          1    SUPREME COURT ..."). Not so much that a right-aligned page
# number (column 70 or so) or a caption's continuation line (column 22 and on) is taken for one; a number there still
# needs the run 1, 2, 3, 4, 5 below it to count. Only for a file whose pages were counted (wide=True): in an e-mail or
# a note, a list indented and numbered 1 to 5 is no transcript, so text not known to be one keeps NARROW.
MARGIN = r"[ \t]{0,16}"
NARROW = r"[ \t]{0,4}"

# A transcript's line number at the left margin: " 1    SUPREME COURT ..." or a number on a line of its own.
_LINE_NO_TAIL = r"(\d{1,2})(?:[ \t]{2,}(?=\S)|[ \t]*$)"
_LINE_NO = {True: re.compile("^" + MARGIN + _LINE_NO_TAIL), False: re.compile("^" + NARROW + _LINE_NO_TAIL)}
# Signs read by title_page_count: the title says it goes on ("Appearances continued", "continued on the
# next page"); someone speaks (THE COURT:, MR. POE:, a Q or A line), so the proceedings have begun; a page
# lists counsel (Esq., "Attorneys for", "BY:").
_CONTINUES = re.compile(r"(?i)\b(?:title|appearances?|caption)\b[^\n]{0,40}\bcontinue[sd]?\b|"
                        r"\bcontinue[sd]?\s+on\s+(?:the\s+)?(?:next|following)\s+page")
_SPEAKER = re.compile(r"(?m)^\s*(?:\d{1,2}\s+)?(?:(?:THE\s+(?:COURT|WITNESS|CLERK|DEFENDANT|PLAINTIFF)|"
                      r"(?:MR|MS|MRS|DR)\.\s+[A-Z][A-Za-z'\- ]*|COURT\s+OFFICER)\s*:|[QA][.:]?[ \t]{2,}\S)")
_COUNSEL = re.compile(r"(?im)\besq\b|\battorneys?\s+for\b|^\s*(?:\d{1,2}\s+)?by\s*:")


def strip_line_numbers(text: str, wide: bool = False) -> tuple[str, bool]:
    """Removes the line numbers some transcripts print in front of the text of each line ("17    SMITH LAW
    GROUP"; with a single space, as OCR reads a page: _strip_ocr_line_numbers), so that the rules see the
    text alone. Returns (text, True) when the lines were numbered that way; text whose numbers stand on lines
    of their own, or that has none, comes back unchanged with False. wide: the text is a transcript's pages (a PDF,
    or an ASCII whose pages were counted), whose numbers may stand up to MARGIN in; else up to NARROW."""
    lines = text.split("\n")
    hits = [(i, m) for i, l in enumerate(lines) if (m := _LINE_NO[wide].match(l))]
    nums = [int(m.group(1)) for _, m in hits]
    counted = any(nums[k:k + 5] == [1, 2, 3, 4, 5] for k in range(len(nums)))
    if not counted or not any(m.end() < len(lines[i]) for i, m in hits):
        return _strip_ocr_line_numbers(lines)
    for i, m in hits:
        lines[i] = lines[i][m.end():]
    return "\n".join(lines), True


# A transcript's line numbers on lines of their own, as PDF text often comes out: "1\n2\n3\n"
BARE_LINE_NOS = re.compile(r"(?m)^\s*1\s*\n\s*2\s*\n\s*3\s*\n")


def looks_like_transcript(text: str, wide: bool = False) -> bool:
    """The text has a transcript's numbered lines, in front of the text or on lines of their own. Used where
    the document's kind isn't known: pasted text the AI reads (extract_llm), and with wide=True a text file that may
    be a CAT software's ASCII (ingest.ingest_plain, whose pages are then read to be sure)."""
    return strip_line_numbers(text, wide)[1] or bool(BARE_LINE_NOS.search(text))


# A line number followed by one space, as text recognition (OCR) reads a numbered page: "9 COUNSEL & COUNSEL". OCR
# text has no indentation, so NARROW always: an e-mail's list indented and numbered "1 March 3" is no page.
_OCR_LINE_NO = re.compile("^" + NARROW + r"(\d{1,2})(?:[ \t]+(?=\S)|[ \t]*$)")


def _strip_ocr_line_numbers(lines: list[str]) -> tuple[str, bool]:
    """strip_line_numbers for numbers followed by a single space ("9 COUNSEL & COUNSEL, LLP"). A street number
    looks the same ("12 Court Street"), so a number is only taken for the line's when the page counts 1, 2, 3,
    4, 5 that way and the number goes on from the last one taken (by 1 to 4, from 1 on each page, up to 28)."""
    hits = [(i, int(m.group(1)), m) for i, l in enumerate(lines) if (m := _OCR_LINE_NO.match(l))]
    nums = [n for _, n, _ in hits]
    if not any(nums[k:k + 5] == [1, 2, 3, 4, 5] for k in range(len(nums))):
        return "\n".join(lines), False
    out, last, taken = list(lines), 0, 0
    page_starts = {i for i, l in enumerate(lines) if "\f" in l}
    hit_at = {i: (n, m) for i, n, m in hits}
    for i, l in enumerate(lines):
        if i in page_starts:
            last = 0
        if i in hit_at:
            n, m = hit_at[i]
            if 0 < n - last <= 4 and n <= 28:
                out[i] = l[m.end():]
                last, taken = n, taken + (m.end() < len(l))
    if taken < 5:  # (numbers on lines of their own, or no numbering: nothing to remove)
        return "\n".join(lines), False
    return "\n".join(out), True


def title_page_count(text: str) -> int:
    """How many pages the title of a transcript takes: its first page, plus the pages after it while the
    title goes on (more appearances than fit on one page). A page belongs to the title when the page before
    says so ("Title continues on next page") or when it lists counsel and nobody speaks on it yet.
    `text` has its pages separated by form feeds ("\\f"), as ingest gives them."""
    pages = text.split("\f")
    count = 1
    for prev, page in zip(pages, pages[1:]):
        if _SPEAKER.search(page) or not (_CONTINUES.search(prev) or _COUNSEL.search(page)):
            break
        count += 1
    return count


def title_pages(text: str) -> str:
    """The title of a transcript (see title_page_count), its pages joined."""
    return "\n\n".join(text.split("\f")[:title_page_count(text)])
