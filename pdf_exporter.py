import re
import zipfile
from datetime import datetime
from io import BytesIO
from typing import Any, Dict, List
from xml.sax.saxutils import escape

import pandas as pd
from reportlab.lib import colors
from reportlab.lib.pagesizes import A4
from reportlab.lib.styles import ParagraphStyle, getSampleStyleSheet
from reportlab.lib.units import mm
from reportlab.platypus import (
    Image as RLImage,
    Paragraph,
    SimpleDocTemplate,
    Spacer,
    Table,
    TableStyle,
)


BRAND_GREEN = colors.HexColor("#00B14F")
DARK_TEXT = colors.HexColor("#1F2937")
MUTED_TEXT = colors.HexColor("#6B7280")
LIGHT_BG = colors.HexColor("#F9FAFB")
BORDER_GRAY = colors.HexColor("#E5E7EB")


def sanitize_filename(name: str, fallback: str = "item") -> str:
    cleaned = re.sub(r'[<>:"/\\|?*\x00-\x1f]', "", name).strip()
    cleaned = re.sub(r"\s+", "_", cleaned)
    return cleaned[:60] or fallback


def _rl_image_from_bytes(img_bytes: bytes | None, width_mm: float, height_mm: float):
    if not img_bytes:
        return None
    try:
        bio = BytesIO(img_bytes)
        im = RLImage(bio, width=width_mm * mm, height=height_mm * mm, kind="proportional")
        return im
    except Exception:
        return None


def generate_menu_pdf(
    restaurant_name: str,
    source_url: str,
    items: List[Dict[str, Any]],
    layout_mode: str = "Catalog Grid (2 per row)",
    notes: str = "",
) -> bytes:
    buf = BytesIO()
    doc = SimpleDocTemplate(
        buf,
        pagesize=A4,
        leftMargin=14 * mm,
        rightMargin=14 * mm,
        topMargin=14 * mm,
        bottomMargin=14 * mm,
        title=f"{restaurant_name} - GrabFood Menu",
    )

    styles = getSampleStyleSheet()
    title_style = ParagraphStyle(
        "MenuTitle",
        parent=styles["Heading1"],
        fontSize=18,
        leading=22,
        textColor=DARK_TEXT,
        spaceAfter=2,
    )
    meta_style = ParagraphStyle(
        "MenuMeta",
        parent=styles["Normal"],
        fontSize=9,
        leading=12,
        textColor=MUTED_TEXT,
        spaceAfter=8,
    )
    cat_style = ParagraphStyle(
        "CatHeader",
        parent=styles["Heading2"],
        fontSize=12,
        leading=15,
        textColor=BRAND_GREEN,
        spaceBefore=10,
        spaceAfter=4,
    )
    item_title_style = ParagraphStyle(
        "ItemTitle",
        parent=styles["Normal"],
        fontSize=10,
        leading=13,
        textColor=DARK_TEXT,
    )
    price_style = ParagraphStyle(
        "ItemPrice",
        parent=styles["Normal"],
        fontSize=10,
        leading=13,
        textColor=BRAND_GREEN,
    )
    desc_style = ParagraphStyle(
        "ItemDesc",
        parent=styles["Normal"],
        fontSize=8.5,
        leading=11,
        textColor=MUTED_TEXT,
    )

    story: List[Any] = []
    scraped_at = datetime.now().strftime("%d %b %Y, %I:%M %p")

    story.append(Paragraph(escape(restaurant_name), title_style))
    meta_lines = f"Exported on {escape(scraped_at)} &bull; Total items: {len(items)}"
    if source_url:
        meta_lines += f"<br/>Source: {escape(source_url)}"
    if notes.strip():
        meta_lines += f"<br/>Notes: {escape(notes.strip())}"
    story.append(Paragraph(meta_lines, meta_style))
    story.append(Spacer(1, 4 * mm))

    # Group items by category while preserving order
    grouped: Dict[str, List[Dict[str, Any]]] = {}
    for it in items:
        cat = str(it.get("category") or "Menu").strip()
        grouped.setdefault(cat, []).append(it)

    for category, cat_items in grouped.items():
        story.append(Paragraph(escape(category), cat_style))

        if "Grid" in layout_mode:
            card_width = 88 * mm
            cards = []
            for it in cat_items:
                img_flow = _rl_image_from_bytes(it.get("image_bytes"), 30, 30)
                if img_flow is None:
                    img_flow = Paragraph("<i>No image</i>", desc_style)

                name_p = Paragraph(f"<b>{escape(it.get('food_name', ''))}</b>", item_title_style)
                price_txt = escape(it.get("price", ""))
                price_p = Paragraph(f"<b>{price_txt}</b>" if price_txt else "", price_style)
                desc_txt = escape(it.get("description", ""))
                desc_p = Paragraph(desc_txt, desc_style)

                inner = Table(
                    [[img_flow, [name_p, price_p, Spacer(1, 1.5 * mm), desc_p]]],
                    colWidths=[32 * mm, 52 * mm],
                )
                inner.setStyle(
                    TableStyle(
                        [
                            ("VALIGN", (0, 0), (-1, -1), "TOP"),
                            ("LEFTPADDING", (0, 0), (-1, -1), 3),
                            ("RIGHTPADDING", (0, 0), (-1, -1), 3),
                            ("TOPPADDING", (0, 0), (-1, -1), 3),
                            ("BOTTOMPADDING", (0, 0), (-1, -1), 3),
                        ]
                    )
                )
                cards.append(inner)

            rows = []
            for i in range(0, len(cards), 2):
                left = cards[i]
                right = cards[i + 1] if i + 1 < len(cards) else ""
                rows.append([left, right])

            grid_table = Table(rows, colWidths=[card_width, card_width], hAlign="LEFT")
            grid_table.setStyle(
                TableStyle(
                    [
                        ("BOX", (0, 0), (-1, -1), 0.5, BORDER_GRAY),
                        ("INNERGRID", (0, 0), (-1, -1), 0.5, BORDER_GRAY),
                        ("VALIGN", (0, 0), (-1, -1), "TOP"),
                        ("TOPPADDING", (0, 0), (-1, -1), 4),
                        ("BOTTOMPADDING", (0, 0), (-1, -1), 4),
                    ]
                )
            )
            story.append(grid_table)
        else:
            table_rows = [
                [
                    Paragraph("<b>Photo</b>", item_title_style),
                    Paragraph("<b>Food Name &amp; Description</b>", item_title_style),
                    Paragraph("<b>Price</b>", item_title_style),
                ]
            ]
            for it in cat_items:
                img_flow = _rl_image_from_bytes(it.get("image_bytes"), 22, 22)
                if img_flow is None:
                    img_flow = Paragraph("<i>No image</i>", desc_style)
                details = [Paragraph(f"<b>{escape(it.get('food_name', ''))}</b>", item_title_style)]
                if it.get("description"):
                    details.append(Paragraph(escape(it["description"]), desc_style))
                price_p = Paragraph(f"<b>{escape(it.get('price', ''))}</b>", price_style)
                table_rows.append([img_flow, details, price_p])

            tbl = Table(table_rows, colWidths=[26 * mm, 124 * mm, 30 * mm], repeatRows=1, hAlign="LEFT")
            tbl.setStyle(
                TableStyle(
                    [
                        ("BACKGROUND", (0, 0), (-1, 0), LIGHT_BG),
                        ("BOX", (0, 0), (-1, -1), 0.5, BORDER_GRAY),
                        ("INNERGRID", (0, 0), (-1, -1), 0.5, BORDER_GRAY),
                        ("VALIGN", (0, 0), (-1, -1), "MIDDLE"),
                        ("TOPPADDING", (0, 0), (-1, -1), 4),
                        ("BOTTOMPADDING", (0, 0), (-1, -1), 4),
                    ]
                )
            )
            story.append(tbl)

        story.append(Spacer(1, 3 * mm))

    doc.build(story)
    return buf.getvalue()


def generate_assets_zip(
    restaurant_name: str,
    source_url: str,
    items: List[Dict[str, Any]],
) -> bytes:
    """Creates a ZIP containing an Excel sheet + renamed food images."""
    zip_buf = BytesIO()
    rows_for_excel = []

    with zipfile.ZipFile(zip_buf, "w", zipfile.ZIP_DEFLATED) as zf:
        for idx, it in enumerate(items, start=1):
            safe_food = sanitize_filename(it.get("food_name", ""), f"item_{idx:02d}")
            img_filename = ""
            if it.get("image_bytes"):
                img_filename = f"images/{idx:02d}_{safe_food}.jpg"
                zf.writestr(img_filename, it["image_bytes"])

            rows_for_excel.append(
                {
                    "No.": idx,
                    "Restaurant": restaurant_name,
                    "Category": it.get("category", ""),
                    "Food Name": it.get("food_name", ""),
                    "Price": it.get("price", ""),
                    "Description": it.get("description", ""),
                    "Saved Image File": img_filename,
                    "Original Image URL": it.get("image_url", ""),
                    "Source URL": source_url,
                }
            )

        excel_buf = BytesIO()
        df = pd.DataFrame(rows_for_excel)
        with pd.ExcelWriter(excel_buf, engine="openpyxl") as writer:
            df.to_excel(writer, sheet_name="Menu Items", index=False)
        zf.writestr(f"{sanitize_filename(restaurant_name, 'GrabFood_Menu')}.xlsx", excel_buf.getvalue())

    return zip_buf.getvalue()