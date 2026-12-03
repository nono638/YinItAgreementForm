"""An ASCII transcript (.txt, as the CAT software exports it) is read like its PDF: the title page's case details, its
pages counted from their printed numbers and initials. And text files are decoded whatever a US Windows program saved
them as. All data fictional."""
import pymupdf
import pytest

from helpers import ASCII_TITLE, ascii_transcript, best, dialogue, pat_settings, transcript_pdf
from minute_filler.batch import (_all_back, group, job_origin, read_docs, settle_old_places,
                                 transcript_files)
from minute_filler.extract_regex import RegexExtractor
from minute_filler.ingest import decode_text, ingest_file, ingest_plain
from minute_filler.layout import looks_like_transcript, strip_line_numbers
from minute_filler.models import SRC_USER, FieldState
from minute_filler.takes import count_pages, read_text_pages, text_pages


def two_reporters(**kw) -> str:
    """Six pages: the title page and two more by Pat Reporter ("pr"), three by Dana Smith ("ds")."""
    return ascii_transcript([(1, "pr", ASCII_TITLE)] + [(n, "pr", dialogue()) for n in (2, 3)]
                            + [(n, "ds", dialogue()) for n in (4, 5, 6)], **kw)


def job(tmp_path, text: str, name: str = "26-06-03--10-15.txt"):
    """The one job a text file makes, read as the window reads it."""
    p = tmp_path / name
    p.write_bytes(text.encode("ascii"))
    s = pat_settings()
    docs, errors = read_docs([str(p)], s)
    assert not errors
    (j,) = group(docs, s)
    return j


# ------------------------------------------------------------------ line numbers far in

@pytest.mark.parametrize("margin", [0, 4, 9, 10, 13, 14])
def test_line_numbers_are_found_however_far_in_the_cat_software_puts_them(margin):
    text = ascii_transcript([(1, "pr", ASCII_TITLE)], margin=margin, eol="\n")
    stripped, numbered = strip_line_numbers(text, wide=True)
    assert numbered and "\nSUPREME COURT OF THE STATE" in stripped and " 1    SUPREME" not in stripped
    assert looks_like_transcript(text, wide=True)


def test_text_not_known_to_be_a_transcript_keeps_the_narrow_margin():
    # (an e-mail's list, indented and numbered 1 to 5, is no transcript: only counted pages take the wide margin)
    text = ascii_transcript([(1, "pr", ASCII_TITLE)], margin=10, eol="\n")
    assert strip_line_numbers(text) == (text, False) and not looks_like_transcript(text)
    assert looks_like_transcript(ascii_transcript([(1, "pr", ASCII_TITLE)], margin=2, eol="\n"))  # (3 spaces in)


def test_a_page_number_at_the_right_is_no_line_number():
    text = ascii_transcript([(1, "pr", ASCII_TITLE), (2, "pr", dialogue())], eol="\n")
    stripped, _ = strip_line_numbers(text, wide=True)
    assert any(l.strip() == "2" for l in stripped.split("\n"))  # (the page number stays where it is)


# ------------------------------------------------------------------ the title page

def test_the_title_page_of_an_ascii_gives_the_case_as_a_pdf_would():
    ing = ingest_plain("26-06-03--10-15.txt", decode_text(two_reporters().encode("ascii")))
    ex = RegexExtractor().extract(ing)
    assert ex.doc_kind == "transcript"
    assert best(ex, "case_name") == "Jane Q. Roe v. Sam Poe"
    assert best(ex, "index_no") == "712345/2021"
    assert best(ex, "judge") == "Maria T. Alvarez" and best(ex, "part") == "14" and best(ex, "county") == "Queens"
    assert best(ex, "dates") == "6/3/2026"
    assert [a.firm for a in ex.attorneys] == ["Example Law Group PC"]


def test_the_testimony_s_dates_do_not_compete_with_the_title_page_s():
    # an e-mail's rules (dates without a year, "all dates in the text") were run over the testimony of a .txt
    lines = dialogue(20) + ["     Q.  Were you there on 9/12 and on 11/4?", "     A.  Yes, and on 11/4/1997."] * 2
    text = ascii_transcript([(1, "pr", ASCII_TITLE)] + [(n, "pr", lines) for n in range(2, 7)])
    ex = RegexExtractor().extract(ingest_plain("t.txt", decode_text(text.encode("ascii"))))
    dates = {c.value: c.confidence for c in ex.fields["dates"]}
    assert max(dates, key=dates.get) == "6/3/2026" and dates["6/3/2026"] == 0.9
    # no day without a year (9/12, 11/4), nor "all dates in the text"; a full date in testimony is a long shot, as in
    # a PDF
    assert "9/12/2026" not in dates and "11/4/2026" not in dates and not any("," in d for d in dates)
    assert dates.get("11/4/1997", 0) < 0.5


@pytest.mark.parametrize("name, date", [("26-06-03--10-15.txt", "6/3/2026"), ("Take 2 ---- 24-11-21----09-42.txt",
                                                                            "11/21/2024")])
def test_the_cat_software_s_file_name_gives_the_date(name, date):
    ex = RegexExtractor().extract(ingest_plain(name, "Notes for the day."))
    assert best(ex, "dates") == date


def test_a_file_name_like_a_date_and_title_is_no_cat_name():
    ex = RegexExtractor().extract(ingest_plain("24-10-30-title1.txt", "Notes for the day."))
    assert "dates" not in ex.fields


# ------------------------------------------------------------------ its pages

def test_an_ascii_s_pages_are_read_from_its_numbers_and_initials():
    facts = read_text_pages(decode_text(two_reporters().encode("ascii")))
    assert [f.mark.number for f in facts] == [1, 2, 3, 4, 5, 6]
    assert [f.mark.initials for f in facts] == ["pr"] * 3 + ["ds"] * 3
    assert [f.mark.head for f in facts] == ["", "Proceedings", "Proceedings", "Proceedings", "Proceedings",
                                            "Proceedings"]
    assert all(f.lined for f in facts) and facts[0].caption
    count = count_pages(facts, what="file")
    assert (count.pages, count.first, count.last, count.warning) == (6, 1, 6, "")


def test_a_head_and_number_on_one_line_are_read_apart():
    text = "\n".join([" " * 37 + "Proceedings" + " " * 20 + "45", ""] +
                     [f"{n:>12}    words" for n in range(1, 26)] + ["", " " * 70 + "fs"])
    (f,) = read_text_pages(text)
    assert (f.mark.number, f.mark.head, f.mark.initials) == (45, "Proceedings", "fs")


def test_pages_without_form_feeds_are_cut_where_the_line_numbers_start_again():
    text = decode_text(two_reporters(form_feeds=False).encode("ascii"))
    pages = text_pages(text)
    assert len(pages) == 6
    assert [f.mark.number for f in read_text_pages(text)] == [1, 2, 3, 4, 5, 6]
    assert [f.mark.initials for f in read_text_pages(text)] == ["pr"] * 3 + ["ds"] * 3


def test_a_job_with_an_ascii_transcript_bills_your_pages_and_counts_the_total(tmp_path):
    j = job(tmp_path, two_reporters())
    assert j.title() == "Jane Q. Roe v. Sam Poe"
    assert j.transcript_pages() == 6  # total pages, every reporter's
    assert j.your_pages() == 3        # Pat Reporter's own
    assert j.page_numbers() == [1, 2, 3, 4, 5, 6]
    assert j.case.get("dates") == "6/3/2026"


def test_a_text_file_without_page_marks_has_no_pages_to_bill(tmp_path):
    # a note that numbers its lines (a list of 1 to 6) is no transcript to bill
    note = "\n".join(f"  {n}  item {n} of the order" for n in range(1, 7))
    ing = ingest_plain("note.txt", note)
    assert not ing.has_pages and ing.count is None


def test_an_email_saved_as_text_with_a_title_page_in_it_counts_no_pages(tmp_path):
    text = "From: Alex Doe <adoe@example.com>\nSubject: minutes\n\nPlease send these.\n\n" + two_reporters()
    p = tmp_path / "mail.txt"
    p.write_bytes(text.encode("ascii"))
    ing = ingest_file(p)
    assert ing.kind == "text" and not ing.has_pages  # (a saved e-mail is read as text, as it always was)


# ------------------------------------------------------------------ decoding

TEXT = "Roe v. Poe – “daily” copy, José Peña\n\fpage two\n"


@pytest.mark.parametrize("raw", [
    TEXT.encode("utf-8"),
    b"\xef\xbb\xbf" + TEXT.encode("utf-8"),
    TEXT.encode("utf-16"),            # (with its byte order mark, as Notepad's "Unicode")
    TEXT.encode("utf-16-le"),         # without one
    TEXT.encode("utf-16-be"),
    b"\xfe\xff" + TEXT.encode("utf-16-be"),
    b"\xff\xfe\x00\x00" + TEXT.encode("utf-32-le"),
    b"\x00\x00\xfe\xff" + TEXT.encode("utf-32-be"),
    TEXT.encode("cp1252"),            # "ANSI"
], ids=["utf8", "utf8-bom", "utf16-bom", "utf16le", "utf16be", "utf16be-bom", "utf32le", "utf32be", "cp1252"])
def test_text_is_decoded_whatever_windows_saved_it_as(raw):
    assert decode_text(raw) == TEXT


@pytest.mark.parametrize("raw", [b"one\r\ntwo\r\n", b"one\ntwo\n", b"one\rtwo\r"], ids=["crlf", "lf", "cr"])
def test_every_line_end_becomes_a_line_feed(raw):
    assert decode_text(raw) == "one\ntwo\n"


def test_control_characters_go_and_form_feeds_and_tabs_stay():
    assert decode_text(b"a\x00b\tc\x0cd\x1a\x07") == "ab\tc\x0cd"


def test_the_bytes_windows_1252_leaves_undefined_are_left_out():
    assert decode_text(b"caf\xe9 \x81\x8d\x8f\x90\x9d\x93ok\x94") == "café “ok”"


def test_a_stray_nul_does_not_make_ascii_utf16():
    assert decode_text(b"plain ascii text\x00 with one nul in it") == "plain ascii text with one nul in it"


# ------------------------------------------------------------------ found by the 2.19 sweep

def pdf_of(path, pages):
    """A transcript PDF of these pages, (printed number, initials, lines) as ascii_transcript takes them: the number at
    the top, the running head after the first page, the lines numbered, the initials at the foot."""
    doc = pymupdf.open()
    for k, (number, initials, lines) in enumerate(pages):
        page = doc.new_page(width=612, height=792)
        if k:
            page.insert_text((150, 36), "Proceedings", fontsize=10, fontname="cour")
        page.insert_text((300, 63), str(number), fontsize=10, fontname="cour")
        for i, line in enumerate(lines[:25]):
            page.insert_text((40, 100 + 24 * i), f"{i + 1:>2}  {line.strip()}", fontsize=10, fontname="cour")
        page.insert_text((520, 740), initials, fontsize=10, fontname="cour")
    doc.save(path)


def jobs_from(tmp_path, files: dict):
    """The jobs these files make (name -> ASCII text, a list of pages for a PDF of them (pdf_of), or None for a 6-page
    transcript PDF), read as the window reads them."""
    paths = []
    for name, text in files.items():
        p = tmp_path / name
        if text is None:
            transcript_pdf(p, pages=6)
        elif isinstance(text, list):
            pdf_of(p, text)
        else:
            p.write_bytes(text.encode("ascii"))
        paths.append(str(p))
    s = pat_settings()
    docs, errors = read_docs(paths, s)
    assert not errors
    return group(docs, s)


def six_pages(**kw) -> str:
    """Six pages, 1-6, all Pat Reporter's."""
    return ascii_transcript([(1, "pr", ASCII_TITLE)] + [(n, "pr", dialogue()) for n in range(2, 7)], **kw)


def test_the_same_day_as_its_ascii_and_another_copy_is_counted_once(tmp_path):
    (j,) = jobs_from(tmp_path, {"Roe.txt": two_reporters(), "Roe corrected.txt": two_reporters()})
    assert j.transcript_pages() == 6 and j.your_pages() == 3 and j.page_numbers() == [1, 2, 3, 4, 5, 6]
    assert "Roe corrected.txt: not counted, Roe.txt has its pages" in j.pages_help()[0]


def test_a_day_s_ascii_has_the_pages_of_the_takes_it_was_made_from(tmp_path):
    whole = two_reporters()
    first = ascii_transcript([(1, "pr", ASCII_TITLE)] + [(n, "pr", dialogue()) for n in (2, 3)])
    second = ascii_transcript([(n, "ds", dialogue()) for n in (4, 5, 6)])
    (j,) = jobs_from(tmp_path, {"take 1.txt": first, "Roe.txt": whole, "take 2.txt": second})
    assert j.transcript_pages() == 6 and j.your_pages() == 3
    assert [d.ing.name for d in j.transcripts()] == ["Roe.txt"]


def test_a_pdf_has_the_pages_of_its_ascii_and_wins(tmp_path):
    pages = [(1, "pr", ASCII_TITLE)] + [(n, "pr", dialogue()) for n in range(2, 7)]
    (j,) = jobs_from(tmp_path, {"Roe.txt": ascii_transcript(pages), "Roe.pdf": pages})
    assert [d.ing.name for d in j.transcripts()] == ["Roe.pdf"] and j.transcript_pages() == 6
    assert "Roe.txt: not counted, Roe.pdf has its pages" in j.pages_help()[0]


def test_takes_numbered_from_1_by_one_reporter_are_different_pages(tmp_path):
    # (the CAT software numbers each take from 1: the same numbers and initials, other words)
    morning = ascii_transcript([(1, "pr", ASCII_TITLE)] + [(n, "pr", dialogue(words="the morning")) for n in range(2, 8)])
    afternoon = ascii_transcript([(n, "pr", dialogue(words="after lunch")) for n in range(1, 5)])
    (j,) = jobs_from(tmp_path, {"26-06-03--10-15.txt": morning, "26-06-03--14-02.txt": afternoon})
    assert j.transcript_pages() == 11 and not j.same_pages()


def test_a_take_renumbered_in_the_day_s_draft_is_found_by_its_words(tmp_path):
    # (the draft numbers the afternoon take on from the morning's: 1-3 in the take file, 4-6 in the draft)
    morning = [(n, "pr", dialogue(words="the morning")) for n in (1, 2, 3)]
    afternoon = [(n, "ds", dialogue(words="after lunch")) for n in (1, 2, 3)]
    draft = morning + [(n + 3, i, lines) for n, i, lines in afternoon]
    (j,) = jobs_from(tmp_path, {"26-06-03--10-15.txt": ascii_transcript(morning),
                                "26-06-03--14-02.txt": ascii_transcript(afternoon),
                                "Draft.txt": ascii_transcript(draft)})
    assert [d.ing.name for d in j.transcripts()] == ["Draft.txt"] and j.transcript_pages() == 6


def test_a_chain_of_copies_names_the_one_counted(tmp_path):
    whole = two_reporters()
    first = ascii_transcript([(1, "pr", ASCII_TITLE)] + [(n, "pr", dialogue()) for n in (2, 3)])
    (j,) = jobs_from(tmp_path, {"take 1.txt": first, "Roe.txt": whole, "Roe.pdf": None,
                                "Roe copy.txt": whole})
    assert {(d.ing.name, o.ing.name) for d, o in j.same_pages()} == {("take 1.txt", "Roe.txt"),
                                                                       ("Roe copy.txt", "Roe.txt")}


def test_two_asciis_of_different_pages_both_count(tmp_path):
    other = ascii_transcript([(n, "pr", dialogue(words="cross examination resumed by counsel")) for n in range(7, 13)])
    (j,) = jobs_from(tmp_path, {"Roe.txt": two_reporters(), "Roe 2.txt": other})
    assert j.transcript_pages() == 12


def test_a_record_waits_for_its_ascii_as_for_its_pdf(tmp_path):
    # the transcript is back, one page shorter than the record counted (a corrected export): the count is read again
    for name, text in (("Roe.txt", six_pages()), ("Roe.pdf", None)):
        (j,) = jobs_from(tmp_path, {name: text})
        assert job_origin(j).get("texts", []) == ([name] if name.endswith(".txt") else [])
        counted = j.transcript_pages()
        j.old_sources, j.old_total, j.old_count = [str(tmp_path / name)], counted + 1, counted + 1
        j.old_texts = job_origin(j).get("texts", [])
        j.case.fields["est_pages"] = FieldState(str(counted + 1), SRC_USER)
        assert _all_back(j), name
        settle_old_places(j)
        assert j.old_count == 0 and j.case.fields["est_pages"].source != SRC_USER, name
    assert transcript_files(["a.PDF", "b.txt", "c.eml", "d.docx"], ["B.TXT"]) == ["a.PDF", "b.txt"]


def test_an_older_record_s_text_file_is_no_transcript_to_wait_for(tmp_path):
    # a 2.18 record of a PDF and an order e-mail saved as .txt: the PDF is back (a page shorter), the e-mail isn't
    (j,) = jobs_from(tmp_path, {"Roe.pdf": None})
    counted = j.transcript_pages()
    j.old_sources = [str(tmp_path / "Roe.pdf"), str(tmp_path / "order.txt")]
    j.old_total = j.old_count = counted + 1
    j.case.fields["est_pages"] = FieldState(str(counted + 1), SRC_USER)
    assert transcript_files(j.old_sources) == [str(tmp_path / "Roe.pdf")]
    assert _all_back(j)
    settle_old_places(j)
    assert j.record_count_held() == "" and not j.pages_typed() and j.transcript_pages() == counted


@pytest.mark.parametrize("note", [
    "Hi Pat,\n\nThe days we need:\n" + "".join(f"      {n}  March {n + 2}\n" for n in range(1, 6))
    + "\nexpedited please.  Roe v. Poe.\n",
    "Hi Pat,\n\nThe days we need:\n" + "".join(f"{n} March {n + 2}\n" for n in range(1, 6))
    + "\nexpedited please.  Roe v. Poe.\n",
], ids=["indented list", "list"])
def test_a_note_with_a_numbered_list_keeps_the_rules_of_an_e_mail(note):
    ex = RegexExtractor().extract(ingest_plain("note.txt", note))
    assert best(ex, "delivery") == "Expedited" and best(ex, "case_name").rstrip(".") == "Roe v. Poe"
    assert "3/3/2026" in {c.value for c in ex.fields["dates"]} or any("3/3" in c.value for c in ex.fields["dates"])
    if note.startswith("Hi Pat,\n\nThe days we need:\n      "):  # (indented: no transcript, as in 2.18, so its
        assert ex.doc_kind == "text"                          # speed is asked for: Job.asked_speed reads doc_kind)


def test_a_note_signed_with_initials_is_no_page_to_bill():
    note = "Days we need:\n" + "".join(f"  {n}  March {n + 2}\n" for n in range(1, 6)) + "\n2026\n\nAl\n"
    ing = ingest_plain("note.txt", note)
    assert not ing.has_pages and ing.page_count == 0


def test_a_form_feed_before_each_page_adds_no_blank_page(tmp_path):
    text = "".join("\f" + page for page in two_reporters().split("\f") if page)
    assert text.startswith("\f")
    facts = read_text_pages(decode_text(text.encode("ascii")))
    assert [f.mark.number for f in facts] == [1, 2, 3, 4, 5, 6]
    (j,) = jobs_from(tmp_path, {"Roe.txt": text})
    assert j.transcript_pages() == 6 and j.your_pages() == 3


def test_a_page_printing_0_takes_the_number_in_its_running_head():
    page = lambda n: "\n".join([" " * 70 + "0", " " * 37 + "Proceedings" + " " * 20 + str(n), ""]
                                + [f"{k:>12}    words" for k in range(1, 26)] + ["", " " * 70 + "pr"])
    facts = read_text_pages("\f".join(page(n) for n in (151, 152, 153)))
    assert [f.mark.number for f in facts] == [151, 152, 153]


@pytest.mark.parametrize("name", ["12-05-24--09-30.txt", "06-03-26--10-15.txt"])
def test_a_us_date_in_a_file_name_is_no_cat_date(name):
    ex = RegexExtractor().extract(ingest_plain(name, "Notes for the day."))
    assert "dates" not in ex.fields


def test_the_cat_file_name_s_date_outranks_a_date_in_the_testimony(tmp_path):
    # (a take with no title page: a date alone on one of its first lines, read out in the testimony)
    lines = ["          September 21, 2018"] + dialogue(24)
    take = ascii_transcript([(n, "ds", lines) for n in range(40, 46)])
    (j,) = jobs_from(tmp_path, {"26-06-03--14-35.txt": take})
    assert j.case.get("dates") == "6/3/2026"


def test_a_stray_byte_leaves_no_replacement_character():
    assert decode_text(b"\xef\xbb\xbfRoe \xff v Poe") == "Roe  v Poe"


def test_an_indented_list_numbered_with_one_space_is_no_transcript():
    # (OCR text has no indentation: the one-space line numbers OCR reads keep their old margin)
    assert not looks_like_transcript("Days:\n" + "".join(f"      {n} March {n + 2}\n" for n in range(1, 6)))


def test_the_ai_may_not_tick_an_orderer_from_an_ascii_transcript():
    # (a transcript lists who appeared, not who ordered; its lines numbered 10 spaces in look like no transcript to the
    # narrow margin, so the pages counted say so)
    from minute_filler.extract_llm import OllamaExtractor
    ing = ingest_plain("26-06-03--10-15.txt", decode_text(two_reporters().encode("ascii")))
    reply = {"attorneys": [{"name": "Alex Doe", "firm": "Example Law Group PC", "is_requester": True}]}
    ex = OllamaExtractor(pat_settings())._to_extraction(reply, ing.text, ing.kind, ing.has_pages)
    assert ing.has_pages and ex.attorneys and not ex.attorneys[0].checked
