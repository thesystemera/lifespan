from fpdf import FPDF

BULLET = chr(8226)

class _DocPDF(FPDF):
    def __init__(self, title: str = "Health Document"):
        super().__init__()
        self.core_fonts_encoding = "windows-1252"
        self.set_auto_page_break(True, 20)
        self._doc_title = title

    def normalize_text(self, text: str) -> str:
        # Core fonts cannot render characters outside cp1252; degrade them instead of raising.
        safe = text.encode(self.core_fonts_encoding, "replace").decode(self.core_fonts_encoding)
        return super().normalize_text(safe)

    def header(self):
        if self.page_no() == 1:
            return
        self.set_font("Helvetica", "B", 8)
        self.set_text_color(140, 140, 140)
        self.cell(0, 6, "LifeSpan", align="L")
        self.ln(6)
        self.set_draw_color(220, 220, 220)
        self.line(self.l_margin, self.get_y(), self.w - self.r_margin, self.get_y())
        self.ln(4)

    def footer(self):
        self.set_y(-15)
        self.set_font("Helvetica", "I", 7)
        self.set_text_color(160, 160, 160)
        self.cell(0, 10, f"Page {self.page_no()}/{{nb}}", align="C")

def generate_document_pdf(doc) -> bytes:
    extracted = doc.extracted_data or {}
    content_md = extracted.get("content_md") or ""
    raw_summary = extracted.get("raw_summary") or ""
    inner = extracted.get("extracted") or {}

    title = (
        extracted.get("title")
        or raw_summary
        or doc.document_type.replace("_", " ").title()
    )

    pdf = _DocPDF(title=title)
    pdf.alias_nb_pages()
    pdf.add_page()

    pdf.set_font("Helvetica", "B", 18)
    pdf.set_text_color(30, 30, 30)
    pdf.multi_cell(0, 10, title)
    pdf.ln(2)

    pdf.set_font("Helvetica", "", 9)
    pdf.set_text_color(120, 120, 120)
    category_label = doc.document_type.replace("_", " ").title()
    pdf.cell(0, 5, f"Category: {category_label}")
    pdf.ln(5)
    if doc.recorded_at:
        date_str = doc.recorded_at.strftime("%Y-%m-%d %H:%M")
        pdf.cell(0, 5, f"Date: {date_str}")
        pdf.ln(5)
    sub = extracted.get("document_subcategory")
    if sub:
        pdf.cell(0, 5, f"Subcategory: {sub.replace('_', ' ').title()}")
        pdf.ln(5)
    pdf.ln(4)

    _divider(pdf)
    pdf.ln(2)

    if content_md or raw_summary:
        if content_md:
            _render_markdown(pdf, content_md)
        elif raw_summary and raw_summary != title:
            pdf.set_font("Helvetica", "", 10)
            pdf.set_text_color(40, 40, 40)
            pdf.multi_cell(0, 5, raw_summary)
        pdf.ln(4)

    has_inner = bool(inner)
    _render_extractions(pdf, inner if has_inner else extracted)

    if doc.raw_notes:
        pdf.ln(4)
        _divider(pdf)
        pdf.ln(2)
        pdf.set_font("Helvetica", "B", 11)
        pdf.set_text_color(60, 60, 60)
        pdf.cell(0, 7, "Notes")
        pdf.ln(10)
        pdf.set_font("Helvetica", "", 10)
        pdf.set_text_color(40, 40, 40)
        pdf.multi_cell(0, 5, doc.raw_notes)

    ai_sections = extracted.get("sections") or []
    if isinstance(ai_sections, list):
        for sec in ai_sections:
            if not isinstance(sec, dict):
                continue
            sec_title = sec.get("title") or sec.get("heading") or ""
            sec_body = sec.get("body") or sec.get("content") or ""
            if not sec_body:
                continue
            pdf.ln(4)
            _divider(pdf)
            pdf.ln(2)
            if sec_title:
                pdf.set_font("Helvetica", "B", 12)
                pdf.set_text_color(40, 40, 40)
                pdf.cell(0, 8, sec_title)
                pdf.ln(10)
            pdf.set_font("Helvetica", "", 10)
            pdf.set_text_color(40, 40, 40)
            _render_markdown(pdf, sec_body)
            pdf.ln(2)

    return pdf.output()

def _divider(pdf):
    pdf.set_draw_color(215, 215, 215)
    pdf.line(pdf.l_margin, pdf.get_y(), pdf.w - pdf.r_margin, pdf.get_y())
    pdf.ln(4)

def _render_markdown(pdf, text: str):
    for line in text.split("\n"):
        stripped = line.strip()
        if not stripped:
            pdf.ln(4)
            continue

        if stripped.startswith("### "):
            pdf.set_font("Helvetica", "B", 11)
            pdf.set_text_color(50, 50, 50)
            pdf.ln(2)
            pdf.multi_cell(0, 6, stripped[4:])
            pdf.set_font("Helvetica", "", 10)
            pdf.set_text_color(40, 40, 40)
            pdf.ln(1)
        elif stripped.startswith("## "):
            pdf.set_font("Helvetica", "B", 12)
            pdf.set_text_color(40, 40, 40)
            pdf.ln(3)
            pdf.multi_cell(0, 7, stripped[3:])
            pdf.set_font("Helvetica", "", 10)
            pdf.set_text_color(40, 40, 40)
            pdf.ln(1)
        elif stripped.startswith("# "):
            pdf.set_font("Helvetica", "B", 13)
            pdf.set_text_color(30, 30, 30)
            pdf.ln(3)
            pdf.multi_cell(0, 8, stripped[2:])
            pdf.set_font("Helvetica", "", 10)
            pdf.set_text_color(40, 40, 40)
            pdf.ln(1)
        elif stripped.startswith("- ") or stripped.startswith("* "):
            pdf.set_font("Helvetica", "", 10)
            pdf.set_text_color(40, 40, 40)
            pdf.cell(5, 5, BULLET)
            pdf.multi_cell(0, 5, _clean_inline(stripped[2:]))
        elif stripped.startswith("|") or stripped.startswith("---"):
            continue
        else:
            pdf.set_font("Helvetica", "", 10)
            pdf.set_text_color(40, 40, 40)
            pdf.multi_cell(0, 5, _clean_inline(stripped))

def _clean_inline(text: str) -> str:
    for char in ("*", "`", "_"):
        text = text.replace(char, "")
    return text

def _render_extractions(pdf, data: dict):
    sections = [
        ("Metrics", "metrics"),
        ("Medications", "medications"),
        ("Supplements", "supplements"),
        ("Diagnoses", "diagnoses"),
        ("Appointments", "appointments"),
        ("Recommendations", "recommendations"),
        ("Orders", "orders"),
    ]

    for section_title, key in sections:
        items = data.get(key)
        if not items or not isinstance(items, list):
            continue

        pdf.ln(4)
        _divider(pdf)
        pdf.ln(2)
        pdf.set_font("Helvetica", "B", 11)
        pdf.set_text_color(60, 60, 60)
        pdf.cell(0, 7, section_title)
        pdf.ln(10)

        for item in items:
            if not isinstance(item, dict):
                continue

            name = item.get("name") or item.get("condition") or item.get("type") or ""
            details = []
            for k, v in item.items():
                if k in ("name", "condition", "type", "status", "date", "confidence"):
                    continue
                if v and isinstance(v, (str, int, float)):
                    details.append(f"{k.replace('_', ' ').title()}: {v}")

            if name:
                pdf.set_font("Helvetica", "B", 10)
                pdf.set_text_color(40, 40, 40)
                pdf.cell(0, 5, str(name))
                pdf.ln(5)

            status = item.get("status") or ""
            item_date = item.get("date") or ""
            if status or item_date:
                pdf.set_font("Helvetica", "", 9)
                pdf.set_text_color(100, 100, 100)
                parts = []
                if status:
                    parts.append(str(status))
                if item_date:
                    parts.append(str(item_date))
                pdf.cell(10, 5, "")
                pdf.cell(0, 5, " | ".join(parts))
                pdf.ln(5)

            if details:
                pdf.set_font("Helvetica", "", 9)
                pdf.set_text_color(90, 90, 90)
                for d in details[:8]:
                    pdf.cell(10, 5, "")
                    pdf.cell(0, 5, str(d)[:120])
                    pdf.ln(5)

            pdf.ln(2)