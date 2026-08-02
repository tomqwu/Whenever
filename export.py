"""Export utilities for Whenever - PDF and CSV rendering of run_search output.

This module is pure-Python (fpdf2 + stdlib csv) with no system library
dependencies. Both functions consume the dict returned by run_search().
"""
import csv
import io
from fpdf import FPDF
from fpdf.enums import XPos, YPos

# CSV column order matches the roadmap spec exactly
_CSV_COLUMNS = [
    "city", "iata", "dep_date", "ret_date",
    "cheapest_cad", "stops", "duration_min",
    "nonstop_cad", "nonstop_duration_min",
    "chosen", "chosen_cad", "chosen_stops", "chosen_duration_min",
    "airlines", "layovers", "source", "book",
]


def _fmt_airlines(airlines):
    """Render a cell's airlines list as a compact "A, B" string ("" when None/empty)."""
    if not airlines:
        return ""
    return ", ".join(str(a) for a in airlines)


def _fmt_layovers(layovers):
    """Render a cell's layovers as a compact "PEK 1h20m, NRT" string.

    Each layover is its IATA plus an optional duration suffix ("1h20m") when known.
    None/[] (nonstop or no per-stop detail) → "". Missing IATA → "?".
    """
    if not layovers:
        return ""
    parts = []
    for lo in layovers:
        iata = lo.get("iata") or "?"
        dur = _fmt_layover_dur(lo.get("duration_min"))
        parts.append(f"{iata} {dur}" if dur else iata)
    return ", ".join(parts)


def _fmt_layover_dur(minutes):
    """Render minutes as a compact "1h20m" (no space), or "" when None/unparseable."""
    if minutes is None:
        return ""
    try:
        h, m = divmod(int(minutes), 60)
    except (TypeError, ValueError):
        return ""
    return f"{h}h{m:02d}m"


# Leading characters that make a spreadsheet treat a CSV field as a formula
# (CWE-1236). city/iata come from the client request and airlines/book from
# provider responses, so any of them could start a =HYPERLINK(...)-style
# payload that executes when the export is opened in Excel/Sheets.
_CSV_FORMULA_CHARS = ("=", "+", "-", "@", "\t", "\r")


def _csv_safe(v):
    """Neutralize spreadsheet formula injection in one CSV field.

    Prefixes a single quote when the field starts with a formula trigger, the
    standard neutralization (Excel/Sheets then render it as text). Real fields
    are unaffected: prices/stops are non-negative numbers, dates start with a
    digit, and no legitimate city/airline/URL starts with a trigger character.
    """
    s = "" if v is None else str(v)
    if s.startswith(_CSV_FORMULA_CHARS):
        return "'" + s
    return s


def _cell_to_row(city, iata, cell):
    """Convert a grid cell dict to a CSV row list. None values become ''."""
    def _s(v):
        return _csv_safe(v)

    return [
        _csv_safe(city),
        _csv_safe(iata),
        _s(cell.get("dep")),
        _s(cell.get("ret")),
        _s(cell.get("cheapest_cad")),
        _s(cell.get("stops")),
        _s(cell.get("duration_min")),
        _s(cell.get("nonstop_cad")),
        _s(cell.get("nonstop_duration_min")),
        _s(cell.get("chosen")),
        _s(cell.get("chosen_cad")),
        _s(cell.get("chosen_stops")),
        _s(cell.get("chosen_duration_min")),
        _csv_safe(_fmt_airlines(cell.get("airlines"))),
        _csv_safe(_fmt_layovers(cell.get("layovers"))),
        _s(cell.get("source")),
        _s(cell.get("book")),
    ]


def render_csv(result: dict) -> str:
    """Render run_search output as a CSV string.

    Columns: city, iata, dep_date, ret_date, cheapest_cad, stops,
             duration_min, nonstop_cad, nonstop_duration_min, chosen,
             chosen_cad, chosen_stops, chosen_duration_min, airlines,
             layovers, source, book.
    One row per (city, dep_date, ret_date) grid cell.
    None/no-data cells render as empty strings and never crash.
    """
    buf = io.StringIO()
    writer = csv.writer(buf)
    writer.writerow(_CSV_COLUMNS)

    for dest in result.get("results", []):
        city = dest.get("city", "")
        iata = dest.get("iata", "")
        for row in dest.get("grid", []):
            for cell in row:
                writer.writerow(_cell_to_row(city, iata, cell))

    return buf.getvalue()


# ---------------------------------------------------------------------------
# PDF helpers
# ---------------------------------------------------------------------------

_PAGE_W = 210  # A4 mm
_MARGIN = 12
_BODY_W = _PAGE_W - 2 * _MARGIN


def _fmt_dur(minutes):
    """Render total minutes as "Xh Ym", or "" when minutes is None/unparseable."""
    if minutes is None:
        return ""
    try:
        h, m = divmod(int(minutes), 60)
    except (TypeError, ValueError):
        return ""
    return f"{h}h {m}m"


def _pdf_safe(s):
    """Coerce any value to a Latin-1-safe string for fpdf2's built-in fonts.

    fpdf2's bundled Helvetica is Latin-1 only, so non-Latin-1 characters
    (e.g. in "Łódź" or "東京") would raise FPDFUnicodeEncodingException.
    Unsupported characters become "?". A future enhancement is to bundle a
    Unicode TTF font for proper non-Latin rendering.
    """
    return str(s).encode("latin-1", "replace").decode("latin-1")


def render_pdf(result: dict) -> bytes:
    """Render run_search output as a PDF using fpdf2.

    Includes:
    - Title with origin, passenger summary, currency.
    - Recommendation text.
    - Per-city best summary line.
    - Dep × ret matrix table per city.

    Returns bytes starting with b'%PDF'.
    """
    pdf = FPDF(orientation="L", unit="mm", format="A4")
    pdf.set_auto_page_break(auto=True, margin=10)
    pdf.add_page()
    pdf.set_margins(_MARGIN, 10, _MARGIN)

    origin = result.get("origin", "")
    adults = result.get("adults", 0)
    child_ages = result.get("child_ages") or []
    families = result.get("families", 1)
    recommendation = result.get("recommendation", "")
    results = result.get("results") or []

    # ---- Title ----
    kids_str = f", {len(child_ages)} child{'ren' if len(child_ages) != 1 else ''}" if child_ages else ""
    pax_str = f"{adults} adult{'s' if adults != 1 else ''}{kids_str}"
    fam_str = f", {families} {'families' if families != 1 else 'family'}"
    title = f"Whenever Flight Matrix - From {origin} | {pax_str}{fam_str} | Currency: CAD"

    pdf.set_font("Helvetica", "B", 14)
    pdf.cell(0, 8, _pdf_safe(title), new_x=XPos.LMARGIN, new_y=YPos.NEXT, align="C")
    pdf.ln(3)

    # ---- Recommendation ----
    if recommendation:
        pdf.set_font("Helvetica", "I", 10)
        pdf.multi_cell(0, 6, _pdf_safe(f"Recommendation: {recommendation}"))
        pdf.ln(4)

    # ---- Per-city sections ----
    for dest in results:
        city = dest.get("city", "") or ""
        iata = dest.get("iata", "") or ""
        best = dest.get("best")
        grid = dest.get("grid") or []

        # City heading
        pdf.set_font("Helvetica", "B", 11)
        pdf.cell(0, 7, _pdf_safe(f"{city} ({iata})"), new_x=XPos.LMARGIN, new_y=YPos.NEXT)

        # Best summary line
        if best:
            best_price = best.get("chosen_cad")
            best_dep = best.get("dep", "") or ""
            best_ret = best.get("ret", "") or ""
            best_chosen = best.get("chosen", "") or ""
            best_stops = best.get("chosen_stops")
            stops_label = (
                "nonstop" if best_stops == 0
                else f"{best_stops} stop{'s' if best_stops != 1 else ''}"
            )
            best_dur = _fmt_dur(best.get("chosen_duration_min"))
            dur_label = f", {best_dur}" if best_dur else ""
            # The best line shows the CHOSEN pick, so its carriers are
            # chosen_airlines (the nonstop's when the nonstop line was selected),
            # paired with chosen_stops/chosen_duration above — never the cheapest's.
            air_label = _fmt_airlines(best.get("chosen_airlines"))
            air_label = f", {air_label}" if air_label else ""
            # The best line shows the CHOSEN pick, so its layovers are chosen_layovers
            # ([] when the nonstop line was selected).
            lay_label = _fmt_layovers(best.get("chosen_layovers"))
            lay_label = f", via {lay_label}" if lay_label else ""
            # `is not None`, not truthiness: a legitimate 0 price must render as
            # a best fare, not be misreported as "no priceable options" (the
            # matrix cells below gate on `cheap is None` — keep the two aligned).
            summary = (
                f"  Best: CA${best_price:,} {best_chosen} ({stops_label}{dur_label}){air_label}{lay_label}, "
                f"dep {best_dep} ret {best_ret}"
            ) if best_price is not None else "  Best: no priceable options"
        else:
            summary = "  Best: no priceable options"

        pdf.set_font("Helvetica", "", 9)
        pdf.cell(0, 5, _pdf_safe(summary), new_x=XPos.LMARGIN, new_y=YPos.NEXT)
        pdf.ln(1)

        if not grid:
            pdf.ln(2)
            continue

        # Build matrix: rows = dep dates, cols = ret dates
        # Collect unique dep/ret dates from the grid
        dep_dates = []
        ret_dates = []
        for r_row in grid:
            if r_row:
                dep_val = r_row[0].get("dep", "")
                if dep_val not in dep_dates:
                    dep_dates.append(dep_val)
        if grid and grid[0]:
            for cell in grid[0]:
                ret_val = cell.get("ret", "")
                if ret_val not in ret_dates:
                    ret_dates.append(ret_val)

        # Determine column width
        n_cols = len(ret_dates) + 1  # +1 for the dep-date label column
        page_w = 297 - 2 * _MARGIN  # landscape A4
        col_w = page_w / n_cols
        row_h = 6

        # Header row (ret dates)
        pdf.set_font("Helvetica", "B", 8)
        pdf.set_fill_color(220, 220, 220)
        pdf.cell(col_w, row_h, _pdf_safe("dep \\ ret"), border=1, fill=True)
        for rd in ret_dates:
            pdf.cell(col_w, row_h, _pdf_safe(rd), border=1, fill=True)
        pdf.ln()

        # Data rows. The header's column count comes from grid[0] only, so clamp
        # each row to that width (a longer row would draw past the right margin)
        # and pad shorter rows with empty no-data cells to keep borders aligned.
        pdf.set_font("Helvetica", "", 8)
        for r_idx, r_row in enumerate(grid):
            dep_label = dep_dates[r_idx] if r_idx < len(dep_dates) else ""
            pdf.cell(col_w, row_h, _pdf_safe(dep_label), border=1)
            for cell in r_row[:len(ret_dates)]:
                cheap = cell.get("cheapest_cad")
                chosen = cell.get("chosen", "")
                chosen_cad = cell.get("chosen_cad")
                if cheap is None:
                    label = "-"
                else:
                    # The matrix cell shows the CHOSEN fare, so pair its price with the
                    # chosen fare's stops (0 when nonstop) and chosen_duration_min — never
                    # the connecting itinerary's duration (codex P2: no mixed itineraries).
                    ns_mark = "*" if chosen == "nonstop" else ""
                    chosen_stops = cell.get("chosen_stops")
                    stops_s = str(chosen_stops) if chosen_stops is not None else "?"
                    dur = _fmt_dur(cell.get("chosen_duration_min"))
                    dur_s = f" {dur}" if dur else ""
                    label = f"CA${chosen_cad:,}{ns_mark} ({stops_s}st){dur_s}"
                pdf.cell(col_w, row_h, _pdf_safe(label), border=1)
            for _ in range(len(ret_dates) - len(r_row)):
                pdf.cell(col_w, row_h, "-", border=1)
            pdf.ln()

        pdf.ln(4)

    return bytes(pdf.output())
