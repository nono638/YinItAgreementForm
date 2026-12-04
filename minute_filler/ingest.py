"""Turns any dropped input into plain text (plus images for the AI model).

- PDF with a text layer: text of the first pages (separated by form feeds, "\\f"), page count,
  first page number, what each page of a transcript says about itself, and its own pages without a Min-U-Script
  cover or the word index, read four ways (takes.read_pages, takes.without_cover, takes.count_pages).
- Scanned PDF / photo: Windows' built-in OCR engine (fast, offline). Line
  positions are used to split the page into blocks, so appearance columns stay
  together.
- ASCII transcript (.txt, as the CAT software exports it): read like a transcript PDF (ingest_plain): its title
  pages as text, its pages counted the same four ways (takes.read_text_pages, count_transcript).
- E-mail: pasted text (the usual way) or a saved .eml; also .txt, .htm(l) and .docx.
Text files are decoded by decode_text, whatever encoding a US Windows program saved them in.
"""
from __future__ import annotations

import asyncio
import email
import email.policy
import io
import re
import zipfile
from dataclasses import dataclass, field
from pathlib import Path

import pymupdf
from PIL import Image, ImageOps

from .layout import looks_like_transcript
from .log import describe, log
from .takes import (AGAINST, PageCount, count_pages, counted_marks, index_heading, read_pages, read_text_pages,
                    text_pages, without_cover)

try:  # iPhone photos (.heic/.heif): pillow-heif teaches Pillow to open them (in requirements and the installer)
    from pillow_heif import register_heif_opener
    register_heif_opener()
    HEIF_OK = True
except Exception as e:  # (a source install without it): such a photo then gets a message saying so
    HEIF_OK = False
    log.warning("HEIC photos can't be read: %s", describe(e))

IMAGE_EXT = {".jpg", ".jpeg", ".png", ".bmp", ".gif", ".tif", ".tiff", ".webp", ".heic", ".heif"}
HEIF_EXT = {".heic", ".heif"}
TEXT_PAGES = 3  # a transcript's title and appearances are on its first pages; the rest is dialogue
# pages with line numbers (and no page number) that make a text a transcript's, its pages uncounted: one is a note's
# numbered list as often as a transcript's page. And pages signed with initials that make a transcript's pages counted
# though no page number was read: one is a note's sign-off ("Al") as often (count_transcript)
UNNUMBERED_MIN = 2


@dataclass
class Ingested:
    """One input as text, ready for the extractors. kind is the file it came in, not what it is: a transcript
    saved as an ASCII is kind "text" with its pages counted (has_pages); what the document is, the rules
    extractor says (Extraction.doc_kind)."""
    name: str                      # file name, or "Pasted text" / "Pasted image"
    kind: str                      # pdf / image / email / text
    text: str = ""
    images: list[bytes] = field(default_factory=list)   # JPEG bytes for the AI model
    page_count: int = 0
    first_page_no: int | None = None  # the number printed on a transcript's first page ("358")
    ocr_used: bool = False
    warnings: list[str] = field(default_factory=list)
    # a transcript (PDF or ASCII): one takes.PageMark per page (its number, the reporter's initials...); [] otherwise
    marks: list = field(default_factory=list)
    count: PageCount | None = None  # a transcript: its own pages, read four ways and reconciled (takes.count_pages)
    index_head: str = ""            # a transcript: the first lines of its word index (may name the case)
    # the pages with a transcript's line numbers, when no page carries a page number: no transcript's pages to count
    # (count_transcript), 0 otherwise
    unnumbered: int = 0

    @property
    def has_pages(self) -> bool:
        """It has pages to count: a PDF (every page of it, when its pages couldn't be read: count is None then), or
        an ASCII transcript whose pages were read (ingest_plain sets page_count only then), but not one whose pages
        have line numbers and no page numbers (unnumbered). What the total pages and your pages are counted from."""
        return self.page_count > 0 and not self.unnumbered

    @property
    def laid_out(self) -> bool:
        """Its pages are laid out as a transcript's: counted (has_pages), or UNNUMBERED_MIN pages or more with line
        numbers though none has a page number (read as a transcript all the same, its pages not counted). A note
        with one numbered list is not."""
        return self.has_pages or self.unnumbered >= UNNUMBERED_MIN

    @property
    def file_type(self) -> str:
        """The type of file it came in, as the window names it: its extension in capitals ("PDF", "TXT", "JPG"),
        else, for something pasted or a name without one, its kind ("text", "photo", "PDF", "e-mail"). A name's last
        dot is no extension when what follows isn't one ("Roe v. Poe", "Roe 6.3.2026")."""
        ext = Path(self.name).suffix[1:]
        if re.fullmatch(r"[A-Za-z][A-Za-z0-9]{0,4}", ext):
            return ext.upper()
        return {"image": "photo", "pdf": "PDF", "email": "e-mail"}.get(self.kind, "text")


# --------------------------------------------------------------------- OCR

def _winrt_ocr(png: bytes):
    """Runs Windows OCR over PNG bytes and returns its OcrResult. Raises when no OCR language is installed."""
    from winrt.windows.graphics.imaging import BitmapDecoder
    from winrt.windows.media.ocr import OcrEngine
    from winrt.windows.storage.streams import DataWriter, InMemoryRandomAccessStream

    async def run():
        stream = InMemoryRandomAccessStream()
        writer = DataWriter(stream)
        writer.write_bytes(png)
        await writer.store_async()
        stream.seek(0)
        decoder = await BitmapDecoder.create_async(stream)
        bitmap = await decoder.get_software_bitmap_async()
        engine = OcrEngine.try_create_from_user_profile_languages()
        if engine is None:
            raise RuntimeError("No Windows OCR language pack is installed")
        return await engine.recognize_async(bitmap)

    return asyncio.run(run())


def ocr_image(img: Image.Image) -> str:
    """OCR a PIL image; returns text with blank lines between visual blocks."""
    from winrt.windows.media.ocr import OcrEngine

    img = img.convert("RGB")
    img.thumbnail((OcrEngine.max_image_dimension,) * 2)  # Windows OCR refuses larger images
    buf = io.BytesIO()
    img.save(buf, "PNG")
    result = _winrt_ocr(buf.getvalue())

    lines = []
    for ln in result.lines:
        rects = [w.bounding_rect for w in ln.words]
        if not rects:
            continue
        x = min(r.x for r in rects)
        y = min(r.y for r in rects)
        h = max(r.y + r.height for r in rects) - y
        lines.append((x, y, h, ln.text))
    if not lines:
        return ""
    heights = sorted(l[2] for l in lines)
    typical = heights[len(heights) // 2] or 10

    # A new block starts after a gap of more than a line, when the text jumps back up the page (the
    # next column), or when it starts far to the left or right of the line before.
    out, prev = [], None
    for x, y, h, text in lines:
        if prev is not None:
            px, py, ph = prev
            gap = y - (py + ph)
            if gap > typical * 1.1 or y < py - typical or abs(x - px) > typical * 4:
                out.append("")
        out.append(text)
        prev = (x, y, h)
    return "\n".join(out)


def ocr_available() -> bool:
    """True when Windows OCR works here (the winrt packages load and a language pack is installed)."""
    try:
        from winrt.windows.media.ocr import OcrEngine
        return OcrEngine.try_create_from_user_profile_languages() is not None
    except Exception:
        return False


def _jpeg(img: Image.Image, max_side: int = 1400) -> bytes:
    """The image as JPEG bytes, at most `max_side` pixels each way (enough for the AI model to read)."""
    img = img.convert("RGB")
    img.thumbnail((max_side, max_side))
    buf = io.BytesIO()
    img.save(buf, "JPEG", quality=88)
    return buf.getvalue()


# ------------------------------------------------------------------ inputs

def ingest_image(path: Path) -> Ingested:
    """A photo or scan file, turned upright (phone photos store their rotation separately) and read."""
    with Image.open(path) as img:  # closed again, so the file can be moved or deleted while the app is open
        return ingest_pil(ImageOps.exif_transpose(img), path.name)


def ingest_pil(img: Image.Image, name: str = "Pasted image") -> Ingested:
    """An image (pasted or from a file): its OCR text, and the picture itself for the AI model. Without
    OCR the text stays blank and a warning says why."""
    ing = Ingested(name, "image", images=[_jpeg(img)])
    try:
        ing.text = ocr_image(img)
        ing.ocr_used = True
    except Exception as e:  # pragma: no cover - depends on Windows install
        ing.warnings.append(f"Windows OCR failed ({e}); only the AI model can read this image.")
    return ing


def ingest_pdf(path: Path) -> Ingested:
    """A PDF file: see _read_pdf."""
    with pymupdf.open(path) as doc:  # closed again, so the file can be moved or deleted while the app is open
        return _read_pdf(doc, path.name)


def _read_pdf(doc: pymupdf.Document, name: str) -> Ingested:
    """The text of the first TEXT_PAGES pages (OCR for scanned ones, whose pictures also go to the
    AI model), the page count, the number printed on the first page, and the page marks. A Min-U-Script cover is
    left out of the pages once, by count_transcript (takes.without_cover; count.cover says so): every place in marks, and so every
    place the app keeps or bills, is counted without it. The text keeps it, for the fields it says."""
    ing = Ingested(name, "pdf", page_count=doc.page_count)
    parts = []
    for i in range(min(TEXT_PAGES, doc.page_count)):
        page = doc[i]
        text = page.get_text()
        if len(text.strip()) < 40:  # scanned page
            pix = page.get_pixmap(dpi=200)
            img = Image.frombytes("RGB", (pix.width, pix.height), pix.samples)
            ing.images.append(_jpeg(img))
            try:
                text = ocr_image(img)
                ing.ocr_used = True
            except Exception as e:  # pragma: no cover
                ing.warnings.append(f"OCR failed on page {i + 1}: {e}")
        parts.append(text)
    ing.text = "\n\f\n".join(parts)
    # Transcript pages carry their own page number at the top (e.g. "   358").
    m = re.match(r"\s*(\d{1,5})\s*\n", parts[0] if parts else "")
    if m:
        ing.first_page_no = int(m.group(1)) or None  # (a 0 printed where the number goes is no page number)
    try:  # every page: who wrote it, and where the transcript ends (the word index after it isn't counted)
        count_transcript(ing, read_pages(doc), doc.page_count, "PDF")
    except Exception as e:  # the run sheet then has one row for the whole transcript
        log.warning("could not read the pages' initials: %s", describe(e))
    return ing


def count_transcript(ing: Ingested, facts: list, page_count: int, what: str) -> None:
    """Sets a transcript's count, marks and index heading from the facts of its pages (takes.read_pages for a PDF,
    takes.read_text_pages for an ASCII; what names it in the count's warnings, "PDF" or "file"). A Min-U-Script cover
    is left out of the pages here, once (takes.without_cover; count.cover says so).

    A transcript's pages carry line numbers and page numbers; the reporter's initials at the foot are optional (the
    user, 2026-12-03). Pages with line numbers, half the file's or more, when no page has a page number are no
    transcript's to count: nothing is set but unnumbered (Job.pages_help says so). Pages signed with the reporter's
    initials, UNNUMBERED_MIN of them or more, are a transcript's all the same: their numbers may be printed in a way
    not read ("Page 45", "- 45 -"), and they were counted before the rule (one page signed may be a note's sign-off,
    "Al"). Pages that couldn't be read (a scan, after a typed title page with line numbers) have neither: they are
    counted as before (every page of a PDF)."""
    lined = sum(f.lined for f in facts)
    signed = sum(bool(f.mark.initials) for f in facts)
    if lined and lined * 2 >= len(facts) and signed < UNNUMBERED_MIN and not any(
            f.mark.number is not None or f.zero for f in facts):
        ing.unnumbered = lined
        log.info("pages with line numbers but no page numbers: not counted")
        return
    facts, cover = without_cover(facts)
    ing.count = count_pages(facts, page_count - cover, cover, what)
    ing.count.cover = cover
    ing.marks = counted_marks(facts, ing.count)
    ing.index_head = index_heading(facts, ing.count)
    if ing.count.warning or ing.count.note:
        # (numbers only: no case, no file). A PDF without line numbers is seldom a transcript (a scanned
        # page sheet, an invoice): its count is only used if it turns out to be one, so no warning
        loud = log.warning if "lines" in ing.count.readings else log.info
        loud("page count: %s", ing.count.warning or ing.count.note)


def _html_to_text(html: str) -> str:
    """Rough plain text of an HTML page or e-mail: line breaks kept, tags and scripts dropped."""
    html = re.sub(r"(?is)<(script|style).*?</\1>", "", html)
    html = re.sub(r"(?i)<br\s*/?>|</p>|</div>|</tr>", "\n", html)
    text = re.sub(r"<[^>]+>", "", html)
    import html as h
    return h.unescape(text)


def ingest_eml(path: Path) -> Ingested:
    """A saved e-mail: its From/To/Subject/Date lines, then the body (plain text if it has one)."""
    msg = email.message_from_bytes(path.read_bytes(), policy=email.policy.default)
    header = "\n".join(f"{k}: {msg[k]}" for k in ("From", "To", "Subject", "Date") if msg[k])
    body = msg.get_body(preferencelist=("plain", "html"))
    text = body.get_content() if body else ""
    if body is not None and body.get_content_type() == "text/html":
        text = _html_to_text(text)
    return Ingested(path.name, "email", text=f"{header}\n\n{text}")


def ingest_docx(path: Path) -> Ingested:
    """A Word file's text, read straight from its XML: one line per paragraph."""
    with zipfile.ZipFile(path) as z:
        xml = z.read("word/document.xml").decode("utf-8", "ignore")
    xml = re.sub(r"</w:p>", "\n", xml)
    xml = re.sub(r"<w:tab/>", "\t", xml)
    return Ingested(path.name, "text", text=re.sub(r"<[^>]+>", "", xml))


# Byte order marks, longest first: UTF-32's little-endian mark starts with UTF-16's (FF FE), so it is looked for first
_BOMS = ((b"\x00\x00\xfe\xff", "utf-32-be"), (b"\xff\xfe\x00\x00", "utf-32-le"), (b"\xef\xbb\xbf", "utf-8"),
         (b"\xfe\xff", "utf-16-be"), (b"\xff\xfe", "utf-16-le"))
# Control characters a text file can carry that no reader wants: NUL (padding), Ctrl-Z (the end-of-file mark DOS-era
# programs write) and the rest of C0 and DEL, but for tab, line feed and form feed (the page break between the pages
# of an ASCII transcript). Carriage returns are gone by then (decode_text makes every line end a line feed).
_TEXT_CONTROL = re.compile(r"[\x00-\x08\x0b\x0d-\x1f\x7f]")
_CP1252_UNDEFINED = b"\x81\x8d\x8f\x90\x9d"  # the five bytes Windows-1252 gives no character: left out


def _utf16_without_bom(raw: bytes) -> str | None:
    """"utf-16-le" or "utf-16-be" for text saved as UTF-16 with no byte order mark, None otherwise. English text so
    saved has a NUL in every other byte (the high byte of each letter): at least a quarter of the bytes NUL, nearly
    all of them at odd places (little-endian, as Windows writes it) or at even ones. A stray NUL in an 8-bit file is
    no such pattern."""
    sample = raw[:4096]
    nuls = sample.count(0)
    if len(sample) < 4 or nuls < len(sample) / 4:
        return None
    odd = sample[1::2].count(0)
    if odd >= 0.9 * nuls:
        return "utf-16-le"
    if nuls - odd >= 0.9 * nuls:
        return "utf-16-be"
    return None


def decode_text(raw: bytes) -> str:
    """A text file's text, from whatever a US Windows program saved it as: a byte order mark says (UTF-8, UTF-16 or
    UTF-32, either byte order), else UTF-16 with no mark (_utf16_without_bom), else UTF-8 (plain ASCII, which the
    CAT software writes, is UTF-8 too), else Windows-1252 ("ANSI": Notepad's old default, and the CAT software's
    curly quotes and accents). Line ends come back as "\\n" whether written CRLF (Windows), LF or CR alone (old Mac
    programs; read as written, the whole file would be one line); NUL, Ctrl-Z and other control characters are left
    out, the form feeds between a transcript's pages kept. No guessing library: the encodings a US court office
    meets are these, and guessers go wrong on short texts. The log says which one was used."""
    bom, enc = next(((b, e) for b, e in _BOMS if raw.startswith(b)), (b"", None))
    raw = raw[len(bom):]  # (a codec that names its byte order leaves the mark in the text)
    enc = enc or _utf16_without_bom(raw)
    if enc is None:
        try:
            text, enc = raw.decode("utf-8"), "utf-8"
        except UnicodeDecodeError:
            text, enc = raw.translate(None, _CP1252_UNDEFINED).decode("cp1252"), "cp1252"
    else:
        text = raw.decode(enc, "ignore")  # (a stray byte is no letter: "\ufffd" in a name helps nobody)
    if enc != "utf-8" or bom:
        log.info("text file read as %s%s", enc, " (its byte order mark said so)" if bom else "")
    return _TEXT_CONTROL.sub("", text.replace("\r\n", "\n").replace("\r", "\n"))


def ingest_plain(name: str, text: str) -> Ingested:
    """A plain text file: an e-mail or a note, or an ASCII transcript. A transcript (numbered lines, no e-mail
    headers) has its pages read and counted as a PDF's are (takes.read_text_pages, count_transcript), and keeps the
    text of its first TEXT_PAGES pages, as a PDF does, so that the dates and names in the testimony don't compete
    with the title page's. Its pages count only when a page has a transcript's line numbers (8 in a row from 1,
    takes.has_line_numbers) and some page carries a page number (count_transcript); initials are optional. A note
    with a numbered list and a sign-off ("Al") has no pages to bill. Pages with line numbers and no page number keep
    the first pages' text all the same when there are UNNUMBERED_MIN of them (Ingested.laid_out), if the file is
    laid out as a transcript's: a title page first (its "-against-" line: a note names "the plaintiff" and the
    "Index No." too), or the CAT software's form feeds between pages (a note quoting two pages of testimony is
    still a note)."""
    ing = Ingested(name, "text", text=text)  # (a saved e-mail too: as a file, it has always been read as text)
    if has_mail_headers(text) or not looks_like_transcript(text, wide=True):
        return ing
    try:
        facts = read_text_pages(text)
        if not any(f.lined for f in facts):  # (no page of a transcript)
            return ing
        count_transcript(ing, facts, len(facts), "file")
        if ing.unnumbered and not ("\f" in text or re.search("(?im)" + AGAINST, text_pages(text)[0])):
            ing.unnumbered = 0  # (a note quoting a transcript's lines: no title page, no CAT form feeds)
    except Exception as e:  # (still read as a transcript's text, with no pages counted)
        log.warning("could not read the pages of a text transcript: %s", describe(e))
        ing.marks = []
    if ing.marks:
        ing.page_count = len(facts)
        ing.first_page_no = ing.marks[0].number
    else:
        ing.count, ing.index_head = None, ""
    if ing.laid_out:
        ing.text = "\n\f\n".join(text_pages(text)[:TEXT_PAGES])
    return ing


def ingest_file(path: str | Path) -> Ingested:
    """Reads any input file by its extension. A file that can't be read raises ValueError with a
    message for the user (or FileNotFoundError / PermissionError as they are)."""
    path = Path(path)
    ext = path.suffix.lower()
    try:
        return _ingest_file(path, ext)
    except Exception as e:
        log.warning("could not read a %s file: %s", ext or "text", describe(e))
        if type(e) is ValueError or isinstance(e, (FileNotFoundError, PermissionError)):
            raise  # already says what is wrong
        # PyMuPDF, Pillow and zipfile report damaged files in their own words
        if path.stat().st_size == 0:
            raise ValueError("the file is empty") from e
        why = str(e).replace(repr(str(path)), path.name).replace(str(path), path.name)
        raise ValueError(f"this doesn't look like a valid {ext or 'text'} file ({why[:120]})") from e


def _ingest_file(path: Path, ext: str) -> Ingested:
    """ingest_file without the error wording: any other extension is read as text."""
    if ext == ".pdf":
        ing = ingest_pdf(path)
    elif ext in HEIF_EXT and not HEIF_OK:  # else Pillow says the photo isn't valid, which isn't the problem
        raise ValueError("this computer's copy of the app can't read HEIC photos (the pillow-heif library is "
                         "missing). Open the photo, save it as JPG and drop that instead.")
    elif ext in IMAGE_EXT:
        ing = ingest_image(path)
    elif ext == ".eml":
        ing = ingest_eml(path)
    elif ext == ".msg":
        raise ValueError("Outlook .msg files aren't supported. Open the e-mail, copy its text "
                         "(Ctrl+A, Ctrl+C) and paste it into the text box instead.")
    elif ext == ".docx":
        ing = ingest_docx(path)
    elif ext in (".htm", ".html"):
        ing = Ingested(path.name, "text", text=_html_to_text(decode_text(path.read_bytes())))
    else:
        ing = ingest_plain(path.name, decode_text(path.read_bytes()))
    return ing


def ingest_text(text: str, name: str = "Pasted text") -> Ingested:
    """Pasted text; it counts as an e-mail when a line starts with From:, To:, Sent: or Subject:."""
    return Ingested(name, "email" if has_mail_headers(text) else "text", text=text)


def has_mail_headers(text: str) -> bool:
    """A line starts with From:, To:, Sent: or Subject:, as an e-mail's headers do."""
    return bool(re.search(r"(?im)^(from|subject|sent|to):", text))
