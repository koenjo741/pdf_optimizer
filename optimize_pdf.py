"""PDF margin/border remover, photo scaler, caption keeper, and pagination utility.

Removes ugly outer margins, browser print headers/footers, frame lines,
and web archive/navigation chrome; scales down oversized article photos;
pulls orphaned photo captions back onto the photo's page so captions never
break onto the next page; and adds clean reading padding and pagination.
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
import pymupdf

ARCHIVE_CHROME_KEYWORDS = (
    "archive.today",
    "archive.ph",
    "webpage capture",
    "gespeichert von",
    "alle mementos",
    "download .zip",
    "kauf mir einen kaffee",
    "wayback machine",
)

NAV_CHROME_KEYWORDS = (
    "anmelden",
    "sign in",
    "login",
    "abonnieren",
    "subscribe",
)


@dataclass(frozen=True)
class CropConfig:
    """Configuration for margin cropping, photo scaling, padding, and pagination."""

    left_margin: float = 29.5
    right_margin_offset: float = 29.5
    top_margin: float = 27.0
    bottom_margin_offset: float = 29.0
    detect_top_chrome: bool = True
    photo_scale: float = 0.72
    pad_top: float = 28.0
    pad_side: float = 12.0
    pad_bottom: float = 34.0
    add_pagination: bool = True
    font_size: float = 9.5


@dataclass(frozen=True)
class OrphanedCaption:
    """Caption lines found at the top of the next page that belong to a photo."""

    lines: tuple[str, ...]
    next_page_top_y: float


def detect_top_chrome_bottom(page: pymupdf.Page, base_top_y: float) -> float:
    """Detect archive/capture banners and top site nav bars on a page."""
    blocks = sorted(page.get_text("blocks"), key=lambda b: b[1])
    chrome_bottom = base_top_y
    found_archive = False

    for b in blocks:
        y0, y1, text = b[1], b[3], b[4]
        if y1 <= base_top_y or y0 > 140:
            continue
        lower = text.lower()
        if any(kw in lower for kw in ARCHIVE_CHROME_KEYWORDS):
            found_archive = True
            chrome_bottom = max(chrome_bottom, y1)

    if found_archive:
        for b in blocks:
            y0, y1 = b[1], b[3]
            if base_top_y < y0 <= chrome_bottom + 14:
                chrome_bottom = max(chrome_bottom, y1)

    nav_search_limit = chrome_bottom + 55
    candidate_nav_bottom = chrome_bottom
    next_content_top = None

    for b in blocks:
        y0, y1, text = b[1], b[3], b[4].strip()
        if not text or y1 <= chrome_bottom + 2:
            continue
        if y0 <= nav_search_limit and (y1 - y0) <= 22:
            lower = text.lower()
            if any(kw in lower for kw in NAV_CHROME_KEYWORDS) or len(text) <= 40:
                candidate_nav_bottom = max(candidate_nav_bottom, y1)
                continue
        if y0 > candidate_nav_bottom:
            next_content_top = y0
            break

    if (
        candidate_nav_bottom > chrome_bottom
        and next_content_top is not None
        and (next_content_top - candidate_nav_bottom) >= 20
    ):
        chrome_bottom = candidate_nav_bottom

    if chrome_bottom > base_top_y:
        if next_content_top is not None and next_content_top > chrome_bottom + 12:
            return min(chrome_bottom + 14.0, next_content_top - 8.0)
        return chrome_bottom + 10.0

    return base_top_y


def find_primary_photo(page: pymupdf.Page, crop_rect: pymupdf.Rect) -> pymupdf.Rect | None:
    """Find a large article photo inside the cropped region, if present."""
    candidates: list[pymupdf.Rect] = []
    for info in page.get_image_info(xrefs=False):
        bbox = pymupdf.Rect(info["bbox"])
        if bbox.width > 240 and bbox.height > 140:
            clipped = bbox & crop_rect
            if not clipped.is_empty and clipped.height > 100:
                candidates.append(clipped)
    if not candidates:
        return None
    return max(candidates, key=lambda r: r.width * r.height)


@dataclass(frozen=True)
class CaptionBlock:
    """Caption paragraph + optional photo credit, with its vertical end coordinate."""

    body_text: str
    credit_text: str | None
    end_y: float


def _group_caption_lines(raw_lines: list[tuple[float, str]]) -> tuple[str, str | None]:
    """Group raw caption lines into a wrapped body paragraph and optional credit line."""
    if not raw_lines:
        return "", None
    if len(raw_lines) > 1 and raw_lines[-1][0] <= 7.8 and len(raw_lines[-1][1]) < 55:
        credit = raw_lines[-1][1]
        body = " ".join(txt for _, txt in raw_lines[:-1])
        return body, credit
    return " ".join(txt for _, txt in raw_lines), None


def extract_inline_caption(
    page: pymupdf.Page,
    photo_rect: pymupdf.Rect,
    crop_rect: pymupdf.Rect,
) -> CaptionBlock | None:
    """Extract caption lines immediately below a photo so they can be wrapped to photo width."""
    blocks = sorted(page.get_text("blocks"), key=lambda b: b[1])
    raw_lines: list[tuple[float, str]] = []
    last_y1 = photo_rect.y1

    for b in blocks:
        x0, y0, y1, text = b[0], b[1], b[3], b[4].strip()
        if not text or y0 < photo_rect.y1 - 2 or y1 > crop_rect.y1:
            continue
        line_count = max(1, text.count("\n") + 1)
        avg_line_h = (y1 - y0) / line_count
        if y0 <= last_y1 + 22 and x0 < 85 and avg_line_h <= 11.5:
            for line in text.splitlines():
                if line.strip():
                    raw_lines.append((avg_line_h, line.strip()))
            last_y1 = max(last_y1, y1)
        else:
            break

    if not raw_lines:
        return None
    body, credit = _group_caption_lines(raw_lines)
    return CaptionBlock(body_text=body, credit_text=credit, end_y=last_y1)


def detect_orphaned_caption(
    current_page: pymupdf.Page,
    current_crop: pymupdf.Rect,
    photo_rect: pymupdf.Rect | None,
    next_page: pymupdf.Page | None,
    next_base_top_y: float,
) -> OrphanedCaption | None:
    """Detect if a bottom photo's caption spilled onto the top of the next page."""
    if photo_rect is None or next_page is None:
        return None
    # Only consider photos near the bottom with no caption below them on the same page
    if photo_rect.y1 < current_crop.y1 - 80:
        return None

    has_below_text = any(
        b[1] >= photo_rect.y1 - 2 and b[3] <= current_crop.y1 and b[4].strip()
        for b in current_page.get_text("blocks")
    )
    if has_below_text:
        return None

    next_blocks = sorted(next_page.get_text("blocks"), key=lambda b: b[1])
    caption_blocks: list[tuple[float, float, float, str]] = []
    next_body_top = None

    for b in next_blocks:
        x0, y0, y1, text = b[0], b[1], b[3], b[4].strip()
        if not text or y1 <= next_base_top_y:
            continue
        line_count = max(1, text.count("\n") + 1)
        avg_line_h = (y1 - y0) / line_count
        if y0 < next_base_top_y + 40 and x0 < 85 and avg_line_h <= 11.5:
            caption_blocks.append((avg_line_h, y0, y1, text))
        else:
            next_body_top = y0
            break

    if not caption_blocks:
        return None

    last_cap_y1 = caption_blocks[-1][2]
    if next_body_top is not None and (next_body_top - last_cap_y1) < 15:
        return None

    raw_lines = [
        (avg_h, line.strip())
        for avg_h, _, _, txt in caption_blocks
        for line in txt.splitlines()
        if line.strip()
    ]
    body, credit = _group_caption_lines(raw_lines)
    lines = (body, credit) if credit else (body,)
    new_next_top = (next_body_top - 8.0) if next_body_top is not None else (last_cap_y1 + 10.0)
    return OrphanedCaption(lines=lines, next_page_top_y=min(new_next_top, last_cap_y1 + 14.0))


def detect_content_crop_rect(
    page: pymupdf.Page,
    page_index: int,
    config: CropConfig,
    override_top_y: float | None = None,
) -> pymupdf.Rect:
    """Compute the clean crop rectangle for a page, excluding outer chrome."""
    mediabox = page.mediabox
    x0 = mediabox.x0 + config.left_margin
    x1 = mediabox.x1 - config.right_margin_offset
    y0 = override_top_y if override_top_y is not None else (mediabox.y0 + config.top_margin)
    y1 = mediabox.y1 - config.bottom_margin_offset

    if override_top_y is None and config.detect_top_chrome and page_index == 0:
        y0 = detect_top_chrome_bottom(page, y0)

    if x1 <= x0 + 20 or y1 <= y0 + 20:
        return mediabox
    return pymupdf.Rect(x0, y0, x1, y1)


def _draw_wrapped_caption(
    out_page: pymupdf.Page,
    x: float,
    y: float,
    width: float,
    body_text: str,
    credit_text: str | None,
) -> float:
    """Draw caption body + optional credit wrapped strictly within `width`."""
    cursor_y = y
    if body_text:
        font = pymupdf.Font("helv")
        # Estimate wrapped line count to compute exact vertical height
        words = body_text.split()
        line_count = 1
        cur_w = 0.0
        space_w = font.text_length(" ", fontsize=8.0)
        for w in words:
            ww = font.text_length(w, fontsize=8.0)
            if cur_w > 0 and cur_w + space_w + ww > width:
                line_count += 1
                cur_w = ww
            else:
                cur_w = ww if cur_w == 0 else cur_w + space_w + ww
        box_h = line_count * 10.5 + 4.0
        out_page.insert_textbox(
            pymupdf.Rect(x, cursor_y, x + width, cursor_y + box_h),
            body_text,
            fontsize=8.0,
            fontname="helv",
            color=(0.30, 0.30, 0.30),
            align=pymupdf.TEXT_ALIGN_LEFT,
        )
        cursor_y += box_h
    if credit_text:
        out_page.insert_textbox(
            pymupdf.Rect(x, cursor_y, x + width, cursor_y + 12.0),
            credit_text,
            fontsize=6.8,
            fontname="helv",
            color=(0.42, 0.42, 0.42),
            align=pymupdf.TEXT_ALIGN_LEFT,
        )
        cursor_y += 11.0
    return cursor_y


def optimize_pdf(
    input_path: Path,
    output_path: Path,
    config: CropConfig = CropConfig(),
) -> int:
    """Create an optimized PDF with margins removed, scaled photos, and intact captions."""
    src_doc = pymupdf.open(input_path)
    out_doc = pymupdf.open()
    total_pages = len(src_doc)
    next_page_top_overrides: dict[int, float] = {}

    try:
        for index in range(total_pages):
            src_page = src_doc[index]
            crop_rect = detect_content_crop_rect(
                src_page,
                index,
                config,
                override_top_y=next_page_top_overrides.get(index),
            )
            photo_rect = find_primary_photo(src_page, crop_rect) if config.photo_scale < 0.99 else None
            inline_cap = (
                extract_inline_caption(src_page, photo_rect, crop_rect)
                if photo_rect is not None
                else None
            )

            next_page = src_doc[index + 1] if index + 1 < total_pages else None
            next_base_top = (next_page.mediabox.y0 + config.top_margin) if next_page else 0.0
            orphan = detect_orphaned_caption(src_page, crop_rect, photo_rect, next_page, next_base_top)
            if orphan is not None:
                next_page_top_overrides[index + 1] = orphan.next_page_top_y

            target_width = crop_rect.width + 2 * config.pad_side
            scale = config.photo_scale if photo_rect is not None else 1.0
            photo_height_delta = (photo_rect.height * (1.0 - scale)) if photo_rect is not None else 0.0
            orphan_extra_h = (len(orphan.lines) * 14.0 + 16.0) if orphan is not None else 0.0
            inline_extra_h = 14.0 if inline_cap is not None else 0.0

            content_height = crop_rect.height - photo_height_delta + orphan_extra_h + inline_extra_h
            target_height = content_height + config.pad_top + config.pad_bottom

            out_page = out_doc.new_page(width=target_width, height=target_height)

            if photo_rect is None:
                dest = pymupdf.Rect(
                    config.pad_side,
                    config.pad_top,
                    config.pad_side + crop_rect.width,
                    config.pad_top + crop_rect.height,
                )
                out_page.show_pdf_page(dest, src_doc, index, clip=crop_rect)
            else:
                cursor_y = config.pad_top

                # Band A: content above the photo (2pt inset avoids 1px image edge bleed)
                if photo_rect.y0 - 2.0 > crop_rect.y0 + 1:
                    above_clip = pymupdf.Rect(crop_rect.x0, crop_rect.y0, crop_rect.x1, photo_rect.y0 - 2.0)
                    above_dest = pymupdf.Rect(
                        config.pad_side,
                        cursor_y,
                        config.pad_side + crop_rect.width,
                        cursor_y + above_clip.height,
                    )
                    out_page.show_pdf_page(above_dest, src_doc, index, clip=above_clip)
                    cursor_y += above_clip.height

                # Band B: scaled photo, centered horizontally
                new_w = photo_rect.width * scale
                new_h = photo_rect.height * scale
                photo_x = config.pad_side + (crop_rect.width - new_w) / 2.0
                photo_dest = pymupdf.Rect(photo_x, cursor_y, photo_x + new_w, cursor_y + new_h)
                out_page.show_pdf_page(photo_dest, src_doc, index, clip=photo_rect)
                cursor_y += new_h

                # Inline caption wrapped strictly to the photo's width
                below_start_y = photo_rect.y1 + 2.0
                if inline_cap is not None:
                    cursor_y = _draw_wrapped_caption(
                        out_page,
                        photo_x,
                        cursor_y + 7.0,
                        new_w,
                        inline_cap.body_text,
                        inline_cap.credit_text,
                    )
                    below_start_y = max(below_start_y, inline_cap.end_y + 4.0)

                # Band C: remaining content below the photo & caption
                if crop_rect.y1 > below_start_y + 2.0:
                    below_clip = pymupdf.Rect(crop_rect.x0, below_start_y, crop_rect.x1, crop_rect.y1)
                    below_dest = pymupdf.Rect(
                        config.pad_side,
                        cursor_y,
                        config.pad_side + crop_rect.width,
                        cursor_y + below_clip.height,
                    )
                    out_page.show_pdf_page(below_dest, src_doc, index, clip=below_clip)
                    cursor_y += below_clip.height

                # Orphaned caption pulled from top of next page
                if orphan is not None:
                    body = orphan.lines[0]
                    credit = orphan.lines[1] if len(orphan.lines) > 1 else None
                    _draw_wrapped_caption(out_page, photo_x, cursor_y + 7.0, new_w, body, credit)

            if config.add_pagination:
                label = f"{index + 1} / {total_pages}"
                footer_rect = pymupdf.Rect(
                    0,
                    target_height - config.pad_bottom + 8.0,
                    target_width,
                    target_height - 4.0,
                )
                out_page.insert_textbox(
                    footer_rect,
                    label,
                    fontsize=config.font_size,
                    fontname="helv",
                    color=(0.38, 0.38, 0.38),
                    align=pymupdf.TEXT_ALIGN_CENTER,
                )

        output_path.parent.mkdir(parents=True, exist_ok=True)
        out_doc.save(output_path, garbage=4, deflate=True)
    finally:
        out_doc.close()
        src_doc.close()

    return total_pages


def main() -> None:
    """Optimize input/al.pdf into output/al.pdf."""
    input_pdf = Path("input/al.pdf")
    output_pdf = Path("output/al.pdf")
    pages = optimize_pdf(input_pdf, output_pdf)
    print(f"Optimized {pages} pages -> {output_pdf}")


if __name__ == "__main__":
    main()
