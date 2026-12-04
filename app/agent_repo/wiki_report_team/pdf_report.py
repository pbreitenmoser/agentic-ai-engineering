"""Render the multilingual Wikipedia report as a PDF (fpdf2)."""

import os
import re
import unicodedata
from datetime import UTC, datetime
from pathlib import Path

from fpdf import FPDF

# Unicode TTF fonts (French/Italian typography: œ, « », “ ”, –, …). The Docker image
# installs fonts-dejavu-core; PDF_FONT_DIR can point to another DejaVu directory.
_FONT_DIRS = [
    os.getenv("PDF_FONT_DIR", ""),
    "/usr/share/fonts/truetype/dejavu",
    "/usr/share/fonts/dejavu",
    "/Library/Fonts",
]

# Fallback for the latin-1-only core fonts if no TTF font is available.
_LATIN1_REPLACEMENTS = {
    "œ": "oe", "Œ": "OE", "“": '"', "”": '"', "„": '"', "‘": "'", "’": "'", "‚": "'",
    "–": "-", "—": "-", "…": "...", "•": "-", "€": "EUR", " ": " ", " ": " ",
}

_ACCENT = (37, 99, 235)  # blue headings
_MUTED = (107, 114, 128)


def _find_font_dir() -> Path | None:
    for d in _FONT_DIRS:
        if d and (Path(d) / "DejaVuSans.ttf").exists() and (Path(d) / "DejaVuSans-Bold.ttf").exists():
            return Path(d)
    return None


def _strip_unsupported(text: str) -> str:
    """Remove emoji / pictographs (not in DejaVu Sans) and zero-width joiners."""
    return "".join(
        c for c in text
        if ord(c) < 0x2600 or (0x2600 <= ord(c) < 0x2700 and unicodedata.category(c) != "So")
    ).replace("‍", "").replace("️", "")


class _ReportPDF(FPDF):
    def __init__(self, footer_text: str) -> None:
        super().__init__(format="A4")
        self.footer_text = footer_text
        font_dir = _find_font_dir()
        self.unicode = font_dir is not None
        if font_dir:
            self.add_font("DejaVu", "", str(font_dir / "DejaVuSans.ttf"))
            self.add_font("DejaVu", "B", str(font_dir / "DejaVuSans-Bold.ttf"))
            oblique = font_dir / "DejaVuSans-Oblique.ttf"
            self.add_font("DejaVu", "I", str(oblique if oblique.exists() else font_dir / "DejaVuSans.ttf"))
            bold_oblique = font_dir / "DejaVuSans-BoldOblique.ttf"
            self.add_font("DejaVu", "BI", str(bold_oblique if bold_oblique.exists() else font_dir / "DejaVuSans-Bold.ttf"))
            self.base_font = "DejaVu"
        else:
            self.base_font = "helvetica"
        self.set_auto_page_break(auto=True, margin=18)
        self.set_margins(18, 18, 18)

    def clean(self, text: str) -> str:
        text = _strip_unsupported(text)
        if not self.unicode:
            for src, dst in _LATIN1_REPLACEMENTS.items():
                text = text.replace(src, dst)
            text = text.encode("latin-1", "replace").decode("latin-1")
        return text

    def footer(self) -> None:
        self.set_y(-12)
        self.set_font(self.base_font, "", 8)
        self.set_text_color(*_MUTED)
        self.cell(0, 6, self.clean(self.footer_text), align="L")
        self.cell(0, 6, f"{self.page_no()}/{{nb}}", align="R")


def _inline(text: str) -> str:
    """Markdown inline -> fpdf2 markdown subset (**bold**, __italic__)."""
    text = re.sub(r"\[([^\]]+)\]\((https?://[^)]+)\)", r"\1 (\2)", text)  # links
    text = re.sub(r"`([^`]+)`", r"\1", text)  # inline code
    text = re.sub(r"(?<![*\w])\*([^*\n]+)\*(?![*\w])", r"__\1__", text)  # *italic*
    return text.replace("--", "–")  # '--' would toggle underline in fpdf2 markdown


def _render_markdown(pdf: _ReportPDF, markdown: str) -> None:
    """Render the Markdown subset produced by the agents (headings, bullets, bold)."""
    width = pdf.w - pdf.l_margin - pdf.r_margin
    for raw in markdown.splitlines():
        line = raw.rstrip()
        stripped = line.strip()
        if not stripped:
            pdf.ln(2.5)
            continue
        if re.fullmatch(r"[-*_]{3,}", stripped):  # horizontal rule
            pdf.ln(1)
            y = pdf.get_y()
            pdf.set_draw_color(220, 220, 220)
            pdf.line(pdf.l_margin, y, pdf.l_margin + width, y)
            pdf.ln(3)
            continue
        heading = re.match(r"(#{1,6})\s+(.*)", stripped)
        if heading:
            size = {1: 14, 2: 13, 3: 12}.get(len(heading.group(1)), 11)
            pdf.ln(1.5)
            pdf.set_font(pdf.base_font, "B", size)
            pdf.set_text_color(*_ACCENT)
            pdf.multi_cell(width, size * 0.5, pdf.clean(heading.group(2).replace("**", "")), new_x="LMARGIN", new_y="NEXT")
            pdf.set_text_color(0, 0, 0)
            pdf.ln(1)
            continue
        pdf.set_font(pdf.base_font, "", 10.5)
        bullet = re.match(r"^(\s*)([*\-+]|\d+[.)])\s+(.*)", line)
        if bullet:
            indent = 4 + min(len(bullet.group(1)) // 2, 3) * 5
            marker = ("•" if pdf.unicode else "-") if not bullet.group(2)[0].isdigit() else bullet.group(2)
            pdf.set_x(pdf.l_margin + indent)
            pdf.cell(5, 5.5, marker)
            pdf.multi_cell(width - indent - 5, 5.5, pdf.clean(_inline(bullet.group(3))), markdown=True, align="L", new_x="LMARGIN", new_y="NEXT")
        else:
            pdf.multi_cell(width, 5.5, pdf.clean(_inline(stripped)), markdown=True, align="L", new_x="LMARGIN", new_y="NEXT")


def build_report_pdf(
    *,
    article_title: str,
    article_url: str,
    question: str,
    sections: list[tuple[str, str]],
    generated_at: datetime | None = None,
) -> bytes:
    """Build the PDF.

    Args:
        article_title: Wikipedia article title.
        article_url: Wikipedia article URL.
        question: The user's original question.
        sections: ``(heading, markdown_text)`` per language, in display order.
        generated_at: Timestamp shown in the header (default: now, UTC).
    """
    generated_at = generated_at or datetime.now(UTC)
    pdf = _ReportPDF(footer_text=f"Wikipedia report: {article_title} · Source: {article_url}")
    width_mm = 210 - 36

    for index, (heading, text) in enumerate(sections):
        pdf.add_page()
        if index == 0:
            pdf.set_font(pdf.base_font, "B", 18)
            pdf.multi_cell(width_mm, 9, pdf.clean(f"Wikipedia report: {article_title}"), new_x="LMARGIN", new_y="NEXT")
            pdf.ln(1)
            pdf.set_font(pdf.base_font, "", 9.5)
            pdf.set_text_color(*_MUTED)
            meta = [
                f"Question: {question}",
                f"Source: {article_url} (Wikipedia, CC BY-SA 4.0)",
                f"Created: {generated_at:%Y-%m-%d %H:%M} UTC · Languages: "
                + ", ".join(h for h, _ in sections),
            ]
            for item in meta:
                pdf.multi_cell(width_mm, 5, pdf.clean(item), new_x="LMARGIN", new_y="NEXT")
            pdf.set_text_color(0, 0, 0)
            pdf.ln(3)
        # Language section header bar
        pdf.set_fill_color(239, 246, 255)
        pdf.set_text_color(*_ACCENT)
        pdf.set_font(pdf.base_font, "B", 15)
        pdf.cell(width_mm, 10, pdf.clean(f"  {heading}"), fill=True, new_x="LMARGIN", new_y="NEXT")
        pdf.set_text_color(0, 0, 0)
        pdf.ln(3)
        _render_markdown(pdf, text)

    return bytes(pdf.output())
