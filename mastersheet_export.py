"""
mastersheet_export.py — CSV / XLSX / PDF serializers for filtered Mastersheet rows.
"""

from __future__ import annotations

from io import BytesIO
import pandas as pd


PDF_ROW_CAP = 1000


def to_csv(df: pd.DataFrame) -> bytes:
    return df.to_csv(index=False).encode("utf-8")


def to_xlsx(df: pd.DataFrame) -> bytes:
    buf = BytesIO()
    with pd.ExcelWriter(buf, engine="openpyxl") as writer:
        df.to_excel(writer, index=False, sheet_name="Filtered MQLs")
    return buf.getvalue()


def to_pdf(df: pd.DataFrame) -> bytes:
    # Imported lazily so the rest of the API doesn't pay the reportlab import
    # cost when only csv/xlsx are used.
    from reportlab.lib import colors
    from reportlab.lib.pagesizes import landscape, A3
    from reportlab.lib.styles import getSampleStyleSheet, ParagraphStyle
    from reportlab.platypus import SimpleDocTemplate, Table, TableStyle, Paragraph, Spacer
    from reportlab.lib.units import mm

    total = len(df)
    truncated = total > PDF_ROW_CAP
    df_render = df.head(PDF_ROW_CAP)

    # PDF gets a slimmer set of columns — full output is heavy in landscape.
    pdf_cols = [c for c in (
        "full_name", "current_position", "company_name",
        "person_industry", "person_country", "company_size_from", "email1",
    ) if c in df_render.columns]
    table_df = df_render[pdf_cols].fillna("").astype(str)

    buf = BytesIO()
    doc = SimpleDocTemplate(
        buf, pagesize=landscape(A3),
        leftMargin=10 * mm, rightMargin=10 * mm,
        topMargin=10 * mm, bottomMargin=10 * mm,
    )

    styles = getSampleStyleSheet()
    cell_style = ParagraphStyle(
        "cell", parent=styles["BodyText"], fontSize=7, leading=9, wordWrap="CJK",
    )

    def cell(v: str) -> Paragraph:
        # Cap any single cell so a giant headline doesn't blow up the row.
        return Paragraph((v or "")[:200], cell_style)

    header = [Paragraph(f"<b>{c}</b>", cell_style) for c in pdf_cols]
    rows = [header] + [[cell(v) for v in r] for r in table_df.values.tolist()]

    table = Table(rows, repeatRows=1, hAlign="LEFT")
    table.setStyle(TableStyle([
        ("BACKGROUND", (0, 0), (-1, 0), colors.HexColor("#1f2937")),
        ("TEXTCOLOR",  (0, 0), (-1, 0), colors.whitesmoke),
        ("FONTSIZE",   (0, 0), (-1, 0), 8),
        ("BOTTOMPADDING", (0, 0), (-1, 0), 4),
        ("GRID", (0, 0), (-1, -1), 0.25, colors.HexColor("#d1d5db")),
        ("ROWBACKGROUNDS", (0, 1), (-1, -1), [colors.white, colors.HexColor("#f9fafb")]),
        ("VALIGN", (0, 0), (-1, -1), "TOP"),
    ]))

    title_style = ParagraphStyle("title", parent=styles["Heading2"], fontSize=12)
    footer_style = ParagraphStyle("footer", parent=styles["BodyText"], fontSize=8, textColor=colors.grey)

    elements = [
        Paragraph("Ascendo Mastersheet — Filtered MQLs", title_style),
        Paragraph(
            f"Showing {len(table_df):,} of {total:,} matching rows."
            + (" (Output capped for PDF — use CSV/XLSX for the full set.)" if truncated else ""),
            footer_style,
        ),
        Spacer(1, 6 * mm),
        table,
    ]
    doc.build(elements)
    return buf.getvalue()


EXPORT_MEDIA_TYPES = {
    "csv":  "text/csv",
    "xlsx": "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
    "pdf":  "application/pdf",
}
