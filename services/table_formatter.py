import re


def _normalize_rows(rows):
    normalized = []
    for row in rows or []:
        if isinstance(row, (list, tuple)):
            normalized.append([str(x if x is not None else '') for x in row])
    return normalized


_KNOWN_FIELD_LABELS = {
    'field', 'value', 'patient name', 'patient', 'test', 'test name', 'status', 'doctor', 'doctor name',
    'department', 'date', 'time', 'report', 'report title', 'report type', 'notification', 'type',
    'medicine', 'dosage', 'frequency', 'instruction', 'duration', 'diagnosis', 'visit date'
}


def _looks_like_label(cell):
    txt = str(cell or '').strip().lower()
    if not txt:
        return False
    if txt in _KNOWN_FIELD_LABELS:
        return True
    if txt.endswith(':'):
        return True
    return any(txt.startswith(f + ' ') for f in _KNOWN_FIELD_LABELS)


def _split_test_and_status(value):
    txt = str(value or '').strip()
    # Example: "Blood Sugar (Processing)" -> ("Blood Sugar", "Processing")
    m = re.match(r'^(.*?)\s*\(([^()]*)\)\s*$', txt)
    if m:
        return m.group(1).strip(), m.group(2).strip()
    return txt, ''


def _normalize_existing_table_semantics(table):
    if not isinstance(table, dict):
        return table
    headers = table.get('columns') or table.get('headers') or []
    rows = table.get('rows_raw') or table.get('rows') or []
    headers = [str(h) for h in headers]
    rows = _normalize_rows(rows)
    if len(headers) < 2 or not rows:
        return table

    # Fix misuse: multi-row data shoved under Field|Value.
    if len(rows) >= 2 and [h.lower() for h in headers[:2]] == ['field', 'value']:
        first_col = [r[0] for r in rows if len(r) >= 2]
        label_hits = sum(1 for c in first_col if _looks_like_label(c))
        # If first column mostly looks like data (names/items), convert to data-table style.
        if label_hits <= max(1, len(first_col) // 3):
            parsed = []
            can_expand = True
            for r in rows:
                left = r[0] if len(r) > 0 else ''
                right = r[1] if len(r) > 1 else ''
                test_name, status = _split_test_and_status(right)
                if status:
                    parsed.append([left, test_name, status])
                else:
                    can_expand = False
                    break
            if can_expand and parsed:
                return {
                    'columns': ['Patient Name', 'Test Name', 'Status'],
                    'headers': ['Patient Name', 'Test Name', 'Status'],
                    'rows_raw': parsed,
                    'title': table.get('title'),
                }
            return {
                'columns': ['Item', 'Details'],
                'headers': ['Item', 'Details'],
                'rows_raw': rows,
                'title': table.get('title'),
            }
    return table


def _build_table(headers, rows, title=None):
    headers = [str(h) for h in (headers or [])]
    rows = _normalize_rows(rows)
    if len(headers) < 2 or not rows:
        return None
    valid_rows = [r for r in rows if len(r) >= 2]
    if not valid_rows:
        return None
    table = {
        'columns': headers,
        'headers': headers,
        'rows_raw': valid_rows,
    }
    if title:
        table['title'] = title
    return table


def table_from_dict_record(record, title=None):
    if not isinstance(record, dict):
        return None
    items = [(k, v) for k, v in record.items() if k is not None]
    if len(items) < 2:
        return None
    rows = [[str(k), str(v if v is not None else '')] for k, v in items]
    return _build_table(['Field', 'Value'], rows, title=title)


def table_from_records(records, title=None):
    if not isinstance(records, list) or not records:
        return None
    first = records[0]
    if isinstance(first, dict):
        headers = [str(k) for k in first.keys()]
        if len(headers) < 2:
            return None
        rows = []
        for rec in records:
            if not isinstance(rec, dict):
                continue
            rows.append([str(rec.get(h, '') if rec.get(h, '') is not None else '') for h in headers])
        return _build_table(headers, rows, title=title)
    if isinstance(first, (list, tuple)) and len(first) >= 2:
        headers = [f'Column {i + 1}' for i in range(len(first))]
        return _build_table(headers, records, title=title)
    return None


def parse_text_to_table(text):
    raw = str(text or '').strip()
    if not raw:
        return None

    # Bullet/line pipe syntax: "- A | B | C"
    pipe_rows = []
    for line in raw.splitlines():
        ln = line.strip()
        if not ln or '|' not in ln:
            continue
        ln = ln.lstrip('-').strip()
        parts = [p.strip() for p in ln.split('|')]
        parts = [p for p in parts if p != '']
        if len(parts) >= 2:
            pipe_rows.append(parts)
    if pipe_rows:
        width = max(len(r) for r in pipe_rows)
        headers = [f'Column {i + 1}' for i in range(width)]
        norm = [r + [''] * (width - len(r)) for r in pipe_rows]
        return _build_table(headers, norm)

    # "Field: Value" style (needs at least 2 rows to be meaningful table)
    kv_rows = []
    for line in raw.splitlines():
        ln = line.strip().lstrip('-').strip()
        if ':' not in ln:
            continue
        left, right = ln.split(':', 1)
        left = left.strip()
        right = right.strip()
        if left and right:
            kv_rows.append([left, right])
    if len(kv_rows) >= 2:
        return _build_table(['Field', 'Value'], kv_rows)

    # "A: B, C: D" single-line structured info
    if ',' in raw and ':' in raw:
        pairs = []
        for seg in raw.split(','):
            part = seg.strip()
            if ':' not in part:
                continue
            left, right = part.split(':', 1)
            left = left.strip()
            right = right.strip()
            if left and right:
                pairs.append([left, right])
        if len(pairs) >= 2:
            return _build_table(['Field', 'Value'], pairs)
    return None


def attach_table_to_chat_payload(result):
    if not isinstance(result, dict):
        return result

    ui = result.get('ui') if isinstance(result.get('ui'), dict) else {}
    table = None

    if isinstance(ui.get('table'), dict):
        existing = _normalize_existing_table_semantics(ui['table'])
        headers = existing.get('columns') or existing.get('headers') or []
        rows = existing.get('rows_raw') or existing.get('rows') or []
        table = _build_table(headers, rows, title=existing.get('title'))
    elif isinstance(result.get('structured_data'), list):
        table = table_from_records(result.get('structured_data'))
    elif isinstance(result.get('data'), list):
        table = table_from_records(result.get('data'))

    if not table:
        table = parse_text_to_table(result.get('response', ''))

    if not table:
        return result

    ui['table'] = table
    if not ui.get('type') or ui.get('type') == 'text':
        ui['type'] = 'table'
    result['ui'] = ui
    return result
