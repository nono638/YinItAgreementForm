"""Who wrote which pages of a transcript: the takes, for the run sheet.

When reporters share a trial, each one puts their initials on every page they write ("ds"), on a line of
its own at the foot of the page (or at the top). Pages in a row with the same initials are one take.
Each page also carries its printed page number and, in most transcripts, a running head ("J. Doe -
Plaintiff - Direct", "Proceedings"), kept as printed: who was on the stand is not read from it (the heads are
laid out differently from one transcript to the next). The word index printed after the transcript (the
concordance, "1:360/25") is left out: its pages are not counted or billed.

The pages are read from a transcript PDF (read_pages, by where the lines stand on each page) or from the ASCII
.txt the CAT software exports (read_text_pages: pages between form feeds, the margins above and below the
numbered lines); what a page says about itself is read the same way from both (_mark).

A page whose initials were misread, or that has none, can put pages in the wrong take: the user corrects where
a take ends (fix_marks, moved_end), and the corrections count wherever the initials do.

The title page lists the reporters by name ("DANA SMITH / Senior Court Reporters"), so the
initials can usually be turned into a name.

An unnumbered Min-U-Script cover before the title page is not a page of the transcript (the user, 2026-11-06): it
is taken out once, where a transcript is read (without_cover, ingest.count_transcript), so that no reading of the
pages has to remember to skip it. A plain typed cover is a page, and still counts.

Page numbers are shown as read from the pages, never worked out from a count (numbers_known, run_numbers); a run
without any says its place among the pages instead (place_words, counted_words).
"""
from __future__ import annotations

import math
import re
from dataclasses import dataclass, field, replace

from .layout import MARGIN

TOP, BOTTOM, HEAD = 0.12, 0.88, 0.075  # page margins, as parts of the page height
_INITIALS = re.compile(r"^[A-Za-z]{2,3}$")
# characters a workbook cell can't hold, which a PDF's text can have: left out of the running heads the run sheet
# writes (one in a cell and Excel refuses the file)
_CONTROL = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]")
_NUMBER = re.compile(r"^\d{1,5}$")
_WORD = re.compile(r"[a-z]{3,}")  # a page's words (PageMark.words)
_INDEX_REF = re.compile(r"\b\d{1,2}:\d{1,5}/\d{1,2}\b")  # the word index: "1:360/25"
_PAGE_LINE = re.compile(r"\b\d{1,5}:\d{1,2}\b")          # and "394:18"
# a time of day, not a reference: "9:10 a.m.", "at 9:10", "about 9:10"
_TIME_AFTER = re.compile(r"(?i)^\s*(?:[ap]\.?\s?m\b|o'clock)")
_TIME_BEFORE = re.compile(r"(?i)\b(?:at|about|around|until|till|by|from|to|between)\s+$")
# a transcript's line number at the left edge ("1", "1    THE COURT:"); an index entry is "1 (5) 312:4;..."
_LEFT_NUMBER = re.compile(r"(?m)^" + MARGIN + r"(\d{1,2})(?:[ \t]+(?!\(\d+\))\S|[ \t]*$)")
LINE_NUMBERS = 8  # this many in a row (1, 2, 3...) at the left edge: a page of the transcript, not of its index
# The letters a name can carry after a comma ("SAM POE, DPM", "Pat Roe, Ph.D."), each as it is written:
# extract_regex.smart_title keeps them so ("Dpm" would be wrong)
CREDENTIALS = ("MD", "M.D.", "DO", "D.O.", "DPM", "D.P.M.", "DDS", "D.D.S.", "DMD", "D.M.D.", "DC", "D.C.",
               "OD", "O.D.", "DVM", "D.V.M.", "PhD", "Ph.D.", "PsyD", "Psy.D.", "EdD", "Ed.D.", "PharmD", "Pharm.D.",
               "RN", "R.N.", "LPN", "NP", "PA", "P.A.", "PA-C", "PT", "DPT", "OT", "LCSW", "LMSW", "CPA", "MPH",
               "MBA", "FACS", "F.A.C.S.", "FACOG", "BSN", "B.S.N.", "MSN", "M.S.N.", "APRN", "CRNA", "FNP", "FNP-C",
               "DNP", "LMHC", "LMFT")
# lines of a title page that are not a reporter's name
_ROLE = re.compile(r"(?i)\b(?:attorneys?|for|esq|court|by|llp|llc|pc|p\.c|plaintiffs?|defendants?|justice|"
                   r"honorable|hon|judge|part|clerk|appearances?|index|county|supreme)\b|:")
_NAME = re.compile(r"[A-Za-z][A-Za-z.'\-]*(?:\s+[A-Za-z][A-Za-z.'\-]*){1,3}")
_CREDENTIALS = re.compile(r"(?:(?:RPR|CSR|CRR|RMR|RDR|CCR|CRC|CRI|CM)(?:\s*,\s*|\s+))+")  # "RPR, CRR " (no dots)
_REPORTER_LINE = re.compile(r"(?i)^(?:senior|official|principal|certified)?\s*(?:court\s+)?reporters?\s*$|"
                            r"court\s+reporters?\s*$")
_LINE_NO = re.compile(r"^\s*\d{1,2}(?:\s+|$)")
TITLE_ONLY = "title page only"  # the run sheet's note for a take of title pages alone (half a take on Day's Take)
# the number at the end of a running head ("Proceedings 151"), and what makes it the head's own, not the page's:
# "VOLUME 3", "PROCEEDINGS - DAY 2", "No. 5", "JUNE 3, 2026", "June 3" (see _head_number)
_HEAD_NUMBER = re.compile(r"(?<=\s)\d{1,5}$")
_HEAD_OWN = re.compile(r"(?i)\b(?:vol(?:ume)?|day|part|session|no|index|exhibit)\b\W*$|"
                       r"\b(?:january|february|march|april|may|june|july|august|september|october|november|december|"
                       r"jan|feb|mar|apr|jun|jul|aug|sept?|oct|nov|dec)\b\.?\s+(?:\d{1,2},?\s+)?$")
SKIP_OK = 5  # numbers this far apart on pages side by side are one stretch (a page left out where a reporter changes)
_BRAND = "min-u-script"  # (a false match would leave a real page unbilled without a word, so nothing looser)
# what a typed title page says and a Min-U-Script cover doesn't: "-against-", "– v. –", "against" on a line of its own,
# "Plaintiff", "Defendants", "Index No.", "Ind. No.", "Index Number", "Index: 712345/2021" (its "Word Index" is none of
# those, nor "In The Matter Of: Jane Roe v. Sam Poe"). What it misses costs a real page, unbilled, with no word said.
# AGAINST alone is the caption's own line: testimony and notes say "the plaintiff" and "Index No." too (ingest_plain)
AGAINST = r"[-–—]\s*(?:against|vs?\.?)\s*[-–—]|^\s*against\s*$"
_CAPTION = re.compile(r"(?im)" + AGAINST + r"|\b(?:plaintiff|defendant)s?\b"
                      r"|\bind(?:ex)?\.?\s*(?:no\b|number\b|#|:\s*\d+\s*[-/]\s*\d)")


# ------------------------------------------------------------------ page numbers as read

def numbers_known(printed: list, pages: int | None = None) -> bool:
    """These pages' printed numbers (None where none was read) can stand for them: one per page, and different
    numbers on at least half of the pages. Not 1, 1, 1 or 1, 1 (a line number taken for the page's: two numbers read
    must be two numbers), nor the one number OCR found on a page of a scan: "pp. 1–1" or "p. 154" would say nothing
    true of the whole run."""
    pages = len(printed) if pages is None else pages
    if not pages or len(printed) != pages:
        return False
    read = [n for n in printed if n is not None]
    return len(set(read)) >= max(1, math.ceil(pages / 2), min(len(read), 2))


def run_numbers_known(printed: list) -> bool:
    """A run of the pages of a day whose numbers are known (numbers_known) can be shown by the numbers read on it:
    different numbers on at least half of its pages. Two numbers read needn't be two numbers here: that tells of a day
    (a line number taken for the page's), and in a day known, 164 printed twice where a reporter changes is those two
    pages, as it is typed."""
    return len({n for n in printed if n is not None}) >= max(1, math.ceil(len(printed) / 2))


@dataclass(frozen=True)
class RunNumbers:
    """Page numbers as read, in the stretches they run in (run_numbers)."""
    text: str = ""       # "819–936", "154", "1–39, 10–29"; "" when none was read
    falls: bool = False  # a number lower than the one before: the numbering starts again somewhere in them

    def pp(self) -> str:
        """As an invoice or a card says them: "pp. 819–936", "p. 154", "" when none was read."""
        if not self.text:
            return ""
        return f"{'pp.' if '–' in self.text or ',' in self.text else 'p.'} {self.text}"


def run_numbers(printed: list, first: int = 1, last: int | None = None) -> RunNumbers:
    """The numbers read on pages first..last of these (places, from 1; all of them by default), as stretches: a new
    one where the numbers fall, or jump by more than SKIP_OK beyond the unread pages between. A page without a number
    is passed over, and a number printed twice stays in its stretch. first–last alone would show a file with a jump
    of 56 as one solid range."""
    spans: list[list[int]] = []
    falls, at = False, 0
    for i, n in enumerate(printed[first - 1:len(printed) if last is None else last]):
        if n is None:
            continue
        if not spans:
            spans.append([n, n])
        elif n < spans[-1][1]:
            falls = True
            spans.append([n, n])
        elif n - spans[-1][1] - (i - at - 1) > SKIP_OK:
            spans.append([n, n])
        else:
            spans[-1][1] = n
        at = i
    return RunNumbers(", ".join(f"{a}–{b}" if a != b else str(a) for a, b in spans), falls)


def place_words(first: int, last: int) -> str:
    """A run by its place in the day, as a table cell says it: "place 1–20", "place 7". Bare, "1–20" read as page
    numbers."""
    return f"place {first}–{last}" if first != last else f"place {first}"


def counted_words(first: int, last: int) -> str:
    """A run by its place in the day, as an invoice or a form says it: "counted pages 1–20", "counted page 7" (no
    number of them is printed)."""
    return f"counted pages {first}–{last}" if first != last else f"counted page {first}"


@dataclass
class PageMark:
    """What one transcript page says about itself."""
    number: int | None = None  # the printed page number
    initials: str = ""         # the reporter's initials, lower case ("" when not found)
    head: str = ""             # the running head ("J. Doe - Plaintiff - Direct", "Proceedings")
    # its words of 3 letters or more, lower case: what tells two pages printing the same number and initials apart
    # (the CAT software numbers each take from 1: batch.same_pages_as). Empty for a page read before 2.19.
    words: frozenset = field(default=frozenset(), compare=False, repr=False)


@dataclass
class Take:
    """Pages in a row by one reporter."""
    initials: str
    # the number read on its first page, as read; None when none was, and the run sheet's Start is then blank: its End
    # formula counts on from the Start, so a later page's number there would give a page past its last (numbers says
    # what was read). Never counted on from the page before.
    start: int | None
    pages: int = 0
    title_only: bool = False   # nothing but title pages
    # the running heads of its pages as printed, each once ("Proceedings", "DIRECT - DEFENDANT - SAM POE"), the
    # title pages' left out: shown as they are, as reading a witness from them goes wrong (the user, 2026-10-23)
    heads: list[str] = field(default_factory=list)
    last_head: str = ""        # the last running head printed in it, as printed (the run sheet's Witness End;
    #                            Witness Start is heads[0], the first)
    at: int = 0                # where its first page is in the marks (0 = the first page): see moved_end
    numbers: list = field(default_factory=list)  # each page's printed number as read, None where none was


# ------------------------------------------------------------------ reading pages

def _lines(page) -> list[tuple[float, float, str, float]]:
    """The page's text lines as (top, bottom, text, left), top to bottom."""
    rows: dict[tuple, list] = {}
    for x0, y0, x1, y1, word, block, line, _ in page.get_text("words"):
        rows.setdefault((block, line), []).append((x0, y0, y1, word))
    out = []
    for words in rows.values():
        words.sort()
        out.append((min(w[1] for w in words), max(w[2] for w in words), " ".join(w[3] for w in words), words[0][0]))
    return sorted(out)


# A page's lines in its top or foot margin, top to bottom, as (text, a line number of the transcript's): what the page
# says about itself is read from those alone (_mark), whichever file the page comes from (_read_page for a PDF,
# _read_text_page for an ASCII)
Zone = list[tuple[str, bool]]


def _page_number(top: Zone, foot: Zone) -> int | None:
    """The printed page number: a number alone on its line at the top of the page, else at the foot. A line number
    ("1" of the first line, "25" of the last) is not the page's. A page printing 0 there gives 0 (its real number is
    in its running head, if anywhere: _head_number): the 0 is picked here, not filtered out with the candidates, or a
    line number would be taken in its place."""
    top_nos = [(t, line_no) for t, line_no in top if _NUMBER.match(t)]
    foot_nos = [(t, line_no) for t, line_no in foot if _NUMBER.match(t)]
    own = lambda nos: [t for t, line_no in nos if not line_no]
    # the topmost one at the top, the lowest one at the foot
    for found, pick in ((own(top_nos), 0), (own(foot_nos), -1),
                        ([t for t, _ in top_nos], 0), ([t for t, _ in foot_nos], -1)):
        if found:
            return int(found[pick])
    return None


def _head_number(head: list[str]) -> int | None:
    """The number at the end of a line of the running head ("Proceedings 151"), for a page that prints 0 where its
    number goes; None when none is there. Not a number that is the head's own ("VOLUME 3", "DAY 2", "No. 5", a date),
    nor 0. Only a candidate: heads end in all sorts of numbers ("Proceedings 2026", "Docket 12345", "Juror 9"), so it
    becomes the page's number only where it goes on from the pages around it (_numbers_in_heads)."""
    for t in head:
        m = _HEAD_NUMBER.search(t)
        if m and not _HEAD_OWN.search(t[:m.start()]):
            return int(m.group()) or None
    return None


def _mark(top: Zone, foot: Zone, head: list[str], head_lines: list[str] | None = None) -> tuple[PageMark, bool,
                                                                                               int | None]:
    """What a page says about itself, from the lines of its top and foot margins and of its running head (each top to
    bottom): its PageMark (the printed number, the initials alone on their line at the foot, or else at the top, and
    the running head), whether it prints 0 where its number goes, and then the number in its head (read from
    head_lines when given: an ASCII's head lines whole, "Proceedings 151", where head has them cut apart)."""
    printed = _page_number(top, foot)
    mark = PageMark(printed or None)
    mark.initials = next((t.lower() for t, _ in reversed(top + foot) if _INITIALS.match(t)), "")
    mark.head = " ".join(t for t in head if not _NUMBER.match(t) and not _INITIALS.match(t)).strip()
    return mark, printed == 0, _head_number(head if head_lines is None else head_lines) if printed == 0 else None


def scan_page(page) -> PageMark:
    """Reads the page number, the initials and the running head of one PDF page. A page printing 0 where its number
    goes has none here: only the pages around it can say what its head's number is (read_pages)."""
    return _read_page(page)[0]


def _read_page(page) -> tuple[PageMark, bool, int | None]:
    """_mark for a PDF page, its margins found by where the lines stand: the top TOP of the page's height, the foot
    below BOTTOM, the running head above HEAD. A number up to 25 at the left edge is a line number."""
    h, w = page.rect.height or 792, page.rect.width or 612
    lines = _lines(page)
    line_no = lambda t, x0: x0 < 0.2 * w and bool(_NUMBER.match(t)) and int(t) <= 25
    top = [(t, line_no(t, x0)) for y0, y1, t, x0 in lines if y1 < TOP * h]
    foot = [(t, line_no(t, x0)) for y0, y1, t, x0 in lines if y0 > BOTTOM * h]
    return _mark(top, foot, [t for y0, _y1, t, _x in lines if y0 < HEAD * h])


# what stands between two things on one line of an ASCII: a running head and the page's number ("Proceedings      45")
_WIDE_GAP = re.compile(r"\s{3,}")
TEXT_MARGIN_LINES = 3  # an ASCII page without line numbers (the word index): its first and last lines are its margins


def _read_text_page(text: str) -> tuple[PageMark, bool, int | None]:
    """_mark for a page of an ASCII transcript: its top margin is what stands above its first numbered line, its foot
    what stands below its last (its first is line 1: a page number at the left above it is no line number; on a page
    without line numbers, its first and last TEXT_MARGIN_LINES lines are its margins). A line of the margin holding
    two things far apart is two lines, as a PDF's would be: "Proceedings      45" is the head and the page's number.
    The running head is the top margin's text."""
    lines = [l for l in text.split("\n") if l.strip()]
    numbered = [(i, int(m.group(1))) for i, l in enumerate(lines) if (m := _LEFT_NUMBER.match(l))]
    if numbered:
        first = next((i for i, n in numbered if n == 1), numbered[0][0])
        top, foot = lines[:first], lines[numbered[-1][0] + 1:]
    else:
        n = min(TEXT_MARGIN_LINES, len(lines) // 2)
        top, foot = lines[:n], lines[len(lines) - n:] if n else []
    parts = lambda zone: [p for l in zone for p in _WIDE_GAP.split(l.strip()) if p]
    top_parts = parts(top)
    return _mark([(t, False) for t in top_parts], [(t, False) for t in parts(foot)], top_parts,
                 [" ".join(l.split()) for l in top])


def is_index_page(text: str) -> bool:
    """The word index (concordance) printed after a transcript: many 'page:line' references ("1:360/25",
    "394:18"). "Min-U-Script" alone doesn't say so: a condensed transcript prints it on every page. A page of
    testimony reading out the times of a chart ("9:10, 9:15, 9:20... 11:15") has the same shape, so a time with
    a.m., p.m. or o'clock after it, or "at", "about", "until"... before it, doesn't count, and a page with the
    transcript's line numbers down its left edge (1, 2, 3... in order, see has_line_numbers) is never the index,
    whatever else is on it (_scan also keeps a page signed with initials seen before it). Taken for the index,
    such a page would end the count, and every page after it go unbilled and off the run sheet."""
    if has_line_numbers(text):
        return False
    refs = len(_INDEX_REF.findall(text))
    for m in _PAGE_LINE.finditer(text):
        line = m.group(0).split(":")[1]
        # a time ("7:00", "9:38") is not a reference: a page has 25 lines, numbered without a 0 in front
        if line.startswith("0") or int(line) > 25:
            continue
        if _TIME_AFTER.match(text[m.end():m.end() + 12]) or _TIME_BEFORE.search(text[max(0, m.start() - 12):m.start()]):
            continue
        refs += 1
    return refs >= 8 or (refs >= 3 and "Min-U-Script" in text)


def has_line_numbers(text: str) -> bool:
    """A transcript page: at least LINE_NUMBERS line numbers in a row at the left edge, counted from 1 (1, 2, 3...),
    as a page's lines always are. The word index's entries for numbers can look the same ("10 [2] 45:3",
    "11 45:3, 67:12"; one with its count in parentheses, "10 (3) 312:4;...", is not taken for a line number), but
    the index sorts them as text ("1", "10", "100", "11" ... "19", "2"), so those in a row start at 10, 20...:
    "10" to "19" is no page of testimony."""
    run, best, prev = 0, 0, None
    for m in _LEFT_NUMBER.finditer(text):
        n = int(m.group(1))
        if n == 1:
            run = 1
        elif run and n == prev + 1:
            run += 1
        else:
            run = 0  # (a number that doesn't go on from 1, like the page number above the lines, counts for nothing)
        best, prev = max(best, run), n
    return best >= LINE_NUMBERS


@dataclass
class PageFacts:
    """What one page says (of a PDF or an ASCII), read once for every reading of the page count (count_pages)."""
    mark: PageMark
    lined: bool = False  # a transcript's line numbers down its left edge (has_line_numbers)
    index: bool = False  # it looks like the word index (is_index_page)
    blank: bool = False  # next to no text and no picture: an empty page (a scanned page is not blank)
    top: str = ""        # an index-looking page's first lines: the heading that can name the case
    branded: bool = False  # it says "Min-U-Script" (what a Min-U-Script cover says: without_cover)
    caption: bool = False  # it says "-against-", "Plaintiff", "Index No.": a typed title page, no cover (without_cover)
    zero: bool = False     # it prints 0 where its number goes (mark.number: from its head, or None: _numbers_in_heads)
    head_number: int | None = None  # that page's number in its running head, to check against the pages around it


def read_pages(doc) -> list[PageFacts]:
    """The facts of every page of a PDF, the word index's too."""
    # (a scanned page has no text either, but it is a page of the transcript: taken for blank, the scanned pages after
    # a typed cover page would all be left out of the count)
    facts = [_facts(page.get_text(), _read_page(page), lambda page=page: bool(page.get_images())) for page in doc]
    _numbers_in_heads(facts)
    return facts


def read_text_pages(text: str) -> list[PageFacts]:
    """The facts of every page of an ASCII transcript (text_pages), as read_pages gives a PDF's."""
    facts = [_facts(page, _read_text_page(page)) for page in text_pages(text)]
    _numbers_in_heads(facts)
    return facts


def _facts(text: str, read: tuple[PageMark, bool, int | None], picture=lambda: False) -> PageFacts:
    """One page's PageFacts from its text and what it says about itself (_mark's three: its PageMark, whether it
    prints 0 where its number goes, the number in its head). picture: whether it holds a picture (a scan), asked
    only of a page with next to no text."""
    lined = has_line_numbers(text)
    index = not lined and is_index_page(text)  # (a page with line numbers is never the index)
    top = "\n".join([l.strip() for l in text.splitlines() if l.strip()][:6]) if index else ""
    blank = len(text.strip()) < 20 and not picture()
    mark, zero, head_number = read
    mark.words = frozenset(_WORD.findall(text.lower()))
    return PageFacts(mark, lined, index, blank, top, _BRAND in text.lower(), bool(_CAPTION.search(text)), zero,
                     head_number)


def text_pages(text: str) -> list[str]:
    """An ASCII transcript's pages: between its form feeds, as the CAT software writes them (after each page, or before
    each), the empty ones at either end left out. One written without form feeds is cut where its line numbers start again at 1, a page's initials (alone
    on their line after its last numbered line) kept with it and what follows them (the next page's number and running
    head) going with the next."""
    if "\f" in text:
        pages = text.split("\f")
        while len(pages) > 1 and not pages[-1].strip():
            pages.pop()
        while len(pages) > 1 and not pages[0].strip():
            pages.pop(0)
        return pages
    lines = text.split("\n")
    cuts, last = [0], None  # (last: the line of the last line number seen)
    for i, line in enumerate(lines):
        m = _LEFT_NUMBER.match(line)
        if not m:
            continue
        if int(m.group(1)) == 1 and last is not None and int(_LEFT_NUMBER.match(lines[last]).group(1)) > 1:
            between = range(last + 1, i)
            signed = [j for j in between if _INITIALS.match(lines[j].strip())]
            cuts.append(signed[-1] + 1 if signed else last + 1)
        last = i
    return ["\n".join(lines[a:b]) for a, b in zip(cuts, cuts[1:] + [len(lines)])]


def _continues(n: int, low: tuple[int, int] | None, high: tuple[int, int] | None) -> bool:
    """A number goes on from those around it, each (how many pages away, its number): it is the number one of them
    implies, counting the pages between, and it is above the one before and below the one after, the other by no more
    than SKIP_OK beyond the pages between (a skip can be on either side of it). 15 after 11 only fits a skip, and a head
    says "Juror 15"."""
    fits = lambda a, b, away: a < b and b - a - (away - 1) <= SKIP_OK
    implied = (low is not None and n == low[1] + low[0]) or (high is not None and n == high[1] - high[0])
    return implied and (low is None or fits(low[1], n, low[0])) and (high is None or fits(n, high[1], high[0]))


def _numbers_in_heads(facts: list[PageFacts]) -> None:
    """A page printing 0 where its number goes takes the number in its running head (PageFacts.head_number) when that
    goes on from the numbers of the pages around it. On the real transcripts every number recovered so fits, exactly; a
    head's other numbers ("Proceedings 2026", "Docket 12345", "Juror 9") don't, and as page numbers they would show
    among the day's and say its numbers fall. No page around it with a number (the whole PDF printing 0): the next
    page's head must go on from it. Left None otherwise: the page still counts (_scan), and what shows is what was
    read."""
    numbered = lambda f: f.mark.number is not None and not f.index
    for i, f in enumerate(facts):
        if f.head_number is None or f.index:
            continue
        low = next(((i - j, facts[j].mark.number) for j in range(i - 1, -1, -1) if numbered(facts[j])), None)
        high = next(((j - i, facts[j].mark.number) for j in range(i + 1, len(facts)) if numbered(facts[j])), None)
        if (low or high) is None:
            high = next(((j - i, facts[j].head_number) for j in range(i + 1, len(facts))
                         if facts[j].head_number is not None), None)
        if _continues(f.head_number, low, high):
            f.mark.number = f.head_number


def without_cover(facts: list[PageFacts]) -> tuple[list[PageFacts], int]:
    """The pages without a Min-U-Script cover, and how many that took off (0 or 1). A cover is the first page, saying
    "Min-U-Script", with no number, initials or line numbers of its own and no caption's words ("-against-", "Index
    No.": a typed title page can say Min-U-Script in its footer or its text), and a next page that doesn't look like
    the word index (_scan never stops at its first page, so an index left first would count whole).

    Taken out here, once, so that no reading of the pages (the count, the takes, the owners, the masks) has to skip
    it: one that forgot would bill a page off without a word. What it misses costs little (the page counts, and asks
    whose it is); what it wrongly took would be a real page unbilled, so a plain typed cover, a condensed
    transcript (Min-U-Script on every page, with line numbers), a scan (no text) and a PDF of one page all stay."""
    if len(facts) < 2:
        return facts, 0
    first = facts[0]
    is_cover = (first.branded and first.mark.number is None and not first.mark.initials and not first.lined
                and not first.zero and not first.caption and not facts[1].index)
    return (facts[1:], 1) if is_cover else (facts, 0)


def scan_pdf(doc) -> list[PageMark]:
    """One PageMark per transcript page, without a Min-U-Script cover before them (without_cover) or the word index
    after them (see _scan)."""
    return _scan(without_cover(read_pages(doc))[0])


def _scan(facts: list[PageFacts]) -> list[PageMark]:
    """The pages up to the first one that looks like the word index: one PageMark each. [] when no page has
    initials or a page number (not a transcript, or a scan without text). A page that looks like the index but
    carries the initials seen on the pages before it is a page of the transcript (the index is unsigned)."""
    pages: list[PageFacts] = []
    seen: set[str] = set()
    for i, f in enumerate(facts):
        if i and f.mark.initials not in seen and f.index:
            break
        if f.mark.initials:
            seen.add(f.mark.initials)
        pages.append(f)
    if not any(f.mark.initials or f.mark.number is not None or f.zero for f in pages):
        return []
    # trailing pages with nothing to say they are the transcript's are dropped; a last page with only its number or a 0
    # where its number goes is kept (it ends the last take: without it the count is a page short). Not for its line
    # numbers alone: the first page of a word index, its entries "1 [2] ..." to "9", can look lined, and the readings
    # compared after this say so (count_pages)
    signed = [i for i, f in enumerate(pages) if f.mark.initials or f.mark.number is not None or f.zero]
    return [f.mark for f in pages[:signed[-1] + 1]]


# ------------------------------------------------------------------ the page count, read several ways

INDEX_SHARE, INDEX_MIN = 0.25, 5  # the word index is at most a quarter of the file, or 5 pages for a short one
SEPARATORS = 2  # blank pages between the transcript and its word index that the walk from the end steps over
# the readings of the page count, in the order a tie between them is settled (see count_pages)
READINGS = {"scan": "reading the pages up to the word index", "lines": "the pages with line numbers",
            "back": "the word index found from the end", "numbers": "the printed page numbers"}


@dataclass
class PageCount:
    """A transcript's own pages (without the word index), and how sure the reading of them is.

    Four readings of the file (a PDF or an ASCII) are compared (READINGS): the pages up to the first one that looks like the index
    (_scan), the last page with a transcript's line numbers, the index found by walking back from the last page,
    and the last page whose printed number follows the first one's (378 on the first page, so 460 on the 83rd).
    A reading that can't tell (a scan has no text, a transcript without printed numbers) has no say. Blank pages
    at the end of the file are neither the transcript nor its index."""
    pages: int
    index_pages: int = 0              # the pages after the transcript (the word index): not written nor billed
    first: int | None = None          # the printed numbers of its first and last page ("378", "460")
    last: int | None = None
    how: str = "scan"                 # the reading the count comes from (READINGS), "pdf" when none could tell
    readings: dict[str, int] = field(default_factory=dict)
    confidence: float = 0.95          # 0.8 with a note (another reading than the scan's), 0.55 with a warning
    note: str = ""                    # which reading the count comes from, when the scan's was put right
    warning: str = ""                 # "⚠ ...: check the count", when the readings don't settle it (count_pages)
    others: list[int] = field(default_factory=list)  # the counts other readings gave
    cover: int = 0                    # the Min-U-Script cover left out before its pages, 0 or 1 (without_cover)


def index_limit(page_count: int) -> int:
    """The most pages the word index can take: a quarter of the file, or INDEX_MIN for a short one."""
    return max(math.ceil(INDEX_SHARE * page_count), INDEX_MIN)


def _empty(f: PageFacts) -> bool:
    """A blank page between the transcript and its index. A short page signed with initials is the transcript's
    last page ("397 / 1 * * * / ds"), however little is on it."""
    return f.blank and not f.mark.initials


def _index_run(facts: list[PageFacts]) -> int:
    """The most pages in a row among these that look like the word index."""
    run = most = 0
    for f in facts:
        run = run + 1 if f.index else 0
        most = max(most, run)
    return most


def count_pages(facts: list[PageFacts], page_count: int | None = None, cover: int = 0,
                what: str = "PDF") -> PageCount:
    """Reads the transcript's own pages four ways (see PageCount) and reconciles them. cover: the Min-U-Script cover
    left out of facts (without_cover), still one of the PDF's pages when its share for the index is worked out. what:
    the file the pages come from, as the warnings name it ("PDF", or "file" for an ASCII transcript).

    The count that most readings give wins, among those that leave the index no more than index_limit() of the
    pages (blank pages at the end left out); a tie goes to the scan's count, then to the reading listed first in
    READINGS. The printed numbers can't see where the index begins when its pages are numbered on, so they never
    count past the index found from the end. The count kept has a warning ("⚠ 30 of the PDF's 96 total pages
    were taken for the word index, more than a quarter: check the count") when no count passes the limit, when
    another count has two readings behind it, and when pages between the scan's count and a larger one look like
    the index (two or more in a row: an index with a page of line numbers after it). A count from another reading than the scan's otherwise says which
    (note). The count is never 0 for a PDF with pages: when no reading can tell, or the readings leave the index
    too much and the pages they leave don't look like one (the scanned pages after a typed cover), it is every
    page, with a warning in the second case."""
    total = len(facts) if page_count is None else page_count
    room = len(facts)  # the pages with something on them: the blank ones at the end left out
    while room > 1 and facts[room - 1].blank:
        room -= 1
    room = min(room, total)
    readings: dict[str, int] = {}
    scanned = len(_scan(facts))
    if scanned:
        readings["scan"] = scanned
    lined = [i for i, f in enumerate(facts) if f.lined]
    if lined:
        readings["lines"] = lined[-1] + 1
    k = room
    while k > 1 and facts[k - 1].index:
        k -= 1
    if k < room:  # (without an index at the end, walking back says nothing)
        j = k
        while j > 1 and _empty(facts[j - 1]):
            j -= 1
        # a blank page or two between the transcript and its index, not the pages of a scanned transcript
        if k - j <= SEPARATORS and not _empty(facts[j - 1]):
            k = j
        readings["back"] = k
    numbered = [(i, f.mark.number) for i, f in enumerate(facts) if f.mark.number is not None]
    offset = None
    if numbered:
        offset = numbered[0][1] - numbered[0][0]  # the printed number of PDF page i is i + offset
        follow = [i for i, n in numbered if n - i == offset]
        if len(follow) >= 3:  # (one or two numbers in a row prove nothing)
            readings["numbers"] = min(follow[-1] + 1, readings.get("back", room))
        else:
            offset = None
    if not readings:
        return PageCount(total, how="pdf")
    votes: dict[int, list[str]] = {}
    for name in READINGS:
        if name in readings:
            votes.setdefault(readings[name], []).append(name)
    limit = index_limit(room + cover)
    passing = {n: names for n, names in votes.items() if room - n <= limit}
    order = list(READINGS)

    def rank(n: int) -> tuple:
        names = votes[n]
        return len(names), "scan" in names, -min(order.index(x) for x in names)
    out = PageCount(0, readings=dict(readings))
    best = max(passing, key=rank) if passing else readings.get("scan", 0)
    if best and best not in passing and sum(f.index for f in facts[best:room]) * 2 < room - best:
        best = 0  # the pages it leaves to the index mostly don't look like one: a scan after a typed cover page
    if not best:  # nothing but readings that leave the index too much: every page, checked
        out.pages, out.how, out.index_pages = room, "pdf", 0
        out.others = sorted(votes)
        out.warning = (f"⚠ the readings of the {what} leave more than a quarter of it to the word index: every page "
                       "is counted, check the count")
        out.confidence = 0.55
        return out
    out.pages, out.how = best, votes[best][0]
    out.index_pages = max(0, room - best)
    out.others = sorted(n for n in votes if n != best)
    # the span printed on the pages, as read from its first and last page, when the first page carries its own number
    # (not "0") and the numbers run on to the count's last page: not across a cover page without one, nor two
    # transcripts numbered apart
    if offset is not None and offset >= 1 and numbered[0][0] == 0 and readings.get("numbers") == best \
            and best - 1 in follow:
        out.first, out.last = facts[0].mark.number, facts[best - 1].mark.number
    rival = [n for n in out.others if len(votes[n]) >= 2 or n in passing]
    # (the user, 2026-10-30: every count says whose pages): a PDF's (or an ASCII's) count is its "total pages"
    if best not in passing:
        out.warning = (f"⚠ {out.index_pages} of the {what}'s {room + cover} total pages were taken for the word index, "
                       f"more than a quarter: check the count"
                       + (f" (another reading gives {rival[0]})" if rival else ""))
    elif any(len(votes[n]) >= 2 for n in out.others):
        other = next(n for n in out.others if len(votes[n]) >= 2)
        too_much = "" if other in passing else f"; that leaves more than a quarter of the {what} to the index"
        out.warning = (f"⚠ the {what} reads as {best} total pages ({READINGS[out.how]}) or {other} "
                       f"({READINGS[votes[other][0]]}{too_much}): check the count")
    elif "scan" in readings and out.how != "scan":
        scanned = readings["scan"]
        if scanned < best and _index_run(facts[scanned:best]) >= 2:  # (one exhibit list is no word index)
            out.warning = (f"⚠ the {what} reads as {best} total pages ({READINGS[out.how]}) or {scanned} "
                           f"({READINGS['scan']}): pages in between look like the word index, check the count")
        else:
            why = ("the word index looked too long" if room - scanned > limit
                   else f"the first reading gave {scanned} total pages")
            out.note = f"counted from {READINGS[out.how]}: {why}"
    out.confidence = 0.55 if out.warning else 0.8 if out.note else 0.95
    return out


def counted_marks(facts: list[PageFacts], count: PageCount) -> list[PageMark]:
    """The PageMarks of the transcript's pages as count_pages counted them: the scan's (as before), or, when
    another reading won, one per page up to its count. [] when none of those pages has initials or a printed
    number (a scan), or when every page is counted because no reading could tell."""
    marks = _scan(facts)
    if marks and len(marks) == count.pages:
        return marks
    marks = [f.mark for f in facts[:count.pages]]
    return marks if count.how != "pdf" and any(m.initials or m.number is not None for m in marks) else []


def index_heading(facts: list[PageFacts], count: PageCount) -> str:
    """The first lines of the word index after the transcript (its heading often names the case), or ""."""
    return next((f.top for f in facts[count.pages:] if f.index and f.top), "")


# ------------------------------------------------------------------ pages -> takes

def body_pages(marks: list[PageMark], page_count: int, count: PageCount | None = None) -> int:
    """The transcript's own pages (without the word index): what is written and billed. count_pages's count
    when given; else the pages scanned, or page_count (the whole PDF) when no page could be read."""
    if count is not None:
        return count.pages
    return len(marks) or page_count


def find_takes(marks: list[PageMark], title_count: int = 1, front: str = "") -> list[Take]:
    """Groups the pages into takes. A page without initials belongs to the take it is in. Each take has its pages'
    numbers as read (Take.numbers, and Take.start: its first page's). Each take lists its running heads as printed
    (Take.heads, each once, the title pages' left out, and last_head), less any character a workbook cell can't
    hold and a page number printed on the head's own line. title_count: how many title pages the transcript
    begins with. front: whose the pages before the first initials are, as Whose pages... answered
    (batch.Job.front_owner: initials, or "none" for nobody's, a take of their own with no reporter); without an
    answer they are the first reporter found's, as on a transcript one reporter wrote, and as the invoice counts
    them on it. marks: as the user corrected them, if they did (fix_marks)."""
    known = [m.initials for m in marks if m.initials]
    if not marks:
        return []
    fill = ("" if front == "none" else front) if front else known[0] if known else ""
    takes: list[Take] = []
    for i, (m, number) in enumerate(zip(marks, page_numbers(marks))):
        initials = m.initials or fill
        fill = initials
        if not takes or takes[-1].initials != initials:
            takes.append(Take(initials, m.number, title_only=i < title_count, at=i))
        take = takes[-1]
        take.pages += 1
        take.numbers.append(m.number)
        take.title_only = take.title_only and i < title_count
        head = _own_number_off(" ".join(_CONTROL.sub("", m.head).split()), number) if i >= title_count else ""
        if head:
            take.heads.append(head)
            take.last_head = head
    for t in takes:
        t.heads = _each_once(t.heads)
    return takes


def _own_number_off(head: str, number: int | None) -> str:
    """A running head without the page's own number printed on its line ("101 PROCEEDINGS" on page 101, or
    "PROCEEDINGS 101"): the head would otherwise differ on every page and be listed once per page. Any other number
    is the head's ("PROCEEDINGS - DAY 2", "VOLUME 3")."""
    if number is None:
        return head
    return re.sub(rf"^{number}\s+(?=\S)|(?<=\S)\s+{number}$", "", head)


def page_numbers(marks: list[PageMark]) -> list[int | None]:
    """Each page's printed number; a page without one is numbered on from the one before (None before the first
    number). Only for telling a page's own number from a running head's (_own_number_off): what the user is shown
    is what was read (Take.numbers, run_numbers)."""
    out: list[int | None] = []
    for m in marks:
        prev = out[-1] if out else None
        out.append(m.number if m.number is not None else (prev + 1 if prev is not None else None))
    return out


def fix_marks(marks: list[PageMark], fixes: dict[int, str] | None) -> list[PageMark]:
    """The pages with the user's corrections (batch.Doc.fixes: a page's place in marks -> the initials it is
    counted for, set by Correct where this take ends): new PageMarks for the pages corrected, the others as they
    are. marks itself is left as read."""
    if not fixes:
        return marks
    return [replace(m, initials=fixes[i]) if i in fixes else m for i, m in enumerate(marks)]


def moved_end(marks: list[PageMark], at: int, end: int, title_count: int = 1, front: str = "") -> dict[int, str]:
    """What makes the take whose first page is marks[at] end on marks[end] (places in marks, as corrected so
    far): the pages whose initials change, as fixes for fix_marks. Moved later, the pages after it up to `end`
    become its reporter's (a take it covers whole is gone), and the page after `end`, when no initials are printed
    on it, is pinned to the reporter it has now (else it and the unsigned pages after it would follow the take's
    reporter too); moved earlier, its pages after `end` become the next take's. {} when it ends there already.
    ValueError when there is no such take, it has no reporter, `end` is before its first page or past the last
    page, or it is the transcript's last take moved earlier (no take after it to take its pages)."""
    takes = find_takes(marks, title_count, front)
    take = next((t for t in takes if t.at == at), None)
    if take is None:
        raise ValueError("no take starts on that page")
    if not take.initials:
        raise ValueError("whose these pages are isn't known (Whose pages... says)")
    if not at <= end < len(marks):
        raise ValueError("the take can't end there")
    last = at + take.pages - 1
    if end > last:
        fixes = {i: take.initials for i in range(last + 1, end + 1)}
        after = end + 1
        if after < len(marks) and not marks[after].initials:
            owner = next((t.initials for t in takes if t.at <= after < t.at + t.pages), "")
            if owner:
                fixes[after] = owner
        return fixes
    if end < last:
        after = takes[takes.index(take) + 1] if take is not takes[-1] else None
        if after is None:
            raise ValueError("the transcript's last take ends on its last page")
        return {i: after.initials for i in range(end + 1, last + 1)}
    return {}


def _each_once(heads: list[str]) -> list[str]:
    """The heads in their order, each once, as first printed: 'PROCEEDINGS' and 'Proceedings' are one."""
    out: dict[str, str] = {}
    for h in heads:
        h = " ".join(h.split())
        out.setdefault(h.lower(), h)
    return list(out.values())


# ------------------------------------------------------------------ initials -> names

def initials_of(name: str) -> set[str]:
    """'DANA SMITH' -> {'ds'}; 'Pat Q. Reporter' -> {'pr', 'pqr'}."""
    words = [w for w in re.findall(r"[A-Za-z][A-Za-z'\-]*", name) if w.lower() not in {"jr", "sr", "ii", "iii"}]
    if len(words) < 2:
        return set()
    return {(words[0][0] + words[-1][0]).lower(), "".join(w[0] for w in words).lower()}


def title_reporters(title: str) -> list[str]:
    """The reporters named on a title page, above "Senior Court Reporter(s)" ("DANA SMITH", "DANA SMITH, RPR")
    or on that line ("DANA SMITH, Senior Court Reporter")."""
    lines = [_LINE_NO.sub("", l).strip() for l in title.replace("\f", "\n").splitlines()]
    names: list[str] = []
    for i, line in enumerate(lines):
        if not line or not _REPORTER_LINE.search(line):
            continue
        found = []
        for prev in reversed(lines[max(0, i - 6):i]):
            if not prev:
                if found:
                    break  # the reporters' block ends at a blank line
                continue
            name = _reporter_name(prev)
            if not name:
                break
            found.append(name)
        names += reversed(found)
        if "," in line:
            names += [n for n in [_reporter_name(line, on_role_line=True)] if n]
    return list(dict.fromkeys(names))


def _reporter_name(line: str, on_role_line: bool = False) -> str:
    """The name on a line of the reporters' block, or "": "DANA SMITH", "DANA SMITH, RPR" or, on the
    "Senior Court Reporter" line itself, "DANA SMITH, Senior Court Reporter". Attorneys' lines are not names."""
    name, comma, rest = line.partition(",")
    if comma and not on_role_line and not _CREDENTIALS.fullmatch(rest.replace(".", "").strip().upper() + " "):
        return ""
    name = " ".join(name.split())
    return name if _NAME.fullmatch(name) and not _ROLE.search(name) else ""


def first_name(name: str, title_case: bool = True) -> str:
    """'DANA SMITH' -> 'Dana' (run sheets name the reporters by first name)."""
    word = (name.split() or [""])[0]
    return word.capitalize() if title_case and (word.isupper() or word.islower()) else word


def my_initials(own_name: str, own_initials: str = "") -> set[str]:
    """The initials the user puts on their pages: those under My info ('P.R.' -> {'pr'}), else the ones of
    their name ('Pat Q. Reporter' -> {'pr', 'pqr'}); empty when neither is known."""
    return {own_initials.lower().replace(".", "").replace(" ", "")} - {""} or initials_of(own_name)


def page_owners(marks: list[PageMark]) -> list[str]:
    """Whose each page is: the initials on it, else those of the page before (a page without them belongs to
    the take it is in, as find_takes says). Pages before the first initials are "": nobody's initials are on
    them, so on a transcript of several reporters whose they are isn't known. [] without marks."""
    out, cur = [], ""
    for m in marks:
        cur = m.initials or cur
        out.append(cur)
    return out


def reporter_label(initials: str, names: list[str], known: dict[str, str], own_name: str = "",
                   own_initials: str = "", title_case: bool = True) -> str:
    """What the run sheet's Reporter column says for these initials: the name given in Settings, the user's
    own first name, a name from the title page whose initials match, else the initials in capitals."""
    if not initials:
        return ""
    key = initials.lower()
    if key in known:
        return known[key]
    own = my_initials(own_name, own_initials)
    if own_name and key in own:
        return first_name(own_name, title_case)
    for n in names:
        if key in initials_of(n):
            return first_name(n, title_case)
    return initials.upper()
