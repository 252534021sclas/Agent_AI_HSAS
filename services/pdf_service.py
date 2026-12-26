import os
import re
from datetime import datetime

from services.report_service import get_report_by_id, update_report_file_path


# Layout constants (single source of truth for alignment)
PAGE_WIDTH = 595.0
PAGE_HEIGHT = 842.0
PAGE_MARGIN_LEFT = 42.0
PAGE_MARGIN_RIGHT = 42.0
PAGE_MARGIN_TOP = 34.0
PAGE_MARGIN_BOTTOM = 44.0
CONTENT_WIDTH = PAGE_WIDTH - PAGE_MARGIN_LEFT - PAGE_MARGIN_RIGHT

HEADER_GAP = 14.0
SECTION_GAP = 12.0
SECTION_BAR_HEIGHT = 20.0
SECTION_BAR_TEXT_PAD_X = 8.0
SECTION_BAR_TEXT_BASELINE_PAD = 14.0
SECTION_BODY_PAD_X = 10.0
SECTION_BODY_PAD_TOP = 9.0

ROW_HEIGHT = 15.0
ROW_VALUE_WRAP_HEIGHT = 12.0
COLUMN_GAP = 12.0
LABEL_X_OFFSET = 8.0
LABEL_COLUMN_WIDTH = 88.0
VALUE_COLUMN_GAP = 4.0

FOOTER_LINE_GAP = 12.0
FOOTER_TEXT_Y = PAGE_MARGIN_BOTTOM - 2.0
CONTINUED_HEADER_BLOCK = 26.0

# Theme (soft medical teal/green)
COLOR_TEXT = (0.12, 0.14, 0.15)
COLOR_SUBTEXT = (0.30, 0.34, 0.36)
COLOR_BRAND = (0.11, 0.43, 0.38)
COLOR_SECTION_BG = (0.26, 0.45, 0.41)
COLOR_SECTION_TEXT = (0.97, 0.99, 0.98)
COLOR_DIVIDER = (0.66, 0.73, 0.69)


def _escape_pdf_text(text):
    return str(text or '').replace('\\', '\\\\').replace('(', '\\(').replace(')', '\\)')


def _safe_filename(report):
    date_text = (report.get('report_date') or datetime.now().date().isoformat()).replace('-', '_')
    return f"patient_{report.get('patient_id')}_report_{report['id']}_{date_text}.pdf"


def _format_date_display(value):
    raw = str(value or '').strip()
    if not raw or raw == '-':
        return '-'
    for fmt in ('%Y-%m-%d', '%Y-%m-%d %H:%M:%S'):
        try:
            dt = datetime.strptime(raw, fmt)
            return dt.strftime('%d/%m/%Y')
        except ValueError:
            continue
    return raw


def _format_time_display(value):
    raw = str(value or '').strip()
    if not raw or raw == '-':
        return '-'
    for fmt in ('%H:%M', '%H:%M:%S', '%I:%M %p'):
        try:
            return datetime.strptime(raw, fmt).strftime('%I:%M %p')
        except ValueError:
            continue
    return raw


def _fallback_email(report):
    email = str(report.get('email') or '').strip()
    if email and '@' in email:
        return email
    return 'patient@hospital.com'


def _split_symptoms(value):
    text = str(value or '').strip()
    if not text:
        return []
    items = [item.strip() for item in text.replace(';', ',').split(',') if item.strip()]
    return items or [text]


def _chars_for_width(width, font_size=9.2, width_factor=0.53):
    return max(10, int(width / (font_size * width_factor)))


def _wrap_text(text, max_chars):
    words = str(text or '').split()
    if not words:
        return ['-']
    lines = []
    line = words[0]
    for word in words[1:]:
        candidate = f'{line} {word}'
        if len(candidate) <= max_chars:
            line = candidate
        else:
            lines.append(line)
            line = word
    lines.append(line)
    return lines


def _normalize_multiline(text, max_chars):
    rows = []
    text = re.sub(r'\b(\d{4})-(\d\d)-(\d\d)\b', r'\3/\2/\1', str(text or ''))
    text = re.sub(r'\b([01]?\d|2[0-3]):[0-5]\d(?::[0-5]\d)?\b(?![:\d]|\s*[AaPp][Mm])',
                  lambda m: _format_time_display(m[0]), text)
    for paragraph in text.split('\n'):
        p = paragraph.strip()
        if not p:
            rows.append('')
            continue
        rows.extend(_wrap_text(p, max_chars))
    return rows or ['-']


def _estimate_center_x(text, font_size, bold=False):
    # Robust and simple center approximation for Helvetica metrics.
    char_width_factor = 0.54 if not bold else 0.57
    text_w = len(str(text or '')) * font_size * char_width_factor
    return max(PAGE_MARGIN_LEFT, (PAGE_WIDTH - text_w) / 2.0)


class PdfCanvas:
    def __init__(self):
        self.pages = []
        self.ops = []
        self.cursor_y = PAGE_HEIGHT - PAGE_MARGIN_TOP
        self._start_new_page(initial=True)

    def _start_new_page(self, initial=False):
        if not initial and self.ops:
            self.pages.append(self.ops)
        self.ops = []
        self.cursor_y = PAGE_HEIGHT - PAGE_MARGIN_TOP

    def finalize_pages(self):
        if self.ops:
            self.pages.append(self.ops)
            self.ops = []
        return self.pages

    def ensure_page_break(self, min_height_needed):
        if self.cursor_y - min_height_needed < PAGE_MARGIN_BOTTOM + 20:
            self._start_new_page()
            self.draw_text(PAGE_MARGIN_LEFT, self.cursor_y, 'MEDICAL REPORT (continued)', 10, True, COLOR_BRAND)
            self.cursor_y -= 15
            self.draw_line(PAGE_MARGIN_LEFT, self.cursor_y, PAGE_MARGIN_LEFT + CONTENT_WIDTH, self.cursor_y, COLOR_DIVIDER, 0.8)
            self.cursor_y -= 10
            self.cursor_y -= max(0, CONTINUED_HEADER_BLOCK - 25)

    def op(self, command):
        self.ops.append(command)

    def draw_text(self, x, y, text, size=10, bold=False, color=COLOR_TEXT):
        font = 'F2' if bold else 'F1'
        r, g, b = color
        self.op(f'BT /{font} {size:.2f} Tf {r:.3f} {g:.3f} {b:.3f} rg {x:.2f} {y:.2f} Td ({_escape_pdf_text(text)}) Tj ET')

    def draw_centered(self, y, text, size=10, bold=False, color=COLOR_TEXT):
        self.draw_text(_estimate_center_x(text, size, bold), y, text, size, bold, color)

    def draw_line(self, x1, y1, x2, y2, color=COLOR_DIVIDER, width=0.8):
        r, g, b = color
        self.op(f'{width:.2f} w {r:.3f} {g:.3f} {b:.3f} RG {x1:.2f} {y1:.2f} m {x2:.2f} {y2:.2f} l S')

    def draw_rect_stroke(self, x, y, w, h, color=COLOR_DIVIDER, width=0.8):
        r, g, b = color
        self.op(f'{width:.2f} w {r:.3f} {g:.3f} {b:.3f} RG {x:.2f} {y:.2f} {w:.2f} {h:.2f} re S')

    def draw_rect_fill(self, x, y, w, h, color):
        r, g, b = color
        self.op(f'{r:.3f} {g:.3f} {b:.3f} rg {x:.2f} {y:.2f} {w:.2f} {h:.2f} re f')

    def draw_section_header(self, x, y_top, width, title):
        self.draw_rect_fill(x, y_top - SECTION_BAR_HEIGHT, width, SECTION_BAR_HEIGHT, COLOR_SECTION_BG)
        text_y = y_top - SECTION_BAR_TEXT_BASELINE_PAD
        self.draw_text(x + SECTION_BAR_TEXT_PAD_X, text_y, title, 11.2, True, COLOR_SECTION_TEXT)
        return y_top - SECTION_BAR_HEIGHT

    def draw_label_value_row(self, label_x, value_x, value_width, y_top, label, value, label_size=9.3, value_size=9.2):
        self.draw_text(label_x, y_top, f'{label}:', label_size, False, COLOR_TEXT)
        lines = _wrap_text(value or '-', _chars_for_width(value_width, value_size))
        y = y_top
        for i, line in enumerate(lines):
            if i > 0:
                y -= ROW_VALUE_WRAP_HEIGHT
            self.draw_text(value_x, y, line, value_size, False, COLOR_SUBTEXT)
        consumed = ROW_HEIGHT + max(0, len(lines) - 1) * ROW_VALUE_WRAP_HEIGHT
        return y_top - consumed

    def draw_wrapped_text_block(self, x, y_top, text, width_chars=96, line_height=12, bullet=False):
        y = y_top
        for line in _normalize_multiline(text, width_chars):
            text_line = f'• {line}' if bullet and line.strip() else line
            self.draw_text(x, y, text_line, 9.4, False, COLOR_SUBTEXT)
            y -= line_height
        return y

    def draw_footer(self, page_no, total_pages):
        y_line = PAGE_MARGIN_BOTTOM + FOOTER_LINE_GAP
        self.draw_line(PAGE_MARGIN_LEFT, y_line, PAGE_MARGIN_LEFT + CONTENT_WIDTH, y_line, COLOR_DIVIDER, 0.95)
        sig_y = PAGE_MARGIN_BOTTOM + 4
        sig_x = PAGE_MARGIN_LEFT + 150
        self.draw_text(PAGE_MARGIN_LEFT, FOOTER_TEXT_Y, f'Generated on: {datetime.now().strftime("%d/%m/%Y %I:%M %p")}', 8.7, False, COLOR_SUBTEXT)
        self.draw_text(PAGE_MARGIN_LEFT, sig_y + 12, 'Doctor Signature', 8.8, False, COLOR_SUBTEXT)
        self.draw_line(sig_x, sig_y + 12, sig_x + 150, sig_y + 12, COLOR_DIVIDER, 0.8)
        stamp_x = PAGE_WIDTH - PAGE_MARGIN_RIGHT - 120
        stamp_y = PAGE_MARGIN_BOTTOM + 2
        self.draw_rect_stroke(stamp_x, stamp_y, 110, 22, COLOR_DIVIDER, 0.8)
        self.draw_text(stamp_x + 10, stamp_y + 8, 'Hospital Stamp', 8.6, False, COLOR_SUBTEXT)
        right_x = PAGE_WIDTH - PAGE_MARGIN_RIGHT - 70
        self.draw_text(right_x, FOOTER_TEXT_Y, f'Page {page_no} of {total_pages}', 9, True, COLOR_SUBTEXT)


def _draw_header(canvas):
    canvas.ensure_page_break(130)
    canvas.draw_centered(canvas.cursor_y, 'Evergreen Wellness Hospital', 26, True, COLOR_BRAND)
    canvas.cursor_y -= 22
    canvas.draw_centered(canvas.cursor_y, '123 Harmony Street, Sunnyville, CA 90210 USA', 10.0, False, COLOR_SUBTEXT)
    canvas.cursor_y -= 14
    canvas.draw_centered(canvas.cursor_y, 'Phone: +1 (555) 123-4567 | info@evergreenhospital.com', 9.0, False, COLOR_SUBTEXT)
    canvas.cursor_y -= 13
    canvas.draw_centered(canvas.cursor_y, 'www.evergreenwellnesshospital.com', 9.0, False, COLOR_SUBTEXT)
    canvas.cursor_y -= HEADER_GAP
    canvas.draw_centered(canvas.cursor_y, 'MEDICAL REPORT', 22, True, COLOR_TEXT)
    canvas.cursor_y -= 17
    canvas.draw_line(PAGE_MARGIN_LEFT, canvas.cursor_y, PAGE_MARGIN_LEFT + CONTENT_WIDTH, canvas.cursor_y, COLOR_DIVIDER, 1.3)
    canvas.cursor_y -= SECTION_GAP


def _top_two_column_rows(report):
    visit_rows = [
        ('Report ID', f"REP-{report.get('id') or '-'}"),
        ('Visit Date', _format_date_display(report.get('report_date'))),
        ('Visit Time', _format_time_display(report.get('visit_time') or '10:30')),
        ('Department', report.get('department') or report.get('report_type') or '-'),
        ("Doctor's Name", report.get('doctor_name') or '-'),
        ('Specialization', report.get('doctor_specialization') or report.get('doctor_department') or '-'),
    ]
    patient_rows = [
        ('Patient ID', report.get('patient_code') or '-'),
        ('Full Name', report.get('patient_name') or '-'),
        ('Date of Birth', _format_date_display(report.get('date_of_birth'))),
        ('Gender', report.get('gender') or '-'),
        ('Phone', report.get('phone') or '-'),
        ('Email', _fallback_email(report)),
        ('Blood Group', report.get('blood_group') or '-'),
        ('Emergency Contact', f"{report.get('emergency_contact_name') or '-'} {report.get('emergency_contact_phone') or ''}".strip()),
    ]
    return visit_rows, patient_rows


def _measure_label_value_block(rows, value_width):
    h = SECTION_BAR_HEIGHT + SECTION_BODY_PAD_TOP + 4
    for _, value in rows:
        wrapped = _wrap_text(value or '-', _chars_for_width(value_width))
        h += ROW_HEIGHT + max(0, len(wrapped) - 1) * ROW_VALUE_WRAP_HEIGHT
    h += 6
    return h


def draw_two_column_section(canvas, left_title, left_rows, right_title, right_rows):
    col_width = (CONTENT_WIDTH - COLUMN_GAP) / 2.0
    left_x = PAGE_MARGIN_LEFT
    right_x = left_x + col_width + COLUMN_GAP

    left_value_width = col_width - ((LABEL_X_OFFSET + LABEL_COLUMN_WIDTH + VALUE_COLUMN_GAP)) - SECTION_BODY_PAD_X
    right_value_width = left_value_width
    left_h = _measure_label_value_block(left_rows, left_value_width)
    right_h = _measure_label_value_block(right_rows, right_value_width)
    box_h = max(left_h, right_h)
    canvas.ensure_page_break(box_h + SECTION_GAP)

    top_y = canvas.cursor_y
    canvas.draw_rect_stroke(left_x, top_y - box_h, col_width, box_h, COLOR_DIVIDER, 0.8)
    canvas.draw_rect_stroke(right_x, top_y - box_h, col_width, box_h, COLOR_DIVIDER, 0.8)

    left_content_top = canvas.draw_section_header(left_x, top_y, col_width, left_title)
    right_content_top = canvas.draw_section_header(right_x, top_y, col_width, right_title)

    label_x_left = left_x + LABEL_X_OFFSET
    value_x_left = label_x_left + LABEL_COLUMN_WIDTH + VALUE_COLUMN_GAP
    value_w_left = col_width - (value_x_left - left_x) - SECTION_BODY_PAD_X
    left_y = left_content_top - SECTION_BODY_PAD_TOP
    for label, value in left_rows:
        left_y = canvas.draw_label_value_row(label_x_left, value_x_left, value_w_left, left_y, label, value)

    label_x_right = right_x + LABEL_X_OFFSET
    value_x_right = label_x_right + LABEL_COLUMN_WIDTH + VALUE_COLUMN_GAP
    value_w_right = col_width - (value_x_right - right_x) - SECTION_BODY_PAD_X
    right_y = right_content_top - SECTION_BODY_PAD_TOP
    for label, value in right_rows:
        right_y = canvas.draw_label_value_row(label_x_right, value_x_right, value_w_right, right_y, label, value)

    canvas.cursor_y = top_y - box_h - SECTION_GAP


def _draw_full_width_block(canvas, title, text, wrap_chars=96, bullet=False):
    lines = _normalize_multiline(text, wrap_chars)
    idx = 0
    is_continued = False
    while idx < len(lines):
        usable_h = canvas.cursor_y - (PAGE_MARGIN_BOTTOM + 20)
        # reserve section bar, paddings and bottom gap
        available_line_h = max(12.0, usable_h - SECTION_BAR_HEIGHT - SECTION_BODY_PAD_TOP - 16.0)
        max_lines = max(1, int(available_line_h // 12.0))
        chunk = lines[idx: idx + max_lines]
        idx += len(chunk)

        content_h = len(chunk) * 12 + 10
        block_h = SECTION_BAR_HEIGHT + content_h
        canvas.ensure_page_break(block_h + SECTION_GAP)
        top_y = canvas.cursor_y
        section_title = f'{title} (continued)' if is_continued else title
        canvas.draw_rect_stroke(PAGE_MARGIN_LEFT, top_y - block_h, CONTENT_WIDTH, block_h, COLOR_DIVIDER, 0.8)
        body_top = canvas.draw_section_header(PAGE_MARGIN_LEFT, top_y, CONTENT_WIDTH, section_title)
        y = body_top - SECTION_BODY_PAD_TOP
        for line in chunk:
            text_line = f'- {line}' if bullet and line.strip() else line
            canvas.draw_text(PAGE_MARGIN_LEFT + SECTION_BODY_PAD_X, y, text_line, 9.4, False, COLOR_SUBTEXT)
            y -= 12
        canvas.cursor_y = y - 8
        is_continued = True


def _draw_symptoms_columns(canvas, symptoms):
    items = _split_symptoms(symptoms)
    if not items:
        items = ['No symptoms documented']
    cols = 3
    rows = (len(items) + cols - 1) // cols
    content_h = rows * 13 + 10
    block_h = SECTION_BAR_HEIGHT + content_h
    canvas.ensure_page_break(block_h + SECTION_GAP)

    top_y = canvas.cursor_y
    canvas.draw_rect_stroke(PAGE_MARGIN_LEFT, top_y - block_h, CONTENT_WIDTH, block_h, COLOR_DIVIDER, 0.8)
    body_top = canvas.draw_section_header(PAGE_MARGIN_LEFT, top_y, CONTENT_WIDTH, 'Symptoms')
    col_w = CONTENT_WIDTH / cols
    start_y = body_top - SECTION_BODY_PAD_TOP
    for idx, item in enumerate(items):
        col = idx // rows if rows else 0
        row = idx % rows if rows else 0
        x = PAGE_MARGIN_LEFT + SECTION_BODY_PAD_X + (col * col_w)
        y = start_y - (row * 13)
        canvas.draw_text(x, y, f'- {item}', 9.4, False, COLOR_SUBTEXT)
    canvas.cursor_y = top_y - block_h - SECTION_GAP


def _draw_balanced_lower_columns(canvas, left_title, left_text, right_title, right_text):
    col_width = (CONTENT_WIDTH - COLUMN_GAP) / 2.0
    left_x = PAGE_MARGIN_LEFT
    right_x = left_x + col_width + COLUMN_GAP

    left_lines = _normalize_multiline(left_text, 44)
    right_lines = _normalize_multiline(right_text, 44)
    body_rows = max(len(left_lines), len(right_lines))
    block_h = SECTION_BAR_HEIGHT + (body_rows * 12) + 12
    canvas.ensure_page_break(block_h + SECTION_GAP)
    top_y = canvas.cursor_y

    canvas.draw_rect_stroke(left_x, top_y - block_h, col_width, block_h, COLOR_DIVIDER, 0.8)
    canvas.draw_rect_stroke(right_x, top_y - block_h, col_width, block_h, COLOR_DIVIDER, 0.8)
    left_body_top = canvas.draw_section_header(left_x, top_y, col_width, left_title)
    right_body_top = canvas.draw_section_header(right_x, top_y, col_width, right_title)

    y_left = left_body_top - SECTION_BODY_PAD_TOP
    for line in left_lines:
        canvas.draw_text(left_x + SECTION_BODY_PAD_X, y_left, line, 9.3, False, COLOR_SUBTEXT)
        y_left -= 12

    y_right = right_body_top - SECTION_BODY_PAD_TOP
    for line in right_lines:
        canvas.draw_text(right_x + SECTION_BODY_PAD_X, y_right, line, 9.3, False, COLOR_SUBTEXT)
        y_right -= 12

    canvas.cursor_y = top_y - block_h - SECTION_GAP


def _render_report_content(canvas, report):
    _draw_header(canvas)
    visit_rows, patient_rows = _top_two_column_rows(report)
    draw_two_column_section(canvas, 'Visit Info', visit_rows, 'Patient Info', patient_rows)
    canvas.cursor_y -= 6

    _draw_full_width_block(canvas, 'Chief Complaint', report.get('summary') or report.get('symptoms') or '-', 96, False)
    _draw_symptoms_columns(canvas, report.get('symptoms') or report.get('summary') or '-')

    exam_details = (
        f"Blood Pressure: {report.get('bp') or '118/78 mmHg'}\n"
        f"Pulse Rate: {report.get('pulse') or '76 bpm'}\n"
        f"Temperature: {report.get('temperature') or '98.4 F'}\n"
        f"Weight: {report.get('weight') or '56 kg'}\n"
        f"Height: {report.get('height') or '160 cm'}\n"
        f"Other Findings: {report.get('other_findings') or 'Visible erythematous patches over forearms'}"
    )
    _draw_balanced_lower_columns(
        canvas,
        'Medical History',
        report.get('medical_history') or report.get('disease_condition') or 'No major surgery history. Previous mild irritation episodes.',
        'Examination Details',
        exam_details,
    )
    _draw_full_width_block(
        canvas,
        'Diagnosis',
        report.get('diagnosis') or report.get('summary') or '-',
        96,
        False,
    )
    _draw_full_width_block(canvas, 'Lab Results', report.get('lab_results') or 'No critical lab abnormalities reported.', 96, False)
    _draw_full_width_block(
        canvas,
        'Prescription',
        report.get('prescription') or (
            '1. Cetirizine 10 mg\n'
            '   - Frequency: Once daily\n'
            '   - Timing: Night\n'
            '   - Take: After food\n'
            '   - Duration: 7 days'
        ),
        96,
        False,
    )
    _draw_full_width_block(canvas, 'Follow-Up', report.get('follow_up') or 'Review after 7 days.', 96, False)
    _draw_full_width_block(
        canvas,
        'Treatment / Advice',
        report.get('treatment_advice') or 'Continue prescribed treatment, avoid known triggers, and maintain hydration.',
        96,
        False,
    )
    _draw_full_width_block(
        canvas,
        'Notes / Remarks',
        report.get('remarks') or report.get('doctor_notes') or '-',
        96,
        False,
    )
    _draw_full_width_block(canvas, 'Doctor Notes', report.get('doctor_notes') or report.get('detailed_content') or '-', 96, False)


def _build_pdf_bytes(page_ops):
    objects = []

    def add_object(data):
        objects.append(data)
        return len(objects)

    catalog_id = add_object('<< /Type /Catalog /Pages 2 0 R >>')
    pages_id = add_object('')
    font_regular_id = add_object('<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>')
    font_bold_id = add_object('<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica-Bold >>')

    page_ids = []
    total_pages = len(page_ops)
    for idx, ops in enumerate(page_ops, start=1):
        footer_canvas = PdfCanvas()
        footer_canvas.ops = list(ops)
        footer_canvas.draw_footer(idx, total_pages)
        stream = '\n'.join(footer_canvas.ops).encode('latin-1', errors='ignore')
        content_id = add_object(f'<< /Length {len(stream)} >>\nstream\n'.encode('ascii') + stream + b'\nendstream')
        page_obj = (
            f'<< /Type /Page /Parent {pages_id} 0 R /MediaBox [0 0 {PAGE_WIDTH:.0f} {PAGE_HEIGHT:.0f}] '
            f'/Resources << /Font << /F1 {font_regular_id} 0 R /F2 {font_bold_id} 0 R >> >> '
            f'/Contents {content_id} 0 R >>'
        )
        page_ids.append(add_object(page_obj))

    kids = ' '.join(f'{pid} 0 R' for pid in page_ids)
    objects[pages_id - 1] = f'<< /Type /Pages /Kids [ {kids} ] /Count {len(page_ids)} >>'

    pdf = b'%PDF-1.4\n'
    offsets = [0]
    for idx, obj in enumerate(objects, start=1):
        offsets.append(len(pdf))
        pdf += f'{idx} 0 obj\n'.encode('ascii')
        pdf += obj if isinstance(obj, bytes) else str(obj).encode('latin-1', errors='ignore')
        pdf += b'\nendobj\n'
    xref_start = len(pdf)
    pdf += f'xref\n0 {len(objects)+1}\n'.encode('ascii')
    pdf += b'0000000000 65535 f \n'
    for off in offsets[1:]:
        pdf += f'{off:010d} 00000 n \n'.encode('ascii')
    pdf += f'trailer\n<< /Size {len(objects)+1} /Root {catalog_id} 0 R >>\nstartxref\n{xref_start}\n%%EOF'.encode('ascii')
    return pdf


def generate_report_pdf(report_id):
    report = get_report_by_id(report_id)
    if not report:
        raise ValueError('Report not found')
    output_dir = os.path.join(os.path.dirname(os.path.dirname(__file__)), 'static', 'reports')
    os.makedirs(output_dir, exist_ok=True)
    output_path = os.path.join(output_dir, _safe_filename(report))

    canvas = PdfCanvas()
    _render_report_content(canvas, report)
    pages = canvas.finalize_pages()
    pdf_bytes = _build_pdf_bytes(pages)
    with open(output_path, 'wb') as handle:
        handle.write(pdf_bytes)

    update_report_file_path(report_id, output_path)
    return output_path
