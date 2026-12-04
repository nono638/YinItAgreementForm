"""Batch processing: many documents in, one job (one set of forms) per case and date out.

Two documents belong to the same job when they are about the same case - the same
index number or, when one of them has no index number, a matching caption - and
share a date of proceedings. A transcript and the invoice for it therefore make
one job, while two days of the same trial make two (unless
Settings.batch_combine_dates is on). The days of one case still share one invoice
(see invoice_groups and joint_invoice), unless Settings.invoice_joint is off; each
attorney's invoice bills only the days it is ticked on, and of a day split by
Excerpts... (Job.portions) only the pages it ordered.

A transcript written by several reporters (their initials alternate at the foot
of its pages, see takes.page_owners) is billed for the user's own pages only,
unless Whose pages... says otherwise (Job.page_basis, Job.front_owner): it can
also tick other reporters, whose pages are billed on invoices in their name
(Job.bill_reporters, Job.billed_by, joint_invoice_sets). A transcript whose
pages are someone else's, or that begins with pages nobody's initials are on,
gets no invoice until the user says whose pages to bill (Job.ownership_problem). Where the
initials put pages in the wrong take, the user corrects where a take ends (Doc.fixes, Doc.correct): the
corrections count wherever the initials do (the takes, the run sheet, Yours, the pages billed) and are kept with
the records of the files made (job_origin, joint_origin: "page_fixes"), for the job opened again (origin_fixes), each
document's given to it as it is read, or once it is back (back_from_record, with Whose pages...).
A Min-U-Script cover isn't one of a transcript's pages (takes.without_cover). A record made before that counts it in
what it keeps by a page's place (counts_covers): opened again, the job moves the takes corrected over as each document
is read or comes back (fixes_without_cover), and the Excerpts... rows once every transcript the record counted is back
(settle_old_places). A job opened again keeps its record's list of documents, in its order (Job.old_sources,
in_record_order), and until its transcripts are back the count the record read (Job.old_count), which the Pages field
says it still holds (Job.record_count_held); a record made meanwhile says the same (_kept_from_record).

A minute agreement, though, counts every page its attorney ordered, whoever wrote it (Job.ordered_pages: the
whole day, or the attorney's runs of an excerpt): firm A ordering a day of 150 pages and firm B 80 of them get
agreements for 150 and 80 pages, while each reporter's invoices bill only that reporter's pages of them (the
pages B didn't order to A alone, those both ordered split between them). The MOFR counts the pages anyone
ordered. The Est. number of pages field shows every page of the transcripts (a number typed in there is the
user's: their invoice bills it, and the agreements count the day as that many pages).

fill_jobs makes the outputs of every job (Generate all). A day once invoiced
(Job.invoiced) is not billed again until a new document is added to it; when a run stops part way, the
attorneys already invoiced (Job.invoiced_keys) are not billed again by the next one. A day once made (Job.made)
stays ticked, as the window's cards show every day ticked (bill_sets: the invoices those days come to, made or
still to make; takes_of: their takes); Generate all then makes nothing more of it but its invoice, while that is
still to make. A day whose invoice is held (Job.invoice_hold: Excerpts... rows that no longer fit it, Whose
pages... to choose, speeds or Parties to check) gets no invoice until the user has checked it. The days of a case
on one invoice also get one minute agreement per attorney and one MOFR for all of them (form_groups,
case_forms), unless Settings.forms_per_case is off. A job is billed by the split rule it was billed by before
(Job.split_rule), else by the one its trial's first invoice was (trial_split_rules, Job.trial_rule), else as
Settings say.

What each output needs of a job is its policy's (OutputPolicy and the classes after it, named by the
courthouse's OutputSpec.policy). Each case's files go into a folder of their own inside Save to when Settings
say so (case_folders, out_dir_for), or into Save to itself when it is that folder already (in_case_folder); its
run sheet too, unless Settings give run sheets a folder of their own, and the case's run sheet is looked for there
before Generate has chosen the folder (case_dir_for). Firms that order the same pages at different speeds
(Job.speeds, and a run's own speeds in Job.portions) commit to one before they are billed (speeds_to_ask,
settle_split_speeds). Documents of a job whose index numbers don't
match are pointed out and asked about before Generate (Job.index_number_notes, Job.index_number_asks). Every file
of a run is dated one day (fill_jobs' `day`, workdays.document_day: today, or the next business day).
"""
from __future__ import annotations

import itertools
import json
import re
from copy import deepcopy
from dataclasses import dataclass, field, replace
from datetime import date
from pathlib import Path
from typing import Callable

from .extract_regex import (RegexExtractor, dedupe_attorneys, find_dates, maybe_same_entry, merge_entry, norm_index,
                            same_entry, same_firm)
from . import courthouses
from .deliver import NO_INVOICE, CaseForm, generate, ledger_for, make_forms
from .fill import agreement_orderers, case_speeds, speeds_case
from .invoice import (ORDERED_BY_NOBODY, DayOrder, InvoiceOpts, Portion, day_reporters, default_speed,
                      invoice_count, reporters_text)
from .invoice_math import is_math_file, math_pdfs
from .ingest import IMAGE_EXT, UNNUMBERED_MIN, Ingested, ingest_file
from .log import error as log_error, log
from .merge import merge, refresh_copies, refresh_dates, refresh_delivery_date, refresh_rate, same_value
from .models import (Attorney, Candidate, CaseInfo, Extraction, FIELD_LABELS, FieldState, SRC_DERIVED, SRC_PDF,
                     SRC_RECORDS, SRC_REGEX, SRC_USER, to_int)
from .pdfout import (case_folder_index, case_folder_name, days_in_name, free_folder, is_generated, name_without_days,
                     short_caption)
from .rates import speed_key
from .records import recorded_cases
from .runsheet import (NO_RUNSHEET, RunSheetOpts, cover_pages, matches, name_rows, page_order, read_info,
                       refresh_orders, rows_from, title_page_texts, transcript_pages)
from .takes import counted_words, fix_marks, my_initials, numbers_known, page_owners, run_numbers, run_numbers_known
from .settings import OUTPUT_FOLDERS, OUTPUTS, SUBFOLDERS, Settings

BATCH_EXT = {".pdf", ".eml", ".docx", ".txt", ".htm", ".html"} | IMAGE_EXT  # taken from a dropped folder
Progress = Callable[[int, int, str], None]
# How fill_jobs begins a day's error when its invoice was held back (a choice to make): the window tells these
# apart from files that could not be saved
NOT_INVOICED = "invoice not made:"
# Job.page_basis of a transcript none of whose pages one reporter's invoices bill (see Job.billed_by)
NOBODY = "-"

# Words that don't help tell two captions apart.
_NOISE = {"the", "of", "and", "in", "re", "matter", "et", "al", "ano", "inc", "llc", "llp", "corp",
          "corporation", "co", "company", "ltd", "pc", "as", "by"}


# ----------------------------------------------------------------- identity

@dataclass(frozen=True)
class Ident:
    """What a document says about which case and day it belongs to."""
    index: str = ""
    dates: frozenset = frozenset()
    sides: tuple = ()  # caption words, one set per side of the "v."

    def __bool__(self) -> bool:
        """False when there is neither index number nor caption: nothing to match the case by."""
        return bool(self.index or self.sides)


def _sides(name: str) -> tuple:
    """Caption words per side; a word written with a full stop ("Auth.") keeps it, as it may be short for another."""
    t = re.sub(r"[^a-z0-9. ]", " ", name.lower().replace("-against-", " v "))
    parts = re.split(r"\s+(?:v|vs|versus|against)\.?\s+", " ".join(t.split()), maxsplit=1)
    sides = []
    for p in parts:
        words = set()
        for w in p.split():
            core = w.replace(".", "")
            if len(core) > 1 and core not in _NOISE:
                words.add(core + ("." if w.endswith(".") else ""))
        sides.append(frozenset(words))
    return tuple(sides) if all(sides) else ()


def index_key(value: str) -> str:
    """An index number as jobs compare it: "712345/21" is "712345/2021" (as on the run sheet, see
    runsheet.index_numbers); "" when it has no number."""
    nums = re.findall(r"\d+", value or "")
    return (norm_index(*nums) if len(nums) == 2 else None) or "/".join(str(int(n)) for n in nums)


MISMATCH_LEAD = "These documents may not be about the same case: "


def index_number_text(groups: list, lead: str = MISMATCH_LEAD) -> str:
    """Which documents have which index numbers, when they don't match (Job.index_number_mismatch): "These
    documents may not be about the same case: Transcript.pdf has 712345/2021; email.txt and order.txt have
    722222/2025" (after `lead`)."""
    def names(g) -> str:
        n = [d.ing.name for d in g]
        return n[0] if len(n) == 1 else ", ".join(n[:-1]) + " and " + n[-1]

    parts = [f"{names(g)} {'has' if len(g) == 1 else 'have'} "
             + " and ".join(sorted({k for d in g for k in d.index_numbers()})) for g in groups]
    return lead + "; ".join(parts)


def ident(case: CaseInfo) -> Ident:
    """What case and days these fields are about: the index number, the dates and the caption words."""
    dates = frozenset(d for _, _, d in find_dates(case.get("dates")))
    return Ident(index_key(case.get("index_no")), dates, _sides(case.get("case_name")))


def _same_word(a: str, b: str) -> bool:
    """The same caption word, or one is short for the other: "auth." is "authority", but "smith" is not
    "smithson" (only a word written with a full stop is a short form)."""
    x, y = a.rstrip("."), b.rstrip(".")
    if x == y:
        return True
    return (a.endswith(".") and len(x) >= 3 and y.startswith(x)) or (b.endswith(".") and len(y) >= 3 and x.startswith(y))


def _same_caption(a: tuple, b: tuple) -> bool:
    """'Roe v Poe' matches 'Jane Roe v. Poe Trucking Corp.': on each side, every
    word of the shorter name appears in the longer one."""
    if not a or len(a) != len(b):
        return False
    for x, y in zip(a, b):
        small, big = sorted((x, y), key=len)
        if not all(any(_same_word(w, v) for v in big) for w in small):
            return False
    return True


def same_case(a: Ident, b: Ident) -> bool:
    """The same index number when both have one, else matching captions (dates are not compared)."""
    if a.index and b.index:
        return a.index == b.index
    return _same_caption(a.sides, b.sides)


# --------------------------------------------------------------------- jobs

@dataclass
class Doc:
    """One input with what was extracted from it."""
    ing: Ingested
    regex: Extraction
    ai: Extraction | None = None
    path: str = ""
    ident: Ident = field(default_factory=Ident)
    records: Extraction | None = None  # the case names the user's records give its index number (a suggestion)
    # The user's corrections of whose its pages are (Who transcribed what -> Correct where this take ends): a page's
    # place in ing.marks -> the initials it counts for, whatever is printed on it (takes.fix_marks). They count
    # wherever the initials do: the takes, the run sheet, Yours and the pages billed.
    fixes: dict = field(default_factory=dict)

    def extractions(self) -> list[Extraction]:
        """The regex extraction, the records' suggestion and the AI model's, those there are (for merge)."""
        return [x for x in (self.regex, self.records, self.ai) if x is not None]

    def key(self) -> str:
        """The document as Job.page_basis and Job.front_owner name it: its path (its name when pasted)."""
        return self.path or self.ing.name

    def is_transcript(self) -> bool:
        """A transcript whose pages were counted: its PDF, or its ASCII .txt (a photo of a transcript has no pages to
        count). Its pages are the ones billed and on the run sheet."""
        return self.regex.doc_kind == "transcript" and self.ing.has_pages

    def index_numbers(self) -> set[str]:
        """Every index number its own reading found (the rules' and the AI's, the file name's too), as jobs
        compare them (index_key): {"712345/2021"}, or several on the title page of cases tried together; empty
        when it has none (see Job.index_number_notes)."""
        found = [c.value for x in (self.regex, self.ai) if x is not None for c in x.fields.get("index_no", [])]
        return {k for k in map(index_key, found) if k}

    def marks(self) -> list:
        """Its pages' marks (takes.PageMark) with the user's corrections (fixes)."""
        return fix_marks(self.ing.marks, self.fixes)

    def correct(self, fixes: dict[int, str]) -> None:
        """Adds corrections (takes.moved_end) to fixes. One that gives a page the initials printed on it is
        dropped: the page is counted as read again."""
        merged = {**self.fixes, **fixes}
        self.fixes = {i: v for i, v in merged.items()
                      if not (i < len(self.ing.marks) and self.ing.marks[i].initials == v)}

    def front(self, chosen: str = "") -> str:
        """Whose the pages before the first initials are, for the takes (takes.find_takes' front): `chosen` (Whose
        pages..., Job.front_owner) on a transcript of several reporters; "" (the one reporter's, as the invoice
        counts them: Job._mask) on one a single reporter wrote, also once a correction left one."""
        return chosen if len(self.reporters()) > 1 else ""

    def owners(self) -> list[str]:
        """Whose each page of this transcript is (the word index after them left out, see
        runsheet.transcript_pages): the reporter's initials, as the user corrected them (fixes; "" for pages
        before the first initials; see takes.page_owners); a page past the last initials found counts for the last
        reporter. [] when no page has initials (a scan, or a reporter who doesn't initial the pages)."""
        n = transcript_pages(self.ing)
        owners = page_owners(self.marks())[:n]
        if not any(owners):
            return []
        return owners + [owners[-1]] * (n - len(owners))

    def reporters(self) -> list[str]:
        """The initials on this transcript's pages, in the order they first appear (["pr", "ds"])."""
        return list(dict.fromkeys(o for o in self.owners() if o))

    def title_names(self) -> list[str]:
        """The reporters its title pages name ("DANA SMITH"; see takes.title_reporters), those after a Min-U-Script
        cover (runsheet.title_page_texts); [] for a document without text."""
        from .takes import title_reporters
        if not self.ing.text:
            return []
        return title_reporters("\n".join(title_page_texts(self.ing)))

    def front_pages(self) -> int:
        """How many pages this transcript begins with before the first initials (whose they are isn't known
        when several reporters wrote it)."""
        owners = self.owners()
        return next((i for i, o in enumerate(owners) if o), 0)


@dataclass(eq=False)
class Job:
    """One case and day (or days, see Settings.batch_combine_dates): its documents, the editable result (case) and
    the user's choices for its outputs - an agreement per ticked attorney, the MOFR, the invoices and the run
    sheet. eq=False: a job is only equal to itself. The window keeps its jobs in a list and finds them with
    index, remove and "in"; two emptied jobs (New job twice) compare equal field by field, and the wrong one
    would be found."""
    docs: list[Doc] = field(default_factory=list)
    case: CaseInfo = field(default_factory=CaseInfo)
    proc_touched: bool = False   # the user changed the proceeding types / attorneys,
    att_touched: bool = False    # so later extractions must not overwrite them
    batch: bool = False          # put together by group()
    include: bool = True         # ticked in the list: the cards show it, and Generate all makes it (unless made)
    saved: list[Path] = field(default_factory=list)  # the files the last Generate made
    error: str = ""  # what the last Generate couldn't do ("" = all done); see issues
    # made by a Generate that left nothing undone (the day's own, or Generate all's): it stays ticked, so the cards
    # still show it, but Generate all makes only its invoice from then on, while that is still to make
    # (MainWindow._to_generate, fill_jobs); Generate for the day shown makes it all again. Reset by unbill
    made: bool = False
    invoiced: bool = False       # an invoice covering this day was made: Generate all must not bill it again
    # which invoice billed it (new_invoice_set): the days invoiced together share one, so the cards show them as
    # they were billed (bill_sets); 0 while not invoiced
    invoice_set: int = 0
    # the Attorney.key()s invoiced for this day by a run that stopped before every attorney's invoice was made:
    # the next run leaves them out (see unbill)
    invoiced_keys: list = field(default_factory=list)
    parties: int = 0             # ordering parties on the invoice; 0 = the attorneys ticked (see ticked_keys)
    # The invoice's own choices (Peripherals and Customize); None = as Settings say.
    invoice_email: bool | None = None  # an e-mailed copy for each party
    invoice_index: str | None = None   # the index: "auto", "on" or "off"
    # The answer to Generate's question about the index (index_question) when the Pages number was typed below
    # the transcripts' own count: True = judged on the number typed (40), False = on the transcripts' pages (83,
    # as without one); None = not asked yet. Only this day's: other days of its invoice are judged on their own
    # pages, and other reporters' invoices bill their own pages, not the number typed (billed_by)
    index_on_typed: bool | None = None
    invoice_show: list | None = None   # what granular detail shows (keys of settings.DETAIL_ITEMS)
    invoice_detail: bool = False       # "Show granular detail" for this job's invoice (off for every new job)
    # Who ordered which pages of the day, set in the Excerpts window (excerpts.store): rows of (last page,
    # Attorney.key()s of attorneys ticked on the day, or [ORDERED_BY_NOBODY] for pages nobody ordered), each
    # row from the page after the one above; the last ends at the day's pages. None = every ticked attorney
    # ordered every page. Only for a job of one day. Kept when they no longer fit (the pages changed, an
    # attorney was unticked): see portions_problem. A row may have a third item, {Attorney.key(): speed}: the
    # firms that ordered that run at another speed than their own on the day (speeds; see speed_of).
    portions: list | None = None
    # The speed each firm ordered this day's pages at, by Attorney.key() (the rate sheet's name: "Daily"); missing =
    # not set: a firm billed alone chooses from its invoice, and the firms of a split order are asked at Generate
    # (speeds_needed). Set in the Who ordered card (for every day of the trial), the Excerpts window or
    # Generate's question.
    speeds: dict = field(default_factory=dict)
    # The firms (Attorney.key()) the user said did NOT order this day of their trial ("Only 6/3/2026" in Who
    # ordered, a firm unticked on this day in Excerpts...): with Settings.trial_orders "trial", a firm ticked on a
    # day of the trial orders every other day of it but these (spread_orders), days read later too
    not_ordered: set = field(default_factory=set)
    # The split rule (courthouses.base.SplitRule.key) its invoices were priced by, once made (settle_split_rule):
    # a job billed one way stays billed that way, made again or opened again from the records, whatever Settings
    # says later (the user, 2026-10-21). "" = not billed yet: as Settings -> Rates and speeds -> Split invoices says.
    split_rule: str = ""
    # The split rule an earlier invoice of this trial (its index number) was billed by, from the records
    # (trial_split_rules), set just before it is priced (note_trial_rules: fill_jobs and the window): every day of
    # a trial is billed the same way, whatever Settings says later (the user, 2026-10-21). Not kept with its
    # records: they say it. "" = no day of it billed yet. Its own split_rule, once it has one, comes first.
    trial_rule: str = ""
    runsheet_to: str | None = None  # the run sheet to add to; "" = a new one; None = as Settings say
    # one reporter wrote this case's transcripts: no run sheet for it, though the box is ticked for other cases
    # (set by the window while it ticks the box itself, see MainWindow._auto_runsheet)
    runsheet_unneeded: bool = False
    # Whose pages of a transcript of several reporters are billed (Whose pages...), by Doc.key(): "me" (the
    # default: the pages with the user's initials), another reporter's initials (billed on invoices in their
    # name), a list of these (each billed on its own invoices, the user's first), or "*" (the whole transcript,
    # on the user's invoices). See basis_of; NOBODY (set by billed_by only): none of its pages.
    page_basis: dict = field(default_factory=dict)
    # Who the pages before the first initials count for, by Doc.key(): their initials, or "none". Missing on a
    # transcript of several reporters that begins with such pages: Whose pages... must say (ownership_problem).
    front_owner: dict = field(default_factory=dict)
    own: tuple = ()  # the user's initials (takes.my_initials), set from the settings by remerge
    runsheet_group: int | None = None  # jobs of one case asked about together: they share the run sheet made
    # The case's own folder inside Save to (Settings.case_folders, see out_dir_for): its name as chosen
    # ("712345-2021 6-3-2026 Roe v Poe", or "... (2)" when a new one was asked for beside it); "" = not chosen yet.
    # folder_named: what case_folder_name gave then, so the job's next Generate uses the folder again without
    # asking, until the name it gives changes (another index number typed in, more days: trial_folder_name); after
    # a rename, or one that couldn't be made, the folder's name as it is (move_case_folders)
    folder: str = ""
    folder_named: str = ""
    # The case's folder already there under another name ("712345-2021 10-13-2026 Roe v Poe"), to be renamed to
    # `folder` as more days go into it ("... 10-13,14-2026 ..."), at the next save (move_case_folders); "" = none
    folder_from: str = ""
    # The documents the user said to keep together although their index numbers don't match
    # (index_number_mismatch), by Doc.key(): asked again when a document not among them has an index number
    index_numbers_ok: list = field(default_factory=list)
    # The attorneys renamed on this job (rename_in_portions: a firm typed in the table, a read's remerge) since
    # Generate all copied it, as (old Attorney.key(), new) in order: the window clears them as it makes the
    # copies, and the attorneys the copy invoiced follow them when the batch ends, or a firm renamed meanwhile
    # would be billed again under its new name (MainWindow._run_batch). Not kept with the records.
    renamed: list = field(default_factory=list, repr=False)
    # What a job opened again keeps from the record it came from (job_from_origin, put_back_orders); a record made
    # meanwhile says the same (_kept_from_record, _away_takes). old_sources: the documents it was made from, in its
    # order (what it keeps by place counts the pages in that order: in_record_order; a trial's day: those not read into
    # its other days). old_places: its places (the Excerpts... rows, the takes corrected) still count a Min-U-Script
    # cover among a document's pages (no "cover_out" in it: counts_covers; also where no document has a cover, which
    # changes nothing). old_total: the day's pages as it counted them (0 when it doesn't say). old_count: the count it
    # read from the transcripts, which the Pages field holds as if typed while a PDF is away (MainWindow.open_past_job);
    # 0 when its number was typed: a number typed says nothing of the pages read. old_places and old_count are settled
    # once, when every transcript the record counted is back (settle_old_places).
    # old_fixes: the takes the user corrected (origin_fixes) in those of its documents not read yet, by the record's
    # path, each as ({place: initials}, whether the record counted a Min-U-Script cover among the places:
    # counts_covers), given to each as it comes back (back_from_record), and kept by a record made meanwhile
    # (_away_takes). Not kept with the records as they are. old_fixes_exact: they go to a document at their path only,
    # never one known by its name: a trial's day's are of every day's documents still away, and its list names those
    # of the other days too, so a day's own volume of the same name would take another day's corrected take. A record
    # of such a day alone says so ("trial_day": job_origin), and opened again it is a trial's day still. old_read: the
    # documents that record read (its "sources"): this day's, no doubt, so theirs are given by name too.
    old_places: bool = False
    old_total: int = 0
    old_sources: list = field(default_factory=list)
    old_count: int = 0
    old_fixes: dict = field(default_factory=dict)
    old_fixes_exact: bool = False
    old_read: list = field(default_factory=list)
    # the file names of the record's ASCII transcripts (job_origin's "texts"): those of its .txt documents it waits for
    # as for its PDFs (transcript_files); none in a record made before 2.19, whose .txt files were e-mails and notes
    old_texts: list = field(default_factory=list)
    # same_pages's answer, kept until the documents or their pages change (the window asks for transcripts() often)
    _same: tuple = field(default=((), []), repr=False, compare=False)

    def is_empty(self) -> bool:
        """Nothing dropped and nothing typed."""
        typed = any(f.source == SRC_USER and f.value for f in self.case.fields.values())
        return not (self.docs or typed or self.case.attorneys or self.proc_touched)

    def idents(self) -> list[Ident]:
        """What the job's fields and each of its documents say about the case (empty ones left out)."""
        return [i for i in [ident(self.case)] + [d.ident for d in self.docs] if i]

    def title(self) -> str:
        """The job's name in the list: the short caption, else the index number, else the first file's name."""
        return (short_caption(self.case.get("case_name"), 48) or self.case.get("index_no")
                or (self.docs[0].ing.name if self.docs else "New job"))

    def missing(self) -> list[str]:
        """The keys of the required fields (models.REQUIRED_KEYS) that are still blank."""
        return self.case.missing_required()

    def no_attorney_chosen(self) -> bool:
        """Attorneys were found but none is ticked, so the form's attorney block would stay blank.
        (A transcript lists everyone who appeared; it can't say who ordered.)"""
        real = [a for a in self.case.attorneys if not a.is_placeholder()]
        return bool(real) and not any(a.checked for a in self.case.attorneys)

    def problems(self) -> list[str]:
        """What to check before the forms are made: "Index Number is missing", "no attorney is ticked"."""
        out = [FIELD_LABELS[k] + " is missing" for k in self.missing()]
        if self.no_attorney_chosen():
            out.append("no attorney is ticked")
        return out

    def index_number_groups(self) -> list[list[Doc]]:
        """The job's documents that have index numbers (Doc.index_numbers), in groups that share one: a single
        group when they are about one case. Documents linked through another are one case too: 712345/2021 on an
        e-mail, 712345/2021 and 722222/2025 on the title page of cases tried together, 722222/2025 on an order."""
        nums = [(d, d.index_numbers()) for d in self.docs]
        groups: list[list[tuple]] = []  # (each in the order of the documents: a document joins the groups it links)
        for d, n in nums:
            if not n:
                continue
            joined = [g for g in groups if any(n & m for _, m in g)]
            groups = [g for g in groups if all(g is not j for j in joined)]
            groups.append([x for g in joined for x in g] + [(d, n)])
        order = {id(d): i for i, (d, _) in enumerate(nums)}
        return sorted(([d for d, _ in sorted(g, key=lambda x: order[id(x[0])])] for g in groups),
                      key=lambda g: order[id(g[0])])

    def index_number_mismatch(self) -> list[list[Doc]]:
        """The groups of index_number_groups when there are more than one (the documents may be about different
        cases: "Transcript.pdf has 712345/2021; email.txt has 722222/2025"), else []."""
        groups = self.index_number_groups()
        return groups if len(groups) > 1 else []

    def index_number_asks(self) -> bool:
        """Generate asks whether the documents belong together: their index numbers don't match, and the user
        hasn't said to keep these documents together (index_numbers_ok)."""
        mismatch = self.index_number_mismatch()
        return bool(mismatch) and not {d.key() for g in mismatch for d in g} <= set(self.index_numbers_ok)

    def index_number_notes(self) -> list[str]:
        """What the documents say about the case's index number that needs a look, a line each: "email.txt: no
        index number found" for a document with none ("No index number found in the document" for a job of one),
        and, while the user hasn't said to keep them together (index_number_asks), which document has which when
        they don't match (index_number_text)."""
        out = []
        if len(self.docs) == 1 and not self.docs[0].index_numbers():
            out.append("No index number found in the document")
        elif len(self.docs) > 1:
            out += [f"{d.ing.name}: no index number found" for d in self.docs if not d.index_numbers()]
        if self.index_number_asks():
            out.append(index_number_text(self.index_number_mismatch()))
        return out

    def asked_speed(self) -> tuple[str, str, Doc | None]:
        """A speed one of the job's e-mails (or texts) asks for, as (speed, the words found, the document):
        ("Daily", "daily copy", <the e-mail>); ("", "", None) when none does. Transcripts and invoices order
        nothing: "regular" in testimony, or an old invoice's list of speeds, ask for no speed. The likeliest
        when several are named."""
        best: tuple[Candidate, Doc] | None = None
        for d in self.docs:
            if d.regex.doc_kind not in ("email", "text"):
                continue
            for ex in d.extractions():
                for c in ex.fields.get("delivery", []):
                    if c.value and (best is None or c.confidence > best[0].confidence):
                        best = (c, d)
        if best is None:
            return "", "", None
        c, d = best
        return c.value, c.note or c.value.lower(), d

    def speed_question(self) -> str:
        """What to ask the user about this job's speed ("" when nothing): a document asks for another speed
        than the agreement form names (the Settings rule's), and the user hasn't chosen one for the job:
        'the e-mail mentions "daily copy"'. Choosing any speed (merge.refresh_speed keeps it) answers it."""
        f = self.case.fields["delivery"]
        if f.source == SRC_USER:
            return ""
        speed, words, doc = self.asked_speed()
        if not speed or speed_key(speed) == speed_key(f.value):
            return ""
        if doc is not None and doc.regex.doc_kind == "email":
            what = "the e-mail"
        elif doc is not None and not doc.ing.name.startswith("Pasted text"):
            what = doc.ing.name  # (a letter or note saved as a file: "Order.docx")
        else:
            what = "the pasted text"
        return f'{what} mentions "{words}"'

    def name_key(self) -> tuple:
        """The case as file names show it: jobs with the same key (days of one case) get dated file names."""
        return short_caption(self.case.get("case_name")).lower(), self.case.get("index_no")

    def form_count(self) -> int:
        """How many minute agreements generate() makes for this day: one per ticked entry (each Attorney.key()
        once) that ordered pages of it, or one with a blank attorney block when nobody is ticked
        (fill.agreement_orderers; invoices: see CaseInfo.invoice_orderers)."""
        return len(agreement_orderers(self.case, self.ordered_pages()))

    def transcripts(self) -> list[Doc]:
        """The transcripts among the job's documents whose pages were counted (Doc.is_transcript), each counted once:
        one whose pages another of them already has is left out (same_pages_as)."""
        dupes = {id(d) for d, _ in self.same_pages()}
        return [d for d in self.docs if d.is_transcript() and id(d) not in dupes]

    def same_pages(self) -> list[tuple[Doc, Doc]]:
        """The transcripts left out of the count, each with the transcript counted that has its pages (same_pages_as;
        a take inside a day's ASCII made from it, inside that day's PDF, names the PDF): [(<Roe.txt>, <Roe.pdf>)]. The
        same day dropped as its PDF and its ASCII, or a day's ASCII with the take files it was made from, would bill
        its pages twice."""
        docs = [d for d in self.docs if d.is_transcript()]
        key = tuple((id(d), id(d.ing), id(d.ing.marks), len(d.ing.marks)) for d in docs)
        if self._same[0] == key:
            return list(self._same[1])
        has = {id(d): same_pages_as(d, docs) for d in docs}
        out = []
        for d in docs:
            other = has[id(d)]
            for _ in docs:  # (to the one counted; a chain is never longer than the documents)
                if other is None or has[id(other)] is None:
                    break
                other = has[id(other)]
            if other is not None:
                out.append((d, other))
        self._same = (key, out)
        return list(out)

    def count_types(self) -> str:
        """The types of the files the transcripts' page count comes from, as the badge of Est. number of pages says
        them: "PDF", "TXT", "PDF + TXT" (Ingested.file_type); while a record's transcripts are away, theirs
        (transcript_files); "" with neither. PDF first, then the others by name, whatever order they were dropped in."""
        types = [d.ing.file_type for d in self.transcripts()]
        if not types:
            types = [Path(p).suffix[1:].upper() for p in transcript_files(self.old_sources, self.old_texts)]
        return " + ".join(sorted({t for t in types if t}, key=lambda t: (t != "PDF", t)))

    def unnumbered(self) -> list[Doc]:
        """The documents laid out as transcripts whose pages aren't counted: line numbers on UNNUMBERED_MIN pages or
        more and a page number on none (Ingested.unnumbered), or on fewer when the rules read it as a transcript
        all the same (a one-page title page: counted before the rule, so not silently dropped). A transcript's pages
        carry both (the user, 2026-12-03); pages_help says so, as nothing is counted from them."""
        return [d for d in self.docs if d.ing.unnumbered >= UNNUMBERED_MIN
                or (d.ing.unnumbered and d.regex.doc_kind == "transcript")]

    def unsigned(self) -> list[Doc]:
        """The transcripts counted whose pages were read but carry no reporter's initials at their foot (as the user
        corrected them: Doc.reporters): every page of them is the user's (billed_mask). Initials are optional (the
        user, 2026-12-03): initials_warning says so, unless Settings.warn_no_initials is off. Not a scan, whose
        pages couldn't be read (no marks)."""
        return [d for d in self.transcripts() if d.ing.marks and not d.reporters()]

    def initials_warning(self) -> str:
        """The warning under Est. number of pages for transcripts without initials (unsigned): "⚠ No reporter's
        initials were found at the foot of Roe.txt's pages: its 93 total pages all count as your pages". "" when
        there are none, or the Pages field was typed in (the number typed is billed, not the pages)."""
        docs = self.unsigned()
        if not docs or self.pages_typed():
            return ""
        names = [d.ing.name for d in docs]
        n = sum(transcript_pages(d.ing) for d in docs)
        if len(names) == 1:
            return (f"⚠ No reporter's initials were found at the foot of {names[0]}'s pages: its {n} total pages "
                    f"all count as your pages")
        return (f"⚠ No reporter's initials were found at the foot of the pages of {', '.join(names[:-1])} and "
                f"{names[-1]}: their {n} total pages all count as your pages")

    def transcript_pages(self) -> int:
        """Pages of the transcripts among the inputs (PDF or ASCII), without the word index printed after them; 0 when
        there is none (then no run sheet can be made, nor an invoice unless the pages are typed in)."""
        return sum(transcript_pages(d.ing) for d in self.transcripts())

    def count_confidence(self) -> float:
        """How sure the readings of the transcripts' pages are (takes.count_pages): the least sure one's, 0.95
        when there is nothing to say."""
        reads = [d.ing.count for d in self.transcripts() if getattr(d.ing, "count", None) is not None]
        return min([c.confidence for c in reads] or [0.95])

    def record_count_held(self) -> str:
        """The warning while the Pages field holds the count of the record the job was opened from (Job.old_count),
        kept as if typed because a transcript of it is away (transcript_files; MainWindow.open_past_job); "" when it
        doesn't. Until it is back it is billed as a number typed: every reporter's pages, and on an older record the covers, on the user's
        invoice (what the document back then corrects: a warning says so, not a hold). A number really typed over it
        says nothing: that is the user's."""
        fs = self.case.fields["est_pages"]
        held = self.old_count and fs.source == SRC_USER and to_int(fs.value, -1) == self.old_count
        if not held or not self.transcripts():
            return ""
        files = transcript_files(self.old_sources, self.old_texts)
        away = [Path(p).name for p in documents_not_here(files, [d.key() for d in self.docs])]
        what = (f"{', '.join(away[:-1])} and {away[-1]} are" if len(away) > 1 else f"{away[0]} is" if away
                else "the rest of its transcripts are")
        cover = "any Min-U-Script cover and " if self.old_places else ""
        return (f"Pages still holds this job's count from its record, {self.old_count} total pages, until {what} back: "
                f"it counts {cover}every reporter's pages")

    def pages_help(self) -> tuple[str, str]:
        """What Est. number of pages counts, for the line under it in the window, and the warnings: that it holds a
        record's count (record_count_held; the line then begins "From this job's record" where a number typed has
        "Typed by you"), and of the transcripts whose readings of their pages disagree (takes.count_pages):
        ("Transcript pages 378–460 · excludes the 13 word-index pages after them", ""). The page numbers are as read,
        in the stretches they run in ("Transcript pages 1–39, 10–29": takes.run_numbers). A Min-U-Script cover left
        out says so ("· without the Min-U-Script cover"). A count taken from another reading than the scan says so on a
        second line. A document with line numbers and no page numbers (unnumbered) has its pages not counted: with no
        transcript counted it is warned of until the Pages field is typed in; beside counted transcripts it is a note
        (their count stands: nothing to type). ("", "") without either."""
        docs = self.transcripts()
        if not docs:
            loose = [] if self.pages_typed() else [
                f"{d.ing.name} has line numbers but no page numbers, so it isn't counted as a transcript: type your "
                f"pages in Est. number of pages" for d in self.unnumbered()]
            return "", "⚠ " + "\n".join(loose) if loose else ""
        reads = [(d, transcript_pages(d.ing), getattr(d.ing, "count", None)) for d in docs]
        total = sum(n for _, n, _ in reads)
        index = sum(c.index_pages if c else max(0, d.ing.page_count - n) for d, n, c in reads)
        many = len(docs) > 1
        name = (lambda d: f"{d.ing.name}: " if many else "")
        held = self.record_count_held()
        warns = [held] * bool(held) + [name(d) + c.warning.removeprefix("⚠ ") for d, _, c in reads if c and c.warning]
        warning = "⚠ " + "\n".join(warns) if warns else ""
        covers = sum(cover_pages(d.ing) for d in docs)
        left_out = f" · without the Min-U-Script cover{'s' if covers > 1 else ''}" if covers else ""
        from_where = "From this job's record" if held else "Typed by you"
        # (the user, 2026-10-30: every count says whose pages): the transcripts' counts are "total pages"
        if all(c and c.how == "pdf" for _, _, c in reads):  # no reading could tell: every page is counted
            if self.pages_typed():
                return f"{from_where} · the PDF{'s have' if many else ' has'} {total} total pages{left_out}", warning
            why = "" if warns else " (no text to find a word index in)"
            return f"{total} total pages: every page of the PDF{'s' if many else ''}{why}{left_out}", warning
        if index:
            gone = (f"excludes the {index} word-index page{'s' if index > 1 else ''} "
                    f"after {'them' if index > 1 else 'it'}")
        else:
            gone = "no word index"
        if self.pages_typed():
            line = (f"{from_where} · the transcript{'s have' if many else ' has'} {total} total pages, "
                    f"{'index excluded' if index else 'no word index'}")
        elif many:
            line = f"{len(docs)} transcripts, {' + '.join(str(n) for _, n, _ in reads)} total pages · {gone}"
        else:
            c = reads[0][2]
            span = f"{total} total pages"
            if c and c.first is not None:  # (as read: first–last would be one solid range where they start again)
                read = run_numbers([m.number for m in docs[0].ing.marks[:c.pages]]).text
                span = f"Transcript pages {read or f'{c.first}–{c.last}'}"
            line = f"{span} · {gone}" if index else f"{span} ({gone})"
        notes = [name(d) + c.note for d, _, c in reads if c and c.note and not c.warning]
        notes += [f"{d.ing.name}: not counted, {other.ing.name} has its pages" for d, other in self.same_pages()]
        notes += [f"{d.ing.name}: not counted, line numbers but no page numbers" for d in self.unnumbered()]
        return "\n".join([line + left_out] + notes), warning

    def runsheet_opts(self, s: Settings) -> RunSheetOpts:
        """The takes of every transcript of the job, for the run sheet, as the user corrected them (Doc.fixes), in
        the order of the pages (runsheet.page_order), each naming its transcript (Row.doc) and marked when a
        correction changed it (Row.corrected). The pages before the first initials go to whoever Whose pages...
        said they are (front_owner), or to the one reporter of a transcript one reporter wrote (Doc.front), as the
        invoice bills them (reporter_pages)."""
        rows = []
        for d in self.transcripts():
            mine = rows_from(d.ing, self._day_of(d), s, d.front(self.front_owner.get(d.key(), "")), d.fixes)
            for r in mine:
                r.doc = d.key()
                # changed by a correction: a page of it corrected, the page after it (it was made to end sooner) or
                # the page before it (the take before it was made to end later)
                r.corrected = r.at is not None and any(r.at - 1 <= i <= r.at + (r.pages or 0) for i in d.fixes)
            rows += mine
        rows.sort(key=page_order(rows))
        name_rows(rows)  # a reporter named on one day's title page is named on the other days too
        return RunSheetOpts(rows, self.runsheet_to)

    def day_text(self, doc: Doc) -> str:
        """A transcript's day as the window's list shows it ("6/3/2026", see _day_of); "" when none is known."""
        day = self._day_of(doc)
        return f"{day.month}/{day.day}/{day.year}" if day else ""

    def _day_of(self, doc: Doc) -> date | None:
        """The day of a transcript: its own date, else the job's first."""
        days = sorted(doc.ident.dates, key=_date_key) or [d for _, _, d in find_dates(self.case.get("dates"))]
        if not days:
            return None
        m, d, y = (int(x) for x in days[0].split("/"))
        return date(y, m, d)

    def pages_typed(self) -> bool:
        """The Pages field was typed in: it is what the user's own invoice bills, whoever wrote the pages
        (another reporter's invoices bill their own pages: see billed_by). The transcripts' own page count typed
        in again is no number of the user's: as one, it would bill the other reporters' pages on the user's
        invoice (billing the whole transcript is Whose pages... -> The whole transcript)."""
        fs = self.case.fields["est_pages"]
        return fs.source == SRC_USER and not self.is_the_count(fs.value)

    def is_the_count(self, value: str) -> bool:
        """A Pages value typed in that is no number of the user's (see pages_typed): blank or no number (a field
        cleared), the transcripts' own count, or the pages the invoice bills anyway (own_pages); "1,200" is
        1200. _all_pages turns such a value back into the count. ("0" is the user's: no invoice for the day.)"""
        n = to_int(value, -1)
        if n < 0:
            return True
        whole = self.transcript_pages()
        return bool(whole) and n in (whole, self.own_pages() or whole)

    def basis_of(self, doc: Doc) -> list[str]:
        """Whose pages of a transcript are billed (see page_basis): ["me"], ["me", "ds"], ["ds"], ["*"]..."""
        v = self.page_basis.get(doc.key(), "me")
        out = [v] if isinstance(v, str) else [x for x in v if isinstance(x, str)] if isinstance(v, list) else []
        return out or ["me"]

    def bill_reporters(self) -> list[str]:
        """Whose invoices the job's transcripts make: "me" (the user's own: their pages, or the whole transcript)
        and the initials of each other reporter Whose pages... ticks, the user first. ["me"] without any."""
        out: list[str] = []
        for d in self.transcripts():
            for b in self.basis_of(d):
                r = "me" if b in ("me", "*") else b
                if r != NOBODY and r not in out:
                    out.append(r)
        return sorted(out, key=lambda r: r != "me") or ["me"]

    def billed_by(self, reporter: str) -> "Job":
        """This job as the invoices of one reporter bill it ("me": the user's own; else another reporter's
        initials): a copy whose transcripts bill that reporter's pages only (those Whose pages... ticks for it;
        none of a transcript it isn't ticked for). The job itself when it bills nobody else."""
        if reporter == "me" and self.bill_reporters() == ["me"]:
            return self
        basis = {}
        for d in self.transcripts():
            chosen = self.basis_of(d)
            if reporter == "me":
                mine = [b for b in chosen if b in ("me", "*")]
                basis[d.key()] = mine[0] if mine else NOBODY
            else:
                basis[d.key()] = reporter if reporter in chosen else NOBODY
        # (its own case: same_entries, run on the copies by joint_invoice, fills a firm into a row and renames the
        # copy's Excerpts... rows; on rows shared with the job, the job's own rows would no longer match them)
        job = replace(self, page_basis=basis, case=deepcopy(self.case))
        if reporter != "me" and self.pages_typed():
            # A Pages number typed in is the user's own count: another reporter's invoices bill their own pages
            # of the transcripts (else each set billed the typed number, the pages twice over)
            job.case.fields["est_pages"] = FieldState()
        return job

    def invoice_sets(self) -> list[InvoiceOpts]:
        """The invoices of this job: the user's own (invoice_opts), and one set for each other reporter Whose
        pages... ticks, in their name (InvoiceOpts.reporter). See joint_invoice_sets."""
        return [opts for _, opts in joint_invoice_sets([self])]

    def billed_mask(self, doc: Doc) -> list[bool] | None:
        """Which pages of a transcript are billed, page by page; None when all of them are. They all are when no
        page has initials, when one reporter wrote it all (the user, or nobody says who the user is), or when
        Whose pages... says the whole transcript. Otherwise those with the user's initials (or the reporter's
        chosen under Whose pages...); the pages before the first initials count for Job.front_owner. With
        several reporters ticked, the first (the user, when ticked) is the one counted here; billed_by gives
        each reporter's."""
        return self._mask(doc, self.basis_of(doc)[0])

    def _mask(self, doc: Doc, basis: str) -> list[bool] | None:
        """billed_mask for one of the choices of Whose pages... ("me", initials, "*" or NOBODY)."""
        owners = doc.owners()
        found = list(dict.fromkeys(o for o in owners if o))
        if basis == NOBODY:
            return [False] * transcript_pages(doc.ing)
        if basis == "*" or not found:
            return None
        if basis == "me" and len(found) == 1 and (not self.own or found[0] in self.own):
            return None
        targets = set(self.own) if basis == "me" else {basis}
        front = found[0] if len(found) == 1 else self.front_owner.get(doc.key(), "")
        return [(o or front) in targets for o in owners]

    def billed_pages_of(self, doc: Doc) -> int:
        """The pages of one transcript that are billed (see billed_mask)."""
        mask = self.billed_mask(doc)
        return transcript_pages(doc.ing) if mask is None else sum(mask)

    def own_pages(self) -> int:
        """The pages of the job's transcripts that are billed: on a transcript of several reporters, the user's
        own or those of the reporter Whose pages... chose first (see billed_mask)."""
        return sum(self.billed_pages_of(d) for d in self.transcripts())

    def _cover_billed(self, doc: Doc) -> bool:
        """A transcript's Min-U-Script cover was among its pages billed, back when it counted as a page (for
        settle_old_places): the whole transcript is billed, or the pages before its first initials, the cover among
        them, are the billed reporter's: the one reporter who wrote it, else the one Whose pages... said
        (front_owner), found by the document's path, else by its file name, as it may have been dropped back from
        another folder (see _mask)."""
        basis = self.basis_of(doc)[0]
        if basis == NOBODY:
            return False
        if self._mask(doc, basis) is None:
            return True
        found = doc.reporters()
        name = Path(doc.key()).name.lower()
        said = self.front_owner.get(doc.key(),
                                    next((v for k, v in self.front_owner.items() if Path(k).name.lower() == name), ""))
        front = found[0] if len(found) == 1 else said
        return front in (set(self.own) if basis == "me" else {basis})

    def your_pages_of(self, doc: Doc) -> int | None:
        """The pages of one transcript the user wrote, whatever Whose pages... bills (the window's list, Yours):
        every page when no page has initials, or when one reporter wrote it all and that is the user (or the
        user's initials aren't known); else those with the user's initials (0 on another reporter's transcript),
        and the first pages when Whose pages... says they are the user's. None when that can't be told: a
        transcript of several reporters while the user's initials aren't known, or whose first pages carry no
        initials and Whose pages... hasn't said whose they are."""
        found = doc.reporters()
        if len(found) > 1 and (not self.own or (doc.front_pages() and doc.key() not in self.front_owner)):
            return None
        mask = self._mask(doc, "me")
        return transcript_pages(doc.ing) if mask is None else sum(mask)

    def your_mask(self) -> list[bool] | None:
        """Which pages of the stretch Excerpts... counts (portion_pages) the user wrote, page by page, whatever
        Whose pages... bills (the Who ordered window's "Your pages transcribed"); None when that can't be told for
        some transcript (your_pages_of) or the stretch isn't the transcripts' pages (the Pages field typed in)."""
        if self.pages_typed():
            return None
        out: list[bool] = []
        for d in self.transcripts():
            if self.your_pages_of(d) is None:
                return None
            mask = self._mask(d, "me")
            out += mask if mask is not None else [True] * transcript_pages(d.ing)
        return out if out and len(out) == self.portion_pages() else None

    def your_pages(self) -> int | None:
        """The pages the user wrote of the job's transcripts (your_pages_of, added up), or the Pages field when
        typed in (what the user's invoice bills); None when a transcript can't tell."""
        if self.pages_typed():
            return self.invoice_pages()
        counts = [self.your_pages_of(d) for d in self.transcripts()]
        return None if None in counts else sum(counts)

    def shared_transcripts(self) -> list[Doc]:
        """The transcripts written by more than one reporter (Whose pages... lists them)."""
        return [d for d in self.transcripts() if len(d.reporters()) > 1]

    def ownership_problem(self) -> str:
        """Why the job's transcripts can't be billed as they are ("" when they can): a transcript of several
        reporters begins with pages nobody's initials are on and Whose pages... hasn't said whose they are, none
        of a transcript's pages carry the user's initials (or the user's initials aren't known), or the reporter
        chosen under Whose pages... is no longer on it. The invoice is held until Whose pages... says (see
        invoice_hold). A Pages field typed in is billed as it is."""
        if self.pages_typed():
            return ""
        for d in self.transcripts():
            found = d.reporters()
            for basis in self.basis_of(d):
                if basis in ("*", NOBODY) or not found:
                    continue
                if basis != "me" and basis not in found:
                    return f"{d.ing.name}: {basis.upper()}'s initials are no longer on its pages"
                front = d.front_pages()
                if len(found) > 1 and front and d.key() not in self.front_owner:
                    pages = "page has" if front == 1 else f"{front} pages have"
                    return f"the first {pages} no reporter's initials in {d.ing.name}: whose are they?"
                if basis == "me" and len(found) > 1 and not self.own:
                    return (f"{d.ing.name} was written by several reporters "
                            f"({', '.join(x.upper() for x in found)}): your initials aren't known (Settings → My info)")
                mask = self._mask(d, basis)
                if basis == "me" and mask is not None and not any(mask):
                    mine = "/".join(sorted(x.upper() for x in self.own))
                    return (f"none of the pages of {d.ing.name} carry your initials ({mine}); "
                            f"they are {', '.join(x.upper() for x in found)}'s")
        return ""

    def invoice_hold(self) -> str:
        """Why no invoice is made for this job until the user checks something ("" when it can be made):
        Excerpts... rows that no longer fit, whose pages to bill (Whose pages...), more speeds on the same pages
        than the courthouse bills for now (speed_problems), or parties not named on pages ordered at different
        speeds (unnamed_problem). Only the first found is said (hold_kind names which)."""
        if self.portions_problem():
            return self.portions_check()
        why = self.ownership_problem()
        if why:
            return f"Whose pages… needs choosing ({why})"
        too_many = self.speed_problems()
        if too_many:
            return f"The speeds need checking ({too_many[0]})"
        return self.unnamed_problem()

    def hold_kind(self) -> str:
        """Which of invoice_hold's reasons holds the invoice, checked in its order, so that what the window
        says and where it points are about the same one: "portions" (Excerpts...), "ownership" (Whose
        pages...), "speeds" (speed_problems), "unnamed" (Parties), "" for none."""
        if self.portions_problem():
            return "portions"
        if self.ownership_problem():
            return "ownership"
        if self.speed_problems():
            return "speeds"
        return "unnamed" if self.unnamed_problem() else ""

    def unnamed_problem(self) -> str:
        """A Parties number above the firms ticked, while those firms ordered the day at different speeds ("" when
        not): the parties not named have no speed, so what each firm pays of the one original can't be worked out
        (the user, 2026-10-21: the reporter decides, not the app). "Parties says 3, but 2 firms are named and they
        ordered different speeds, so what the other party pays can't be worked out: tick it in Who ordered and
        set its speed in its row, or set Parties to 2". A day split under Excerpts... counts the firms
        that ordered, not Parties, so it never has this problem."""
        if not self.parties or self.valid_portions() is not None:
            return ""
        keys = self.ticked_keys()
        if self.parties <= len(keys) or len(keys) < 2:
            return ""
        speeds = {speed_key(sp) for sp in (self.speed_of(k) for k in keys) if sp}
        if len(speeds) < 2:
            return ""
        more = self.parties - len(keys)
        who = "the other party pays" if more == 1 else f"the other {more} parties pay"
        return (f"Parties says {self.parties}, but {len(keys)} firms are named and they ordered different speeds, so "
                f"what {who} can't be worked out: tick {'it' if more == 1 else 'them'} in Who ordered and set "
                f"{'its' if more == 1 else 'their'} speed in {'its row' if more == 1 else 'their rows'}, or set "
                f"Parties to {len(keys)}")

    def invoice_pages(self) -> int:
        """The pages to bill: the Pages field when typed in (with a transcript or without one: a caption page
        and "40" typed are enough for an invoice), else the billed pages of the transcripts (own_pages: all of
        them when one reporter wrote them, else the user's own unless Whose pages... says otherwise). 0 = no
        transcript and no pages typed (a number read from an e-mail is no count to bill), or none of the
        transcript's pages is billed (then ownership_problem says why)."""
        if self.pages_typed():
            return max(0, to_int(self.case.get("est_pages"), self.transcript_pages()))
        # worked out afresh, not read from the Pages field: Whose pages... may have changed since it was filled
        return self.own_pages()

    def day_mask(self) -> list[bool] | None:
        """Which pages of the job's transcripts (one after the other) are billed; None when they all are or the
        Pages field was typed in. Excerpts... rows count pages in this whole stretch."""
        if self.pages_typed():
            return None
        masks = [(self.billed_mask(d), transcript_pages(d.ing)) for d in self.transcripts()]
        if all(m is None for m, _ in masks):
            return None
        return [b for m, n in masks for b in (m if m is not None else [True] * n)]

    def portion_pages(self) -> int:
        """The pages Excerpts... splits: every page of the day's transcripts when only some of them are
        billed (a firm is billed for the billed pages of the stretch it ordered), else the pages billed."""
        mask = self.day_mask()
        return len(mask) if mask is not None else self.invoice_pages()

    def printed_pages(self) -> list[int | None]:
        """The number printed on each page Excerpts... counts ([358, 359, ...]; None where none was read, never
        counted on from the page before: page_numbers); [] when the Pages field was typed in (a number typed is the
        user's count, not a choice of pages: nothing ties its places to the pages read) or the count doesn't come to
        portion_pages."""
        if self.pages_typed():
            return []
        out = self.page_numbers()
        return out if len(out) == self.portion_pages() else []

    def page_numbers(self) -> list[int | None]:
        """The number printed on each page of the job's transcripts, one transcript after the other, as read
        from the PDFs, whatever is billed or typed in ([236, ..., 328, None, 330, ...]; None where none was
        read, never worked out from the page before). The Who ordered window shows a job of several days by
        them (the user, 2026-10-30: "extracted as is from the PDFs"; excerpts.number_spans leaves a page
        without a number out)."""
        out: list[int | None] = []
        for d in self.transcripts():
            n = transcript_pages(d.ing)
            nums = [m.number for m in d.ing.marks[:n]]
            nums += [None] * (n - len(nums))
            if not d.ing.marks and d.ing.first_page_no is not None and nums:
                nums[0] = d.ing.first_page_no  # (no page read: the number printed on its first page)
            out += nums
        return out

    def invoice_days(self) -> list[tuple[str, int]]:
        """(date, pages) of each day billed, earliest first: a line per day of the transcripts (volumes of one
        day added up), or one line with the job's dates and all the pages when there is one day, the Pages
        field was typed in, or a transcript has no date (its day isn't known). Empty without pages to bill (no
        transcript and no pages typed)."""
        pages = self.invoice_pages()
        if not pages:
            return []
        by_day: dict[date | None, int] = {}
        for d in self.transcripts():
            day = self._day_of(d)
            by_day[day] = by_day.get(day, 0) + self.billed_pages_of(d)
        typed = self.pages_typed()
        if len(by_day) < 2 or typed or None in by_day:
            return [(self.case.get("dates"), pages)]
        return [(f"{d.month}/{d.day}/{d.year}", n) for d, n in sorted(by_day.items())]

    def day_totals(self) -> list[int]:
        """Every page of the transcripts of each day of invoice_days (the user's or not), in the same order."""
        days = self.invoice_days()
        if len(days) < 2:
            return [self.transcript_pages()] if days else []
        by_day: dict[date | None, int] = {}
        for d in self.transcripts():
            by_day[self._day_of(d)] = by_day.get(self._day_of(d), 0) + transcript_pages(d.ing)
        return [n for _, n in sorted(by_day.items())]

    def day_yours(self) -> list[int] | None:
        """The pages the user wrote of each day of invoice_days, for the records' "Your pages transcribed"
        (invoice.DayOrder.mine), when they aren't the pages billed: a transcript billed whole (Whose pages... ->
        The whole transcript) bills every reporter's pages, 10, of which the user wrote 5. None when the pages
        billed are the user's own anyway (or the Pages field was typed in: that number is the user's count). A
        transcript that can't tell (your_pages_of None) counts the pages billed, as before."""
        if self.pages_typed() or not any(self.basis_of(d)[0] == "*" for d in self.transcripts()):
            return None

        def yours(d: Doc) -> int:
            n = self.your_pages_of(d) if self.basis_of(d)[0] == "*" else None
            return self.billed_pages_of(d) if n is None else n

        days = self.invoice_days()
        if len(days) < 2:
            return [sum(yours(d) for d in self.transcripts())] if days else []
        by_day: dict[date | None, int] = {}
        for d in self.transcripts():
            by_day[self._day_of(d)] = by_day.get(self._day_of(d), 0) + yours(d)
        return [n for _, n in sorted(by_day.items())]

    def ordered_days(self) -> list[tuple[str, dict[str, int]]]:
        """The pages each attorney ordered on each day of the job, as its minute agreement counts them: every
        page of the stretches it ordered, whoever wrote them (its invoice bills only the billed pages among them,
        see invoice_orders), without the word index. (date, {Attorney.key(): pages, "": the pages anyone
        ordered}) per day, earliest first, the days as invoice_days lists them. A day cut into runs under
        Excerpts... (valid_portions) counts the runs each attorney ordered (a run nobody ordered: nobody's, not
        in ""); else every ticked attorney ordered the whole day. With nobody ticked, "" is the whole day (the
        agreement with a blank attorney block). A Pages number typed in (pages_typed) is the day's pages, with a
        transcript or without one: the whole day is that number, an excerpt its runs of it. [] with neither a
        transcript nor pages typed, or with the Pages field typed as 0 (the forms then show the Pages field as
        it is)."""
        whole = self.transcript_pages()
        if not whole and not self.pages_typed():
            return []
        keys = self.ticked_keys()
        if self.pages_typed():
            n = to_int(self.case.get("est_pages"), whole)
            days = [(self.case.get("dates"), n)] if n > 0 else []
        else:
            by_day: dict[date | None, int] = {}
            for d in self.transcripts():
                by_day[self._day_of(d)] = by_day.get(self._day_of(d), 0) + transcript_pages(d.ing)
            days = ([(self.case.get("dates"), whole)] if len(by_day) < 2 or None in by_day else
                    [(f"{d.month}/{d.day}/{d.year}", n) for d, n in sorted(by_day.items())])
        if len(days) != 1:  # (several days on one form: every day is ordered whole, as invoice_orders bills it)
            return [(day, {**{k: n for k in keys}, "": n}) for day, n in days]
        day, n = days[0]
        rows = self.valid_portions()
        if not rows or rows[-1][0] != n:
            rows = [(n, keys)]
        got: dict[str, int] = {k: 0 for k in keys}
        got[""], start = 0, 0
        for last, ks, *_ in rows:
            real = [k for k in dict.fromkeys(ks) if k != ORDERED_BY_NOBODY]
            for k in real:
                got[k] = got.get(k, 0) + last - start
            got[""] += (last - start) if real else 0
            start = last
        if not keys:
            got[""] = n
        return [(day, got)]

    def ordered_pages(self) -> dict[str, int]:
        """The pages each attorney ordered on the job's days together, whoever wrote them (ordered_days):
        {Attorney.key(): pages, "": the pages anyone ordered}, what each minute agreement and the MOFR count
        (deliver.generate). Empty with neither a transcript nor pages typed, or with the Pages field typed as
        0."""
        out: dict[str, int] = {}
        for _, got in self.ordered_days():
            for k, n in got.items():
                out[k] = out.get(k, 0) + n
        return out

    def ticked_keys(self) -> list[str]:
        """The Attorney.key() of each attorney ticked on this day who gets an invoice, each once (see
        CaseInfo.invoice_orderers): who can order its pages."""
        return [a.key() for a in self.case.invoice_orderers() if a is not None]

    def refresh_copies(self, s: Settings) -> None:
        """No. of copies of this day's forms follows its ordering parties, as its invoice counts them (the
        Parties number when set, else the attorneys ticked: merge.refresh_copies), unless the user typed a
        number. Called wherever the attorneys ticked, or the Parties number, change. On a day split under
        Excerpts... the Parties number counts for nothing, as on its invoices: the firms that ordered do."""
        refresh_copies(self.case, s, self.copies_parties())

    def copies_parties(self) -> int:
        """The Parties number as No. of copies counts it: on a day split under Excerpts..., whose invoices leave
        it out, the firms that ordered pages of it (split_orderers; a firm ticked without a run of its own orders
        nothing and gets no forms); else the number set (0: not set, the firms ticked count)."""
        return self.split_orderers() if self.valid_portions() is not None else self.parties

    def split_orderers(self) -> int:
        """How many firms ordered pages of the day (ordered_pages: more than 0), as its agreements are made for
        them (fill.agreement_orderers)."""
        return sum(1 for k, n in self.ordered_pages().items() if k and n > 0)

    def parties_mismatch(self) -> str:
        """A Parties number set by hand that the day's Excerpts... rows disagree with ("" when there is none):
        "you set Parties to 3, but 2 firms ordered pages under Who ordered which pages…". The invoices and No. of
        copies count the firms that ordered; a firm left unticked by mistake is what Generate asks about."""
        if not self.parties or self.valid_portions() is None:
            return ""
        n = self.split_orderers()
        if n == self.parties:
            return ""
        firms = f"{n} firm{'s' if n != 1 else ''}"
        return f"you set Parties to {self.parties}, but {firms} ordered pages under Who ordered which pages…"

    def invoice_opts(self) -> InvoiceOpts:
        """The invoice's pages (of each day), ordering parties (the ticked attorneys unless set), who ordered
        which pages, the attorneys invoiced already by a run that stopped part way, the job's own Peripherals
        and granular detail choices, and the split rule it is priced by (its own, else its trial's; "" = as
        Settings say). my_pages: the user's own pages (day_yours, when the transcripts are billed whole)."""
        yours = self.day_yours()
        return InvoiceOpts(self.invoice_pages(), self.parties or max(1, len(self.ticked_keys())),
                           days=self.invoice_days(), email=self.invoice_email, index=self.invoice_index,
                           show=self.invoice_show, detail=self.invoice_detail, orders=self.invoice_orders(),
                           skip=self.billed_keys(), my_pages=sum(yours) if yours is not None else self.invoice_pages(),
                           total_pages=self.transcript_pages(), reporters=self.reporters_text(),
                           typed=self.pages_typed(), split_rule=self.split_rule or self.trial_rule,
                           billed_whole=yours is not None)

    def settle_split_rule(self, s: Settings) -> None:
        """Its invoices are being made: the split rule they are priced by is the job's from now on (split_rule),
        so made again or opened again later it is billed the same way. One it has already is kept; else its
        trial's (trial_rule: an earlier day's invoice), else Settings'."""
        if not self.split_rule:
            rule = courthouses.split_rule(self.trial_rule or s.invoice_split_rule)
            self.split_rule = rule.key if rule is not None else ""

    def reporter_pages(self, docs: list[Doc] | None = None) -> dict[str, int]:
        """How many pages of the job's transcripts (or of these of them) each reporter wrote, by initials, as the
        user corrected the takes (Doc.owners) ({"pr": 65, "ds": 85}; "" for pages nobody's initials are on). Empty
        when no page has initials."""
        out: dict[str, int] = {}
        for d in self.transcripts() if docs is None else docs:
            owners, found = d.owners(), d.reporters()
            front = found[0] if len(found) == 1 else self.front_owner.get(d.key(), "")
            for o in owners:
                who = o or (front if front != "none" else "")
                out[who] = out.get(who, 0) + 1
        return out

    def reporters_text(self) -> str:
        """'PR 65, DS 85' (see reporter_pages), for the records; "" when no page has initials."""
        return reporters_text(self.reporter_pages())

    def day_reporters(self) -> list[dict[str, int]]:
        """reporter_pages of each day of invoice_days, in the same order (a firm's invoice of some of the days
        names who wrote those days only)."""
        days = self.invoice_days()
        if len(days) < 2:
            return [self.reporter_pages()] if days else []
        by_day: dict[date | None, list[Doc]] = {}
        for d in self.transcripts():
            by_day.setdefault(self._day_of(d), []).append(d)
        return [self.reporter_pages(docs) for _, docs in sorted(by_day.items())]

    def billed_keys(self) -> list[str]:
        """The attorneys not to invoice again for this day: those a stopped run invoiced already. Empty once
        the day is invoiced (Generate, for the job shown, bills it again when asked)."""
        return [] if self.invoiced else list(self.invoiced_keys)

    def unbill(self) -> None:
        """New documents may mean new pages to bill: the day is billable again, for every attorney, and Generate
        all makes it again."""
        self.invoiced, self.invoice_set, self.made = False, 0, False
        self.invoiced_keys = []

    def portions_unavailable(self) -> str:
        """Why the pages of this job can't be split between attorneys (Excerpts...), or "" when they can: it
        needs pages to bill (a job of several days is in the Excerpts window too, ordered whole)."""
        return "" if self.invoice_days() else ("There are no transcript pages to bill yet (without a transcript, "
                                               "type the pages in Est. number of pages).")

    def portions_fit_pages(self) -> bool:
        """Job.portions (when there are any) are rows that end in order, the last on the day's pages (all of
        them, see portion_pages)."""
        rows = self.portions
        try:
            ends = [int(row[0]) for row in rows]
            return bool(ends) and ends[-1] == self.portion_pages() and all(a < b for a, b in zip([0] + ends, ends))
        except (TypeError, ValueError):
            return False

    def portions_problem(self) -> str:
        """Why Job.portions can't bill the day as they are ("" when they can, or there are none): the job no
        longer has one day of pages, the rows don't end on its pages, a row names an attorney not ticked on it
        (unticked or renamed since), or nobody is ticked. The rows are kept for the user to check:
        no invoice is made for the day until they do (see the window's Excerpts...)."""
        if self.portions is None:
            return ""
        if not self.invoice_days() or len(self.invoice_days()) > 1:
            return "it is for one day, and this job no longer is"
        if not self.portions_fit_pages():
            # (the user, 2026-10-30: every count says whose pages)
            whose = "pages typed" if self.pages_typed() else "total pages"
            return f"its rows don't end on this day's {self.portion_pages()} {whose}"
        ticked = set(self.ticked_keys()) | {ORDERED_BY_NOBODY}  # (a run nobody ordered: billed to nobody)
        if any(not keys or any(k not in ticked for k in keys) for _, keys, *_ in self.portions):
            return "it names an attorney no longer ticked"
        if not self.ticked_keys():
            return "nobody is ticked"
        return self._typed_portions_problem()

    def _typed_portions_problem(self) -> str:
        """portions_problem for the other reporters' invoices of a day whose Pages field is typed in ("" when
        there is none): the typed number is the user's own count, so another reporter's invoices split that
        reporter's pages of the whole transcript (billed_by), and rows that end on the pages typed don't fit
        them: "the 6 pages typed are your own count, and DS's invoices split DS's pages of the 10 total pages:
        the rows can't end on both: clear the Pages field, or untick DS under Whose pages…". Without this
        check DS's set was billed whole, split between every firm, with no word said."""
        if not self.pages_typed():  # (billed_by changes nothing else about the rows; no copy is typed in)
            return ""
        for r in self.bill_reporters():
            if r == "me":
                continue
            theirs = self.billed_by(r)
            if theirs.portions_problem():
                who = r.upper()
                return (f"the {self.invoice_pages()} pages typed are your own count, and {who}'s invoices split "
                        f"{who}'s pages of the {theirs.portion_pages()} total pages, so the rows can't end on both: "
                        f"clear the Pages field, or untick {who} under Whose pages…")
        return ""

    def portions_check(self) -> str:
        """The warning for portions_problem ("" when there is none): 'Who ordered which pages… needs checking (…)'."""
        why = self.portions_problem()
        return f"Who ordered which pages… needs checking ({why})" if why else ""

    def valid_portions(self) -> list | None:
        """Job.portions when they bill the day as they are (see portions_problem), else None. Nothing is
        changed: rows that don't fit are kept until the user checks them."""
        return self.portions if self.portions is not None and not self.portions_problem() else None

    def rename_in_portions(self, old: str, new: str) -> None:
        """An attorney's name (or firm) was changed, from Attorney.key() `old` to `new`: the Excerpts... rows
        follow it (a name cleared drops it from them), and so do its speeds (Job.speeds, the runs' own) and the
        attorneys a stopped run invoiced already (invoiced_keys: "key", or "key@ds" for another reporter's
        invoice), or a retry would bill them again. Noted in Job.renamed, for a copy Generate all is working on."""
        if not old or old == new:
            return
        self.renamed = self.renamed + [(old, new)]  # (a list of its own: a copy made by replace() shares it)
        self.invoiced_keys = renamed_keys(self.invoiced_keys, old, new)
        self.speeds = _renamed(self.speeds, old, new)
        if old in self.not_ordered:
            self.not_ordered = (self.not_ordered - {old}) | ({new} if new else set())
        if self.portions is None:
            return
        self.portions = [portion_row(last,
                                     list(dict.fromkeys(new if k == old else k for k in keys if k != old or new)),
                                     _renamed(more[0], old, new) if more else None)
                         for last, keys, *more in self.portions]

    def invoice_orders(self) -> list[DayOrder]:
        """Who ordered the pages of each day billed (see invoice.DayOrder): the job's Excerpts... rows when
        they fit it, else every ticked attorney orders every page, shared by the Parties number when it was
        set. A row counts the billed pages in it (on a transcript of several reporters, see day_mask), and
        carries the speeds set for its firms (portion_speeds). (Rows that need checking must stop the invoice
        before this: see portions_problem.) A day answered to be judged
        on its typed Pages number (index_on_typed) has no total: its index is judged on that number
        (invoice.index_pages)."""
        days, totals, counts = self.invoice_days(), self.day_totals(), self.day_reporters()
        if self.index_on_typed and self.pages_typed():
            totals = []
        yours = self.day_yours()
        yours = yours if yours is not None and len(yours) == len(days) else [None] * len(days)
        rows = self.valid_portions()
        if rows and len(days) == 1:
            out, start = [], 0
            mask, printed = self.day_mask(), self.printed_pages()
            for i, (last, keys, *_) in enumerate(rows):
                out.append(Portion(sum(mask[start:last]) if mask is not None else last - start, list(keys),
                                   span=_run_words(printed, start + 1, last), speeds=self.portion_speeds(keys, i)))
                start = last
            return [DayOrder(days[0][0], days[0][1], out, totals[0] if totals else 0, counts[0] if counts else {},
                             yours[0])]
        keys = self.ticked_keys()
        n = self.parties or len(keys)  # with nobody ticked: every attorney on the invoice (see firm_pages)
        totals += [0] * (len(days) - len(totals))
        counts += [{}] * (len(days) - len(counts))
        return [DayOrder(day, pages, [Portion(pages, keys, n, speeds=self.portion_speeds(keys))], total, who, mine)
                for (day, pages), total, who, mine in zip(days, totals, counts, yours)]

    # ------------------------------------------------------------- the speed each firm ordered

    def speed_of(self, key: str, row: int | None = None) -> str:
        """The speed firm `key` ordered: on run `row` of the Excerpts rows (Job.portions), that run's own when it
        has one, else the day's (Job.speeds); "" when none is set."""
        if row is not None and self.portions and row < len(self.portions):
            more = self.portions[row][2:]
            if more and isinstance(more[0], dict) and more[0].get(key):
                return more[0][key]
        return self.speeds.get(key, "")

    def ordered_speeds(self) -> dict[str, list[tuple[str, str]]]:
        """The speeds each firm ordered this day's pages at, where they are set, for its minute agreement
        (fill.agreement_case) and the MOFR: by Attorney.key(), [(speed, where)], where being the day ("6/3/2026"),
        or the pages of it at that speed when the firm ordered two ("6/3/2026 pp. 101–160, 221–280": _runs_words). A
        firm without a speed isn't in it (its forms name the case's)."""
        days = self.invoice_days()
        if not days:
            return {}
        day = (days[0][0] if len(days) == 1 else self.case.get("dates")) or ""
        rows = self.valid_portions()
        if not rows or len(days) != 1:
            return {k: [(self.speeds[k], day)] for k in self.ticked_keys() if self.speeds.get(k)}
        per: dict[str, dict[str, list[tuple[int, int]]]] = {}
        start, printed = 0, self.printed_pages()
        for i, (last, keys, *_) in enumerate(rows):
            for k in dict.fromkeys(keys):
                if k != ORDERED_BY_NOBODY and self.speed_of(k, i):
                    per.setdefault(k, {}).setdefault(self.speed_of(k, i), []).append((start + 1, last))
            start = last
        return {k: [(next(iter(by)), day)] if len(by) == 1 else
                [(sp, f"{day} {_runs_words(printed, _join(s))}") for sp, s in by.items()] for k, by in per.items()}

    def portion_speeds(self, keys, row: int | None = None) -> tuple[tuple[str, str], ...]:
        """((key, speed), ...) of the firms among `keys` whose speed is set (speed_of), for invoice.Portion."""
        return tuple((k, self.speed_of(k, row)) for k in dict.fromkeys(keys)
                     if k != ORDERED_BY_NOBODY and self.speed_of(k, row))

    def runs_ordered(self) -> list[tuple[str, list[str], list[str]]]:
        """Who ordered each run of the day, for the speed checks: (where, the firms, their speeds as set, ""
        where none is) per run of the Excerpts rows that bill it (valid_portions), else one for the whole day and
        the firms ticked ("6/3/2026 pp. 1–60", ["k1", "k2"], ["Daily", ""]). [] without pages to bill or while
        the Excerpts... rows need checking (portions_problem; not invoice_hold, which asks speed_problems, which
        asks this)."""
        days = self.invoice_days()
        if not days or self.portions_problem():
            return []
        day = days[0][0] if len(days) == 1 else self.case.get("dates")
        rows = self.valid_portions()
        if not rows or len(days) != 1:
            keys = self.ticked_keys()
            return [(day or "", keys, [self.speed_of(k) for k in keys])]
        out, start, printed = [], 0, self.printed_pages()
        for i, (last, keys, *_) in enumerate(rows):
            ks = [k for k in dict.fromkeys(keys) if k != ORDERED_BY_NOBODY]
            if ks:
                out.append((f"{day} {_run_words(printed, start + 1, last)}", ks, [self.speed_of(k, i) for k in ks]))
            start = last
        return out

    def split_keys(self) -> list[str]:
        """The firms of a split order on this day: those that ordered a run together with another ticked firm
        (a Parties number alone is billing one side: its other parties aren't in the table)."""
        return list(dict.fromkeys(k for _, ks, _ in self.runs_ordered() if len(ks) > 1 for k in ks))

    def speed_problems(self, s: Settings | None = None) -> list[str]:
        """What stops this day's speeds from being billed (none when nothing does): more different speeds on the
        same pages than the courthouse allows (speeds_together: Job.invoice_hold holds the invoice for these),
        and, with the settings `s`, a speed their rate sheet doesn't have (the Excerpts window warns of it). A
        firm's speed not set yet is no problem: Generate asks (speeds_needed)."""
        out = []
        cap = courthouses.speeds_together()
        sheet = s.sheet() if s is not None else None
        names = {a.key(): a.label() for a in self.case.attorneys}
        for where, keys, speeds in self.runs_ordered():
            if sheet is not None:
                for k, sp in zip(keys, speeds):
                    if sp and sheet.find(sp) is None:
                        out.append(f"{names.get(k, k)}'s speed, {sp}, isn't on the rate sheet {sheet.name}")
            kinds = list(dict.fromkeys(sp for sp in speeds if sp))
            kinds = [sp for i, sp in enumerate(kinds) if speed_key(sp) not in map(speed_key, kinds[:i])]
            if len(kinds) > cap:
                # (a temporary, arbitrary cap of the courthouse's until the practice is settled: see
                # courthouses.speeds_together)
                out.append(f"{where}: {len(kinds)} different speeds ({', '.join(kinds)}); for now at most {cap} "
                           "may share pages")
        return list(dict.fromkeys(out))

    def speeds_needed(self, s: Settings) -> list[str]:
        """The firms whose speed Generate must ask for on this day (courthouses.speed_upfront): those of a split
        order (split_keys) with no speed on some run of theirs (shared or not), and a firm with a speed on some
        of its runs but not others (an invoice can't be partly "choose one"). By Attorney.key(), each once."""
        if not courthouses.speed_upfront():
            return []
        split = set(self.split_keys())
        out = []
        for _, keys, speeds in self.runs_ordered():
            for k, sp in zip(keys, speeds):
                if not sp and (k in split or self.has_speed(k)):
                    out.append(k)
        return list(dict.fromkeys(out))

    def has_speed(self, key: str) -> bool:
        """Firm `key` has a speed set on this day, for all its pages or for a run of them."""
        return bool(self.speeds.get(key)) or any(
            isinstance(r[2], dict) and r[2].get(key) for r in self.portions or [] if len(r) > 2)

    def set_speed(self, key: str, speed: str, row: int | None = None) -> None:
        """Sets the speed firm `key` ordered: for all its pages of the day (clearing its runs' own speeds), or
        for run `row` of the Excerpts rows alone (none kept when it is the day's). "" clears it."""
        if row is None:
            if speed:
                self.speeds[key] = speed
            else:
                self.speeds.pop(key, None)
            if self.portions:
                self.portions = [portion_row(r[0], r[1], {k: v for k, v in r[2].items() if k != key}
                                             if len(r) > 2 and isinstance(r[2], dict) else None)
                                 for r in self.portions]
            return
        if not self.portions or row >= len(self.portions):
            return
        r = self.portions[row]
        own = dict(r[2]) if len(r) > 2 and isinstance(r[2], dict) else {}
        if speed and speed != self.speeds.get(key, ""):
            own[key] = speed
        else:
            own.pop(key, None)
        self.portions[row] = portion_row(r[0], r[1], own)

    def order_lines(self, attorneys: list[Attorney] | None = None) -> list[OrderLine]:
        """Who orders what, spelled out (for batch.order_of, the window's Who ordered card): a line per day and attorney,
        with the stretches of pages it ordered (whole day or an excerpt), who shares each of them, and how many
        billed pages that is (see day_mask). attorneys: also give a line ("orders nothing") to these when they
        are not ticked on the day (the other days' attorneys of a joint invoice). While the invoice is held
        (invoice_hold) each line is a note saying why. [] without pages to bill."""
        days = self.invoice_days()
        if not days and not self.ownership_problem():
            return []
        held = self.invoice_hold()  # (the wording the Invoice card and Generate all use)
        ticked = [a for a in self.case.invoice_orderers() if a is not None]
        keys = [a.key() for a in ticked]
        names = {a.key(): a.label() for a in ticked}
        others = [a for a in attorneys or [] if a.key() not in names]

        def nothing(day: str) -> list[OrderLine]:
            """The lines of the attorneys of the other days who aren't ticked on this one."""
            return [OrderLine(day, a.key(), a.label(), note="not ticked on this day: orders nothing")
                    for a in others]

        out: list[OrderLine] = []
        if held or not days:
            day = days[0][0] if len(days) == 1 else self.case.get("dates")
            return [OrderLine(day, k, names[k], note="⚠ " + held) for k in keys] + nothing(day)
        if len(days) > 1:  # a job of several days (Settings: all days on one form): every day is whole
            for (day, billed), whole in zip(days, self.day_totals()):
                for k in keys:
                    line = OrderLine(day, k, names[k], [(1, whole)], True, {o: [(1, whole)] for o in keys
                                                                            if o != k}, billed, whole)
                    line.parties = self.parties  # invoice_orders shares each day that many ways when typed
                    out.append(line)
                out += nothing(day)
            return out
        day = days[0][0]
        pages = self.portion_pages()
        rows = self.valid_portions() or [(pages, keys)]
        mask, printed = self.day_mask(), self.printed_pages()
        stretches, start = [], 0  # (first, last, keys), 1-based
        for last, ks, *_ in rows:
            stretches.append((start + 1, last, [k for k in ks if k in names]))
            start = last

        def billed(first: int, last: int) -> int:
            """The pages billed among first..last (see day_mask: some only, when several reporters wrote the day)."""
            return sum(mask[first - 1:last]) if mask is not None else last - first + 1

        for k in keys:
            mine = [(a, b) for a, b, ks in stretches if k in ks]
            spans = _join(mine)
            shared: dict[str, list[tuple[int, int]]] = {}
            for a, b, ks in stretches:
                if k in ks:
                    for o in ks:
                        if o != k:
                            shared.setdefault(o, []).append((a, b))
            line = OrderLine(day, k, names[k], spans, spans == [(1, pages)],
                             {o: _join(s) for o, s in shared.items()}, sum(billed(a, b) for a, b in spans), pages)
            line.printed = [_printed_span(printed, a, b) for a, b in spans]
            line.parties = self.parties if self.valid_portions() is None else 0
            line.typed = self.pages_typed()
            out.append(line)
        return out + nothing(day)

    def output_problems(self, outputs) -> list[str]:
        """What stops the chosen outputs, each output's own (its policy, see output_policy), each problem once and
        in the order the courthouse lists the outputs: missing fields for the agreement or MOFR, or a speed to
        choose for them (speed_question), no pages to bill for an invoice (no transcript and no pages typed) or
        why it is held (invoice_hold: Excerpts... rows to check, Whose pages... to choose, too many speeds on the
        same pages), no transcript for a run sheet."""
        chosen = set(outputs)
        return list(dict.fromkeys(p for o in courthouses.keys() if o in chosen
                                  for p in output_policy(o).problems(self)))

    def issues(self, outputs) -> list[str]:
        """Everything to check about the job, each once: why Generate failed last time, documents whose index
        numbers don't match (index_number_asks), fields missing or no attorney ticked (problems), and what stops
        the outputs ticked (output_problems). The job list marks a job ⚠ when there is any (and it isn't saved),
        and its tooltip lists them."""
        out = [f"Not saved: {self.error}"] if self.error else []
        if self.index_number_asks():  # (the documents may be about different cases)
            out.append(index_number_text(self.index_number_mismatch(), "the documents' index numbers don't match: "))
        return list(dict.fromkeys(out + self.problems() + self.output_problems(outputs)))

    def to_check(self, outputs) -> bool:
        """The job list's ⚠: something to check (issues) on a job not saved yet (a failed Generate counts)."""
        return bool((self.error or not (self.saved or self.invoiced)) and self.issues(outputs))

    def makeable(self, outputs) -> list[str]:
        """The outputs this job can have: those whose policy finds nothing missing (output_policy: left_out).
        The run sheet needs a transcript, and the invoice pages to bill (no transcript and no pages typed, or the
        Pages field says 0). An invoice held until Whose pages... says whose pages to bill is kept: it is held,
        with the reason (see invoice_hold). No run sheet either for a case one reporter wrote, when the window
        ticked the box for others (runsheet_unneeded)."""
        return [o for o in outputs if not output_policy(o).left_out(self)]

    def unneeded(self, output: str) -> bool:
        """makeable() leaves this output out by choice, not for want of anything (its policy's unneeded): the
        run sheet of a case one reporter wrote (runsheet_unneeded). Nothing to tell the user about."""
        return output_policy(output).unneeded(self)

    def left_out_reason(self, output: str = "invoice") -> str:
        """Why makeable() left an output out (its policy's left_out): the run sheet, no transcript; the invoice,
        no pages to bill (the Pages field says 0, or there is no transcript and no pages were typed). "" when it
        isn't left out."""
        return output_policy(output).left_out(self)

    def file_count(self, outputs) -> int:
        """How many files generate() makes for this job of the outputs each day has its own of (group "form" or
        "doc": the agreements, one per attorney that ordered pages, form_count, and the MOFR, one, as
        OutputSpec.per says). output_counts counts the invoices and run sheets, which the days of a case share,
        and the forms made once for several days (case_forms)."""
        n = 0
        for o in outputs:
            spec = courthouses.output(o)
            if spec is not None and spec.group in ("form", "doc"):
                n += self.form_count() if spec.per == "attorney" else 1
        return n


class OutputPolicy:
    """What an output asks of a job before Generate makes it (courthouses.OutputSpec.policy), for the batch and
    the window: Job.makeable, unneeded, left_out_reason and output_problems ask it. These defaults suit an output
    every job can have: nothing missing, nothing to check. (Those methods once asked `"invoice" in outputs` for
    each rule; each output's rules now sit with it, so the batch handles an output it has never heard of.)"""

    @staticmethod
    def left_out(job: Job) -> str:
        """Why the job can't have this output, in words for the batch's summary ("no transcript (PDF or .txt) among the
        inputs"); "" when it can."""
        return ""

    @staticmethod
    def unneeded(job: Job) -> bool:
        """True when left_out is a choice, not a want of anything: nothing to tell the user about."""
        return False

    @staticmethod
    def problems(job: Job) -> list[str]:
        """What stops it, for the job list's ⚠ and the questions before Generate."""
        return []


class FormPolicy(OutputPolicy):
    """The minute agreement and the MOFR: every job can have them, once the fields they need are filled in
    (Job.problems) and the speed is chosen when a document names another (Job.speed_question)."""

    @staticmethod
    def problems(job: Job) -> list[str]:
        out = list(job.problems())
        if job.speed_question():  # (the speed they name)
            out.append(f"{job.speed_question()}: choose the speed (Who ordered → Speed)")
        return out


class InvoicePolicy(OutputPolicy):
    """The invoice needs pages to bill (Job.invoice_pages: a transcript, or the pages typed in); one held until
    Whose pages... says whose pages to bill is kept, with the reason (Job.invoice_hold), and so is one with
    Excerpts... rows or speeds to check."""

    @staticmethod
    def left_out(job: Job) -> str:
        if job.invoice_pages() or job.ownership_problem():
            return ""
        if job.transcript_pages() or job.pages_typed():
            return "the Pages field says 0"
        return "no transcript (PDF or .txt), and no pages typed in Est. number of pages"

    @staticmethod
    def problems(job: Job) -> list[str]:
        if job.invoice_hold():
            return [job.invoice_hold()]
        return [] if job.invoice_pages() else [NO_INVOICE]


class RunSheetPolicy(OutputPolicy):
    """The run sheet needs a transcript (its pages and the reporters' initials); a case one reporter wrote gets
    none when the window ticked the box for the others (Job.runsheet_unneeded): left out by choice."""

    @staticmethod
    def left_out(job: Job) -> str:
        if not job.transcript_pages():
            return "no transcript (PDF or .txt) among the inputs"
        return "a case one reporter wrote" if job.runsheet_unneeded else ""

    @staticmethod
    def unneeded(job: Job) -> bool:
        return job.runsheet_unneeded and bool(job.transcript_pages())

    @staticmethod
    def problems(job: Job) -> list[str]:
        return [] if job.transcript_pages() else [NO_RUNSHEET]


def output_policy(key: str) -> type[OutputPolicy]:
    """What the output `key` asks of a job (its OutputSpec.policy); OutputPolicy's defaults for one without a
    policy, or not the courthouse's."""
    spec = courthouses.output(key)
    return (spec.policy_impl() if spec is not None else None) or OutputPolicy


@dataclass
class OrderLine:
    """One attorney's order of one day, as Who ordered counts it (see Job.order_lines, order_of). spans:
    the stretches of the day's pages it ordered, counted from 1 over every page of the day's transcripts
    ([(20, 40)]); whole: every page of the day; shared: the other attorneys who ordered some of the same
    pages, and which; billed: the billed pages among them (what its invoice counts); pages: the day's pages;
    printed: the printed page numbers of each span ("pp. 120-140", "" when not known); note: instead of spans,
    why there is nothing to show ("not ticked on this day", a choice still to make)."""
    day: str
    key: str
    name: str
    spans: list = field(default_factory=list)
    whole: bool = False
    shared: dict = field(default_factory=dict)
    billed: int = 0
    pages: int = 0
    printed: list = field(default_factory=list)
    note: str = ""
    parties: int = 0  # the Parties number typed for the day (its price is shared that many ways); 0 = not typed
    typed: bool = False  # the pages are the Pages field's number, typed in, not the transcript's pages


def _join(spans: list[tuple[int, int]]) -> list[tuple[int, int]]:
    """Stretches of pages that touch made one: [(1, 19), (20, 40)] -> [(1, 40)]."""
    out: list[tuple[int, int]] = []
    for a, b in sorted(spans):
        if out and a <= out[-1][1] + 1:
            out[-1] = (out[-1][0], max(out[-1][1], b))
        else:
            out.append((a, b))
    return out


def _printed_span(printed: list, first: int, last: int) -> str:
    """'pp. 120–140': the numbers read on pages first to last of the day (places, from 1; 'pp. 106–107, 1–3' where
    they start again), when they can stand for the day (takes.numbers_known) and for these pages
    (takes.run_numbers_known); "" when they can't."""
    nums = printed[first - 1:last] if printed else []
    return run_numbers(nums).pp() if numbers_known(printed) and run_numbers_known(nums) else ""


def _run_words(printed: list, first: int, last: int) -> str:
    """Pages first to last of the day as an invoice, a form or Generate's questions name them: by the numbers read,
    'pp. 120–140' (_printed_span), else by their place, 'counted pages 1–20' (a bare 'pages 1–20' read as page
    numbers)."""
    return _printed_span(printed, first, last) or counted_words(first, last)


def _runs_words(printed: list, runs: list[tuple[int, int]]) -> str:
    """Several runs of the day as _run_words names them, the words said once for each kind of run in a row: 'pp.
    101–160, 221–280', 'counted pages 1–60, 121–180', 'counted pages 61–120, pp. 281–340'. For the agreement form's
    note, which has little room: 'counted pages' on each of four runs was cut off."""
    parts: list[tuple[bool, list[str]]] = []  # (by the numbers read, else by place; what each run says after the words)
    for a, b in runs:
        said = _printed_span(printed, a, b)
        by_number = bool(said)
        text = said.split(" ", 1)[1] if said else f"{a}–{b}" if a != b else str(a)
        if parts and parts[-1][0] == by_number:
            parts[-1][1].append(text)
        else:
            parts.append((by_number, [text]))

    def words(by_number: bool, texts: list[str]) -> str:
        """The words for these, one or several pages."""
        many = len(texts) > 1 or "–" in texts[0] or "," in texts[0]
        name = ("pp." if many else "p.") if by_number else ("counted pages" if many else "counted page")
        return f"{name} {', '.join(texts)}"
    return ", ".join(words(*part) for part in parts)


def portion_row(last, keys: list, speeds: dict | None = None) -> tuple:
    """A Job.portions row: (last page, firms), with the run's own speeds third only when there are any."""
    return (last, keys, dict(speeds)) if speeds else (last, keys)


def renamed_keys(keys: list[str], old: str, new: str) -> list[str]:
    """Attorneys invoiced, as InvoiceOpts.skip_key names them ("key", or "key@ds" for another reporter's
    invoice), with attorney `old` now `new` (Job.rename_in_portions), each once. A name cleared (new "") leaves
    them as they are: nobody is under "" to be billed again."""
    if not keys or not new or not old:
        return list(keys)
    return list(dict.fromkeys(new + k[len(old):] if k == old or k.startswith(old + "@") else k for k in keys))


def _renamed(speeds: dict, old: str, new: str) -> dict:
    """Speeds by firm key, with firm `old` now `new` (a firm already under `new` keeps its own; new "" drops it)."""
    if old not in speeds:
        return speeds
    out = {k: v for k, v in speeds.items() if k != old}
    if new and new not in out:
        out[new] = speeds[old]
    return out


# The choices of a job's invoice that are kept with its records (job_origin) and put back (job_from_origin)
_ORIGIN_CHOICES = ("parties", "invoice_email", "invoice_index", "index_on_typed", "invoice_show", "invoice_detail",
                   "portions", "speeds", "page_basis", "front_owner", "split_rule")
# Not put back when a job is opened again: they are worked out afresh (today's date, the delivery date from it)
_ORIGIN_SKIP = ("agreement_date", "delivery_date")
# Those each day of a trial keeps in the record of a file made for several days (trial_orders): its rows and speeds
# have keys of their own there, and the split rule is the record's
_DAY_CHOICES = tuple(k for k in _ORIGIN_CHOICES if k not in ("portions", "speeds", "split_rule"))


def _put_back_choices(job: Job, choices: dict) -> None:
    """The invoice's own choices a record kept for a job (job_origin's, or a trial's day's: trial_orders), put back
    on it: Parties, the Peripherals, the granular detail and Whose pages... Anything not as expected is left as the
    job has it, but the granular detail, which is on only where the record says so."""
    if isinstance(choices.get("parties"), int) and not isinstance(choices.get("parties"), bool):
        job.parties = max(0, choices["parties"])
    if isinstance(choices.get("invoice_email"), bool):
        job.invoice_email = choices["invoice_email"]
    if choices.get("invoice_index") in ("auto", "on", "off"):
        job.invoice_index = choices["invoice_index"]
    if isinstance(choices.get("index_on_typed"), bool):
        job.index_on_typed = choices["index_on_typed"]
    if isinstance(choices.get("invoice_show"), list):
        job.invoice_show = [k for k in choices["invoice_show"] if isinstance(k, str)]
    job.invoice_detail = choices.get("invoice_detail") is True
    for name in ("page_basis", "front_owner"):
        value = choices.get(name)
        if isinstance(value, dict):  # (page_basis: a list of reporters too, see Job.basis_of)
            setattr(job, name, {k: v for k, v in value.items() if isinstance(k, str) and (
                isinstance(v, str) or name == "page_basis" and isinstance(v, list)
                and all(isinstance(x, str) for x in v))})


def _typed_of(job: Job) -> dict[str, str]:
    """The fields typed in on a day (an emptied one too: it must not come back from the documents), as a trial's record
    keeps them for it (trial_orders): without them, a day read again from its documents has only what those say."""
    return {k: f.value for k, f in job.case.fields.items() if f.source == SRC_USER and k not in _ORIGIN_SKIP}


def job_origin(job: Job) -> dict:
    """Where a job came from, kept with the record of each file made from it (deliver.generate adds the case):
    the documents read (their paths; pasted text has none) and the invoice's own choices (Peripherals, Excerpts...,
    the speed each firm ordered, Whose pages..., the takes corrected: page_fixes), whether its places are counted
    without a Min-U-Script cover ("cover_out": see counts_covers; a job still waiting for its transcripts,
    Job.old_places, counts the covers, in its corrected takes too), and what a job opened again still keeps from its
    record: its list of documents (_kept_from_record), the takes corrected in those still away (_away_takes, those
    counted as it counts its places: _kept_alike) and the count it still holds (Job.old_count). It is all one way of
    counting: while the job waits for its transcripts, or the documents still away all have their takes kept with
    the covers among the places (a trial's record without "cover_out"), it counts the covers everywhere, its rows
    given theirs back; else those takes were left out, and the documents came back uncorrected. (Kept both ways,
    those kept without the covers win, as before: either way the others would need a cover not here.) A day of a trial
    opened again with a document away says so ("trial_day": Job.old_fixes_exact): its list names the other days'
    documents too, and nothing says which are its own, so opened again that record takes one of those only when it is
    of this day (MainWindow.open_past_job) and gives such a document a corrected take at its path only. Read in,
    another day's transcript was billed on this day with no word, or a volume of this day of the same name took
    another day's corrected take."""
    away = _away_takes([job])
    waiting = job.old_places or (bool(away) and all(covers for _, covers in away.values()))
    fixes = {**page_fixes(job.docs, waiting), **_kept_alike(away, waiting)}
    choices = {k: getattr(job, k) for k in _ORIGIN_CHOICES}
    if waiting and not job.old_places and job.portions is not None:
        choices["portions"] = _rows_with_covers(job)
    kept = _kept_from_record(job)
    texts = _texts_of(job)
    return {"sources": [d.path for d in job.docs if d.path],
            **({"texts": texts} if texts else {}),
            "job": {**choices,
                    "proc_touched": job.proc_touched, "att_touched": job.att_touched,
                    **({"not_ordered": sorted(job.not_ordered)} if job.not_ordered else {}),
                    **({"page_fixes": fixes} if fixes else {}),
                    **({"cover_out": True} if not waiting and _places_without_cover([job]) else {}),
                    **kept,
                    **({"trial_day": True} if kept and job.old_fixes_exact else {}),
                    **({"old_count": job.old_count} if job.old_count else {})}}


def _kept_from_record(job: Job) -> dict:
    """A job opened again with a document of its record still away keeps the record's list in a record made now
    ("old_sources", beside "sources", which names what was read: a trial day's list names other days' documents, and
    those read in would be taken for this job's). Opened again, that record still waits for the document, which still
    goes where it was in the record's order (in_record_order). Nothing is added once they are all here (earlier
    records are compared by their text, see billed_split_rule)."""
    away = documents_not_here(job.old_sources, [d.key() for d in job.docs])
    return {"old_sources": list(job.old_sources)} if away else {}


def _away_takes(days: list[Job]) -> dict:
    """The takes the user corrected in the documents of a record that are still away (Job.old_fixes, of those its list
    names: _kept_from_record), for a record made now to keep beside those read (page_fixes): left out, they were lost to
    a record of that record, and the document came back with its takes uncorrected, the bill changed with no word. By
    the record's path, as Job.old_fixes has them; {} once they are all here (earlier records are compared by their
    text)."""
    here = [d.key() for j in days for d in j.docs]
    away = {p.lower() for j in days for p in documents_not_here(j.old_sources, here)}
    out: dict = {}
    for j in days:  # (a trial's days each keep the takes of every document still away)
        for path, (kept, covers) in j.old_fixes.items():
            if path.lower() in away and kept:
                out.setdefault(path, (kept, covers))
    return out


def _kept_alike(takes: dict, with_covers: bool) -> dict:
    """Those of _away_takes whose places are counted as the record made now counts them (with_covers: no "cover_out"),
    as page_fixes keeps them. The others would need the cover of a document not here to be put right: left out, never
    kept at the wrong place."""
    return {path: {str(i): v for i, v in sorted(kept.items())} for path, (kept, covers) in takes.items()
            if covers == with_covers}


def page_fixes(docs: list[Doc], with_covers: bool = False) -> dict:
    """The takes the user corrected in these documents (Doc.fixes), as a record keeps them: by Doc.key(), the
    pages' places as text ({"...\\Roe 6-3.pdf": {"5": "ds"}}); {} when none was (and the record is then as it
    always was: earlier records are compared by their text, see billed_split_rule). with_covers: in a record that
    counts Min-U-Script covers among the pages (no "cover_out"; fixes_without_cover undoes it)."""
    return {d.key(): {str(i + (cover_pages(d.ing) if with_covers else 0)): v for i, v in sorted(d.fixes.items())}
            for d in docs if d.fixes}


def joint_origin(days: list[Job], **more) -> dict:
    """The record of a file made for several days at once (their run sheet, the trial's forms, a joint invoice):
    their documents (opened again, they are read a job per day: MainWindow.open_past_job), `more`, the takes
    corrected in them and in those still away (page_fixes, _away_takes; left out when none was), whether its places
    are counted without a Min-U-Script cover (see counts_covers) and who ordered each day (trial_orders: opened again,
    the days come back with it, put_back_orders). One mark says it for the whole record, so a record is all one way of
    counting: while a day still waits for its transcripts (Job.old_places), or a document still away has its takes
    kept with the covers among the places (a day without Excerpts... rows never waits), it counts the covers
    everywhere, the days moved over given theirs back, or those days would be moved a second time when it is opened
    again."""
    away = _away_takes(days)
    waiting = any(j.old_places for j in days) or any(covers for _, covers in away.values())
    fixes = {**page_fixes([d for j in days for d in j.docs], waiting), **_kept_alike(away, waiting)}
    return {"sources": [d.path for j in days for d in j.docs if d.path], "joint": True, **more,
            **({"page_fixes": fixes} if fixes else {}),
            **({"cover_out": True} if not waiting and _places_without_cover(days) else {}),
            "orders": trial_orders(days, waiting)}


def _places_without_cover(days: list[Job]) -> bool:
    """A record of these days says "cover_out": a document has a Min-U-Script cover and the rows and corrections kept
    are counted without it. Only when there is a cover, as with page_fixes: every other record stays as it always was
    (earlier records are compared by their text, see billed_split_rule); a document still away may be the one that has
    it. A job still in old places (Job.old_places: not all its record's transcripts are back) writes none: its rows are
    still counted with the cover."""
    return all(not j.old_places for j in days) and any(
        any(cover_pages(d.ing) for d in j.docs) or _kept_from_record(j) for j in days)


def counts_covers(origin: dict) -> bool:
    """A record's places (its Excerpts... rows and its corrected takes) count a Min-U-Script cover among a document's
    pages: it has no "cover_out" (job_origin, joint_origin). True also of a record of documents without a cover,
    where it changes nothing."""
    choices = origin.get("job") if isinstance(origin.get("job"), dict) else {}
    return choices.get("cover_out", origin.get("cover_out")) is not True


def cover_note(docs: list[Doc]) -> str:
    """What a job opened again from a record that counted Min-U-Script covers says, when these documents have one; ""
    when they don't. Its past invoices and records keep what they say."""
    transcripts = [d for d in docs if d.is_transcript()]
    covers = sum(cover_pages(d.ing) for d in transcripts)
    if not covers:
        return ""
    now = sum(transcript_pages(d.ing) for d in transcripts)
    return (f"A Min-U-Script cover no longer counts as a page: {now} total pages now, {now + covers} when this job was "
            "made. What was made then keeps what it says.")


def fixes_without_cover(fixes: dict[int, str], covers: int) -> dict[int, str]:
    """The takes corrected in a document (Doc.fixes), kept by a record that counted its cover among its pages, as
    places without it: {5: "ds"} -> {4: "ds"}. A correction of the cover itself goes with it. Not done, the wrong page
    would change reporter, and the wrong pages be billed without a word."""
    return {i - covers: v for i, v in fixes.items() if i >= covers}


def _cover_places(job: Job) -> list[int]:
    """Where each transcript's Min-U-Script cover was among the day's pages (places, from 1), counted as a record that
    counted the covers counts them."""
    covers, place = [], 1
    for d in job.transcripts():
        if cover_pages(d.ing):
            covers.append(place)
        place += transcript_pages(d.ing) + cover_pages(d.ing)
    return covers


def _rows_with_covers(job: Job) -> list:
    """Job.portions as a record that counts the covers keeps them: what settle_old_places moves back to these rows.
    Rows counted in a number typed were never moved."""
    if job.pages_typed():
        return job.portions

    def old_place(n: int) -> int:
        """Where the page in place n was, with the covers among the pages."""
        for at in _cover_places(job):
            if at <= n:
                n += 1
        return n
    return [(old_place(int(last)), keys, *more) for last, keys, *more in job.portions]


SAME_WORDS = 0.6  # two pages are one when this share of their words is the same (real copies: 0.97 and up)
SAME_SAMPLE = 5   # pages compared, spread over the run


def _same_words(a, b) -> float:
    """How alike two pages' words are (PageMark.words): the share of all their words they have both, 0 to 1."""
    return len(a & b) / len(a | b) if a and b else 0.0


def _same_run(doc: Doc, other: Doc, at: int) -> bool:
    """doc's pages are other's from page `at` on: their words, on up to SAME_SAMPLE pages spread over the run, are
    alike (the middle of their likenesses at least SAME_WORDS)."""
    n = len(doc.ing.marks)
    picks = sorted({round(k * (n - 1) / max(1, SAME_SAMPLE - 1)) for k in range(SAME_SAMPLE)})
    alike = sorted(_same_words(doc.ing.marks[i].words, other.ing.marks[at + i].words) for i in picks)
    return alike[len(alike) // 2] >= SAME_WORDS


def same_pages_as(doc: Doc, docs: list[Doc]) -> Doc | None:
    """The transcript among docs (those of a job whose pages are counted) that already has every page of doc, when one
    of the two is an ASCII; None when none has. Its pages are doc's when, in a run of its pages, each says the same
    words as doc's page at its place (_same_run, found from doc's wordiest page: anchor): whatever their printed
    numbers, as the CAT software numbers each take from 1 and the day's draft renumbers them on, and two takes of one
    reporter print the same numbers and initials on different pages. A longer one has a shorter one's pages (a day's
    ASCII made from take files, or a take's PDF inside a day's ASCII); of two with the same pages the PDF has them, else
    the one listed first. Two PDFs are counted as before, each, and so is a transcript with no words read."""
    marks = doc.ing.marks
    if not any(m.words for m in marks):
        return None
    pdf, n = doc.ing.kind == "pdf", len(marks)
    anchor = max(range(n), key=lambda i: len(marks[i].words))
    mine = list(enumerate(docs))
    me = next(k for k, d in mine if d is doc)
    for k, other in mine:
        theirs, other_pdf = other.ing.marks, other.ing.kind == "pdf"
        if other is doc or (pdf and other_pdf) or len(theirs) < n:
            continue
        if not any(_same_words(marks[anchor].words, theirs[at + anchor].words) >= SAME_WORDS
                   and _same_run(doc, other, at) for at in range(len(theirs) - n + 1)):
            continue
        if len(theirs) > n or (other_pdf and not pdf) or (other_pdf == pdf and k < me):
            return other
    return None


def transcript_files(paths: list[str], texts=()) -> list[str]:
    """Those of a record's documents (their paths) that may be its transcripts: a PDF, and a text file the record names
    among its ASCII transcripts (texts: Job.old_texts, file names; a record made before 2.19 names none). A record says
    no more of a document away: an order letter saved as a PDF is taken for one too, and its count is kept until it is
    back (MainWindow.open_past_job, Job.record_count_held, _all_back)."""
    names = {t.lower() for t in texts}
    return [p for p in paths if p.lower().endswith(".pdf") or Path(p).name.lower() in names]


def _texts_of(job: Job) -> list[str]:
    """The file names of a job's ASCII transcripts, for its record (job_origin's "texts"): those counted (not one
    whose PDF has its pages: Job.transcripts), and those its record named (still away, or gone for good: a name is all
    it is). A file read now answers for itself: one an older record named that isn't counted now (an ASCII
    dropped with its own PDF, named by 2.19) is named no more."""
    read = {Path(d.path).name for d in job.transcripts() if d.path and d.ing.kind != "pdf"}
    here = {Path(d.path).name.lower() for d in job.docs if d.path}
    return sorted(read | {t for t in job.old_texts if isinstance(t, str) and t.lower() not in here})


def documents_not_here(named: list[str], here: list[str]) -> list[str]:
    """Those of a record's documents (named: their paths) that none of `here` (Doc.key()s) is: the same path, else the
    same file name, as one may be dropped back from another folder. Each of `here` answers for one of them: two
    documents of a day can share a name ("AM\\Transcript.pdf", "PM\\Transcript.pdf"), and the first back isn't both."""
    paths = [p.lower() for p in here]
    rest = []
    for p in named:
        if p.lower() in paths:
            paths.remove(p.lower())
        else:
            rest.append(p)
    names = [Path(p).name for p in paths]
    out = []
    for p in rest:
        if Path(p).name.lower() in names:
            names.remove(Path(p).name.lower())
        else:
            out.append(p)
    return out


def trial_day_only(job: Job, docs: list[Doc]) -> tuple[list[Doc], list[Doc]]:
    """Of the documents read again for a trial's day's own record opened again ("trial_day": job_origin; Job.old_read),
    (those it takes, those it leaves out): the ones it read, and of the trial's others its list names, those dated this
    day (the dates read from them, Doc.ident, all among the job's). Nothing says which day's those are: one of another
    day was billed on this day with no word, and one with no date read can't be told. Any other job takes them all."""
    if not (job.old_fixes_exact and job.old_read):
        return docs, []
    own = {p.lower() for p in job.old_read}
    days = ident(job.case).dates
    taken: list[Doc] = []
    out: list[Doc] = []
    for d in docs:
        (taken if d.key().lower() in own or (d.ident.dates and d.ident.dates <= days) else out).append(d)
    return taken, out


def _all_back(job: Job) -> bool:
    """Every transcript the record of a job opened again counted is read: every PDF or .txt it was made from is here
    (transcript_files, documents_not_here), or the pages here, with the covers it counted, come to the day's pages as it counted them
    (Job.old_total). A letter saved as a PDF may be away for good: the pages adding up say nothing is missing, and on a
    record that read its count (Job.old_count), more pages than it counted say a transcript got longer. A number
    typed says less of the pages read, so only pages coming to exactly that number count (14 typed says nothing of a
    first document of 21). A transcript that got shorter never adds up: its documents all here say nothing more will
    come. A trial's day may have other days' documents among those it waits for, so it can go by its own pages. A
    record saying neither has nothing to wait for."""
    counted = job.transcript_pages() + (sum(cover_pages(d.ing) for d in job.transcripts()) if job.old_places else 0)
    if job.old_total and (counted == job.old_total or (job.old_count and counted > job.old_total)):
        return True
    files = transcript_files(job.old_sources, job.old_texts)
    if not files:
        return not job.old_total
    return not documents_not_here(files, [d.key() for d in job.docs])


def in_record_order(job: Job) -> bool:
    """Puts a job opened again in the order its record had its documents (Job.old_sources), as what it keeps by place
    counts the pages in that order: one dropped back later comes last otherwise, the bill going to the wrong pages with
    nothing to hold it. A document is found by its path, else by its file name; one the record doesn't name goes after
    those it does. False when that doesn't say where a transcript goes, and so where any cover was: it isn't named
    (back under another name, or new), or it shares its name with another and no path says which is which. With one
    transcript there is no order to tell."""
    if not job.old_sources:
        return True
    free = {i: p.lower() for i, p in enumerate(job.old_sources)}
    at: dict[int, int] = {}
    for d in job.docs:
        i = next((i for i, p in free.items() if p == d.key().lower()), None)
        if i is not None:
            at[id(d)] = i
            del free[i]
    unknown = set()
    for d in [d for d in job.docs if id(d) not in at]:
        same = [i for i, p in free.items() if Path(p).name == Path(d.key()).name.lower()]
        if same:
            at[id(d)] = same[0]
            del free[same[0]]
        if len(same) != 1:
            unknown.add(id(d))
    job.docs.sort(key=lambda d: at.get(id(d), len(job.old_sources)))
    docs = job.transcripts()
    return len(docs) == 1 or not any(id(d) in unknown for d in docs)


def _record_paths(job: Job) -> dict[int, str]:
    """Which of the documents of the record a job was opened from (Job.old_sources) each of its documents is, by id():
    the one at its path, else the one of its file name, when that is the only one of the record's of that name not here
    at its path, and the only document of the job of that name not at a path of the record's. Two documents of a day
    can share a name ("AM\\Transcript.pdf", "PM\\Transcript.pdf"): back from other folders, nothing says which is which,
    and a document not known isn't in it (never a guess, as in_record_order)."""
    left = list(job.old_sources)
    out: dict[int, str] = {}
    for d in job.docs:
        p = next((p for p in left if p.lower() == d.key().lower()), None)
        if p is not None:
            out[id(d)] = p
            left.remove(p)

    def name(path: str) -> str:
        return Path(path).name.lower()
    rest = [d for d in job.docs if id(d) not in out]
    for d in rest:
        same = [p for p in left if name(p) == name(d.key())]
        if len(same) == 1 and sum(name(e.key()) == name(d.key()) for e in rest) == 1:
            out[id(d)] = same[0]
    return out


def _rekeyed(chosen: dict, old: str, new: str) -> dict:
    """Whose pages... (Job.page_basis or Job.front_owner) with what was chosen for the document at `old` now under
    `new`, in its place; a choice made since for `new` itself stays."""
    if old not in chosen:
        return chosen
    if new in chosen:
        return {k: v for k, v in chosen.items() if k != old}
    return {(new if k == old else k): v for k, v in chosen.items()}


def back_from_record(job: Job) -> None:
    """What the record a job was opened from keeps by a document's path (Doc.key()) follows the document back, whenever
    it comes: the takes the user corrected in it (Job.old_fixes) go on it, at its own path or known by its name
    (_record_paths; a trial's day, at its path only: Job.old_fixes_exact), as places without a Min-U-Script cover when
    the record counted it (fixes_without_cover), and Whose pages... (Job.page_basis, Job.front_owner) moves to the
    path one dropped back from another folder has now. Lost, the bill changed with no word: the whole transcript
    chosen, one back from another folder billed only the user's own pages. Takes the user has corrected in it since
    stay. A document the user took out of the job is no longer one of the record's (MainWindow._remove_doc), and its
    own were given to it when it was read."""
    if not (job.old_sources or job.old_fixes):
        return
    fixes = dict(job.old_fixes)
    known = _record_paths(job)
    own = {p.lower() for p in job.old_read}  # (a trial's day's own record: those it read, no doubt whose)
    for d in job.docs:
        p = known.get(id(d))
        # (by its path first: also one the record's list leaves out, added while another document was away)
        mine = next((k for k in fixes if k.lower() == d.key().lower()),
                    p if p in fixes and (not job.old_fixes_exact or p.lower() in own) else None)
        if mine is not None:
            kept, covers = fixes.pop(mine)
            if not d.fixes:
                d.fixes = fixes_without_cover(kept, cover_pages(d.ing) if covers else 0)
        if p is not None and p != d.key():
            job.page_basis = _rekeyed(job.page_basis, p, d.key())
            job.front_owner = _rekeyed(job.front_owner, p, d.key())
    job.old_fixes = fixes


def settle_old_places(job: Job) -> None:
    """Settles, once, what a job opened again keeps from its record (Job.old_places, Job.old_count), as soon as every
    transcript the record counted is read (_all_back: until then the record's numbers stay as they are, as a day
    settled on part of its documents would bill wrong once the rest came back). Its documents are put in the record's
    order first, every time (in_record_order). The Pages field goes back to the count when it holds the count the
    record read (Job.old_count: a document that was away, or a corrected transcript, may have changed it), or, on a
    record that counted Min-U-Script covers among its pages (Job.old_places), the old count of every page or of the
    pages billed, the cover among them, as an older version kept it as typed: as a number typed it would bill the
    cover. A number the user really typed stays, and so do the rows counted in it: nothing ties those to the pages
    read. And the Excerpts... rows of such a record move over to places without the covers: each row's last place
    loses the covers at or before it, and a row left with no pages goes. Always moved, not first checked for fitting:
    rows that didn't fit before can't start fitting by accident; left where they are when the order of the
    transcripts can't be told, they don't end on the pages, and the invoice is held for the user to check. (The takes
    corrected are the documents': fixes_without_cover.)"""
    in_order = in_record_order(job)
    docs = job.transcripts()
    if not (job.old_places or job.old_count) or not docs or not _all_back(job):
        return
    moving, count = job.old_places, job.old_count
    job.old_places, job.old_count = False, 0
    covers = _cover_places(job) if moving else []
    fs = job.case.fields["est_pages"]
    typed = to_int(fs.value, -1) if fs.source == SRC_USER else -1
    total = job.transcript_pages() + len(covers)
    billed = job.own_pages() + sum(1 for d in docs if moving and cover_pages(d.ing) and job._cover_billed(d))
    # (as is_the_count had it then: a typed "0" is the user's, no invoice)
    if (count and typed == count) or (covers and typed in (total, billed or total)):
        job.case.fields["est_pages"] = FieldState()
    elif typed >= 0:
        return  # (the user's number: the rows count pages of it)
    if not covers or not job.portions or not in_order:
        return
    rows, kept = [], 0
    for last, keys, *more in job.portions:
        now = int(last) - sum(1 for at in covers if at <= int(last))
        if now > kept:
            rows.append((now, keys, *more))
            kept = now
    job.portions = rows


def trial_orders(days: list[Job], with_covers: bool = False) -> list[dict]:
    """Who ordered each of these days (a trial's), as the record of a file made for them keeps it (joint_origin's
    "orders"), so a trial opened again comes back with who ordered (put_back_orders): each day's dates, its
    attorneys as they were (ticks included), the firms it says don't order it (Job.not_ordered), the speeds and its
    Excerpts... rows (the pages each firm ordered: without them every firm ticked would order the whole day), and the
    day's own choices of its invoice (_DAY_CHOICES: Parties, the Peripherals, Whose pages...) and the fields typed in
    on it ("typed": its Pages typed among them). Each of those changes the bill: an older record has none, and its days
    come back with what their documents and Settings say. A day opened again with a document still away keeps its
    record's list of documents too (_kept_from_record).
    with_covers: in a record that counts Min-U-Script covers among the pages, the days moved over given theirs back."""
    def rows_of(j: Job) -> list:
        """The day's rows as this record counts them."""
        return _rows_with_covers(j) if with_covers and not j.old_places else j.portions
    return [{"dates": j.case.get("dates"), "attorneys": [a.to_dict() for a in j.case.attorneys],
             "not_ordered": sorted(j.not_ordered), "speeds": dict(j.speeds),
             "portions": [[r[0], list(r[1])] + ([dict(r[2])] if len(r) > 2 and isinstance(r[2], dict) else [])
                          for r in rows_of(j)] if j.portions is not None else None,
             **{k: getattr(j, k) for k in _DAY_CHOICES},
             **({"typed": _typed_of(j)} if _typed_of(j) else {}),
             **_kept_from_record(j)} for j in days]


def _paths_of(value) -> list[str]:
    """A list of a record's documents as kept ([] when it isn't one)."""
    return [p for p in value if isinstance(p, str)] if isinstance(value, list) else []


def record_documents(origin: dict) -> list[str]:
    """Every document a record was made from: those read ("sources"), then those it says were away when it was made
    (_kept_from_record), for what the window says when it is opened again. A trial's day's own record ("trial_day":
    job_origin) names the other days' documents too: the window takes in only those of this day (trial_day_only)."""
    named = _paths_of(origin.get("sources"))
    choices = origin.get("job") if isinstance(origin.get("job"), dict) else {}
    days = origin.get("orders") if isinstance(origin.get("orders"), list) else []
    for kept in [choices] + [d for d in days if isinstance(d, dict)]:
        named += documents_not_here(_paths_of(kept.get("old_sources")), named)
    return named


def put_back_orders(jobs: list[Job], origin: dict, s: Settings) -> list[Job]:
    """Who ordered each day of a trial opened again, as its record kept it (trial_orders, in origin["orders"]):
    each of `jobs` (read again from the record's documents, a job per day) whose dates a day of it has gets that
    day's attorneys and ticks (the user's, Job.att_touched), the firms it doesn't order, the speeds and the Excerpts...
    rows (moved to places without a Min-U-Script cover, when the record counted it, once the day's transcripts are
    all here: settle_old_places), its own choices of the invoice and the fields typed in on it (each as the user left
    it: _put_back_choices, as a job's own record gives them back), and the record's documents but those read into
    its other days (Job.old_sources: a trial's record names every day's); No. of copies follows. An invoiced day is
    left as it is. Returns the jobs changed; anything not as expected is left out."""
    rows = origin.get("orders")
    if not isinstance(rows, list):
        return []
    known = set(Attorney.__dataclass_fields__)
    changed: list[Job] = []
    sources = _paths_of(origin.get("sources"))
    for row in rows:
        if not isinstance(row, dict) or not isinstance(row.get("dates"), str) or not row["dates"]:
            continue
        job = next((j for j in jobs if j.case.get("dates") == row["dates"] and not j.invoiced), None)
        if job is None:
            continue
        atts = [Attorney(**{k: v for k, v in a.items() if k in known and k != "checked" and isinstance(v, str)},
                         checked=a.get("checked") is True)
                for a in row.get("attorneys") or [] if isinstance(a, dict)]
        if atts:
            job.case.attorneys = atts
            job.att_touched = True
        if isinstance(row.get("not_ordered"), list):
            job.not_ordered = {k for k in row["not_ordered"] if isinstance(k, str) and k}
        if isinstance(row.get("speeds"), dict):
            job.speeds = {k: v for k, v in row["speeds"].items() if isinstance(k, str) and isinstance(v, str) and v}
        _put_back_choices(job, row)
        typed = {k: v for k, v in (row["typed"] if isinstance(row.get("typed"), dict) else {}).items()
                 if k in job.case.fields and k not in _ORIGIN_SKIP and isinstance(v, str)}
        for key, value in typed.items():
            job.case.fields[key] = FieldState(value, SRC_USER, 1.0, [value] if value else [])
        others = {d.key().lower() for j in jobs if j is not job for d in j.docs}
        job.old_sources = [p for p in _paths_of(row.get("old_sources")) or sources if p.lower() not in others]
        job.old_texts = _paths_of(origin.get("texts"))
        runs = row.get("portions")
        if isinstance(runs, list) and all(isinstance(r, list) and len(r) in (2, 3) and isinstance(r[0], int)
                                          and isinstance(r[1], list) for r in runs):
            job.portions = [portion_row(r[0], [k for k in r[1] if isinstance(k, str)],
                                        {k: v for k, v in r[2].items() if isinstance(k, str) and isinstance(v, str)
                                         and v} if len(r) > 2 and isinstance(r[2], dict) else None) for r in runs]
            job.old_places = counts_covers(origin)
            # (the day's own: the record has no count, its rows end on the day's pages; under a Pages number typed,
            # on that number, which is no count of the pages read: taken for one, settling would clear it)
            job.old_total = int(job.portions[-1][0]) if job.portions else 0
            job.old_count = 0 if job.pages_typed() else job.old_total
        settle_old_places(job)
        if typed:  # (what follows from them worked out again: the rate of a speed typed, the delivery date)
            remerge(job, s)
        job.refresh_copies(s)
        changed.append(job)
    return changed


def origin_fixes(origin: dict) -> dict[str, dict[int, str]]:
    """The corrected takes a record kept (page_fixes: in its "job" choices, job_origin, or at the top for a file
    made for several days at once, joint_origin), by Doc.key(), for the documents read again when it is opened
    again (MainWindow.open_past_job), or once they are back (Job.old_fixes): {"...\\Roe 6-3.pdf": {5: "ds"}}. Anything
    not as expected is left out."""
    choices = origin.get("job") if isinstance(origin.get("job"), dict) else {}
    kept = choices.get("page_fixes", origin.get("page_fixes"))
    if not isinstance(kept, dict):
        return {}
    # (isdecimal, not isdigit: "²" is a digit int() can't read)
    return {k: {int(i): v for i, v in pages.items()
                if isinstance(i, str) and i.isdecimal() and isinstance(v, str) and v}
            for k, pages in kept.items() if isinstance(k, str) and isinstance(pages, dict)}


# When 2.9.0 (published 2026-10-21, 11:11 New York time) brought a second split rule (Settings -> Rates and speeds -> Split
# invoices) without keeping yet which one billed an invoice: one recorded before was billed by the courthouse's
# first rule, the only one there was (Activity.ts is local time, compared as text)
SPLIT_RULES_SINCE = "2026-10-21T11:11"


def recorded_split_rule(value, invoiced: str = "") -> str:
    """The split rule a record kept (`value`: its job's "split_rule", or None when it has none) as Job.split_rule:
    the key of one of the courthouse's rules, else "" (as Settings say). An older record has none: `invoiced`
    (Ledger.invoiced_from) says when the first invoice was made from it, "" for never. Billed before 2.9.0, it was
    by the courthouse's first rule (Make-Whole Split, in Queens), the only one; by 2.9.0 itself, by either: ""."""
    if value is None:
        rules = courthouses.split_rules()
        return rules[0].key if rules and invoiced and invoiced < SPLIT_RULES_SINCE else ""
    rule = courthouses.split_rule(value) if isinstance(value, str) and value else None
    return rule.key if rule is not None and rule.key == value else ""


def billed_split_rule(origin: str, ledger) -> str:
    """The split rule the job of a record (Activity.origin, as kept) was billed by (Job.split_rule), "" for none
    (as Settings say), for Open this job again: a job billed one way is billed that way again. A job's origin keeps
    it with its choices, an invoice of several days' at the top ({"joint": True, "split_rule": ...}). The invoices'
    record keeps the rule they were billed by and the run's other files the job's from before it
    (deliver.generate's invoice_origin: an invoice that fails leaves the job billed by nothing yet), so the file of
    a job billed by nothing before ("") was billed when that run's invoice was made: its record is the same but
    for the rule. ledger: records.Ledger (invoiced_from)."""
    try:
        data = json.loads(origin)
    except (TypeError, ValueError):
        return ""
    if not isinstance(data, dict):
        return ""
    choices = data.get("job") if isinstance(data.get("job"), dict) else {}
    value = choices.get("split_rule", data.get("split_rule"))
    if value == "" and choices:  # (deliver._where_from writes the invoice's the same way)
        for rule in courthouses.split_rules():
            if ledger.invoiced_from(json.dumps({**data, "job": {**choices, "split_rule": rule.key}})):
                return rule.key
        return ""
    return recorded_split_rule(value, ledger.invoiced_from(origin) if value is None else "")


class _FirstInvoices:
    """Ledger.invoiced_from answered from one reading of the records (Ledger.first_invoices), for
    billed_split_rule asked about every trial at once (trial_split_rules)."""

    def __init__(self, ledger):
        self.first = ledger.first_invoices()

    def invoiced_from(self, origin: str) -> str:
        """As Ledger.invoiced_from: when the first invoice was made from this origin, "" for never."""
        return self.first.get(origin, "") if origin else ""


def trial_split_rules(ledger) -> dict[str, str]:
    """The split rule each trial was first billed by, by its index number (index_key): that of its earliest
    invoice not in the trash whose rule is known (billed_split_rule; one recorded without its origin was billed by
    the courthouse's first rule when it is older than 2.9.0's second, recorded_split_rule), for Job.trial_rule. A
    trial is billed one way, day after day (the user, 2026-10-21). ledger: records.Ledger."""
    out: dict[str, str] = {}
    first = _FirstInvoices(ledger)  # (one query for every trial, not one for each invoice's origin)
    for number, origin, ts in ledger.invoice_origins():
        key = index_key(number)
        if not key or key in out:
            continue
        rule = billed_split_rule(origin, first) if origin else recorded_split_rule(None, ts)
        if rule:
            out[key] = rule
    return out


def note_trial_rules(jobs: list[Job], rules: dict[str, str]) -> None:
    """Gives each job its trial's split rule (Job.trial_rule) from trial_split_rules, "" for a trial not billed
    yet."""
    for job in jobs:
        job.trial_rule = rules.get(index_key(job.case.get("index_no") or ""), "")


def job_from_origin(origin: dict, s: Settings, split_rule: str = "") -> Job:
    """A job as it was when a file was made from it (origin: Activity.origin, read from JSON), without its
    documents: the window reads those again (origin["sources"]) when they are still there. Each field comes
    back with the source it had, so what the user typed stays theirs and what was read from the documents is
    read again; the attorneys and proceeding types come back as the user left them (ticks included), the day's
    invoice choices too, and split_rule, the rule it was billed by (billed_split_rule, which needs the records).
    The agreement and delivery dates are today's again. The takes the user corrected are not here: they belong to
    the documents, and are given to them as they are read again, or as they come back (origin_fixes, Job.old_fixes:
    the window's). The record's list of documents (Job.old_sources) and what it counted (Job.old_total,
    Job.old_count) are kept, the count until its transcripts are all read (settle_old_places), and rows kept by a
    record that counted a Min-U-Script cover among its pages are moved then (Job.old_places). Anything in `origin`
    that isn't as expected is left out."""
    job = Job()
    snap = origin.get("case") if isinstance(origin.get("case"), dict) else {}
    choices = origin.get("job") if isinstance(origin.get("job"), dict) else {}

    def listed(name: str) -> list:
        """A list of the case snapshot ([] when it isn't one)."""
        return snap[name] if isinstance(snap.get(name), list) else []

    for key, state in (snap["fields"] if isinstance(snap.get("fields"), dict) else {}).items():
        if key in job.case.fields and key not in _ORIGIN_SKIP and isinstance(state, list) and len(state) == 3 \
                and all(isinstance(x, str) for x in state[:2]) and isinstance(state[2], (int, float)):
            job.case.fields[key] = FieldState(state[0], state[1], float(state[2]), [state[0]])
    known = {f for f in Attorney.__dataclass_fields__}
    for a in listed("attorneys"):
        if isinstance(a, dict):
            text = {k: v for k, v in a.items() if k in known and k != "checked" and isinstance(v, str)}
            job.case.attorneys.append(Attorney(**text, checked=a.get("checked") is True))
    # (touched: the user had changed them, be it to none at all; records from before that was kept say so
    # by having some)
    job.att_touched = bool(job.case.attorneys) or choices.get("att_touched") is True
    job.case.proc_types = {p for p in listed("proc") if isinstance(p, str)}
    job.proc_touched = bool(job.case.proc_types) or choices.get("proc_touched") is True
    _put_back_choices(job, choices)

    def speeds(value) -> dict:
        """Speeds by firm key as kept ({} when it isn't one)."""
        return {k: v for k, v in value.items() if isinstance(k, str) and isinstance(v, str) and v} \
            if isinstance(value, dict) else {}

    rows = choices.get("portions")
    if isinstance(rows, list) and all(isinstance(r, list) and len(r) in (2, 3) and isinstance(r[0], int)
                                      and isinstance(r[1], list) for r in rows):
        job.portions = [portion_row(r[0], [k for k in r[1] if isinstance(k, str)],
                                    speeds(r[2]) if len(r) > 2 else None) for r in rows]
    job.speeds = speeds(choices.get("speeds"))
    if isinstance(choices.get("not_ordered"), list):
        job.not_ordered = {k for k in choices["not_ordered"] if isinstance(k, str) and k}
    job.split_rule = recorded_split_rule(split_rule) if split_rule else ""  # (one this courthouse has)
    one_row_per_firm(job)
    job.own = tuple(sorted(my_initials(s.profile.name, s.profile.initials)))
    job.old_places = counts_covers(origin)
    # (a record made while a document was away says what the record before it said: _kept_from_record, job_origin)
    job.old_sources = _paths_of(choices.get("old_sources")) or _paths_of(origin.get("sources"))
    job.old_texts = _paths_of(origin.get("texts"))
    # (a trial's day alone: its list names other days' documents, and their corrected takes go by path only; those it
    # read are its own, known by name too)
    job.old_fixes_exact = choices.get("trial_day") is True
    job.old_read = _paths_of(origin.get("sources")) if job.old_fixes_exact else []
    est = job.case.fields["est_pages"]
    kept = choices.get("old_count")
    job.old_count = (kept if isinstance(kept, int) and not isinstance(kept, bool) and kept > 0 else
                     to_int(est.value, 0) if est.source == SRC_PDF else 0)
    rows_end = int(job.portions[-1][0]) if job.portions else 0
    job.old_total = max(rows_end, job.old_count or to_int(est.value, 0))
    return job


def one_row_per_firm(job: Job) -> None:
    """Brings a job of a record made by version 2.0 or earlier up to date: then every attorney had a row of
    their own, keyed by the name (Attorney.legacy_keys). Now a firm is one row naming all its attorneys, keyed
    by the firm: the rows of one firm (same_firm) are merged into the first (merge_entry: ticked when any was),
    and the Excerpts... rows (Job.portions) that name an attorney by an old key name the row it is now in (the
    attorneys of a firm in one run become the firm, once). Rows of different firms, and keys that are still
    current, are left alone."""
    rows: list[Attorney] = []
    homes: list[tuple[set[str], Attorney]] = []  # each row's old keys, and the row it is in now
    for a in job.case.attorneys:
        old = {a.key(), *a.legacy_keys()}  # (before merging: the merged name loses "Esq.", "Mr. Jones"...)
        twin = next((b for b in rows if a.firm and b.firm and same_firm(a.firm, b.firm)), None)
        if twin is None:
            rows.append(a)
        else:
            merge_entry(twin, a)
        homes.append((old, twin or a))
    job.case.attorneys = rows
    if not job.portions:
        return
    current = {a.key() for a in rows}

    def now(k: str) -> str:
        """An Excerpts... key as it reads now: the key of the row its attorney was merged into, else of the row
        one of whose attorneys it names; a key no row knows stays as it is."""
        if k in current or k == ORDERED_BY_NOBODY:
            return k
        return next((home.key() for old, home in homes if k in old),
                    next((a.key() for a in rows if k in a.legacy_keys()), k))

    job.portions = [portion_row(last, list(dict.fromkeys(now(k) for k in keys)),
                         {now(k): v for k, v in more[0].items()} if more and isinstance(more[0], dict) else None)
                    for last, keys, *more in job.portions]


def make_doc(ing: Ingested, regex: Extraction, s: Settings, path: str = "") -> Doc:
    """A Doc, with what it says about its case worked out from its regex fields, and the case names the user's
    records give its index number (records_extraction)."""
    doc_ident = ident(merge([regex], s))
    return Doc(ing, regex, path=path, ident=doc_ident, records=records_extraction(doc_ident.index, regex))


RECORDS_CONF = 0.55  # a case name from the records alone: offered, marked for review, below any read from the document


def records_extraction(index: str, regex: Extraction) -> Extraction | None:
    """The case names of earlier jobs with this index number in the user's records (records.recorded_cases), as
    a suggestion (SRC_RECORDS): many days of a trial share one case, and the first day's name may have been put
    right by hand. A recorded name that is the same case as one the document gives itself ('Roe v. Poe' and
    'Jane Roe v. Sam Poe', see _same_caption) is added in the document's own words, so that merge.pool counts
    the two as agreeing (+0.1, once per job), and in its own words too when they differ; any other at
    RECORDS_CONF (offered, and marked for review whatever its confidence), below a name the document's caption,
    word index or a "Re:" line gives (0.75 and up), above a guess from a lowercase "roe v poe" or a file name.
    None when the index number is not a number and a year, or the records have none for it."""
    if not re.fullmatch(r"\d+/\d{4}", index or ""):
        return None
    own = [c.value for c in regex.fields.get("case_name", [])]
    out = Extraction()
    for number, name in recorded_cases(index.split("/")[0]):
        if index_key(number) != index:
            continue
        twin = next((v for v in own if _same_caption(_sides(v), _sides(name))), None)
        if twin:
            out.add("case_name", twin, SRC_RECORDS, RECORDS_CONF, "your records: same index number")
            if same_value("case_name", twin, name):
                continue
            # the recorded wording too, as put right by hand once, maybe ('Jane Roe v. Sam Poe, DPM' for the
            # e-mail's 'Roe v. Poe'): offered, not above the document's
        if len(out.fields.get("case_name", [])) < 3:
            out.add("case_name", " ".join(name.split()), SRC_RECORDS, RECORDS_CONF, "your records: same index number")
    return out if out.fields else None


def case_reporters(jobs: list[Job]) -> set[str]:
    """Who wrote the transcripts of these jobs (the days of a case), together: the initials at the foot of the
    pages ("ds"), and the reporters the title pages name whose initials are not among them, by name (a title
    page naming two reporters of a transcript without initials gives two). A run sheet is wanted from two."""
    from .takes import initials_of
    docs = [d for j in jobs for d in j.transcripts()]
    found = {i for d in docs for i in d.reporters()}
    return found | {n.lower() for d in docs for n in d.title_names() if not initials_of(n) & found}


def joint_invoice_sets(group: list[Job]) -> list[tuple[CaseInfo, InvoiceOpts]]:
    """The invoices for a group of days (see joint_invoice): the user's own, then those of each other reporter
    Whose pages... ticks on any of the days, in their name (InvoiceOpts.reporter), each billing that reporter's
    pages only (Job.billed_by). A reporter with no pages to bill gets none (the user's own set is always first
    when the user bills any). One joint_invoice when nobody else is billed."""
    reporters: list[str] = []
    for j in group:
        reporters += [r for r in j.bill_reporters() if r not in reporters]
    reporters.sort(key=lambda r: r != "me")
    if reporters == ["me"]:
        return [joint_invoice(group)]
    out = []
    for r in reporters:
        case, opts = joint_invoice([j.billed_by(r) for j in group])
        opts.reporter = "" if r == "me" else r
        if opts.pages > 0:
            out.append((case, opts))
    return out


def first_invoice_set(group: list[Job]) -> tuple[CaseInfo, InvoiceOpts]:
    """The first set of these days' invoices (joint_invoice_sets: the user's own, when the user bills any), which is
    what a card prices: one reporter's invoices, each firm's one invoice of them, not a mix of each day's reporters
    (nor a Pages number typed, on another reporter's: Job.billed_by). The days as they stand (joint_invoice) when no
    reporter has pages to bill."""
    sets = joint_invoice_sets(group)
    return sets[0] if sets else joint_invoice(group)


def remerge(job: Job, s: Settings) -> None:
    """Rebuilds job.case from its documents, keeping what the user entered: typed fields, and the proceeding
    types and attorneys (with their ticks) once the user has changed them (Job.proc_touched, Job.att_touched).
    The dates of a batch job, its pages, copies, rate and delivery date are then worked out again. A job opened again
    from a record first gives the documents back what the record kept by their paths (back_from_record), has them put
    in the record's order (in_record_order) and, as soon as all its transcripts are here, what it kept of the record
    settled (settle_old_places)."""
    back_from_record(job)  # (first: settling counts the pages billed, and so whose they are)
    settle_old_places(job)
    prev = job.case
    new = merge([e for d in job.docs for e in d.extractions()], s, previous=prev)
    if job.proc_touched:
        new.proc_types = prev.proc_types
    if job.att_touched:
        known = prev.attorneys
        keys = [(a, a.key(), a.checked) for a in known]
        new.attorneys = dedupe_attorneys(known + list(new.attorneys), s.profile)

        def home_of(a: Attorney) -> Attorney | None:
            """The row a row of the user's table is in now: itself, or the row it was merged into."""
            return a if any(a is b for b in new.attorneys) else \
                next((b for b in new.attorneys if same_entry(a, b)), None)

        homes = [(home_of(a), k, ticked) for a, k, ticked in keys]
        for b in new.attorneys:  # a row is ticked as the user left it: when two of the user's rows became one
            mine = [t for h, _, t in homes if h is b]  # (a firm), ticked when either was; a row only the
            b.checked = any(mine)                      # documents bring is not (though it ticks its sender)
        current = {b.key() for b in new.attorneys}
        # a firm filled in from a duplicate, or a row merged into its firm's: the Excerpts... rows follow its key
        for home, k, _ in homes:
            if k not in current and home is not None and home.key() != k:
                job.rename_in_portions(k, home.key())
    else:
        # the rows are the documents' again: a speed set for a firm (Who ordered, Generate's question) follows
        # it when a document renames it ("Dana Smith" of "Smith Law" now), else it is lost
        current = {b.key() for b in new.attorneys}
        for a in prev.attorneys:
            k = a.key()
            home = next((b for b in new.attorneys if same_entry(a, b)), None) if k not in current else None
            if home is not None and home.key() != k:
                job.rename_in_portions(k, home.key())
    if job.batch:
        _all_dates(new, job)
    job.own = tuple(sorted(my_initials(s.profile.name, s.profile.initials)))
    _all_pages(new, job)
    refresh_copies(new, s, job.copies_parties())  # the attorneys ticked may be the user's, restored above
    refresh_rate(new, s)  # a speed chosen by the user was restored after the defaults were applied
    if s.fill_delivery_date:
        refresh_delivery_date(new, s)
    job.case = new


def split_forgotten(job: Job, keys: set[str], s: Settings) -> bool:
    """Answers about rows that may be one firm were forgotten (keys: those rows' keys, see Attorney.key). A job
    whose table the user changed keeps its rows as they are on a merge (remerge), so a row that joined such
    rows ("Smith Law: Dana Smith, Sam Poe") would stay joined. Its rows are read again from its documents
    instead: the user's ticks go back on the rows they were on (the same key, or same_entry), and rows the user
    added stay. Returns True when the job's rows were read again (False: none of its rows has one of the keys,
    or the user hasn't changed its table, and then the next remerge reads its rows again anyway)."""
    if not job.att_touched or not any(a.key() in keys for a in job.case.attorneys):
        return False
    prev = job.case.attorneys
    job.att_touched = False
    remerge(job, s)
    job.att_touched = True
    rows = job.case.attorneys
    for b in rows:
        b.checked = any(p.checked and (p.key() == b.key() or same_entry(p, b)) for p in prev)
    rows += [p for p in prev if p.source == SRC_USER and not any(p.key() == b.key() for b in rows)]
    job.refresh_copies(s)
    return True


def _date_key(d: str) -> tuple:
    """'6/2/2026' -> (2026, 6, 2), to sort M/D/YYYY dates."""
    m, day, y = (int(x) for x in d.split("/"))
    return y, m, day


def dates_text(texts) -> str:
    """Days as the Dates field of a job or form of several days holds them: '9/28/2026, 9/30/2026, 10/1/2026',
    each once, earliest first (the forms then write days in a row as a range: fill.date_ranges). texts: the
    dates, or texts holding them ("9/28/2026, 9/30/2026"); one in which no date is found is kept as it is, after
    the others."""
    found, other = [], []
    for t in texts:
        days = [d for _, _, d in find_dates(t or "")]
        if days:
            found += days
        elif t and t.strip():
            other.append(t.strip())
    return ", ".join(sorted(dict.fromkeys(found), key=_date_key) + list(dict.fromkeys(other)))


def _all_dates(case: CaseInfo, job: Job) -> None:
    """When the grouped documents name different days, the form lists all of them (to review)."""
    fs = case.fields["dates"]
    if fs.source == SRC_USER:
        return
    have = {d for _, _, d in find_dates(fs.value)}
    every = have.union(*(d.ident.dates for d in job.docs))
    if every - have:
        value = dates_text(every)
        case.fields["dates"] = FieldState(value, fs.source or SRC_REGEX, 0.55,
                                          [value] + [a for a in fs.alternatives if a != value])


def _all_pages(case: CaseInfo, job: Job) -> None:
    """A job with transcripts (PDF or ASCII) takes its Est. number of pages from them (SRC_PDF, its badge naming the file
    type: Job.count_types), never
    from a number in a document's words: every page of the transcripts of the job (days, volumes) added up,
    whoever wrote them, without the word index. Each attorney's minute agreement then shows the pages that
    attorney ordered (Job.ordered_pages) and the invoice bills the user's own pages of them (Job.invoice_pages;
    the Invoice card's Billed row shows how many), so the user's own count is not offered in the ▾ list:
    picked, it would be a number typed in, the day's count on every agreement. A number the user typed stays
    (it is then what the user's invoice bills, and the day's pages on the agreements: Job.pages_typed),
    unless it is the pages the invoice bills anyway (Job.own_pages) or the count itself: then it is the count
    again (the user's own pages billed). Such a "typed" count came from a record of an older version opened
    again while one of its documents had moved, from the suggestion then shown picked from the menu, or from the
    count typed again.
    A transcript whose readings of its pages disagree lowers the confidence (takes.count_pages: 0.8 when the
    count came from another reading than the scan, 0.55 with a warning, marked for review), and with a warning
    the totals its other counts would give are offered in the ▾ list (the scan's count that the others put
    right is no rival)."""
    counts = [transcript_pages(d.ing) for d in job.transcripts()]
    if not counts:
        return
    fs = case.fields["est_pages"]
    total = sum(counts)
    value = str(total)
    own = str(job.own_pages() or total)
    if fs.source == SRC_USER and not job.is_the_count(fs.value):
        return  # typed by the user: theirs, and what their invoice bills (Job.pages_typed)
    reads = [d.ing.count for d in job.transcripts() if getattr(d.ing, "count", None) is not None]
    rivals = [str(total - c.pages + n) for c in reads if c.warning for n in c.others]
    case.fields["est_pages"] = FieldState(value, SRC_PDF, job.count_confidence(), list(dict.fromkeys(
        [value] + rivals + [a for a in fs.alternatives if a and a != own])))


def group(docs: list[Doc], s: Settings, jobs: list[Job] | None = None) -> list[Job]:
    """Sorts documents into jobs: into one of `jobs` when they match it, else into new ones. A document that
    matches several jobs joins them into one. Returns every job, old and new."""
    jobs = list(jobs or [])
    changed: list[Job] = []
    any_date = s.batch_combine_dates

    def put(doc: Doc, hits: list[Job]) -> None:
        """Adds doc to the first of the jobs it matches, merging the others into it; to a new job when none."""
        if hits:
            job = hits[0]
            for other in hits[1:]:  # this document links jobs that were separate
                job.docs += other.docs
                job.proc_touched |= other.proc_touched
                job.att_touched |= other.att_touched
                # the user's invoice and run sheet choices of either job are kept
                job.parties = job.parties or other.parties
                job.invoice_detail |= other.invoice_detail
                # (rows taken from a job opened again, its transcripts not read: what its record said goes with them,
                # and rows still in old places are still to be moved)
                if job.portions is None and not job.old_places and (other.portions is not None or not job.old_sources):
                    job.old_places, job.old_total, job.old_count, job.old_sources, job.old_texts = (
                        other.old_places, other.old_total, other.old_count, other.old_sources, other.old_texts)
                for name in ("invoice_email", "invoice_index", "index_on_typed", "invoice_show", "portions",
                             "runsheet_to"):
                    if getattr(job, name) is None:
                        setattr(job, name, getattr(other, name))
                job.page_basis = {**other.page_basis, **job.page_basis}
                job.front_owner = {**other.front_owner, **job.front_owner}
                job.old_fixes = {**other.old_fixes, **job.old_fixes}  # (a record's, still to come back)
                job.old_fixes_exact = job.old_fixes_exact or other.old_fixes_exact
                job.old_read = job.old_read or other.old_read
                job.speeds = {**other.speeds, **job.speeds}
                job.not_ordered |= other.not_ordered
                job.split_rule = job.split_rule or other.split_rule  # (one billed already: billed that way)
                jobs.remove(other)
        else:
            job = Job()
            jobs.append(job)
        job.docs.append(doc)
        job.unbill()  # a new document may mean new pages to bill
        if job not in changed:
            changed.append(job)

    # Documents that name a day go first; the others then join the case if there is only one candidate.
    for doc in [d for d in docs if d.ident and d.ident.dates]:
        same = [j for j in jobs if any(same_case(doc.ident, i) for i in j.idents())]
        hits = [j for j in same if any(same_case(doc.ident, i) and i.dates and (any_date or doc.ident.dates & i.dates)
                                       for i in j.idents())]
        undated = [j for j in same if not any(i.dates for i in j.idents())]
        put(doc, hits or (undated if len(undated) == 1 else []))
    for doc in [d for d in docs if d.ident and not d.ident.dates]:
        same = [j for j in jobs if any(same_case(doc.ident, i) for i in j.idents())]
        put(doc, same if len(same) == 1 else [])
    for doc in [d for d in docs if not d.ident]:  # no index number or caption: can't be matched
        put(doc, [])

    for job in changed:
        job.batch = True
        remerge(job, s)
        if not job.idents():
            job.include = False  # nothing says which case this is: no form unless the user ticks it
    for t in trials(jobs):  # a firm ordering a trial orders a day of it read now too (Settings.trial_orders)
        if any(j in changed for j in t):
            spread_orders(t, s)
    return jobs


# ------------------------------------------------------------ files in, PDFs out

def _an_empty_math_file(path: Path) -> bool:
    """A math PDF's name taken by a save that failed, and couldn't be deleted: empty, so no mark for is_generated to read.
    (A file of that name with anything in it is a math PDF saved, marked, or a transcript named so, to be read.)"""
    try:
        return is_math_file(path) and path.stat().st_size == 0
    except OSError:  # (reading it says what is wrong with it)
        return False


def expand_paths(paths: list[str]) -> list[str]:
    """Files as given, folders replaced by the documents in them; no duplicates."""
    out, seen = [], set()

    def add(p: Path) -> None:
        key = str(p.resolve()).lower()
        if key not in seen:
            seen.add(key)
            out.append(str(p))

    for raw in paths:
        p = Path(raw)
        if p.is_dir():
            for f in sorted(p.rglob("*")):
                # forms this app filled earlier are not source documents
                if (f.is_file() and f.suffix.lower() in BATCH_EXT
                        and not f.name.startswith(("Minute Agreement", "MOFR", "~$")) and not _an_empty_math_file(f)
                        and not is_generated(f)):
                    add(f)
        elif p.is_file():
            add(p)
    return out


def read_docs(paths: list[str], s: Settings, progress: Progress | None = None) -> tuple[list[Doc], list[str]]:
    """Reads and extracts every file. Returns the documents and a message per unreadable file."""
    return read_loaders([lambda p=p: ingest_file(p) for p in paths], [Path(p).name for p in paths], s, paths,
                        progress)


def read_loaders(loaders: list[Callable[[], Ingested]], names: list[str], s: Settings,
                 paths: list[str] | None = None, progress: Progress | None = None) -> tuple[list[Doc], list[str]]:
    """read_docs for any inputs (files, pasted text, images): each loader returns the Ingested document.
    One input that can't be read doesn't stop the others; it gets a message instead."""
    extractor = RegexExtractor(s.profile, s.title_case_names, s.index_patterns)
    paths = paths or [""] * len(loaders)
    docs, errors = [], []
    for i, (load, name, path) in enumerate(zip(loaders, names, paths)):
        if progress:
            progress(i, len(loaders), name)
        try:
            ing = load()
            docs.append(make_doc(ing, extractor.extract(ing), s, path))
        except Exception as e:
            errors.append(f"{name}: {e}")
            log.info("skipped a document that could not be read")
    return docs, errors


def _case_named(folder: Path, job: Job, s: Settings) -> bool:
    """The folder is named as the job's case's own folder (case_folder_name), or as one made beside it
    ("712345-2021 (2)": pdfout.free_folder), or is the case's by its index number (_case_index_named: a folder
    of the case's days, "712345-2021 10-13,14-2026 Roe v Poe", or one an older version named "712345-2021")."""
    name = case_folder_name(job.case, s.case_folder_pattern).casefold()
    bare = re.sub(r" \(\d+\)$", "", folder.name).casefold()
    index = case_folder_index(job.case).casefold()
    # (any name that starts with the index number: the folder the user keeps the case's documents in, "712345-2021
    # Roe", is theirs to use as it is, never renamed: case_folders leaves such jobs out. A folder in Save to is
    # chosen and renamed only by stricter names: existing_case_folder)
    return (bool(name) and bare == name) or (bool(index) and (bare == index or bare.startswith(index + " "))) \
        or _case_named_but_days(bare, job, s)


def _case_index_named(name: str, job: Job) -> bool:
    """A folder of this name may be the job's case's by its index number: it is the index number as a folder has
    it (pdfout.case_folder_index: "712345-2021", as older versions named it), or starts with it and days
    ("712345-2021 10-13,14-2026 Roe v Poe"; existing_case_folder still wants the records to know it, or the case's
    own name); not "712345-2021 Transcripts from the clerk", a folder of the user's own, which isn't renamed or
    filled without a word."""
    index = case_folder_index(job.case).casefold()
    name = name.casefold()
    return bool(index) and (name == index or name.startswith(index + " ") and bool(days_in_name(name[len(index):])))


def _case_named_but_days(name: str, job: Job, s: Settings) -> bool:
    """A folder of this name is the one the pattern names the job's case's, the days aside
    (pdfout.name_without_days): named for other days of it, also a case with no index number ("10-13-2026 Jones v
    USA Hauling" for 10/14/2026's)."""
    bare = name_without_days(case_folder_name(job.case, s.case_folder_pattern, []))
    return bool(bare) and name_without_days(name) == bare


def save_to_for(job: Job, s: Settings) -> Path:
    """The job's Save to folder: Settings.output_dir, else the folder of its first document (the case's own folder
    for one in a folder inside it, "...\\712345-2021\\Invoices\\order.pdf": settings.SUBFOLDERS), else
    Documents/Minute Agreements."""
    if s.output_dir:
        return Path(s.output_dir)
    for d in job.docs:
        if d.path:
            folder = Path(d.path).parent
            subs = {v.casefold() for v in SUBFOLDERS.values() if v}
            if s.case_folders and folder.name.casefold() in subs and _case_named(folder.parent, job, s):
                return folder.parent  # (not another "712345-2021" inside its Invoices: in_case_folder)
            return folder
    return Path.home() / "Documents" / "Minute Agreements"


def in_case_folder(job: Job, s: Settings) -> bool:
    """The job's Save to folder (save_to_for) is already named as its case's own folder would be: most often
    Save to is blank and the documents sit in a folder of that name ("...\\712345-2021\\Roe 6-3.pdf"). That folder
    is the case's, used as it is, not given another "712345-2021" inside it (the user, 2026-10-10); "712345-2021
    (2)", one made beside another, too, and one named by the index number and other days ("712345-2021 6-3-2026
    Roe v Poe") or by the pattern for other days (_case_named)."""
    return _case_named(save_to_for(job, s), job, s)


def out_dir_for(job: Job, s: Settings) -> Path:
    """Where a job's files go: its case's own folder inside the Save to folder (save_to_for) when
    Settings.case_folders is on and one was chosen (Job.folder: see case_folders), else Save to itself, also
    when Save to is the case's folder already (in_case_folder). (Each kind of file goes in its folder inside the
    case's, "Invoices", "Trial Runs"..., and an output with a folder of its own goes there: Settings.folder_for.)
    The folder is kept by its name, so a preview made with Save to a temporary folder puts its files in one of
    that name there."""
    base = save_to_for(job, s)
    return base / job.folder if s.case_folders and job.folder and not in_case_folder(job, s) else base


def case_dir_for(job: Job, s: Settings, loaded: list[Job] = ()) -> Path:
    """Where the job's files go (out_dir_for), also before Generate has chosen its case's folder: then the
    case's folder already there (existing_case_folder, among the jobs `loaded` too), else the one case_folders
    would name ("...\\Minute Agreements\\712345-2021 6-3-2026 Roe v Poe"), where the case's run sheet is looked
    for before anything is asked. A folder still to be renamed (Job.folder_from) is looked in as it is now."""
    if not s.case_folders or in_case_folder(job, s):
        return out_dir_for(job, s)
    base = save_to_for(job, s)
    if job.folder and job.folder_from and not (base / job.folder).exists() and (base / job.folder_from).is_dir():
        return base / job.folder_from
    if job.folder and _case_named(base / job.folder, job, s):
        return base / job.folder
    there = existing_case_folder(base, [job], s, loaded)
    return base / (there or _folder_at(base, case_folder_name(job.case, s.case_folder_pattern)))


def _days(job: Job) -> set[str]:
    """The job's dates (M/D/YYYY)."""
    return {d for _, _, d in find_dates(job.case.get("dates"))}


def _case_groups(jobs: list[Job], s: Settings) -> list[list[Job]]:
    """The jobs by case (same_case) and Save to folder, as their folder is chosen for them together: the days of a
    trial in one folder named for all of them."""
    groups: list[tuple[Path, Ident, list[Job]]] = []
    for j in jobs:
        base, i = save_to_for(j, s), ident(j.case)
        g = next((g for b, k, g in groups if b == base and (i.index or i.sides) and same_case(k, i)), None)
        if g is None:
            groups.append((base, i, [j]))
        else:
            g.append(j)
    return [g for _, _, g in groups]


def existing_case_folder(base: Path, jobs: list[Job], s: Settings, loaded: list[Job] = (), ledger=None) -> str:
    """The name of the case's own folder already in `base`, for these days of one case (named, maybe, for other
    days of it): the one a day of the case was saved into (Job.folder, of these jobs or of the others `loaded`),
    still there; else one the pattern names it, the days aside (_case_named_but_days: "712345-2021 10-13-2026 Roe
    v Poe", also with no index number), "712345-2021" as older versions named it, or one named by the index
    number and days that `ledger` (the records) has files of (the caption read otherwise another day); not one
    made beside another, "... (2)", which only a day saved into it chooses, nor a folder of the user's own that
    only has the index number and a date in its name ("712345-2021 10-13-2026 transcripts from the clerk"). The
    one changed last when there are several. "" for none."""
    first = jobs[0]
    i = ident(first.case)
    for j in [*jobs, *(k for k in loaded if k not in jobs)]:
        if j.folder and (j in jobs or same_case(i, ident(j.case))) and save_to_for(j, s) == base \
                and (base / j.folder).is_dir():
            return j.folder
    index = case_folder_index(first.case).casefold()

    def ours(d: Path) -> bool:
        if d.name.casefold() == index or _case_named_but_days(d.name, first, s):
            return True
        try:
            return _case_index_named(d.name, first) and ledger is not None and bool(ledger.dates_in(d))
        except Exception as e:
            log_error("could not read the records of a case's folder", e)
            return False
    try:
        found = [d for d in base.iterdir() if d.is_dir() and not re.search(r" \(\d+\)$", d.name) and ours(d)]
        return max(found, key=lambda d: d.stat().st_mtime).name if found else ""
    except OSError:
        return ""


def _folder_at(base: Path, name: str) -> str:
    """The name a case's folder gets in base: `name`, or, when a file of that name is in the way, the first folder
    beside it ("712345-2021 (2)"), there or not yet (case_folders and case_dir_for alike)."""
    if not (base / name).exists() or (base / name).is_dir():
        return name
    return next((f"{name} ({i})" for i in range(2, 1000)
                 if (base / f"{name} ({i})").is_dir() or not (base / f"{name} ({i})").exists()), name)


@dataclass(eq=False)
class CaseFolder:
    """A case's own folder (Settings.case_folders), as Generate is about to use it: `name`
    (pdfout.case_folder_name) inside `base` (the jobs' Save to folder), for these `jobs` (the days of the case
    Generate makes now). files: how many files are in it already; 0 when it isn't there or is empty, which is
    used without asking. named: the name the pattern gave, when a file of that name is in the way ("712345-2021",
    a file): `name` is then the folder beside it ("712345-2021 (2)"), for every day of the case. old: the case's
    folder already there under another name (named for fewer days, or by an older version), renamed `name` when
    the files are saved (move_case_folders); its files are no reason to ask, as the new ones join them."""
    base: Path
    name: str
    jobs: list
    files: int = 0
    named: str = ""
    old: str = ""

    @property
    def path(self) -> Path:
        """The folder itself: `name` inside `base`."""
        return self.base / self.name

    def new_name(self) -> str:
        """The name of a new folder beside it: "712345-2021 (2)" (the first free)."""
        return free_folder(self.base / (self.named or self.name)).name

    def use(self, new: bool = False) -> None:
        """Its jobs' files go into it (Job.folder; the folder `old` renamed to it first: Job.folder_from), or, with
        new and files in it, into a new one beside it ("712345-2021 (2)"); into a new one too when a file of that
        name is in the way (no folder can be made there)."""
        blocked = self.path.exists() and not self.path.is_dir()
        name = self.new_name() if (new and self.files) or blocked else self.name
        for j in self.jobs:
            j.folder, j.folder_named = name, self.named or self.name
            j.folder_from = self.old if name == self.name else ""


def trial_folder_name(jobs: list[Job], s: Settings, more: set[str] = frozenset()) -> str:
    """The name of the folder of these days of one case (case_folder_name with Settings.case_folder_pattern),
    for all their dates and `more` (M/D/YYYY: the days already in the folder), from the earliest day's case."""
    days = set(more).union(*(_days(j) for j in jobs))
    return case_folder_name(min(jobs, key=_first_day).case, s.case_folder_pattern, sorted(days))


def case_folders(jobs: list[Job], s: Settings, outputs: list[str] | None = None, loaded: list[Job] = (),
                 ledger=None) -> list[CaseFolder]:
    """The case folders these jobs' files are to go into (Settings.case_folders, named by
    Settings.case_folder_pattern), one for the days of each case with the same Save to folder, named for all of
    them (trial_folder_name: "712345-2021 10-13,14,15-2026 Jones v USA Hauling"); [] with the setting off, or when
    every one of `outputs` (default: Settings.outputs) has a folder of its own (Settings -> Files and folders -> Folders).
    When the case has a folder there already (existing_case_folder, the jobs `loaded` in the window too) named
    for other days, its name gets theirs too (the days of the jobs saved into it, and those `ledger`, the
    records, has files of in it) and it is renamed so as the files are saved (CaseFolder.old: the user,
    2026-10-28), unless Settings.case_folder_existing says to make a new one. The run sheet goes in the case's
    folder too: made alone, it is still asked about. A job that chose its folder at an earlier Generate keeps it
    without being listed, until the name changes (another index number typed in, more days), and so does one
    whose Save to is its case's folder already (in_case_folder: its documents, there, are no reason to ask).
    Nothing is chosen yet: CaseFolder.use does, once the user said (Settings.case_folder_existing, or the
    window's question when it is "ask" and the folder has files in it)."""
    wanted = s.outputs if outputs is None else outputs
    if not s.case_folders or not any(not s.output_dirs.get(o) and o not in OUTPUT_FOLDERS for o in wanted):
        return []
    out: dict[Path, CaseFolder] = {}
    for group in _case_groups([j for j in jobs if not in_case_folder(j, s)], s):
        base = save_to_for(group[0], s)
        old = existing_case_folder(base, group, s, loaded, ledger)
        more: set[str] = set()
        if old and s.case_folder_existing != "new":  # (the days already in it, which it is renamed for (not with
            # "new": a folder for these days alone): those of the days saved into it and of the files the records have
            # there, and as its name says them (made on another computer, say, whose records these aren't), but a day
            # whose files the records say were deleted since, made by mistake, say, and none of its files left)
            more = set().union(*(_days(j) for j in loaded if j.folder == old and save_to_for(j, s) == base))
            gone: set[str] = set()
            try:
                if ledger is not None:
                    more |= {d for text in ledger.dates_in(base / old) for _, _, d in find_dates(text)}
                    gone = {d for text in ledger.dates_in(base / old, gone=True) for _, _, d in find_dates(text)}
            except Exception as e:
                log_error("could not read the days of a case's folder from the records", e)
            more |= days_in_name(old) - (gone - more)
        name = trial_folder_name(group, s, more)
        group = [j for j in group if not (j.folder and j.folder_named == name and not j.folder_from)]
        if not group:
            continue
        # (with a file of that name in the way, every day of the case, Generated now or later, gets the same folder
        # beside it, asked about as Settings say when it has files)
        at = _folder_at(base, name)
        rename = old if old and old != at and not (base / at).exists() and s.case_folder_existing != "new" else ""
        if base / at not in out:
            out[base / at] = CaseFolder(base, at, [], 0 if rename else _files_in(base / at),
                                        name if at != name else "", rename)
        out[base / at].jobs += group
    return list(out.values())


def settle_case_folders(jobs: list[Job], s: Settings, outputs: list[str] | None = None, loaded: list[Job] = (),
                        ledger=None) -> None:
    """Chooses the case folders of jobs that have none yet without asking, as Settings.case_folder_existing
    says ("ask": add to it, as nobody can be asked here): for fill_jobs."""
    for f in case_folders(jobs, s, outputs, loaded, ledger):
        f.use(new=s.case_folder_existing == "new")


def move_case_folders(jobs: list[Job], s: Settings, ledger=None, loaded: list[Job] = (),
                      moved: list | None = None) -> list[str]:
    """Renames the case folders these jobs are to be saved into, named for more days now (Job.folder_from, set
    by CaseFolder.use), before anything is saved: "712345-2021 10-13-2026 Roe v Poe" -> "712345-2021
    10-13,14-2026 Roe v Poe". The records' files in it follow (Ledger.move_folder, when `ledger` is given), and
    so do the jobs `loaded` saved into it and any document read from it, with what is kept by its path (Whose
    pages..., the run sheet chosen: follow_moves). A folder that can't be renamed (a file in it open, after a few
    tries as Dropbox or a virus scanner may hold it a moment) keeps its name, and the jobs' files go into it as it
    is; it is tried again at the next Generate. A folder no longer there is made under the new name. moved: gets
    (the folder, its new path) of each one renamed, for what else holds its paths (the window's run sheet chosen,
    the record of the job as it was shown). Returns what to tell the user (the folders not renamed)."""
    problems: list[str] = []
    named: dict[tuple, str] = {}  # (Save to, the old name) -> the folder's name now
    for j in jobs:
        if not j.folder_from:
            continue
        base, old, new = save_to_for(j, s), j.folder_from, j.folder
        j.folder_from = ""
        key = (base, old.casefold())
        if key not in named:
            named[key] = _rename_case_folder(base, old, new, ledger, problems)
            if named[key] == new:
                _follow_folder(base / old, base / new, [*jobs, *loaded], s, old)
                if moved is not None:
                    moved.append((base / old, base / new))
        if named[key] != new:
            j.folder, j.folder_named = named[key], named[key]  # (tried again next time: the name isn't the pattern's)
    return problems


def _rename_case_folder(base: Path, old: str, new: str, ledger, problems: list[str]) -> str:
    """Renames the case's folder `old` in `base` to `new` (move_case_folders); its name after."""
    import time
    src, dst = base / old, base / new
    if not src.is_dir() or dst.exists():  # (gone, or one of the new name there already: the files go into that)
        return new
    err: OSError | None = None
    for attempt in range(5):
        try:
            src.rename(dst)
            break
        except OSError as e:
            err = e
            time.sleep(0.3)
    else:
        log.info("could not rename a case folder for its new days (%s)", type(err).__name__)
        problems.append(f"The case's folder \"{old}\" could not be renamed to \"{new}\" (a file in it may be "
                        "open), so the new files go into it as it is. It will be renamed the next time a day of "
                        "this case is made.")
        return old
    log.info("renamed a case folder for its new days")
    if ledger is not None:
        try:
            ledger.move_folder(src, dst)
        except Exception as e:
            log_error("could not move the records' files to a renamed case folder", e)
            problems.append(f"The case's folder was renamed \"{new}\", but Records couldn't be told (it may be "
                            "open in another copy of the app): its files made before still point at "
                            f"\"{old}\".")
    return new


def _follow_folder(src: Path, dst: Path, jobs: list[Job], s: Settings, old: str) -> None:
    """The case's folder `src` is `dst` now: the jobs saved into it are saved into `dst`, and the documents
    read from it are read from there (follow_moves)."""
    for j in [j for j in jobs if j.folder.casefold() == old.casefold() and save_to_for(j, s) == src.parent]:
        j.folder, j.folder_named = dst.name, dst.name
    follow_moves(jobs, [(src, dst)])


def moved_path(path: str, src: Path, dst: Path) -> str:
    """`path` once the folder `src` is `dst` (a case's folder renamed: move_case_folders); as it is when it isn't
    in `src`."""
    if not path or not _is_inside(Path(path), src):
        return path
    return str(dst / Path(*Path(path).parts[len(src.parts):]))


def follow_moves(jobs: list[Job], moves: list[tuple[Path, Path]]) -> None:
    """The folders `moves` ((the folder, its new path)) were renamed: these jobs' documents read from them, what
    is kept by a document's path (Doc.key(): Whose pages..., Job.page_basis and Job.front_owner, which would
    otherwise be lost and the pages billed otherwise; the documents kept together though their index numbers
    differ, Job.index_numbers_ok; the documents of a job's record, Job.old_sources and Job.old_read, and the takes
    corrected in those still to come back, Job.old_fixes) and the run sheet chosen for them (Job.runsheet_to) follow.
    Generate all's copies of the jobs have dicts of their own: they are given here too (MainWindow._run_batch)."""
    for src, dst in moves:
        for d in {id(d): d for j in jobs for d in j.docs}.values():
            d.path = moved_path(d.path, src, dst)
        for j in jobs:
            j.page_basis = {moved_path(k, src, dst): v for k, v in j.page_basis.items()}
            j.front_owner = {moved_path(k, src, dst): v for k, v in j.front_owner.items()}
            j.index_numbers_ok = [moved_path(k, src, dst) for k in j.index_numbers_ok]
            j.old_sources = [moved_path(k, src, dst) for k in j.old_sources]
            j.old_read = [moved_path(k, src, dst) for k in j.old_read]
            j.old_fixes = {moved_path(k, src, dst): v for k, v in j.old_fixes.items()}
            if j.runsheet_to:
                j.runsheet_to = moved_path(j.runsheet_to, src, dst)


def _is_inside(path: Path, folder: Path) -> bool:
    """`path` is in `folder` or a folder inside it (the letters' case aside, as Windows has it)."""
    p, f = path.parts, folder.parts
    return len(p) > len(f) and [x.casefold() for x in p[:len(f)]] == [x.casefold() for x in f]


@dataclass
class SpeedAsk:
    """A firm whose speed Generate asks for on a day (speeds_to_ask): the day's job, the firm (Attorney.key() and
    its name), who it ordered pages with ("Smith Law"; "" for a firm that ordered these pages alone, asked as its
    other pages have a speed or are asked about), the speed the question starts from, and the firm's row (to find
    it again should a document rename it while the question is on screen). days: the days the question is for,
    when it is one for several days of the trial ("All 4 days", "6/3/2026, 6/4/2026"; "" = the job's)."""
    job: Job
    key: str
    name: str
    shared_with: str
    speed: str
    attorney: Attorney | None = None
    days: str = ""


def speeds_to_ask(jobs: list[Job], s: Settings) -> list[SpeedAsk]:
    """The firms whose speed must be set before these jobs are billed, as the courthouse has firms of a split
    order commit to one (courthouses.speed_upfront): on each day, the firms of a split order without a speed
    (Job.speeds_needed), and those with a speed on some of their pages but not others, on that day or on another
    day of the case billed with it (invoice_groups: an invoice can't be partly "choose one"). Only firms ticked
    on the day. Each starts from the firm's speed on its other pages of the case, else the agreement form's
    (invoice.default_speed). [] where firms needn't commit."""
    if not courthouses.speed_upfront():
        return []
    out: list[SpeedAsk] = []
    for group_ in invoice_groups(jobs, s):
        known: dict[str, str] = {}  # (the speed each firm has on some day of the case)
        for j in group_:
            for _, keys, speeds in j.runs_ordered():
                for k, sp in zip(keys, speeds):
                    if sp:
                        known.setdefault(k, sp)
        # the firms that will have a speed on some day of the case: those set, and those asked about now (a firm
        # alone on one day and sharing pages on another commits on both)
        pending = set(known) | {k for j in group_ for k in j.speeds_needed(s)}
        for j in group_:
            need = set(j.speeds_needed(s))
            together: dict[str, list[str]] = {}
            for _, keys, speeds in j.runs_ordered():
                for k, sp in zip(keys, speeds):
                    if not sp and k in pending:
                        need.add(k)
                    together.setdefault(k, [])
                    together[k] += [o for o in keys if o != k and o not in together[k]]
            rows = {a.key(): a for a in j.case.attorneys}
            names = {k: a.label() for k, a in rows.items()}
            for k in [k for k in j.ticked_keys() if k in need]:
                out.append(SpeedAsk(j, k, names.get(k, k), ", ".join(names.get(o, o) for o in together.get(k, [])),
                                    known.get(k) or default_speed(j.case, s), rows.get(k)))
    return out


def settle_split_speeds(jobs: list[Job], s: Settings, outputs: list[str] | None = None) -> list[SpeedAsk]:
    """Sets the speeds Generate would ask for (speeds_to_ask) without asking, each to the speed the question
    starts from, for all the firm's pages of the day without one of their own (for fill_jobs, the command line and
    as_billed's copies; the window asks before only with Settings.split_speeds "ask": MainWindow._ask_split_speeds).
    Only when an output to be made asks it (courthouses.asks "speeds"). Returns what was set, for the warnings."""
    if not courthouses.asks(s.outputs if outputs is None else outputs, "speeds"):
        return []
    asked = speeds_to_ask(jobs, s)
    for a in asked:
        a.job.speeds.setdefault(a.key, a.speed)
    return asked


def speed_days(group: list[Job], pool: list[Job] | None = None) -> list[Job]:
    """The days the speeds of an invoice's days are worked out over: them and, unless they are billed already, the
    other days Generate counts (pool: MainWindow._speed_days), each once. (Days billed already show what they were
    billed: a speed set since on a day still to bill isn't theirs.)"""
    more = [] if all(j.invoiced for j in group) else pool or []
    return list({id(j): j for j in [*group, *more]}.values())


def as_billed(group: list[Job], s: Settings, pool: list[Job] | None = None) -> list[Job]:
    """The days of an invoice as Generate bills them, for the prices shown and the invoices held (excerpts.prices,
    bill_sets, output_counts): with Settings.split_speeds "shown", copies with the speeds Generate sets without asking
    (settle_split_speeds: what Who ordered's rows show), in the same order; asked at Generate, the days themselves (a
    speed still to answer is priced as it stands). The days themselves are never changed. pool: the other days
    Generate works the speeds out over (speed_days)."""
    if s.split_speeds == "ask":
        return group
    copies = {id(j): replace(j, case=deepcopy(j.case), speeds=dict(j.speeds), portions=deepcopy(j.portions))
              for j in speed_days(group, pool)}
    settle_split_speeds(list(copies.values()), s, ["invoice"])
    return [copies[id(j)] for j in group]


def _files_in(folder: Path) -> int:
    """How many files are in `folder`, its subfolders' too ("Invoices", "Trial Runs": Settings.folder_for), so a
    case's folder holding only subfolders with nothing in them counts as empty (0 too when it isn't there or can't
    be read)."""
    try:
        return sum(1 for f in folder.rglob("*") if f.is_file()) if folder.is_dir() else 0
    except OSError:
        return 0


def saved_folders(paths: list, s: Settings) -> list[Path]:
    """The folders the files saved are in, each once, as the window names and opens them. With a folder for each
    case (Settings.case_folders), a file in a folder inside its case's own ("...\\712345-2021\\Invoices":
    settings.SUBFOLDERS) counts as in the case's folder, so the files of one case are one folder. A folder of an
    output's own (Settings -> Files and folders -> Folders: "D:\\Billing\\Invoices") is named as it is. A math PDF in its Math
    folder counts as in the folder that one is inside, whichever that is (Settings.folder_for), so the box names,
    and Open folder opens, the folder of the invoices, never the math's."""
    def folder(p: Path) -> Path:
        case = p.parent.parent
        math = is_math_file(p) and p.parent.name.casefold() == SUBFOLDERS["math"].casefold()
        inside = math or (s.case_folders and any(p.parent == case / sub for kind, sub in SUBFOLDERS.items()
                                                 if sub and not s.own_folder(kind)))
        return case if inside else p.parent
    return list(dict.fromkeys(folder(p) for p in map(Path, paths)))


def copy_inputs(job: Job, s: Settings, out_dir: Path | None = None) -> list[Path]:
    """With Settings.save_inputs on, copies the documents the job was made from into the "Inputs" folder beside
    its files (Settings.folder_for "inputs"; `out_dir`: where its files went, default out_dir_for), to look back
    at what a file was made from should it come out wrong: each file as it is, pasted text as "Pasted text.txt"
    and a pasted picture as "Pasted image.jpg". Never twice: a file of the same name and the same content there
    already is left as it is (another beside it gets "(2)", pdfout.unique_path), and a document read from that
    folder, or from where the files went (anywhere in the case's own folder; Save to itself, without case
    folders), isn't copied. Each is copied on
    its own: one that can't be (a full disk) is logged and the others are still copied. Not files Generate made:
    not recorded, nor counted. Returns the copies made."""
    import shutil

    from .pdfout import unique_path
    if not s.save_inputs:
        return []
    out_dir = out_dir if out_dir is not None else out_dir_for(job, s)
    folder = s.folder_for("inputs", out_dir)
    made: list[Path] = []
    for d in job.docs:
        try:
            if d.path:
                src = Path(d.path)
                in_case = s.case_folders and (job.folder or in_case_folder(job, s))  # (out_dir: the case's)
                kept = _is_inside(src, out_dir) if in_case else src.parent == out_dir
                if not src.is_file() or kept or _is_inside(src, folder):
                    continue  # (with the files made already: anywhere in the case's folder, or in Save to; Inputs)
                target, data = folder / src.name, None
            elif d.ing.kind == "image" and d.ing.images:
                target, data = folder / "Pasted image.jpg", d.ing.images[0]
            elif d.ing.text.strip():
                target, data = folder / "Pasted text.txt", d.ing.text.encode("utf-8")
            else:
                continue
            if _same_file(target, src if data is None else data):
                continue
            folder.mkdir(parents=True, exist_ok=True)
            target = unique_path(target)
            if data is None:
                shutil.copy2(src, target)
            else:
                target.write_bytes(data)
            made.append(target)
        except OSError as e:
            log_error("could not copy a document read into the Inputs folder", e)
    return made


def _same_file(target: Path, what: Path | bytes) -> bool:
    """`target` (or one beside it, "name (2).pdf") is there with the same content as the file or bytes `what`."""
    data = what if isinstance(what, bytes) else None
    size = len(data) if data is not None else what.stat().st_size
    for i in range(1, 1000):
        p = target if i == 1 else target.with_name(f"{target.stem} ({i}){target.suffix}")
        if not p.exists():
            return False
        if p.is_file() and p.stat().st_size == size and \
                p.read_bytes() == (data if data is not None else what.read_bytes()):
            return True
    return False


def input_folders(job: Job) -> list[Path]:
    """The folders of the job's documents (a run sheet may be kept next to the transcripts)."""
    return list(dict.fromkeys(Path(d.path).parent for d in job.docs if d.path))


def _first_day(job: Job) -> tuple:
    """The job's earliest date as a sort key; undated jobs last."""
    days = sorted((d for _, _, d in find_dates(job.case.get("dates"))), key=_date_key)
    return _date_key(days[0]) if days else (9999,)


def trial_days(job: Job, jobs: list[Job]) -> list[Job]:
    """The days of job's trial among `jobs`: every job of the same case (the same index number, or a matching
    caption, as invoice_groups joins them), earliest day first. job itself is always among them, even when it has
    no index number or caption yet to match."""
    i = ident(job.case)
    days = sorted([j for j in jobs if j is job or (i and same_case(i, ident(j.case)))], key=_first_day)
    return days if any(j is job for j in days) else days + [job]


def takes_of(days: list[Job], s: Settings) -> list:
    """Who transcribed what on these days: the takes of every transcript of each, as the run sheet has them
    (Job.runsheet_opts: runsheet.Row, a reporter's run of pages each), earliest day first and in the order of the
    pages (runsheet.page_order: a day's transcripts by the first number read in each, each whole), each reporter
    named alike on every day (runsheet.name_rows). Days of several cases: a case's takes of a day together, each
    row naming its case (Row.case, the short caption), as two cases heard the same day would mix by page number."""
    cases: list[Ident] = []
    rows = []
    for j in days:
        n = next((i for i, c in enumerate(cases) if same_case(c, ident(j.case))), None)
        if n is None:
            n = len(cases)
            cases.append(ident(j.case))
        rows += [(n, j, r) for r in j.runsheet_opts(s).rows]
    order = page_order([r for _, _, r in rows])
    rows.sort(key=lambda x: (x[2].day or date.max, x[0], order(x[2])))
    if len(cases) > 1:
        for _, j, r in rows:
            r.case = short_caption(j.case.get("case_name"), 24) or j.title()
    out = [r for _, _, r in rows]
    name_rows(out)
    return out


_INVOICE_SETS = itertools.count(1)


def new_invoice_set() -> int:
    """A number of its own for the days one invoice bills (Job.invoice_set). Counted from 1 at each start: it is
    not kept with the records, only told apart while the app runs."""
    return next(_INVOICE_SETS)


def bill_sets(jobs: list[Job], s: Settings) -> tuple[list[list[Job]], list[Job]]:
    """The invoices these days come to (the days ticked in the window, whose cards show them so: the user,
    2026-10-23), each a list of the days it bills, earliest invoice first: those Generate all would make
    (invoice_groups of the days not invoiced yet and not held), and those made already, each with the days it
    billed (Job.invoice_set; a day of it not among `jobs` is left out of it). Days with no pages to bill are in
    none. Second, the days not invoiced yet whose invoice is held (Job.invoice_hold), as Generate bills them
    (as_billed: a speed it sets can be what holds one: a third on the same pages, or firms at different speeds with
    parties not named): Generate all makes none for them until it is checked."""
    days = [j for j in jobs if j.invoice_pages()]
    due = [j for j in days if not j.invoiced]
    held = [j for j, b in zip(due, as_billed(due, s)) if b.invoice_hold()]
    sets = invoice_groups([j for j in due if not any(j is h for h in held)], s)
    billed: dict[int, list[Job]] = {}
    for j in days:
        if j.invoiced:  # (no number: invoiced on its own)
            billed.setdefault(j.invoice_set or -id(j), []).append(j)
    sets += [sorted(g, key=_first_day) for g in billed.values()]
    sets.sort(key=lambda g: _first_day(g[0]))
    return sets, held


def trial_marks(job: Job, jobs: list[Job]) -> dict:
    """The marks of the firms of job's trial (firm_marks: each firm a colour of its side's), by Attorney.key():
    given over the attorneys of all its days among `jobs` (trial_days), earliest day first, so a firm keeps its
    mark whichever day is shown."""
    from .firm_marks import mark_of, marks
    attorneys = [a for j in trial_days(job, jobs) for a in j.case.attorneys]
    given = marks(attorneys)
    out: dict = {}
    for a in attorneys:  # (the first mark of an entry: one key is one firm, firm_id)
        if (m := mark_of(a, given)) is not None:
            out.setdefault(a.key(), m)
    return out


def invoice_groups(jobs: list[Job], s: Settings) -> list[list[Job]]:
    """The jobs that share an invoice, earliest day first. With Settings.invoice_joint, every day of one case
    (the same index number, or a matching caption); otherwise each job alone. Jobs with no pages to bill (no
    transcript and no pages typed, or the Pages field says 0: Job.invoice_pages) have no invoice and are left
    out."""
    billable = [j for j in jobs if j.invoice_pages()]
    if not s.invoice_joint:
        return [[j] for j in billable]
    groups: list[list[Job]] = []
    for job in billable:
        i = ident(job.case)
        home = next((g for g in groups if i and any(same_case(i, ident(k.case)) for k in g)), None) if i else None
        if home is None:
            groups.append([job])
        else:
            home.append(job)
    for g in groups:
        g.sort(key=_first_day)
    return groups


def firm_questions(jobs: list[Job]) -> list[tuple[Attorney, Attorney]]:
    """The rows of these jobs (the days of a case) that may be one firm or attorney, but it isn't sure
    (extract_regex.maybe_same_entry: 'Smith Law' and 'Smith Law Group', 'Mr. Smith' and Dana Smith of Smith
    Law): the user is asked (the Who ordered card, and Generate). Each pair once; placeholders are left out."""
    rows = [a for j in jobs for a in j.case.attorneys if not a.is_placeholder() and a.key()]
    out: list[tuple[Attorney, Attorney]] = []
    seen: set[frozenset] = set()
    for i, a in enumerate(rows):
        for b in rows[i + 1:]:
            pair = frozenset((a.key(), b.key()))
            if len(pair) == 2 and pair not in seen and maybe_same_entry(a, b):
                seen.add(pair)
                out.append((a, b))
    return out


def join_entries(jobs: list[Job], a: Attorney, b: Attorney) -> None:
    """The user said a and b are one firm or attorney (and the answer is in extract_regex's answers, so
    same_entry says so from now on): on each of these days their rows become one (merge_entry: the first kept,
    ticked when either was), and its Excerpts... rows and the attorneys already invoiced follow the row kept;
    the days of a case then name it alike (same_entries)."""
    keys = {a.key(), b.key()}
    days = [(j, [x for x in j.case.attorneys if x.key() in keys]) for j in jobs]
    found = [x for _, rows in days for x in rows]
    if not found:
        return
    whole = deepcopy(found[0])  # the entry as all the days name it together
    for x in found[1:]:
        merge_entry(whole, x)
    for j, rows in days:
        if not rows:
            continue
        keep, old = rows[0], [x.key() for x in rows]
        for x in rows[1:]:
            merge_entry(keep, x)
        j.case.attorneys = [x for x in j.case.attorneys if not any(x is y for y in rows[1:])]
        # one key on every day: the firm, or without one the attorney's name ('Mr. Smith' on one day and 'Dana
        # Smith' on another, which same_entries leaves apart, as neither has a firm)
        if whole.firm:
            keep.firm = whole.firm
        else:
            keep.name = whole.name
        for k in dict.fromkeys(old):
            if k != keep.key():
                j.rename_in_portions(k, keep.key())
    if len(jobs) > 1:
        same_entries(jobs)


def same_entries(group: list[Job]) -> None:
    """The same firm or attorney on several days of a case is one entry, with one Attorney.key() on every day
    (the days' invoices, agreements and Excerpts... rows name it by its key): a row of one day that is another
    day's firm written without it ('Dana Smith' when a day's title page says 'Dana Smith' of 'Smith Law'), or
    with its name spelled otherwise ('Smith Law' and 'Smith Law Firm, PLLC'), gets that firm, spelled as on the
    first day that has it (with its address when the row has none), and its Excerpts... rows follow the new key."""
    rows = [(j, a) for j in group for a in j.case.attorneys if not a.is_placeholder() and a.key()]
    for i, (j, a) in enumerate(rows):
        at, home = next(((n, b) for n, (k, b) in enumerate(rows) if k is not j and b.firm and b.key() != a.key()
                         and same_entry(a, b)), (None, None))
        if home is None or (a.firm and at > i):
            continue  # (a firm spelled two ways keeps the spelling of the first day that has it)
        old = a.key()
        a.firm, a.address = home.firm, a.address or home.address
        if a.key() != old:
            j.rename_in_portions(old, a.key())


def group_attorneys(group: list[Job]) -> list[Attorney]:
    """The attorneys ticked on any day of the group who get an invoice, each once (see
    CaseInfo.invoice_orderers: no placeholders or blank rows; the same firm on two days is one, see
    same_entries)."""
    if len(group) > 1:
        same_entries(group)
    out, seen = [], set()
    for job in group:
        for a in job.case.invoice_orderers():
            if a is not None and a.key() not in seen:
                seen.add(a.key())
                out.append(a)
    return out


# ------------------------------------------------------------ who ordered a trial (the Who ordered card)

def trials(jobs: list[Job]) -> list[list[Job]]:
    """The jobs of each case among `jobs` (the same index number, or a matching caption, as trial_days joins
    them), each earliest day first; a job nothing says the case of is a trial of its own. Unlike invoice_groups,
    days with nothing to bill are in it too: who ordered is the same for every day of a trial."""
    out: list[list[Job]] = []
    for job in jobs:
        i = ident(job.case)
        home = next((g for g in out if any(same_case(i, ident(k.case)) for k in g)), None) if i else None
        if home is None:
            out.append([job])
        else:
            home.append(job)
    for g in out:
        g.sort(key=_first_day)
    return out


def standing(days: list[Job], key: str) -> bool:
    """Firm `key` orders the whole of these days (a trial's), days read later too: no day of them says it doesn't
    (Job.not_ordered). Its ticks are then spread to every day (spread_orders); a firm that orders some days only
    (said in Who ordered or Excerpts...) keeps the days it was ticked on."""
    return not any(key in j.not_ordered for j in days)


def trial_speeds(days: list[Job]) -> dict[str, str]:
    """Each firm's speed for all its pages of a day of these (a trial's) still to bill that it is ticked on: the
    speed a day it is ticked on without one gets (spread_orders, order_firm). Not an invoiced day's (the speed it
    was billed at: "They choose" chosen since is every day's still to bill, set_firm_speed)."""
    known: dict[str, str] = {}
    for j in days:
        if j.invoiced:
            continue
        ticked = set(j.ticked_keys())
        for k, sp in j.speeds.items():
            if sp and k in ticked:
                known.setdefault(k, sp)
    return known


def spread_orders(days: list[Job], s: Settings) -> bool:
    """A trial's days (trials) kept to what a tick in Who ordered means with Settings.trial_orders "trial": a firm
    ticked on a day of it that orders the whole trial (standing: no day says it doesn't) is ticked on every day,
    days read later too, as a standing order (the user, 2026-10-24: "most common that one or more sides order the
    entire trial"). On each day not invoiced yet (an invoiced day stays as it was billed) the firm is ticked, its
    row added when the day's documents don't name it (as the first day that ticks it has it), ordering the whole
    day when the day is in runs (Excerpts...), at the speed it has on another day when it has none on this one;
    and a speed chosen for the trial's agreement forms (the Speed box, by the user) is every day's. A day changed
    is the user's (Job.att_touched: a merge keeps its ticks). Returns True when a day changed. Nothing changes
    with "day", or for a single day."""
    if s.trial_orders != "trial" or len(days) < 2:
        return False
    same_entries(days)  # (one key for a firm on every day, before they are compared)
    rows: dict[str, Attorney] = {}
    for j in days:
        for a in j.case.attorneys:
            if a.checked and not a.is_placeholder() and a.key() and standing(days, a.key()):
                rows.setdefault(a.key(), a)
    known = trial_speeds(days)
    # (the forms' speed the user chose for the days still to bill: an invoiced day's may be one chosen before, or
    # put back with ↺ since)
    chosen = next((j.case.fields["delivery"] for j in days if not j.invoiced
                   and j.case.fields["delivery"].source == SRC_USER and j.case.get("delivery")), None)
    changed = False
    for j in [j for j in days if not j.invoiced]:
        mine: dict[str, Attorney] = {}
        for a in j.case.attorneys:
            mine.setdefault(a.key(), a)
        ticked = False
        for k, a in rows.items():
            b = mine.get(k)
            if b is not None and b.checked:
                # ordering already: its runs as they are, at the firm's speed when the day has none (a day read
                # later that its document ticks the firm on)
                if known.get(k) and not j.has_speed(k):
                    j.speeds[k] = known[k]
                    ticked = True
                continue
            if b is None:
                j.case.attorneys.append(replace(a, checked=True))
            else:
                b.checked = True
            if j.portions is not None:  # (every run of the day: the firm orders the whole trial)
                j.portions = [portion_row(last, keys if k in keys else
                                          [x for x in keys if x != ORDERED_BY_NOBODY] + [k], more[0] if more else None)
                              for last, keys, *more in j.portions]
            if known.get(k) and not j.has_speed(k):
                j.speeds[k] = known[k]
            ticked = True
        if ticked:
            j.att_touched = True
            j.refresh_copies(s)
        if chosen is not None and j.case.fields["delivery"].source != SRC_USER:
            j.case.fields["delivery"] = FieldState(chosen.value, SRC_USER, 1.0, [chosen.value])
            refresh_rate(j.case, s)
            if s.fill_delivery_date:
                refresh_delivery_date(j.case, s)
            ticked = True
        changed |= ticked
    return changed


def spread_all(jobs: list[Job], s: Settings) -> bool:
    """spread_orders over every trial among `jobs` (trials). True when a day changed."""
    changed = False
    for t in trials(jobs):
        changed |= spread_orders(t, s)
    return changed


def pin_orders(days: list[Job], firms: list[Attorney]) -> None:
    """The days of a trial as a table of days and firms says them (the Excerpts... window, where a firm is
    ticked day by day): a firm of `firms` not ticked on a day doesn't order that day (Job.not_ordered), one ticked
    does, so a firm ticked on some days only isn't spread to the others (spread_orders). Invoiced days stay as
    they are."""
    for j in days:
        if j.invoiced:
            continue
        ticked = set(j.ticked_keys())
        keys = {a.key() for a in firms if a.key()}
        j.not_ordered = (j.not_ordered | (keys - ticked)) - ticked


def order_firm(days: list[Job], key: str, whole: bool, shown: Job | None = None) -> None:
    """Who ordered's What for firm `key` on a trial's days not invoiced yet: the whole trial (whole: ticked on
    every day, its row added where a day doesn't name it, ordering every run, none of them saying it doesn't), or
    only the day shown (ticked there, not on the others, which then say it doesn't: Job.not_ordered, and their
    Excerpts... runs leave it out: drop_from_runs). A day it is ticked on without a speed gets the one it has on
    another day (trial_speeds). The days changed are the user's (Job.att_touched)."""
    model = next((a for j in days for a in j.case.attorneys if a.key() == key), None)
    if model is None:
        return
    speed = trial_speeds(days).get(key, "")
    for j in days:
        if j.invoiced and j is not shown:
            continue
        on = whole or j is shown
        rows = [a for a in j.case.attorneys if a.key() == key]
        if on and not rows:
            j.case.attorneys.append(replace(model, checked=True))
        for a in rows:
            a.checked = on
        if on:
            j.not_ordered.discard(key)
            if j.portions is not None:
                j.portions = [portion_row(last, keys if key in keys else
                                          [x for x in keys if x != ORDERED_BY_NOBODY] + [key],
                                          more[0] if more else None)
                              for last, keys, *more in j.portions]
            if speed and not j.has_speed(key):
                j.speeds[key] = speed
        else:
            j.not_ordered.add(key)
            drop_from_runs(j, key)
        j.att_touched = True


def drop_from_runs(job: Job, key: str) -> None:
    """Firm `key` no longer orders the day: its Excerpts... runs leave it out (a run left without a firm is
    nobody's), so they still fit the ticks (Job.portions_problem would hold the day's invoice otherwise)."""
    if job.portions is None:
        return
    job.portions = [portion_row(last, [k for k in keys if k != key] or [ORDERED_BY_NOBODY],
                                {k: v for k, v in more[0].items() if k != key} if more and more[0] else None)
                    for last, keys, *more in job.portions]


def tick_firm(days: list[Job], key: str, on: bool, s: Settings, shown: Job | None = None) -> None:
    """A firm ticked or unticked in Who ordered: with Settings.trial_orders "trial", for the whole trial (ticked on
    every day, as order_firm; unticked on every day not invoiced yet, none of them then saying it doesn't, so a
    tick later is the whole trial again, its Excerpts... runs leaving it out); with "day", on the day shown alone
    (its row added, as another day has it, when the day doesn't name the firm). Day by day, the days it isn't
    ticked on say it doesn't order them (Job.not_ordered), so a switch to "trial" keeps the days picked."""
    if s.trial_orders != "trial" or len(days) < 2:
        model = next((a for j in days for a in j.case.attorneys if a.key() == key), None)
        for j in [shown] if shown is not None else days:
            rows = [a for a in j.case.attorneys if a.key() == key]
            if on and not rows and model is not None:
                j.case.attorneys.append(replace(model, checked=True))
            for a in rows:
                a.checked = on
            if on:
                j.not_ordered.discard(key)
            else:
                j.not_ordered.add(key)
            j.att_touched = True
        if on and shown is not None:
            for j in days:
                if j is not shown and not j.invoiced and key not in j.ticked_keys():
                    j.not_ordered.add(key)
        return
    if on:
        order_firm(days, key, True, shown)
        return
    # (an invoiced day ordered by it stays so: the days unticked then say it doesn't order them, or that day's tick
    # would spread back to them)
    billed = any(j.invoiced and j is not shown and key in j.ticked_keys() for j in days)
    for j in days:
        if j.invoiced and j is not shown:
            continue
        for a in j.case.attorneys:
            if a.key() == key:
                a.checked = False
        if billed:
            j.not_ordered.add(key)
        else:
            j.not_ordered.discard(key)
        drop_from_runs(j, key)
        j.att_touched = True


@dataclass
class TrialOrder:
    """What firm `key` orders of a trial's days (order_of), for its row in Who ordered: the days it orders every
    page of, those it orders some of (runs, set in Excerpts...), and the pages of them billed (yours, or Whose
    pages... says whose) of the pages ordered."""
    key: str
    days: list[Job]  # the days counted (those ticked in the job list)
    whole: list[Job] = field(default_factory=list)
    part: list[Job] = field(default_factory=list)
    billed: int = 0
    pages: int = 0

    @property
    def kind(self) -> str:
        """"whole" (every page of every day), "none" (no day), or "some"."""
        if not self.whole and not self.part:
            return "none"
        return "whole" if len(self.whole) == len(self.days) else "some"

    def words(self) -> str:
        """The order in a few words, for its What box: "The whole trial (4 days)", "The whole day", "6/2/2026 and
        6/4/2026", "6/2/2026, part of 6/3/2026", "Part of the day"; "" for none."""
        kind = self.kind
        if kind == "none":
            return ""
        if len(self.days) == 1:
            return "The whole day" if kind == "whole" else "Part of the day"
        if kind == "whole":
            return f"The whole trial ({len(self.days)} days)"
        dates = [j.case.get("dates") or j.title() for j in self.whole]
        dates += [f"part of {j.case.get('dates') or j.title()}" for j in self.part]
        return dates[0] if len(dates) == 1 else ", ".join(dates[:-1]) + " and " + dates[-1]


def order_of(days: list[Job], key: str) -> TrialOrder:
    """What firm `key` orders of these days (a trial's, those ticked in the job list): a day it is ticked on is
    whole unless its runs (Excerpts...) leave it pages it didn't order; a day whose invoice waits for a choice
    (Job.invoice_hold) counts by its tick, without pages."""
    out = TrialOrder(key, list(days))
    for j in days:
        if key not in j.ticked_keys():
            continue
        rows = j.valid_portions()
        mine = [keys for _, keys, *_ in rows or []]
        if rows and not all(key in keys for keys in mine):
            if any(key in keys for keys in mine):
                out.part.append(j)
            continue
        out.whole.append(j)
    for j in out.whole + out.part:
        for line in j.order_lines():
            if line.key == key and not line.note:
                out.billed += line.billed
                out.pages += sum(b - a + 1 for a, b in line.spans) if line.spans else line.pages
    return out


@dataclass
class ShownSpeed:
    """The speed a firm's row in Who ordered says it is billed at (speed_shown): `speed`, and how: "set" (chosen for
    it), "billed" (none chosen, but it orders pages with another firm, so it commits to one: the one Generate sets
    without asking, settle_split_speeds), "several" (different speeds on its days or runs, set in Excerpts...;
    speed ""), "choose" (it orders alone: it chooses from its invoice, the speeds offered; speed ""), or "none"
    (it orders nothing; speed "")."""
    speed: str
    kind: str


def speed_shown(days: list[Job], key: str, s: Settings) -> ShownSpeed:
    """What firm `key` is billed at on these days (a trial's not invoiced yet), worked out as Generate bills it:
    each of its runs at the speed set for it, else at the speed settle_split_speeds would set it to (the speed
    Generate's question starts from, speeds_to_ask), else chosen on its invoice. The same speed on all its runs
    (speed_key: "Expedite" is "Expedited") is that speed; different ones are "several"."""
    found: list[tuple[Job, str]] = []
    for j in days:
        for _, keys, speeds in j.runs_ordered():
            found += [(j, sp) for k, sp in zip(keys, speeds) if k == key]
    if not found:
        return ShownSpeed("", "none")
    asked = {id(a.job): a.speed for a in speeds_to_ask(days, s) if a.key == key}
    billed = [(sp, "set") if sp else (asked[id(j)], "billed") if id(j) in asked else ("", "choose")
              for j, sp in found]
    kinds = list(dict.fromkeys(speed_key(sp) if sp else "" for sp, _ in billed))
    if len(kinds) > 1:
        return ShownSpeed("", "several")
    sp = billed[0][0]
    if not sp:
        return ShownSpeed("", "choose")
    return ShownSpeed(sp, "set" if all(how == "set" for _, how in billed) else "billed")


def set_firm_speed(days: list[Job], key: str, speed: str) -> None:
    """A firm's speed chosen in Who ordered: for all its pages of every day of the trial not invoiced yet
    (Job.set_speed: its runs' own speeds are cleared), those it doesn't order now that keep a speed of it too (it
    is the firm's again when it orders them again). "" = none (it chooses from its invoice)."""
    for j in days:
        if not j.invoiced and (key in j.ticked_keys() or j.has_speed(key)):
            j.set_speed(key, speed)


def joint_invoice(group: list[Job]) -> tuple[CaseInfo, InvoiceOpts]:
    """The case and choices for one invoice covering a group of days (see invoice_groups): the first day's
    case with every date and every attorney ticked on any day, the pages of each day and who ordered them
    (each attorney's invoice then bills only its own days and pages, see invoice.firm_invoices). Each of the
    Peripherals, the granular detail shown and the parties comes from the earliest day that has one of its own, so a
    choice isn't lost when an earlier day joins the group; the granular detail is on when any day has it on."""
    first = group[0]
    if len(group) == 1:
        return first.case, first.invoice_opts()
    same_entries(group)  # (before the days' orders are read: their keys may change)
    case = deepcopy(first.case)
    days = [d for job in group for d in job.invoice_days()]
    case.set("dates", ", ".join(day for day, _ in days if day), case.fields["dates"].source)
    case.attorneys = [deepcopy(a) for a in group_attorneys(group)]
    opts = first.invoice_opts()
    opts.days, opts.pages = days, sum(n for _, n in days)
    opts.orders = [o for job in group for o in job.invoice_orders()]
    # (the user's own pages: fewer than those billed on a day whose transcripts are billed whole, DayOrder.mine)
    opts.my_pages = sum(o.pages if o.mine is None else o.mine for o in opts.orders)
    opts.billed_whole = any(o.mine is not None for o in opts.orders)
    opts.total_pages = sum(j.transcript_pages() for j in group)
    opts.reporters = reporters_text(day_reporters(opts.orders))
    opts.typed = any(j.pages_typed() for j in group)

    def own(name: str):
        """The job choice `name` of the earliest day that has one (None: none has, as Settings say)."""
        return next((getattr(j, name) for j in group if getattr(j, name) is not None), None)

    opts.email, opts.index, opts.show = own("invoice_email"), own("invoice_index"), own("invoice_show")
    opts.detail = any(j.invoice_detail for j in group)  # ticked on any day of the invoice
    # (a day billed already: its rule; else an earlier invoice of the trial's)
    opts.split_rule = (next((j.split_rule for j in group if j.split_rule), "")
                       or next((j.trial_rule for j in group if j.trial_rule), ""))
    opts.parties = next((j.parties for j in group if j.parties), 0) or max(1, len(case.attorneys))
    # an attorney whose invoice for these days a stopped run made already (on every one of them) isn't billed
    # again; when a day was added since, it is, as its invoice now covers that day too
    opts.skip = [k for k in first.billed_keys() if all(k in j.billed_keys() for j in group)]
    return case, opts


def fill_jobs(jobs: list[Job], s: Settings, progress: Progress | None = None,
              batch: list[Job] | None = None, outputs: list[str] | None = None, ledger=None,
              math: list | None = None, day: date | None = None, folders_chosen: bool = False) -> list[Path]:
    """Makes the outputs (default: Settings.outputs) of every job; problems are recorded in job.error
    instead of stopping the batch. A job without a transcript gets no run sheet, nor an invoice unless its pages
    were typed in (noted in job.error).
    A job already invoiced (Job.invoiced) is not billed again, nor an attorney a stopped run invoiced already
    (Job.invoiced_keys). A job whose invoice is held (Job.invoice_hold: Excerpts... rows to check, whose pages
    to bill, speeds or Parties to check) gets no invoice, nor the days of a case with a day nobody is ticked on
    (group_problem): their errors say so. Each reporter Whose pages... bills gets their own invoices
    (joint_invoice_sets). An invoice is priced by the split rule its job was billed by before, else by the one
    its trial's first invoice was (trial_split_rules, read from `ledger` as the run goes), else as Settings say,
    and the job keeps it (Job.settle_split_rule) once an invoice of it is made. `batch` is the whole batch when
    only some of its jobs are filled: jobs for several days of one case get the date in their file names.
    ledger: the records to number and enter the invoices in
    (default: the user's; the preview's own copy, see Ledger.preview_copy); math: gets (FirmInvoice, number) of
    each invoice made (see generate).
    The days of a case that share an invoice get their agreements and MOFR once for all of them (form_groups,
    case_forms; made after the days' own files, each listed under the days it covers): a day that is not among
    `jobs` is not on them.
    A day made before (Job.made: the window gives it to Generate all only while its invoice is still to make)
    gets its invoice alone, with its case's other days as invoice_groups says: its other files were made already.
    The days of a case are one piece of work (case_units): its run sheet is written first, with the takes of
    all its days in one go (never a run sheet with a day missing), and when a file of it can't be written (the
    run sheet open in Excel) nothing more is made for any of its days, whose errors say why (HELD): they are
    done again together.
    The outputs are the courthouse's (courthouses.OutputSpec): one of group "form" is made once for a trial as
    the agreements are (trial_forms), and any other ("doc") with each day's own files, through generate. The
    run sheet and the joint invoice have phases of their own here (named "runsheet" and "invoice"): another
    output of group "sheet" or "billing" needs work in this function.
    Each case's files go into its own folder (Settings.case_folders, out_dir_for); the run sheet of several days,
    the trial forms and a joint invoice into the first day's. A job without its folder chosen gets it here,
    without a question (settle_case_folders: the window asks before), and so do the firms of a split order without
    a speed (settle_split_speeds: the speed the question would start from); a case's folder named for fewer days
    is renamed first (move_case_folders). folders_chosen: the window chose and renamed them before (MainWindow:
    one it couldn't rename keeps its name until the next Generate, as it told the user), so nothing is chosen or
    renamed here. Each day's documents are copied beside its files at the end when Settings.save_inputs says so
    (copy_inputs).
    Every file is dated `day` (default: today, or the next business day as Settings -> Dates says,
    workdays.document_day, worked out once as the run starts). Before anything is made, each job's date of
    agreement filled in by default becomes that day and its delivery date not typed is counted again
    (merge.refresh_dates: the jobs given are changed)."""
    from .workdays import document_day
    day = day or document_day(s).day
    for job in jobs:
        refresh_dates(job.case, s, day)
    outputs = list(s.outputs if outputs is None else outputs)
    ledger = ledger or ledger_for(s)
    if not folders_chosen:
        settle_case_folders(jobs, s, outputs, batch or jobs, ledger)
        move_case_folders(jobs, s, ledger, batch or jobs)  # (one that can't be renamed is logged, saved in as it is)
    settle_split_speeds([j for j in jobs if not j.invoiced], s, outputs)  # (one billed already gives no speed: speed_days)
    names = [j.name_key() for j in batch or jobs]
    unchecked = {id(j) for j in jobs if j.invoice_hold()} if "invoice" in outputs else set()
    to_bill = [j for j in jobs if not j.invoiced and id(j) not in unchecked]
    joint = [g for g in invoice_groups(to_bill, s) if len(g) > 1] if "invoice" in outputs else []
    in_joint = {id(j) for g in joint for j in g}  # these days are billed together, after the loop
    # the days whose agreements and MOFR are made once for all of them (form_groups), after the loop too
    forms = trial_forms()
    fresh = [j for j in jobs if not j.made]  # (a made day is here for its invoice only)
    trials = form_groups(fresh, s) if set(forms) & set(outputs) else []
    in_trial = {id(j) for g in trials for j in g}
    sheets = sheet_units(fresh, outputs, s)
    unit_of = case_units(jobs, sheets + trials + joint)
    stopped: dict[int, str] = {}  # case unit -> why nothing more is made for its days
    failed: set[int] = set()   # id(job) of the day a held case's problem happened on (its own error says it)
    steps = len(sheets) + len(jobs) + len(trials) + len(joint)
    done: list[Path] = []
    started: list[Path] = []  # run sheets started by this batch: the other days of the trial go on them too
    sheet_of: dict[int, RunSheetOpts] = {}  # id(job) -> the run sheet its takes went on
    # each run sheet written: its case and the case of each of its days (its Who Ordered tab, at the end)
    sheet_cases: dict[Path, tuple[CaseInfo, list[CaseInfo]]] = {}
    for k, unit in enumerate(sheets):  # first: a run sheet open in Excel then stops its case before anything
        if progress:
            progress(k, steps, f"Run sheet for {unit[0].title()}")
        if unit_of[id(unit[0])] in stopped:  # (another run sheet of its case couldn't be saved)
            continue
        sheet = unit_sheet(unit, s, started)
        try:
            made = generate(unit_case(unit), s, out_dir_for(unit[0], s), ["runsheet"], None, ledger,
                            runsheet=sheet, folders=[f for j in unit for f in input_folders(j)],
                            origin=job_origin(unit[0]) if len(unit) == 1 else joint_origin(unit), day=day)
        except Exception as e:
            stopped[unit_of[id(unit[0])]] = _held_note(unit[0] if len(unit) == 1 else None, e, "the run sheet")
            log_error("could not add the takes to the run sheet", e)
            continue
        for j in unit:
            sheet_of[id(j)] = sheet
            j.saved = list(made)  # (left out when it had every take already)
        if sheet.path:
            case, named = sheet_cases.get(sheet.path, (unit_case(unit), []))
            sheet_cases[sheet.path] = case, named + [j.case for j in unit]
        done += [p for p in made if p not in done]
        if sheet.created and sheet.path and sheet.path not in started:
            started.append(sheet.path)
    for i, job in enumerate(jobs):
        if progress:
            progress(len(sheets) + i, steps, job.title())
        unit = unit_of[id(job)]
        if unit in stopped:  # its run sheet, or another day of its case, couldn't be saved
            continue
        sheet = sheet_of.get(id(job))
        keys: list[str] = []  # the attorneys invoiced for this job by generate
        rule_was = job.split_rule  # (put back when no invoice comes of it: billed by nothing yet)
        try:
            want = [o for o in job.makeable(outputs) if not job.made or o == "invoice"]
            billed_elsewhere = job.invoiced or id(job) in in_joint  # billed before, or on the joint invoice
            unchecked_here = id(job) in unchecked and "invoice" in want and not billed_elsewhere
            if billed_elsewhere or unchecked_here:
                want = [o for o in want if o != "invoice"]
            if id(job) in in_trial:  # its agreements and MOFR cover the other days of the case too
                want = [o for o in want if o not in forms]
            job.refresh_copies(s)  # (the parties as they are now, whatever changed the ticks)
            ran_sheet = "runsheet" in want  # (written above, for its case)
            want = [o for o in want if o != "runsheet"]
            origin = job_origin(job)  # (the other files' record: billed by nothing yet should the invoice fail)
            if "invoice" in want:  # (billed this way now, and so again: Job.split_rule; as its trial was before)
                note_trial_rules([job], trial_split_rules(ledger))
                job.settle_split_rule(s)
            sheet_made = list(job.saved) if ran_sheet else []
            job.saved = sheet_made + [
                p for p in generate(job.case, s, out_dir_for(job, s), want, job.invoice_sets(), ledger,
                                    dated=names.count(job.name_key()) > 1, folders=input_folders(job),
                                    invoiced=keys, origin=origin, math=math, ordered=job.ordered_pages(),
                                    speeds=job.ordered_speeds(), day=day, invoice_origin=job_origin(job))
                if p not in sheet_made] if want else sheet_made
            if "invoice" in want:  # (billed alone: an invoice of its own)
                job.invoiced, job.invoice_set = True, new_invoice_set()
            left_out = [o for o in outputs if o not in want and not job.unneeded(o)
                        and not (job.made and o != "invoice")
                        and not (o == "runsheet" and ran_sheet)
                        and not (o == "invoice" and (billed_elsewhere or unchecked_here))
                        and not (o in forms and id(job) in in_trial)]
            why: dict[str, list[str]] = {}  # the outputs left out by reason ("no invoice or run sheet: ...")
            for o in left_out:
                why.setdefault(job.left_out_reason(o), []).append(OUTPUTS[o].lower())
            problems = [f"no {' or '.join(kinds)}: {reason}" for reason, kinds in why.items()]
            if unchecked_here and job.portions_problem():
                problems.append(f"{NOT_INVOICED} check Who ordered which pages… for "
                                f"{job.case.get('dates') or job.title()}")
            elif unchecked_here and job.ownership_problem():
                problems.append(f"{NOT_INVOICED} choose under Whose pages… ({job.ownership_problem()})")
            elif unchecked_here:  # (speeds to check, speed_problems, or parties not named, unnamed_problem)
                held = job.invoice_hold()
                problems.append(f"{NOT_INVOICED} {held[:1].lower()}{held[1:]}")
            job.error = "; ".join(problems)
            done += [p for p in job.saved if p not in done]  # one run sheet takes several days
        except Exception as e:
            job.saved = (list(job.saved) if sheet else []) + list(getattr(e, "made", []))  # made before it
            job.error = f"{type(e).__name__}: {e}"
            if keys:  # some attorneys' invoices were made: the next run leaves them out
                job.invoiced_keys = list(dict.fromkeys(job.invoiced_keys + keys))
            done += [p for p in job.saved if p not in done]  # one run sheet takes several days
            log_error("could not save the forms of a job", e)
            if len([j for j in jobs if unit_of[id(j)] == unit]) > 1:  # the other days of its case wait for it
                stopped[unit] = _held_note(job, e)
                failed.add(id(job))
        if not keys:
            job.split_rule = rule_was
    for k, g in enumerate(trials):  # one agreement per attorney and one MOFR for all the days of a case
        if progress:
            progress(len(sheets) + len(jobs) + k, steps, f"Forms for {g[0].title()}")
        if unit_of[id(g[0])] in stopped:
            continue
        forms: list[tuple[CaseForm, list[Job]]] = []
        try:
            forms = case_forms(g, s, outputs, day)
            made = make_forms([f for f, _ in forms], s, out_dir_for(g[0], s), ledger,
                              origin=joint_origin(g), day=day)
            problem = ""
        except Exception as e:
            made = list(getattr(e, "made", []))
            problem = f"{type(e).__name__}: {e}"  # every day of it says so
            log_error("could not make the forms for several days of a case", e)
            stopped[unit_of[id(g[0])]] = _held_note(None, e, "a minute agreement or the MOFR")
        for (_, covered), path in zip(forms, made):  # each form is listed under the days it covers
            for job in covered:
                if path not in job.saved:
                    job.saved.append(path)
        if problem:
            for job in g:
                job.error = "; ".join(x for x in (job.error, problem) if x)
        done += [p for p in made if p not in done]
    for k, g in enumerate(joint):  # one invoice for all the days of a case
        first = g[0]
        if progress:
            progress(len(sheets) + len(jobs) + len(trials) + k, steps, f"Invoice for {first.title()}")
        if unit_of[id(first)] in stopped:
            continue
        keys = []  # the attorneys invoiced
        held = group_problem(g)
        if held:  # a day with nobody ticked: no invoice until it says who ordered it
            for job in g:
                job.error = "; ".join(x for x in (job.error, f"{NOT_INVOICED} {held}") if x)
            continue
        rules_were = [job.split_rule for job in g]  # (put back when no invoice comes of it)
        try:
            note_trial_rules(g, trial_split_rules(ledger))  # (as an earlier invoice of the trial was billed)
            # (any day's: a day whose documents didn't give the index number is of the same trial, and the
            # window prices the days by any day's too, joint_invoice)
            trial = next((j.trial_rule for j in g if j.trial_rule), "")
            for job in g:
                job.trial_rule = job.trial_rule or trial
            for job in g:  # (billed this way now, and so again: Job.split_rule; a day billed already keeps its own)
                job.split_rule = job.split_rule or next((j.split_rule for j in g if j.split_rule), "")
                job.settle_split_rule(s)
            sets = joint_invoice_sets(g)
            case = sets[0][0]
            # each set with its own case: another reporter's invoices name the days that reporter wrote
            # (opened again from the records, the days are read from their documents: one job each, billed by
            # the invoice's split rule again: MainWindow.open_past_job)
            made = generate(case, s, out_dir_for(first, s), ["invoice"], [o for _, o in sets], ledger,
                            invoiced=keys, math=math, cases=[c for c, _ in sets],
                            origin=joint_origin(g, split_rule=first.split_rule),
                            day=day)
            problem = ""
        except Exception as e:
            made = list(getattr(e, "made", []))
            # every day of it says so (plain text, for the window's message)
            problem = f"invoice: {str(e) or type(e).__name__}"
            log_error("could not make the invoice for several days of a case", e)
        if not keys:
            for job, rule in zip(g, rules_were):
                job.split_rule = rule
        billed_as = new_invoice_set()
        for job in g:  # the invoice is each day's: none of them is billed again
            job.saved += [p for p in made if p not in job.saved]
            if problem:
                job.error = "; ".join(x for x in (job.error, problem) if x)
                # the attorneys whose invoices were made before the problem aren't billed again by the next run
                job.invoiced_keys = list(dict.fromkeys(job.billed_keys() + keys))
            else:
                job.invoiced, job.invoice_set = True, billed_as
        done += made
    for path, (case, named) in sheet_cases.items():  # (the run sheets were written first: the invoices made since)
        refresh_orders(path, case, s, named)
    for job in jobs:  # every day of a held case says why: they stay to be done again, together
        why = stopped.get(unit_of[id(job)])
        if why and id(job) not in failed:  # (the day it happened on says so itself)
            job.error = "; ".join(x for x in (job.error, why) if x)
    for job in jobs:  # (the documents read, beside each day's files, as Settings.save_inputs says)
        if job.saved and unit_of[id(job)] not in stopped:
            copy_inputs(job, s)
    log.info("saved %d form(s) for %d job(s)", len(done), len(jobs))
    return done


# how a day's error starts when its case was held (see fill_jobs): "more", as its run sheet may have been written
# before another day's file failed
HELD = "Nothing more made for this case:"


def _held_note(job: Job | None, e: Exception, what: str = "") -> str:
    """Why a case was held, for each of its days: the file that couldn't be saved and why ("Jane Roe - Run
    Sheet.xlsx is open in another program - close it in Excel and try again"). job: the day it happened on
    (None: the case as a whole); what: the file, when the error doesn't name it."""
    reason = str(e) if isinstance(e, PermissionError) and str(e) else f"{type(e).__name__}: {e}"
    where = f" ({job.case.get('dates') or job.title()})" if job is not None else ""
    return f"{HELD} {what or 'a file'}{where} couldn't be saved: {reason}"


def sheet_units(jobs: list[Job], outputs, s: Settings | None = None) -> list[list[Job]]:
    """The jobs whose takes go on one run sheet together, written in one go (fill_jobs): those the window asked
    about together (Job.runsheet_group), else the days of one case (the same index number or case name), unless
    Settings say to start a new run sheet each time (Settings.runsheet_existing "new": a day each). Only jobs
    that can have a run sheet (Job.makeable)."""
    each_new = s is not None and s.runsheet_existing == "new"
    units: list[list[Job]] = []
    for j in jobs:
        if "runsheet" not in j.makeable(outputs):
            continue
        unit = next((u for u in units if (u[0].runsheet_group, j.runsheet_group) != (None, None)
                     and u[0].runsheet_group == j.runsheet_group or
                     u[0].runsheet_group is None and j.runsheet_group is None and not each_new and
                     same_case(ident(u[0].case), ident(j.case))), None)
        if unit is None:
            units.append([j])
        else:
            unit.append(j)
    return units


def unit_sheet(unit: list[Job], s: Settings, started: list[Path]) -> RunSheetOpts:
    """The takes of every day of a run sheet unit (sheet_units), in the order of the days, for one save; where
    they go: as the window chose for the case (Job.runsheet_to), else a run sheet this batch started for the
    case, else as Settings say."""
    rows = [r for j in unit for r in j.runsheet_opts(s).rows]
    rows.sort(key=page_order(rows))
    name_rows(rows)  # a reporter named on one day's title page is named on the other days too
    sheet = RunSheetOpts(rows, unit[0].runsheet_to, days=[j.case for j in unit])
    if sheet.target is None and s.runsheet_existing != "new":
        sheet.target = _started_for(unit[0], started, s)
    return sheet


def unit_case(unit: list[Job]) -> CaseInfo:
    """The case a run sheet unit's record names: the first day's, with every day's dates."""
    if len(unit) == 1:
        return unit[0].case
    case = deepcopy(min(unit, key=_first_day).case)  # (the earliest: its attorneys are that day's, runsheet._case_day)
    case.set("dates", dates_text(j.case.get("dates") for j in unit), case.fields["dates"].source)
    return case


def case_units(jobs: list[Job], groups: list[list[Job]]) -> dict[int, int]:
    """id(job) -> the number of its case unit: jobs in any one of `groups` (a run sheet's days, a trial's forms,
    a joint invoice) are one unit with every job they share a group with; the others are a unit each."""
    unit = {id(j): n for n, j in enumerate(jobs)}
    for g in groups:
        ids = [id(j) for j in g if id(j) in unit]
        if not ids:
            continue
        old = {unit[i] for i in ids}
        new = min(old)
        for k, v in unit.items():
            if v in old:
                unit[k] = new
    return unit


def _started_for(job: Job, started: list[Path], s: Settings) -> str | None:
    """A run sheet this batch started that is this job's case too (another day of the trial): the same index
    number, or the same case name when Settings say to add to such run sheets. None: as Settings say."""
    for p in started:
        info = read_info(p)
        why = matches(info, job.case.get("case_name"), job.case.get("index_no")) if info else ""
        if why == "index" or (why == "name" and s.runsheet_existing == "add"):
            return str(p)
    return None


def group_problem(group: list[Job]) -> str:
    """Why the joint invoice of these days can't be made yet ("" when it can): a day with nobody ticked while
    other days have attorneys ticked. Nobody can be billed for its pages until it says who ordered them, so
    the window and the batch warn instead of guessing. Days with no attorney ticked at all (a transcript
    without appearances) still make one invoice with a blank Bill To."""
    if len(group) < 2:
        return ""
    empty = [j for j in group if not j.ticked_keys()]
    if not empty or len(empty) == len(group):
        return ""
    days = ", ".join(j.case.get("dates") or j.title() for j in empty)
    return f"nobody is ticked on {days}: tick who ordered {'that day' if len(empty) == 1 else 'those days'}"


def typed_days(group: list[Job]) -> list[Job]:
    """The days of an invoice whose Pages number, typed below their transcripts' own count (40 typed, the
    transcript has 83), is billed on the user's own invoice: those whose index Generate asks about
    (index_question) and Peripherals... shows the answer of (Job.index_on_typed). A number above the
    transcripts' is the whole day either way; other reporters' invoices bill their own pages (Job.billed_by)."""
    return [j for j in group if "me" in j.bill_reporters() and j.pages_typed()
            and 0 < j.invoice_pages() < j.transcript_pages()]


@dataclass
class IndexQuestion:
    """What to ask when a typed page count decides the index another way than the transcript (index_question):
    the days asked about (their answer goes on them: Job.index_on_typed), the pages typed and their transcripts'
    own pages (40 typed, the transcript has 83) and how many transcripts those are, and why there is an index
    judged on the transcripts and none on the pages typed ("83 total pages, 50 or more", "40 pages typed, under
    50": invoice.index_reason). (Judged on fewer pages, a day never gets an index it wouldn't have.) priced:
    the rate sheet has an index price for a speed the invoice bills (one it offers, or one a firm committed to:
    invoice.index_priced); without one no index is charged either way, so the window warns rather than asks."""
    jobs: list
    typed: int
    counted: int
    transcripts: int
    pdf_why: str
    typed_why: str
    priced: bool = True


def index_question(group: list[Job], s: Settings) -> IndexQuestion | None:
    """Whether to ask the user about the index of the user's own invoice of these days (joint_invoice_sets'
    first): a day whose Pages field was typed below its transcripts' own count (typed_days: 40 typed, the
    transcript has 83) and that changes which days get one. The index is decided on the whole transcript
    (invoice.index_pages: the 83), but a count the user typed over the one read from the PDF is theirs, so the
    window asks rather than decides (the user, 2026-10-08: "they'd want more granular control"). The answer is
    kept on those days (Job.index_on_typed), which judges them on the number typed or on the transcript from
    then on; under the rule "each" day on its own, the other days keep theirs. None when no day is typed so, the
    days are answered already, a Yes or No is chosen (Peripherals..., or indexes turned off in Settings), or both
    ways give the same answer. (The command line, --batch, has no typed counts: the transcript decides.)"""
    from .invoice import index_mode, index_priced, index_reason, indexed_days
    typed = [j for j in typed_days(group) if j.index_on_typed is None]
    if not typed:
        return None
    mine = [j.billed_by("me") for j in group]  # (the job itself, when it bills nobody else)
    case, opts = joint_invoice(mine)
    if not opts.orders or index_mode(opts, s) != "auto":
        return None
    # the typed days judged on the number typed: their transcripts' own count taken out (DayOrder.total). The
    # orders are the days' invoice_orders one after the other, one for each of their invoice_days
    alt, at, places = [], 0, []
    for j, m in zip(group, mine):
        n = len(m.invoice_days())
        if j in typed:
            places += range(at, at + n)
        alt += [replace(o, total=0) if j in typed else o for o in opts.orders[at:at + n]]
        at += n
    if at != len(opts.orders):
        return None  # (the orders aren't the days': nothing to compare)
    typed_opts = replace(opts, orders=alt)
    if indexed_days(opts, s) == indexed_days(typed_opts, s):
        return None
    return IndexQuestion(typed, sum(j.invoice_pages() for j in typed), sum(j.transcript_pages() for j in typed),
                         sum(len(j.transcripts()) for j in typed),
                         index_reason(opts, s, places), index_reason(typed_opts, s, places), index_priced(case, s, opts))


def trial_forms() -> list[str]:
    """The outputs form_groups makes once for several days: the courthouse's forms (group "form": the minute
    agreement and the MOFR)."""
    return courthouses.keys("form")


def form_groups(jobs: list[Job], s: Settings) -> list[list[Job]]:
    """The days whose minute agreements and MOFR fill_jobs makes once for all of them (case_forms) instead of a
    set per day: with Settings.forms_per_case and the joint invoice (Settings.invoice_joint), the days of a case
    that share an invoice (invoice_groups: those with pages to bill), less a day whose invoice is held
    (Job.invoice_hold: Excerpts... to check, whose pages to bill or speeds to check; what its attorneys ordered,
    or at what speed, isn't settled yet) and a case with a
    day nobody is ticked on (group_problem: it gets no joint invoice either). Days already invoiced count, as
    every run makes the forms of its days again. Each group has two days or more; the other days keep a set of
    forms of their own."""
    if not (s.forms_per_case and s.invoice_joint):
        return []
    days = [j for j in jobs if not j.invoice_hold()]
    return [g for g in invoice_groups(days, s) if len(g) > 1 and not group_problem(g)]


def _latest(jobs: list[Job], key: str) -> FieldState | None:
    """The field `key` of the job whose date in it is the latest (None when no job has a date there)."""
    dated = [(_date_key(found[0][2]), i) for i, j in enumerate(jobs) if (found := find_dates(j.case.get(key)))]
    return deepcopy(jobs[max(dated)[1]].case.fields[key]) if dated else None


def case_forms(group: list[Job], s: Settings, outputs, day: date | None = None) -> list[tuple[CaseForm, list[Job]]]:
    """The minute agreements and the MOFR of a group of days (form_groups), with the days each covers (it is
    listed under them, see fill_jobs), as `outputs` asks for them: each output of group "form" (trial_forms),
    one per attorney or one for the case as its OutputSpec.per says. One agreement per attorney ticked on any of
    the days who ordered pages (CaseInfo.invoice_orderers: the same attorney entered twice gets one; with nobody
    ticked on any day, one with a blank attorney block): it lists only the days that attorney ordered something
    on (with Excerpts..., a run of pages), earliest first, and its Est. number of pages is the pages it ordered
    on them, every page whoever wrote it (Job.ordered_days: the whole day, or its runs of an excerpt; the Pages
    field's number when typed); its invoices bill only their reporter's pages of them. One MOFR lists every
    day, its pages those ordered by anyone on each day, added up. The rest is the first day's case, as on the
    joint invoice (court, part, judge, case name, index, speed, rate), with No. of copies on every one of these
    forms the ordering parties (the Parties number set on the earliest day that has one and isn't split under
    Excerpts..., else every attorney ticked on any of the days; unless typed on the first day), the proceeding
    types of all the days covered and the latest estimated delivery date among them (every day's transcript is
    promised by then). An agreement names the speed(s) its attorney ordered at, where set (Job.ordered_speeds,
    fill.speeds_case: its delivery date then counted from `day`, the forms' date, default: workdays.document_day's);
    the MOFR every speed ordered (fill.case_speeds)."""
    want = [o for o in trial_forms() if o in outputs]
    if not want:
        return []
    if len(group) > 1:
        same_entries(group)  # (before the days' orders are read: their keys may change)
    reporters = [r for j in group for r in j.bill_reporters()]
    who = "me" if "me" in reporters else reporters[0]  # (another reporter's pages only: theirs, as generate does)
    # each day of the group with the pages each attorney ordered on it (every page, whoever wrote it)
    days: list[tuple[Job, str, dict[str, int]]] = [(j, d, got) for j in group for d, got in j.ordered_days()]
    base = deepcopy(group[0].case)
    base.attorneys = [deepcopy(a) for a in group_attorneys(group)]
    # every form of the trial: the Parties number of the earliest day set by hand, else every attorney ticked on any
    # of the days (a day split under Excerpts... has no say: its own count is only its own firms, see copies_parties)
    refresh_copies(base, s, next((j.parties for j in group if j.parties and j.valid_portions() is None), 0))

    def covering(picked: list[int]) -> list[Job]:
        """The days (jobs) of these entries of `days`, each once, in order (a job of several days has several)."""
        out: list[Job] = []
        for i in picked:
            if not any(days[i][0] is j for j in out):
                out.append(days[i][0])
        return out

    def form_case(jobs: list[Job], dates: str, pages: int) -> CaseInfo:
        """The case as a form of these days shows it: `base` with their dates and pages, their proceeding types
        (and Other text) together, and the latest delivery date among them."""
        case = deepcopy(base)
        case.set("dates", dates or base.get("dates"), base.fields["dates"].source)
        case.set("est_pages", str(pages), SRC_DERIVED)
        case.proc_types = set().union(*(j.case.proc_types for j in jobs))
        other = [j.case.get("proc_other").strip() for j in jobs if j.case.get("proc_other").strip()]
        if other:
            case.set("proc_other", ", ".join(dict.fromkeys(other)), base.fields["proc_other"].source)
        latest = _latest(jobs, "delivery_date")
        if latest is not None:
            case.fields["delivery_date"] = latest
        return case

    def mine(jobs: list[Job]) -> int:
        """The pages of these days the user's invoices bill (another reporter's, when the user bills none), for
        the records."""
        return sum(j.billed_by(who).invoice_pages() for j in jobs)

    out: list[tuple[CaseForm, list[Job]]] = []
    for kind in want:  # (as the outputs are listed: the agreements, then the MOFR)
        if courthouses.output(kind).per == "attorney":  # (OutputSpec.per: one for each attorney, as agreements)
            orderers = base.invoice_orderers()
            for atty in orderers:
                k = "" if atty is None else atty.key()
                picked = [i for i, (_, _, got) in enumerate(days) if got.get(k, 0) > 0]
                if not picked:
                    continue  # ordered no pages on any of the days: no agreement (nor invoice)
                pages = sum(days[i][2][k] for i in picked)
                jobs = covering(picked)
                case = form_case(jobs, dates_text(days[i][1] for i in picked), pages)
                # (the speed(s) it ordered at over these days: two make one form naming both, see speeds_case)
                case = speeds_case(case, [x for j in jobs for x in j.ordered_speeds().get(k, [])], s, day)
                form = CaseForm(kind, case, atty, pages, mine(jobs), sum(j.transcript_pages() for j in jobs))
                out.append((form, jobs))
        else:  # one for the case, as the MOFR: every day, with the pages anyone ordered
            pages = sum(got.get("", 0) for _, _, got in days)
            case = form_case(group, dates_text(j.case.get("dates") for j in group), pages)
            ordered: dict[str, int] = {}
            speeds: dict[str, list] = {}
            for j in group:
                for k, n in j.ordered_pages().items():
                    ordered[k] = ordered.get(k, 0) + n
                for k, xs in j.ordered_speeds().items():
                    speeds.setdefault(k, []).extend(xs)
            case = speeds_case(case, case_speeds(case, ordered, speeds), s, day)  # (every speed ordered: ticked)
            out.append((CaseForm(kind, case, None, pages, mine(group), sum(j.transcript_pages() for j in group)),
                        list(group)))
    return out


def output_counts(jobs: list[Job], outputs, s: Settings | None = None, again: bool = False) -> dict[str, int]:
    """How many files fill_jobs will make for these jobs, by output: {"agreement": 2, "mofr": 1, "invoice": 2,
    "runsheet": 1, "detailed": 0, "math": 2}. The days of one case share a run sheet, and (as
    Settings.invoice_joint says) the invoices, one for each attorney ticked on any of its days who ordered pages
    and was not invoiced yet (and the set of each other reporter Whose pages... bills, see joint_invoice_sets).
    Days already invoiced (Job.invoiced), and days whose invoice is held (Excerpts... rows to check, Whose
    pages... to choose, speeds or Parties to check: Job.invoice_hold, as_billed), get none. A day made already (Job.made, the
    window gives it to Generate all for its invoice alone) counts its invoice only, unless `again`. again: a day
    already invoiced counts as one not invoiced yet, as Generate (the job shown) bills it again (Job.billed_keys);
    Generate all doesn't. "detailed": with Settings.invoice_detailed_copy, the detailed copy of each invoice
    without the granular detail. "math": the PDFs of the math saved with the invoices (Settings.save_math, as
    invoice_math.save_math makes them: one per invoice with "each" and "both", and one for all of a reporter's
    invoices of a group with "all", and with "both" when there are two or more); counted in the Generate buttons'
    number of files, not shown beside an output, as the user asked on 2026-10-09. The days whose agreements and
    MOFR are made once for all of them (form_groups) count those of case_forms. Any other output each day has its
    own of (group "doc") counts as Job.file_count says. The window shows them beside each output's box in the
    Outputs row (MainWindow._show_counts)."""
    s = s or Settings()
    out = {**dict.fromkeys(courthouses.keys(), 0), "detailed": 0, "math": 0}
    forms = trial_forms()
    own = forms + courthouses.keys("doc")  # (the outputs each day has its own of, unless made for the trial)
    fresh = jobs if again else [j for j in jobs if not j.made]  # (Generate all: a made day's invoice alone)
    trials = form_groups(fresh, s) if set(forms) & set(outputs) else []
    in_trial = {id(j) for g in trials for j in g}
    for j in fresh:
        for o in outputs:
            if o in own and not (o in forms and id(j) in in_trial):
                out[o] += j.file_count([o])
    for g in trials:
        for form, _ in case_forms(g, s, outputs):
            out[form.kind] += 1
    # the invoices and the run sheet: the days of a case share them (their own phases of fill_jobs)
    if "invoice" in outputs and "invoice" in out:
        due = [j for j in jobs if again or not j.invoiced]
        groups = invoice_groups([j for j, b in zip(due, as_billed(due, s)) if not b.invoice_hold()], s)
        for g in groups:
            if not group_problem(g):
                for case, opts in joint_invoice_sets(g):  # (each reporter billed)
                    n = invoice_count(case, opts)
                    out["invoice"] += n
                    if s.invoice_detailed_copy and not opts.detail:
                        out["detailed"] += n
                    out["math"] += math_pdfs(s.save_math, n)  # (of a reporter's invoices of this group)
    if "runsheet" in out:
        cases: list[Ident] = []
        for j in fresh:
            if "runsheet" in j.makeable(outputs):
                i = ident(j.case)
                if not i or not any(same_case(i, k) for k in cases):
                    cases.append(i)
        out["runsheet"] = len(cases)
    return out


def files_to_make(jobs: list[Job], outputs, s: Settings | None = None) -> int:
    """How many files fill_jobs will make for these jobs: output_counts added up (an invoice's detailed copy, and
    the math saved with the invoices, are files too)."""
    return sum(output_counts(jobs, outputs, s).values())
