"""What makes a transcript (the user, 2026-12-03): its pages carry line numbers and page numbers; the reporter's
initials at their foot are optional. Without initials every page is the user's, and a warning says so until its
"Don't show this again" (Settings.warn_no_initials; nothing to check unless an invoice or a run sheet is made). Line
numbers without page numbers or initials count no pages, and a warning says so (a note on the line, beside a
transcript that is counted); signed pages whose numbers aren't read still count, and a note quoting testimony stays a
note. The badge of Est. number of pages names the type of the files counted ("PDF", "TXT", "PDF + TXT", PDF first).
Pasted text is never a transcript. All data fictional."""
import time

import pymupdf
import pytest

from helpers import (ASCII_TITLE, CAPTION_DPM, ascii_transcript, best, dialogue, page_numbered_transcript,
                     pat_settings)
from minute_filler.batch import group, read_docs
from minute_filler.extract_regex import RegexExtractor
from minute_filler.batch import _texts_of
from minute_filler.ingest import Ingested, count_transcript, decode_text, ingest_file, ingest_plain, ingest_text
from minute_filler.takes import PageFacts, PageMark
from minute_filler.models import SRC_PDF, SRC_USER, FieldState


def jobs_of(tmp_path, files: dict, s=None):
    """The jobs these files make (name -> ASCII text, or a Path already written), read as the window reads them."""
    paths = []
    for name, text in files.items():
        if isinstance(text, str):
            (tmp_path / name).write_bytes(text.encode("ascii"))
            paths.append(str(tmp_path / name))
        else:
            paths.append(str(text))
    s = s or pat_settings(initials="pr")
    docs, errors = read_docs(paths, s)
    assert not errors
    return group(docs, s)


def unsigned(numbers=True, **kw) -> str:
    """Six pages of an ASCII with no initials at their foot; numbers False: no page numbers either."""
    return ascii_transcript([(1 if numbers else None, "", ASCII_TITLE)]
                            + [(n if numbers else None, "", dialogue()) for n in range(2, 7)], **kw)


# ------------------------------------------------------------------ initials are optional

def test_an_ascii_without_initials_is_a_transcript_and_every_page_is_yours(tmp_path):
    (j,) = jobs_of(tmp_path, {"Roe.txt": unsigned()})
    assert j.transcript_pages() == 6 and j.your_pages() == 6 and j.invoice_pages() == 6
    assert j.page_numbers() == [1, 2, 3, 4, 5, 6]
    assert [d.ing.name for d in j.unsigned()] == ["Roe.txt"]
    assert j.initials_warning() == ("⚠ No reporter's initials were found at the foot of Roe.txt's pages: its 6 total "
                                    "pages all count as your pages")


def test_a_pdf_without_initials_is_warned_of_too(tmp_path):
    pdf = page_numbered_transcript(tmp_path / "Roe.pdf", 8, initials=[""] * 8)
    (j,) = jobs_of(tmp_path, {"Roe.pdf": pdf})
    assert j.transcript_pages() == 8 and j.your_pages() == 8
    assert "Roe.pdf's pages: its 8 total pages all count as your pages" in j.initials_warning()


def test_signed_pages_and_typed_pages_have_no_initials_warning(tmp_path):
    signed = ascii_transcript([(1, "pr", ASCII_TITLE)] + [(n, "pr", dialogue()) for n in range(2, 7)])
    (j,) = jobs_of(tmp_path, {"Roe.txt": signed})
    assert not j.unsigned() and j.initials_warning() == ""
    (j,) = jobs_of(tmp_path, {"Poe.txt": unsigned()})
    j.case.fields["est_pages"] = FieldState("4", SRC_USER)  # (the number typed is billed, not the pages)
    assert j.unsigned() and j.initials_warning() == ""


def test_initials_corrected_in_takes_clear_the_warning(tmp_path):
    (j,) = jobs_of(tmp_path, {"Roe.txt": unsigned()})
    d = j.transcripts()[0]
    d.fixes = {0: "pr"}  # (the user's correction: the pages from the first are Pat Reporter's)
    assert d.reporters() == ["pr"] and j.initials_warning() == ""


def test_a_scan_is_no_transcript_without_initials(tmp_path):
    # (its pages couldn't be read: nothing says they have no initials)
    (j,) = jobs_of(tmp_path, {"Roe.pdf": page_numbered_transcript(tmp_path / "Roe.pdf", 6)})
    d = j.transcripts()[0]
    d.ing.marks = []
    assert j.unsigned() == [] and j.initials_warning() == ""


# ------------------------------------------------------------------ page numbers are not

def test_an_ascii_with_line_numbers_and_no_page_numbers_counts_no_pages(tmp_path):
    lines = dialogue(23) + ["     Q.  Were you there on 9/12 and on 11/4?", "     A.  Yes."]
    text = ascii_transcript([(None, "", ASCII_TITLE)] + [(None, "", lines) for _ in range(5)])
    ing = ingest_plain("Roe.txt", decode_text(text.encode("ascii")))
    assert not ing.has_pages and ing.count is None and ing.marks == [] and ing.unnumbered == 6
    assert ing.laid_out  # (still read as a transcript, not an e-mail: its title page gives the case)
    ex = RegexExtractor().extract(ing)
    assert ex.doc_kind == "transcript" and best(ex, "case_name") == "Jane Q. Roe v. Sam Poe"
    assert best(ex, "dates") == "6/3/2026" and "est_pages" not in ex.fields
    assert not {"9/12/2026", "11/4/2026"} & {c.value for c in ex.fields["dates"]}  # (an e-mail's days without a year)
    (j,) = jobs_of(tmp_path, {"Roe.txt": text})
    assert j.transcript_pages() == 0 and j.transcripts() == []
    assert j.pages_help() == ("", "⚠ Roe.txt has line numbers but no page numbers, so it isn't counted as a "
                                  "transcript: type your pages in Est. number of pages")
    j.case.fields["est_pages"] = FieldState("6", SRC_USER)
    assert j.pages_help() == ("", "")  # (typed: the warning has been acted on)


def test_a_pdf_with_line_numbers_and_no_page_numbers_counts_no_pages(tmp_path):
    pdf = page_numbered_transcript(tmp_path / "Roe.pdf", 8, numbered=False, initials=[""] * 8)
    ing = ingest_file(pdf)
    assert ing.unnumbered == 8 and not ing.has_pages and ing.count is None
    (j,) = jobs_of(tmp_path, {"Roe.pdf": pdf})
    assert j.transcript_pages() == 0
    assert "Roe.pdf has line numbers but no page numbers" in j.pages_help()[1]


def test_one_page_number_makes_a_transcript(tmp_path):
    ing = ingest_file(page_numbered_transcript(tmp_path / "Roe.pdf", 8, numbered=False, number_at=(0,),
                                           initials=[""] * 8))
    assert ing.has_pages and ing.unnumbered == 0 and ing.count.pages == 8


def test_a_scan_after_a_typed_title_page_still_counts_every_page(tmp_path):
    # (one page of line numbers in thirty: the rest couldn't be read, so nothing says they have no page numbers)
    facts_lined = [True] + [False] * 29
    from minute_filler.ingest import count_transcript
    from minute_filler.takes import PageFacts, PageMark
    ing = Ingested("Roe.pdf", "pdf", page_count=30)
    count_transcript(ing, [PageFacts(PageMark(), lined=k) for k in facts_lined], 30, "PDF")
    assert ing.unnumbered == 0 and ing.has_pages and ing.count.pages == 30


def test_a_note_with_one_numbered_list_is_no_transcript_laid_out():
    note = "Days we need:\n" + "".join(f"          {n}  March {n + 2}\n" for n in range(1, 10)) + "\nAl\n"
    ing = ingest_plain("note.txt", note)
    assert not ing.laid_out and not ing.has_pages
    assert RegexExtractor().extract(ing).doc_kind != "transcript"


# ------------------------------------------------------------------ the badge says the file's type

@pytest.mark.parametrize("name, kind, word", [("Roe.pdf", "pdf", "PDF"), ("Roe.txt", "text", "TXT"),
                                              ("scan.jpeg", "image", "JPEG"), ("Pasted text", "text", "text"),
                                              ("Pasted image", "image", "photo"), ("order.eml", "email", "EML"),
                                              ("Roe v. Poe", "text", "text"),
                                              ("Roe 6.3.2026", "text", "text")])
def test_a_file_s_type_is_its_extension(name, kind, word):
    assert Ingested(name, kind).file_type == word


def test_the_count_names_the_types_it_was_counted_from(tmp_path):
    pdf = page_numbered_transcript(tmp_path / "Roe AM.pdf", 6)
    other = ascii_transcript([(n, "pr", dialogue(words="the afternoon session resumed")) for n in range(1, 5)])
    (j,) = jobs_of(tmp_path, {"Roe AM.pdf": pdf})
    assert j.count_types() == "PDF"
    (k,) = jobs_of(tmp_path, {"Roe PM.txt": other})
    assert k.count_types() == "TXT"
    j.docs += k.docs  # (the day's morning PDF and afternoon ASCII in one job)
    assert len(j.transcripts()) == 2 and j.count_types() == "PDF + TXT"
    j.docs = []  # (a record's transcripts away: their names say)
    j.old_sources, j.old_texts = [str(tmp_path / "Roe AM.pdf"), str(tmp_path / "Roe PM.txt")], ["Roe PM.txt"]
    assert j.count_types() == "PDF + TXT"


# ------------------------------------------------------------------ the window

@pytest.fixture
def window(tmp_path, monkeypatch, make_window):
    from PySide6 import QtWidgets
    monkeypatch.setattr(QtWidgets.QMessageBox, "exec", lambda self: 0)
    s = pat_settings(initials="pr")
    s.use_ai = s.open_after = False
    s.outputs = ["agreement", "invoice"]  # (the initials warning is for whose pages an invoice bills)
    s.output_dir = str(tmp_path / "out")
    s.records_dir = str(tmp_path / "records")
    return make_window(s)


def load(window, path):
    """Drops a file on the window and waits until it is read."""
    from PySide6 import QtWidgets
    window.add_files([str(path)])
    end = time.time() + 20
    while time.time() < end and (window.work or not window.cur.docs):
        QtWidgets.QApplication.processEvents()
        time.sleep(0.01)


def test_the_badge_says_txt_for_a_count_from_an_ascii(window, tmp_path):
    p = tmp_path / "Roe.txt"
    p.write_bytes(unsigned().encode("ascii"))
    load(window, p)
    row = window.rows["est_pages"]
    assert row.text() == "6" and row.state.source == SRC_PDF
    assert row.badge.text() == "TXT"


def test_the_initials_warning_shows_until_it_is_turned_off(window, tmp_path, monkeypatch):
    p = tmp_path / "Roe.txt"
    p.write_bytes(unsigned().encode("ascii"))
    load(window, p)
    window._refresh_outputs()
    assert not window.initials_warn.isHidden()
    assert window.initials_warn.text().startswith("⚠ No reporter's initials were found at the foot of Roe.txt")
    assert "Don't show this again" in window.initials_warn.text()
    assert any("No reporter's initials" in p.text for p in window._problems())
    saved = []
    monkeypatch.setattr(window, "_save_settings", lambda: saved.append(True))
    window.initials_warn.linkActivated.emit("stop")
    assert window.s.warn_no_initials is False and saved
    assert window.initials_warn.isHidden()
    assert not any("No reporter's initials" in p.text for p in window._problems())


def test_the_initials_warning_stays_off_when_settings_say(window, tmp_path):
    window.s.warn_no_initials = False
    p = tmp_path / "Roe.txt"
    p.write_bytes(unsigned().encode("ascii"))
    load(window, p)
    window._refresh_outputs()
    assert window.initials_warn.isHidden()


# ------------------------------------------------------------------ the sweep's cases (2.20.0)

def test_signed_pages_whose_numbers_aren_t_read_are_still_counted(tmp_path):
    # (a number printed "Page 45" isn't read; the initials say it is a transcript's, counted as before the rule)
    ing = ingest_file(page_numbered_transcript(tmp_path / "Roe.pdf", 8, numbered=False))
    assert ing.unnumbered == 0 and ing.has_pages and ing.count.pages == 8


@pytest.mark.parametrize("lined, pages, unnumbered", [(2, 4, 2), (2, 5, 0)])
def test_line_numbers_on_half_the_pages_or_more_without_a_number_are_unnumbered(lined, pages, unnumbered):
    ing = Ingested("Roe.pdf", "pdf", page_count=pages)
    count_transcript(ing, [PageFacts(PageMark(), lined=k < lined) for k in range(pages)], pages, "PDF")
    assert ing.unnumbered == unnumbered and ing.has_pages == (not unnumbered)


def test_a_one_page_transcript_without_a_page_number_is_warned_of(tmp_path):
    pdf = page_numbered_transcript(tmp_path / "Roe.pdf", 1, numbered=False, initials=[""])
    (j,) = jobs_of(tmp_path, {"Roe.pdf": pdf})
    assert j.transcript_pages() == 0 and j.docs[0].ing.unnumbered == 1
    assert [d.ing.name for d in j.unnumbered()] == ["Roe.pdf"]
    assert "Roe.pdf has line numbers but no page numbers" in j.pages_help()[1]


def test_an_unnumbered_file_beside_a_counted_transcript_is_a_note_not_a_warning(tmp_path):
    (j,) = jobs_of(tmp_path, {"Roe.txt": ascii_transcript([(n, "pr", dialogue(words="the morning session"))
                                                           for n in range(1, 9)])})
    pdf = page_numbered_transcript(tmp_path / "Poe.pdf", 8, numbered=False, initials=[""] * 8)
    (k,) = jobs_of(tmp_path, {"Poe.pdf": pdf})
    j.docs += k.docs
    assert j.transcript_pages() == 8
    line, warning = j.pages_help()
    assert "Poe.pdf: not counted, line numbers but no page numbers" in line
    assert "no page numbers" not in warning  # (the count stands: nothing to type)


@pytest.mark.parametrize("opening", ["Please send these two pages from June 3:",
                                     "Re: Roe v. Poe, Index No. 712345/2021. The defendant's pages from June 3:"])
def test_a_note_quoting_two_pages_of_testimony_is_still_a_note(opening):
    # ("Index No." and "the defendant" are no title page: its "-against-" line is)
    quoted = ascii_transcript([(None, "", dialogue()), (None, "", dialogue())], form_feeds=False)
    ing = ingest_plain("request.txt", opening + "\n\n" + quoted + "\nAl\n")
    assert ing.unnumbered == 0 and not ing.laid_out and not ing.has_pages
    assert RegexExtractor().extract(ing).doc_kind != "transcript"


def test_pasted_text_is_never_a_transcript():
    ing = ingest_text(ascii_transcript([(1, "pr", ASCII_TITLE)] + [(n, "pr", dialogue()) for n in range(2, 7)]))
    assert not ing.has_pages and not ing.laid_out and ing.count is None


def test_the_badge_names_pdf_first_and_each_type_once(tmp_path):
    txt = ascii_transcript([(n, "pr", dialogue(words="the afternoon session resumed")) for n in range(1, 5)])
    (j,) = jobs_of(tmp_path, {"Roe PM.txt": txt})
    (k,) = jobs_of(tmp_path, {"Roe AM.pdf": page_numbered_transcript(tmp_path / "Roe AM.pdf", 6)})
    j.docs += k.docs  # (the ASCII dropped first)
    assert len(j.transcripts()) == 2 and j.count_types() == "PDF + TXT"
    (m,) = jobs_of(tmp_path, {"Lee.pdf": page_numbered_transcript(tmp_path / "Lee.pdf", 4, first=900,
                                                                  caption=CAPTION_DPM.replace("Roe", "Lee"))})
    k.docs += m.docs
    assert len(k.transcripts()) == 2 and k.count_types() == "PDF"


def test_a_record_names_only_the_asciis_counted(tmp_path):
    # (an ASCII dropped with its own PDF isn't counted: the record mustn't name it, or the badge says "PDF + TXT"
    # while the files are away)
    text = ascii_transcript([(1, "pr", ASCII_TITLE)] + [(n, "pr", dialogue()) for n in range(2, 7)])
    (tmp_path / "Roe.txt").write_bytes(text.encode("ascii"))
    doc = pymupdf.open()
    for page in text.split("\f"):
        doc.new_page().insert_text((40, 40), page, fontsize=9)
    doc.save(tmp_path / "Roe.pdf")
    (j,) = jobs_of(tmp_path, {"Roe.pdf": tmp_path / "Roe.pdf", "Roe.txt": tmp_path / "Roe.txt"})
    assert [d.ing.name for d in j.transcripts()] == ["Roe.pdf"] and j.count_types() == "PDF"
    assert _texts_of(j) == []
    j.old_sources, j.old_texts, j.docs = [str(tmp_path / "Roe.pdf"), str(tmp_path / "Roe.txt")], _texts_of(j), []
    assert j.count_types() == "PDF"


def test_a_record_of_2_19_naming_an_ascii_not_counted_names_it_no_more(tmp_path):
    text = ascii_transcript([(1, "pr", ASCII_TITLE)] + [(n, "pr", dialogue()) for n in range(2, 7)])
    (tmp_path / "Roe.txt").write_bytes(text.encode("ascii"))
    doc = pymupdf.open()
    for page in text.split("\f"):
        doc.new_page().insert_text((40, 40), page, fontsize=9)
    doc.save(tmp_path / "Roe.pdf")
    (j,) = jobs_of(tmp_path, {"Roe.pdf": tmp_path / "Roe.pdf", "Roe.txt": tmp_path / "Roe.txt"})
    j.old_texts = ["Roe.txt"]  # (what 2.19 wrote: the ASCII dropped with its own PDF)
    assert _texts_of(j) == []
    j.old_texts = ["Roe PM.txt"]  # (one away is still named)
    assert _texts_of(j) == ["Roe PM.txt"]


def test_the_status_names_a_file_without_page_numbers_by_its_own_words(window, tmp_path):
    p = tmp_path / "Roe.txt"
    lines = dialogue()
    p.write_bytes(ascii_transcript([(None, "", ASCII_TITLE)] + [(None, "", lines) for _ in range(5)]).encode("ascii"))
    load(window, p)
    problems = [q for q in window._problems() if "no page numbers" in q.text]
    assert problems and problems[0].short != "Check the total page count"
    assert problems[0].short.startswith("Roe.txt has line numbers")


def test_the_status_tooltip_has_one_warning_sign_a_line(window, tmp_path):
    p = tmp_path / "Roe.txt"
    p.write_bytes(unsigned().encode("ascii"))
    load(window, p)
    window._refresh_outputs()
    window._update_status()
    tip = window.status.toolTip()
    assert "No reporter's initials" in tip and "⚠ ⚠" not in tip


def test_the_initials_warning_is_nothing_to_check_without_an_invoice_or_a_run_sheet(window, tmp_path):
    p = tmp_path / "Roe.txt"
    p.write_bytes(unsigned().encode("ascii"))
    load(window, p)
    window._refresh_outputs()
    assert any("No reporter's initials" in q.text for q in window._problems())
    window._outputs = lambda: ["agreement", "runsheet"]  # (the batch's run sheet box, ticked for another case)
    window.cur.runsheet_unneeded = True  # (this case one reporter wrote: no run sheet for it)
    assert window.cur.makeable(window._outputs()) == ["agreement"]
    assert not any("No reporter's initials" in q.text for q in window._problems())
    window._outputs = lambda: ["agreement"]
    assert not any("No reporter's initials" in q.text for q in window._problems())
    assert not window.initials_warn.isHidden()  # (still shown under the field)


def test_the_initials_warning_s_link_works_by_keyboard(window):
    from PySide6.QtCore import Qt
    assert window.initials_warn.textInteractionFlags() & Qt.LinksAccessibleByKeyboard
    assert window.initials_warn.focusPolicy() & Qt.TabFocus
