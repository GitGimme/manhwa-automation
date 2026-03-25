"""
run_logger.py
Logs every completed run to manhwa_log.xlsx in the project root.
Creates the file on first run, appends rows on every run after.

Columns:
  Date | Manhwa | Chapter | Panels | Scenes | Audio Duration
  Video Size MB | YT Long URL | Shorts Count | TikTok Count | Status | Notes
"""

import os
from datetime import datetime
try:
    from openpyxl import Workbook, load_workbook
    from openpyxl.styles import Font, PatternFill, Alignment, Border, Side
    from openpyxl.utils import get_column_letter
    OPENPYXL_AVAILABLE = True
except ImportError:
    OPENPYXL_AVAILABLE = False
    print("[Logger] ⚠️  openpyxl not installed. Run: pip install openpyxl")

LOG_PATH = os.path.join(os.path.dirname(__file__), "..", "manhwa_log.xlsx")

HEADERS = [
    "Date",
    "Manhwa",
    "Chapter",
    "Panels",
    "Scenes Scripted",
    "Audio Duration (min)",
    "Video Size (MB)",
    "YT Long-Form URL",
    "Shorts Uploaded",
    "TikTok Uploaded",
    "Status",
    "Notes",
]

COL_WIDTHS = [18, 30, 10, 10, 16, 22, 18, 45, 18, 18, 12, 40]

# Header style
HEADER_FILL  = PatternFill("solid", start_color="1F3864")  # dark navy
HEADER_FONT  = Font(bold=True, color="FFFFFF", name="Arial", size=11)
HEADER_ALIGN = Alignment(horizontal="center", vertical="center", wrap_text=True)

# Row styles — alternate
ROW_FILL_A = PatternFill("solid", start_color="EBF0FA")   # light blue
ROW_FILL_B = PatternFill("solid", start_color="FFFFFF")   # white
ROW_FONT   = Font(name="Arial", size=10)
ROW_ALIGN  = Alignment(vertical="center", wrap_text=False)

THIN = Side(style="thin", color="C0C0C0")
BORDER = Border(left=THIN, right=THIN, top=THIN, bottom=THIN)

STATUS_COLORS = {
    "✅ Complete":  "C6EFCE",  # green
    "⚠️ Partial":   "FFEB9C",  # yellow
    "❌ Failed":    "FFC7CE",  # red
}


def _create_sheet(wb):
    ws = wb.active
    ws.title = "Run Log"
    ws.row_dimensions[1].height = 32

    for col_idx, (header, width) in enumerate(zip(HEADERS, COL_WIDTHS), start=1):
        cell = ws.cell(row=1, column=col_idx, value=header)
        cell.font      = HEADER_FONT
        cell.fill      = HEADER_FILL
        cell.alignment = HEADER_ALIGN
        cell.border    = BORDER
        ws.column_dimensions[get_column_letter(col_idx)].width = width

    # Freeze header row
    ws.freeze_panes = "A2"
    return ws


def _style_row(ws, row_num, status):
    fill = ROW_FILL_A if row_num % 2 == 0 else ROW_FILL_B
    status_fill_color = STATUS_COLORS.get(status)

    for col_idx in range(1, len(HEADERS) + 1):
        cell = ws.cell(row=row_num, column=col_idx)
        cell.font   = ROW_FONT
        cell.border = BORDER
        cell.alignment = Alignment(vertical="center", horizontal="left")

        # Status column gets its own color
        if col_idx == HEADERS.index("Status") + 1 and status_fill_color:
            cell.fill = PatternFill("solid", start_color=status_fill_color)
        else:
            cell.fill = fill

    ws.row_dimensions[row_num].height = 18


def log_run(
    manhwa_title,
    chapter_number,
    panels_count=0,
    scenes_count=0,
    audio_duration_secs=0,
    video_size_mb=0,
    yt_url=None,
    shorts_count=0,
    tiktok_count=0,
    status="✅ Complete",
    notes=""
):
    """
    Append one row to the log spreadsheet.
    Creates the file if it doesn't exist.
    """
    # Load or create workbook
    if not OPENPYXL_AVAILABLE:
        print(f"[Logger] Skipping log — openpyxl not installed")
        return

    if os.path.exists(LOG_PATH):
        wb = load_workbook(LOG_PATH)
        ws = wb.active
    else:
        wb = Workbook()
        ws = _create_sheet(wb)

    # Next empty row
    next_row = ws.max_row + 1

    audio_mins = round(audio_duration_secs / 60, 1) if audio_duration_secs else 0

    row_data = [
        datetime.now().strftime("%Y-%m-%d %H:%M"),
        manhwa_title,
        chapter_number,
        panels_count,
        scenes_count,
        audio_mins,
        round(video_size_mb, 1),
        yt_url or "",
        shorts_count,
        tiktok_count,
        status,
        notes,
    ]

    for col_idx, value in enumerate(row_data, start=1):
        ws.cell(row=next_row, column=col_idx, value=value)

    _style_row(ws, next_row, status)

    # Make URL a hyperlink if present
    if yt_url:
        url_col = HEADERS.index("YT Long-Form URL") + 1
        cell = ws.cell(row=next_row, column=url_col)
        cell.hyperlink = yt_url
        cell.font = Font(name="Arial", size=10, color="0563C1", underline="single")

    # Summary row at bottom (dynamic formula)
    _update_summary(ws)

    wb.save(LOG_PATH)
    print(f"[Logger] ✅ Logged: {manhwa_title} Ch.{chapter_number} → manhwa_log.xlsx")


def _update_summary(ws):
    """Add/update a summary row at the bottom showing totals."""
    last_data_row = ws.max_row

    # Find or create summary row (2 rows below last data)
    summary_row = last_data_row + 2

    # Clear any old summary rows first
    for r in range(last_data_row + 1, last_data_row + 5):
        for c in range(1, len(HEADERS) + 1):
            ws.cell(row=r, column=c).value = None

    label_cell = ws.cell(row=summary_row, column=1, value="TOTALS")
    label_cell.font = Font(bold=True, name="Arial", size=10)
    label_cell.fill = PatternFill("solid", start_color="D9E1F2")

    data_start = 2  # row 2 is first data row

    # Total panels
    panels_col = get_column_letter(HEADERS.index("Panels") + 1)
    ws.cell(row=summary_row, column=HEADERS.index("Panels") + 1,
            value=f"=SUM({panels_col}{data_start}:{panels_col}{last_data_row})")

    # Total scenes
    scenes_col = get_column_letter(HEADERS.index("Scenes Scripted") + 1)
    ws.cell(row=summary_row, column=HEADERS.index("Scenes Scripted") + 1,
            value=f"=SUM({scenes_col}{data_start}:{scenes_col}{last_data_row})")

    # Total audio hours
    audio_col = get_column_letter(HEADERS.index("Audio Duration (min)") + 1)
    ws.cell(row=summary_row, column=HEADERS.index("Audio Duration (min)") + 1,
            value=f"=SUM({audio_col}{data_start}:{audio_col}{last_data_row})")

    # Total shorts
    shorts_col = get_column_letter(HEADERS.index("Shorts Uploaded") + 1)
    ws.cell(row=summary_row, column=HEADERS.index("Shorts Uploaded") + 1,
            value=f"=SUM({shorts_col}{data_start}:{shorts_col}{last_data_row})")

    # Total tiktoks
    tiktok_col = get_column_letter(HEADERS.index("TikTok Uploaded") + 1)
    ws.cell(row=summary_row, column=HEADERS.index("TikTok Uploaded") + 1,
            value=f"=SUM({tiktok_col}{data_start}:{tiktok_col}{last_data_row})")

    # Style summary row
    for col_idx in range(1, len(HEADERS) + 1):
        cell = ws.cell(row=summary_row, column=col_idx)
        cell.font   = Font(bold=True, name="Arial", size=10)
        cell.fill   = PatternFill("solid", start_color="D9E1F2")
        cell.border = BORDER
        cell.alignment = Alignment(horizontal="center", vertical="center")

# Install note: pip install openpyxl
