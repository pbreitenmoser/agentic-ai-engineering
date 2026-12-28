"""Render the multilingual Wikipedia report as a PDF (fpdf2)."""

from datetime import UTC, datetime

from app.context.artifacts.markdown_pdf import ACCENT, MUTED, MarkdownPDF, render_markdown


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
    pdf = MarkdownPDF(footer_text=f"Wikipedia report: {article_title} · Source: {article_url}")
    width_mm = 210 - 36

    for index, (heading, text) in enumerate(sections):
        pdf.add_page()
        if index == 0:
            pdf.set_font(pdf.base_font, "B", 18)
            pdf.multi_cell(width_mm, 9, pdf.clean(f"Wikipedia report: {article_title}"), new_x="LMARGIN", new_y="NEXT")
            pdf.ln(1)
            pdf.set_font(pdf.base_font, "", 9.5)
            pdf.set_text_color(*MUTED)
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
        pdf.set_text_color(*ACCENT)
        pdf.set_font(pdf.base_font, "B", 15)
        pdf.cell(width_mm, 10, pdf.clean(f"  {heading}"), fill=True, new_x="LMARGIN", new_y="NEXT")
        pdf.set_text_color(0, 0, 0)
        pdf.ln(3)
        render_markdown(pdf, text)

    return bytes(pdf.output())
