"""ส่งออกรายงานการประชุมเป็น Word (.docx) ฟอนต์ TH Sarabun New 16 pt ตามแบบหนังสือราชการ"""
import re

from docx import Document
from docx.enum.table import WD_TABLE_ALIGNMENT
from docx.enum.text import WD_ALIGN_PARAGRAPH
from docx.oxml import OxmlElement
from docx.oxml.ns import qn
from docx.shared import Cm, Pt

THAI_FONT = "TH Sarabun New"
BASE_SIZE = 16


def _set_run_font(run, size=BASE_SIZE, bold=None):
    run.font.name = THAI_FONT
    run.font.size = Pt(size)
    if bold is not None:
        run.bold = bold
    rpr = run._element.get_or_add_rPr()
    rfonts = rpr.find(qn("w:rFonts"))
    if rfonts is None:
        rfonts = OxmlElement("w:rFonts")
        rpr.insert(0, rfonts)
    for attr in ("w:ascii", "w:hAnsi", "w:cs", "w:eastAsia"):
        rfonts.set(qn(attr), THAI_FONT)
    szcs = rpr.find(qn("w:szCs"))
    if szcs is None:
        szcs = OxmlElement("w:szCs")
        rpr.append(szcs)
    szcs.set(qn("w:val"), str(int(size * 2)))
    if bold:
        if rpr.find(qn("w:bCs")) is None:
            rpr.append(OxmlElement("w:bCs"))


def _setup_document() -> Document:
    doc = Document()
    for s in doc.sections:
        s.top_margin, s.bottom_margin = Cm(2.5), Cm(2)
        s.left_margin, s.right_margin = Cm(3), Cm(2)
    normal = doc.styles["Normal"]
    normal.font.name = THAI_FONT
    normal.font.size = Pt(BASE_SIZE)
    rpr = normal.element.get_or_add_rPr()
    rfonts = rpr.find(qn("w:rFonts"))
    if rfonts is None:
        rfonts = OxmlElement("w:rFonts")
        rpr.insert(0, rfonts)
    for attr in ("w:ascii", "w:hAnsi", "w:cs", "w:eastAsia"):
        rfonts.set(qn(attr), THAI_FONT)
    szcs = OxmlElement("w:szCs")
    szcs.set(qn("w:val"), str(BASE_SIZE * 2))
    rpr.append(szcs)
    lang = OxmlElement("w:lang")
    lang.set(qn("w:bidi"), "th-TH")
    rpr.append(lang)
    pf = normal.paragraph_format
    pf.space_after = Pt(0)
    pf.space_before = Pt(0)
    return doc


_INLINE = re.compile(r"(\*\*[^*]+\*\*)")


def _add_inline(paragraph, text, size=BASE_SIZE, bold=False):
    """รองรับ **ตัวหนา** ในบรรทัด"""
    for part in _INLINE.split(text):
        if not part:
            continue
        is_bold = part.startswith("**") and part.endswith("**")
        run = paragraph.add_run(part[2:-2] if is_bold else part)
        _set_run_font(run, size, bold or is_bold)


def _para(doc, text="", align=None, bold=False, size=BASE_SIZE, indent_cm=None, space_before=0):
    p = doc.add_paragraph()
    if align is not None:
        p.alignment = align
    if indent_cm is not None:
        p.paragraph_format.left_indent = Cm(indent_cm)
    if space_before:
        p.paragraph_format.space_before = Pt(space_before)
    if text:
        _add_inline(p, text, size, bold)
    return p


def _add_table(doc, rows):
    rows = [r for r in rows if not re.fullmatch(r"\|?\s*:?-{2,}.*", r.strip())]  # ตัดเส้นคั่น |---|
    cells = [[c.strip() for c in r.strip().strip("|").split("|")] for r in rows]
    if not cells:
        return
    ncol = max(len(r) for r in cells)
    table = doc.add_table(rows=len(cells), cols=ncol)
    table.style = "Table Grid"
    table.alignment = WD_TABLE_ALIGNMENT.CENTER
    for i, row in enumerate(cells):
        for j in range(ncol):
            cell = table.cell(i, j)
            cell.text = ""
            _add_inline(cell.paragraphs[0], row[j] if j < len(row) else "", BASE_SIZE - 2, bold=(i == 0))
    doc.add_paragraph()


def markdown_to_docx(doc, md: str):
    lines = md.splitlines()
    i = 0
    while i < len(lines):
        raw = lines[i]
        line = raw.strip()
        if not line:
            i += 1
            continue
        if line.startswith("|"):
            block = []
            while i < len(lines) and lines[i].strip().startswith("|"):
                block.append(lines[i])
                i += 1
            _add_table(doc, block)
            continue
        if line.startswith("# "):
            _para(doc, line[2:], WD_ALIGN_PARAGRAPH.CENTER, bold=True, size=18, space_before=6)
        elif line.startswith("## "):
            _para(doc, line[3:], bold=True, space_before=8)
        elif line.startswith("### "):
            _para(doc, line[4:], bold=True, indent_cm=0.75, space_before=4)
        elif re.match(r"^[-*•]\s+", line):
            level = (len(raw) - len(raw.lstrip())) // 2
            _para(doc, "•  " + re.sub(r"^[-*•]\s+", "", line), indent_cm=1.25 + 0.75 * level)
        elif re.match(r"^\d+[.)]\s+", line):
            _para(doc, line, indent_cm=1.25)
        elif line in ("---", "***"):
            pass
        else:
            p = _para(doc, line, indent_cm=0.75)
            p.paragraph_format.first_line_indent = Cm(1.25)
        i += 1


def export_docx(path: str, body_md: str, info: dict):
    doc = _setup_document()
    title = info.get("title") or ""
    _para(doc, f"รายงานการประชุม{title}", WD_ALIGN_PARAGRAPH.CENTER, bold=True, size=20)
    if info.get("number"):
        _para(doc, f"ครั้งที่ {info['number']}", WD_ALIGN_PARAGRAPH.CENTER, bold=True)
    if info.get("date"):
        _para(doc, f"เมื่อวันที่ {info['date']}", WD_ALIGN_PARAGRAPH.CENTER, bold=True)
    if info.get("place"):
        _para(doc, f"ณ {info['place']}", WD_ALIGN_PARAGRAPH.CENTER, bold=True)
    _para(doc, "-" * 40, WD_ALIGN_PARAGRAPH.CENTER)

    attendees = info.get("attendees") or []
    if attendees:
        _para(doc, "ผู้มาประชุม", bold=True, space_before=6)
        for n, name in enumerate(attendees, 1):
            _para(doc, f"{n}. {name}", indent_cm=0.75)
    absent = info.get("absent") or []
    if absent:
        _para(doc, "ผู้ไม่มาประชุม", bold=True, space_before=6)
        for n, name in enumerate(absent, 1):
            _para(doc, f"{n}. {name}", indent_cm=0.75)

    if info.get("start_time"):
        _para(doc, f"เริ่มประชุมเวลา {info['start_time']} น.", bold=True, space_before=8)
    if info.get("chair"):
        _para(doc, f"{info['chair']} ประธานในที่ประชุม กล่าวเปิดการประชุมและดำเนินการประชุมตามระเบียบวาระ ดังนี้",
              indent_cm=0.75).paragraph_format.first_line_indent = Cm(1.25)

    markdown_to_docx(doc, body_md)

    if info.get("end_time"):
        _para(doc, f"เลิกประชุมเวลา {info['end_time']} น.", bold=True, space_before=12)

    _para(doc, space_before=24)
    rec = info.get("recorder") or "........................................"
    _para(doc, "(ลงชื่อ)........................................ ผู้จดรายงานการประชุม", WD_ALIGN_PARAGRAPH.RIGHT)
    _para(doc, f"({rec})          ", WD_ALIGN_PARAGRAPH.RIGHT)
    _para(doc, space_before=12)
    _para(doc, "(ลงชื่อ)........................................ ผู้ตรวจรายงานการประชุม", WD_ALIGN_PARAGRAPH.RIGHT)
    _para(doc, "(........................................)          ", WD_ALIGN_PARAGRAPH.RIGHT)
    doc.save(path)


def export_markdown(path: str, body_md: str, info: dict):
    head = [f"# รายงานการประชุม{info.get('title', '')}"]
    for k, label in (("number", "ครั้งที่"), ("date", "วันที่"), ("place", "สถานที่"),
                     ("chair", "ประธาน"), ("start_time", "เริ่มประชุม"), ("end_time", "เลิกประชุม")):
        if info.get(k):
            head.append(f"- **{label}:** {info[k]}")
    if info.get("attendees"):
        head.append("\n**ผู้มาประชุม**\n" + "\n".join(f"{i}. {a}" for i, a in enumerate(info["attendees"], 1)))
    with open(path, "w", encoding="utf-8") as f:
        f.write("\n".join(head) + "\n\n" + body_md + "\n")


def export_text(path: str, text: str):
    with open(path, "w", encoding="utf-8-sig") as f:  # BOM ให้ Notepad เปิดภาษาไทยถูก
        f.write(text)
