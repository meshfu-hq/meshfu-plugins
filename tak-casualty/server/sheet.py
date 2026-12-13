"""A form as a file for TAK devices: a sheet (the Teams and incidents plugin's service teams.form: a title, boxes and
tables in plain values) written as a PDF, and the PDF wrapped as a TAK data package.

The PDF is written here, with nothing but Python: pages of text, lines and frames in the two standard fonts every
PDF reader has (Helvetica and Helvetica-Bold), so nothing is embedded and nothing is fetched. Those fonts hold the
Western European letters (Windows-1252); any other character is written as "?". Text is wrapped by the fonts' own
widths; a box or a table that does not fit goes on over the next page, with the table's headings again.

The data package is a zip with MANIFEST/manifest.xml naming the file, as TAK apps expect of what they fetch from a
server's list of packages (the same shape MeshFu's own packages have). The same sheet gives the same bytes, so
handing one form over twice does not make two files.
"""
import hashlib, io, uuid, zipfile
from xml.sax.saxutils import quoteattr

PORTRAIT, LANDSCAPE = (612.0, 792.0), (792.0, 612.0)          # US letter, in points
MARGIN, PAD = 36.0, 4.0
TITLE, LABEL, TEXT, CELL, HEAD, FOOT = 13.0, 8.0, 10.0, 8.5, 7.5, 8.0      # font sizes
MOST_PAGES, MOST_PARTS, MOST_ROWS, MOST_TEXT = 200, 60, 2000, 20000

# Helvetica's widths for the printable ASCII characters, in thousandths of the font size (Adobe's font metrics);
# every other character counts as a wide one, so a line never runs over.
_W = [278, 278, 355, 556, 556, 889, 667, 191, 333, 333, 389, 584, 278, 333, 278, 278, 556, 556, 556, 556, 556, 556, 556, 556, 556, 556, 278, 278, 584, 584, 584, 556,
      1015, 667, 667, 722, 722, 667, 611, 778, 722, 278, 500, 667, 556, 833, 722, 778, 667, 778, 722, 667, 611, 722, 667, 944, 667, 667, 611, 278, 278, 278, 469, 556,
      333, 556, 556, 500, 556, 556, 278, 556, 556, 222, 222, 500, 222, 833, 556, 556, 556, 556, 333, 500, 278, 556, 500, 722, 500, 500, 500, 334, 260, 334, 584]
_OTHER, _BOLD = 722, 1.1                           # a character outside ASCII; how much wider the bold font runs, at most


def width(text, size, bold=False):
    """How wide a piece of text is, in points (a little over, never under)."""
    return sum(_W[ord(c) - 32] if 32 <= ord(c) < 127 else _OTHER for c in text) * size / 1000.0 * (_BOLD if bold else 1.0)


def wrap(text, size, room, bold=False):
    """Text as lines that fit a width: broken at its own line ends, then between words, and inside a word only when
    the word alone is wider than the room."""
    out = []
    for para in str(text or "").replace("\r\n", "\n").replace("\r", "\n").replace("\t", " ").split("\n"):
        line = ""
        for word in para.split(" "):
            trial = word if not line else line + " " + word
            if width(trial, size, bold) <= room:
                line = trial
                continue
            if line:
                out.append(line)
            while width(word, size, bold) > room and len(word) > 1:      # a word wider than the room: cut where it fills it
                n = 1
                while n < len(word) and width(word[:n + 1], size, bold) <= room:
                    n += 1
                out.append(word[:n])
                word = word[n:]
            line = word
        out.append(line)
    return out or [""]


def _pdf_text(text):
    """Text as a PDF string in Windows-1252: what the font does not hold is "?"."""
    out = []
    for b in str(text).encode("cp1252", "replace"):
        if b in (0x28, 0x29, 0x5C):
            out.append("\\" + chr(b))
        elif 32 <= b < 127:
            out.append(chr(b))
        else:
            out.append("\\%03o" % b)
    return "(" + "".join(out) + ")"


class _Doc:
    """Pages being written: a place on the current page (y, counted down from the top) and what is drawn on each."""

    def __init__(self, landscape=False):
        self.w, self.h = LANDSCAPE if landscape else PORTRAIT
        self.pages, self.y = [[]], MARGIN
        self.left, self.right, self.bottom = MARGIN, self.w - MARGIN, self.h - MARGIN - 16      # room kept for the footer

    def room(self):
        return self.bottom - self.y

    def page(self):
        if len(self.pages) >= MOST_PAGES:
            raise ValueError("That form is longer than %d pages." % MOST_PAGES)
        self.pages.append([])
        self.y = MARGIN

    def text(self, x, y, text, size, bold=False, to=None):
        if text:
            self.pages[to if to is not None else -1].append("BT /F%d %.1f Tf %.2f %.2f Td %s Tj ET" % (2 if bold else 1, size, x, self.h - y, _pdf_text(text)))

    def frame(self, x, y, w, h):
        self.pages[-1].append("%.2f %.2f %.2f %.2f re S" % (x, self.h - y - h, w, h))

    def out(self, title, footer, note):
        """The finished file. Every page gets the footer: what form it is, the note, and its number."""
        n = len(self.pages)
        for i in range(n):
            y = self.h - MARGIN
            self.text(self.left, y, footer, FOOT, to=i)
            self.text((self.w - width(note, FOOT)) / 2, y, note, FOOT, to=i)
            num = "Page %d of %d" % (i + 1, n)
            self.text(self.right - width(num, FOOT), y, num, FOOT, to=i)
        objs = ["<< /Type /Catalog /Pages 2 0 R >>",
                "<< /Type /Pages /Kids [%s] /Count %d >>" % (" ".join("%d 0 R" % (6 + 2 * i) for i in range(n)), n),
                "<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica /Encoding /WinAnsiEncoding >>",
                "<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica-Bold /Encoding /WinAnsiEncoding >>",
                "<< /Title %s /Producer (MeshFu) >>" % _pdf_text(title)]
        for i, ops in enumerate(self.pages):
            body = "0.5 w\n" + "\n".join(ops) + "\n"
            objs.append("<< /Type /Page /Parent 2 0 R /MediaBox [0 0 %d %d] /Resources << /Font << /F1 3 0 R /F2 4 0 R >> >> /Contents %d 0 R >>" % (self.w, self.h, 7 + 2 * i))
            objs.append("<< /Length %d >>\nstream\n%sendstream" % (len(body), body))
        buf, at = bytearray(b"%PDF-1.4\n%\xe2\xe3\xcf\xd3\n"), []
        for i, o in enumerate(objs):
            at.append(len(buf))
            buf += ("%d 0 obj\n%s\nendobj\n" % (i + 1, o)).encode("ascii")
        xref = len(buf)
        buf += ("xref\n0 %d\n0000000000 65535 f \n" % (len(objs) + 1)).encode("ascii")
        buf += "".join("%010d 00000 n \n" % a for a in at).encode("ascii")
        buf += ("trailer\n<< /Size %d /Root 1 0 R /Info 5 0 R >>\nstartxref\n%d\n%%%%EOF\n" % (len(objs) + 1, xref)).encode("ascii")
        return bytes(buf)


def _box(doc, label, value, least=1):
    """One box: its label in small bold letters, its value under it; over as many pages as it needs."""
    wide = doc.right - doc.left
    lines = wrap(str(value or "")[:MOST_TEXT], TEXT, wide - 2 * PAD)
    lines += [""] * max(0, int(least or 1) - len(lines))
    step, head, first = TEXT + 2, LABEL + 3, True
    while lines or first:
        fit = int((doc.room() - head - 2 * PAD) // step)
        if fit < 1:
            doc.page()
            continue
        part, lines = lines[:fit], lines[fit:]
        high = head + len(part) * step + 2 * PAD
        doc.frame(doc.left, doc.y, wide, high)
        doc.text(doc.left + PAD, doc.y + PAD + LABEL, label if first else label + " (continued)", LABEL, bold=True)
        for i, line in enumerate(part):
            doc.text(doc.left + PAD, doc.y + PAD + head + i * step + TEXT - 2, line, TEXT)
        doc.y += high
        first = False
        if lines:
            doc.page()


def _table(doc, label, columns, rows):
    """One table: its label, its headings, a row for each row; the headings again on every page it goes on to."""
    wide = doc.right - doc.left
    cols = [(str(c[0]), float(c[1]) if len(c) > 1 and isinstance(c[1], (int, float)) and c[1] > 0 else 1.0) for c in list(columns)[:16] if isinstance(c, (list, tuple)) and c] or [("", 1.0)]
    total = sum(w for _, w in cols)
    widths = [wide * w / total for _, w in cols]
    rows = [[str(v if v is not None else "")[:2000] for v in list(r)[:len(cols)]] + [""] * (len(cols) - len(list(r)[:len(cols)])) for r in list(rows)[:MOST_ROWS] if isinstance(r, (list, tuple))]
    rows = rows or [[""] * len(cols) for _ in range(3)]              # an empty table keeps room to write in
    heads = [wrap(name, HEAD, w - 2 * PAD, bold=True) for (name, _), w in zip(cols, widths)]
    head_high = max(len(h) for h in heads) * (HEAD + 2) + 2 * PAD
    step = CELL + 2

    def top(first):
        if doc.room() < LABEL + 2 * PAD + head_high + step + 2 * PAD:
            doc.page()
        doc.frame(doc.left, doc.y, wide, LABEL + 2 * PAD)
        doc.text(doc.left + PAD, doc.y + PAD + LABEL - 1, label if first else label + " (continued)", LABEL, bold=True)
        doc.y += LABEL + 2 * PAD
        x = doc.left
        for h, w in zip(heads, widths):
            doc.frame(x, doc.y, w, head_high)
            for i, line in enumerate(h):
                doc.text(x + PAD, doc.y + PAD + i * (HEAD + 2) + HEAD - 1, line, HEAD, bold=True)
            x += w
        doc.y += head_high
    top(True)
    for r in rows:
        cells = [wrap(v, CELL, w - 2 * PAD) for v, w in zip(r, widths)]
        while any(cells):
            fit = int((doc.room() - 2 * PAD) // step)
            if fit < 1:
                doc.page()
                top(False)
                continue
            part = [c[:fit] for c in cells]
            cells = [c[fit:] for c in cells]
            high = max(1, max(len(c) for c in part)) * step + 2 * PAD
            x = doc.left
            for c, w in zip(part, widths):
                doc.frame(x, doc.y, w, high)
                for i, line in enumerate(c):
                    doc.text(x + PAD, doc.y + PAD + i * step + CELL - 1, line, CELL)
                x += w
            doc.y += high


def pdf(sheet):
    """A sheet as a PDF file (bytes). sheet: {"title", "name", "landscape", "footer", "zone", "parts"}; a part is
    {"label", "value", "lines"} (a box) or {"label", "columns": [[heading, width], ...], "rows": [[cell, ...], ...]}
    (a table). Anything else in it is skipped; sizes are bounded."""
    if not isinstance(sheet, dict):
        raise ValueError("That is not a form.")
    doc = _Doc(bool(sheet.get("landscape")))
    title = " ".join(str(sheet.get("title") or sheet.get("name") or "Form").split())[:120]
    doc.text((doc.w - width(title, TITLE, True)) / 2, doc.y + TITLE, title, TITLE, bold=True)
    doc.y += TITLE + 10
    for p in list(sheet.get("parts") or [])[:MOST_PARTS]:
        if not isinstance(p, dict):
            continue
        label = " ".join(str(p.get("label") or "").split())[:120]
        if isinstance(p.get("columns"), (list, tuple)):
            _table(doc, label, p["columns"], p.get("rows") or [])
        else:
            least = p.get("lines") if isinstance(p.get("lines"), int) and 1 <= p["lines"] <= 30 else 1
            _box(doc, label, p.get("value"), least)
    zone = " ".join(str(sheet.get("zone") or "").split())[:20]
    return doc.out(" ".join(str(sheet.get("name") or title).split())[:120], " ".join(str(sheet.get("footer") or "").split())[:80], ("Times are %s. From MeshFu." % zone) if zone else "From MeshFu.")


def file_name(name, otherwise="form"):
    """A plain file name from a form's name: letters, digits, spaces, dots, dashes, underscores and #; 60 at most."""
    name = "".join(c if (c.isascii() and c.isalnum()) or c in " .-_#" else "_" for c in " ".join(str(name or "").split()))[:60].strip(" ._")
    return name or otherwise


def package(name, files):
    """A TAK data package (bytes): a zip of the given {name in the package: bytes} with the manifest that names them.
    The same name and files give the same bytes."""
    digest = hashlib.sha256(repr(sorted((n, hashlib.sha256(b).hexdigest()) for n, b in files.items())).encode() + name.encode("utf-8")).hexdigest()
    uid = str(uuid.UUID(digest[:32]))
    manifest = ('<MissionPackageManifest version="2"><Configuration><Parameter name="uid" value=%s/><Parameter name="name" value=%s/></Configuration><Contents>%s</Contents></MissionPackageManifest>'
                % (quoteattr(uid), quoteattr(name), "".join('<Content ignore="false" zipEntry=%s/>' % quoteattr(n) for n in files)))
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z:
        for n, data in [("MANIFEST/manifest.xml", manifest.encode("utf-8"))] + list(files.items()):
            info = zipfile.ZipInfo(n, date_time=(2026, 1, 1, 0, 0, 0))         # a fixed date: the same form, the same file
            info.compress_type = zipfile.ZIP_DEFLATED
            info.external_attr = 0o644 << 16
            z.writestr(info, data)
    return buf.getvalue()
