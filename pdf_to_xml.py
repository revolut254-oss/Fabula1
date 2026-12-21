#!/usr/bin/env python3
"""Offline PDF -> XML passport (draft format based on two supplied examples)."""
from __future__ import annotations

import argparse
import csv
from datetime import date, datetime, timedelta, timezone
import io
import json
import re
import shutil
import subprocess
import sys
import tempfile
import unicodedata
import xml.etree.ElementTree as ET
from pathlib import Path


LABELS = {
    'surname': r'Фамилия',
    'given_name': r'Имя',
    'patronymic': r'Отчество',
    'organization': r'Наименование\s+организации',
    'occupation': r'Род\s+занятий\s*\(\s*должность\s*\)',
    'email': r'Адрес\s+электронной\s+почты',
    'phone': r'Контактный\s+телефон',
    'address': r'Почтовый\s+адрес',
    'appeal_id': r'(?:[IІl1И][DД]|Ш)\s+обращения',
    'attachment': r'Приложение\s+в\s+электронной\s+форме',
    'topic': r'Тема\s+обращения',
    'body': r'Текст\s+обращения',
}
LABEL_PATTERN = re.compile(
    r'^[^\S\r\n]*(?:[:：;|•·][^\S\r\n]*)*(?:' + '|'.join(f'(?P<{k}>{v})' for k,v in LABELS.items()) + r')[^\S\r\n]*[:：][^\S\r\n]*',
    re.IGNORECASE | re.MULTILINE,
)
EMAIL = re.compile(r'^[A-Za-z0-9.!#$%&\'*+/=?^_`{|}~-]+@[A-Za-z0-9-]+(?:\.[A-Za-z0-9-]+)+$')
NAME = re.compile(r"^[А-Яа-яЁёA-Za-z][А-Яа-яЁёA-Za-z'’\- ]*$")
REGION = re.compile(r'\b(?:обл(?:асть)?\.?|край|респ(?:ублика)?\.?|округ|АО)\b|^(?:г\.\s*)?(?:Москва|Санкт-Петербург|Севастополь)$', re.I)
STREET = re.compile(r'^(?:ул(?:ица)?\.?|пер(?:еулок)?\.?|пр(?:-т|оспект)?\.?|пл(?:ощадь)?\.?|ш(?:оссе)?\.?|д(?:ом)?\.?|кв(?:артира)?\.?|корп(?:ус)?\.?|стр(?:оение)?\.?|мкр\.?|тер\.)\s', re.I)


# OCR sometimes uses look-alike Latin letters in Russian labels. Matching a
# same-length shadow preserves the original field values and their offsets.
LABEL_CONFUSABLES = str.maketrans('ABCEHKMOPTXYacekmoptxy', 'АВСЕНКМОРТХУасекмортху')

def label_shadow(text: str) -> str:
    return text.translate(LABEL_CONFUSABLES)


def clean(value: str) -> str:
    return ' '.join(unicodedata.normalize('NFC', value).split())


def _legacy_fields_from_text(text: str) -> dict[str, str]:
    # Explicit labels avoid confusing the e-mail header with the applicant.
    text = unicodedata.normalize('NFC', text.replace('\r\n', '\n').replace('\r', '\n'))
    matches = list(LABEL_PATTERN.finditer(label_shadow(text)))
    fields: dict[str, str] = {}
    for i, match in enumerate(matches):
        key = match.lastgroup
        if key is None or key in fields:
            continue
        end = matches[i+1].start() if i+1 < len(matches) else len(text)
        content = text[match.end():end]
        if key == 'body':
            content = re.split(r'^\s*(?:Официальный\s+сайт|Стр\.\s*\d+\s+из\s+\d+)', content, maxsplit=1, flags=re.I|re.M)[0]
        if key in ('surname', 'given_name', 'patronymic', 'email', 'phone'):
            content = next((line for line in content.splitlines() if line.strip()), '')
        fields[key] = clean(content)
    if fields.get('email'):
        compact = re.sub(r'\s+', '', fields['email'])
        if EMAIL.fullmatch(compact):
            fields['email'] = compact
    return fields


# The layouts have distinct applicant sections. Select from the first page
# before reading the statement or any attachments. Do not select by filename.
WEB_FORM_BANNER = re.compile(r'(?im)^\s*Заполнена\s+[^\n]{1,24}?форм[аы]\s+интернет[\s\-–—]+обращения\b')
PRESIDENT_BANNER = re.compile(r'(?im)^\s*Управление\s+Президента\s+(?:РФ|Российской\s+Федерации)\s+по\s+работе\s+с\s+обращениями\b')
EMAIL_TOKEN = re.compile(r"(?<![\w@])[A-Za-z0-9.!#$%&'*+/=?^_`{|}~-]+@[A-Za-z0-9-]+(?:\.[A-Za-z0-9-]+)+")
NAME_PART = re.compile(r"[А-Яа-яЁёA-Za-z]{2,}(?:['’\-][А-Яа-яЁёA-Za-z]{2,})*")
FORM_NAMES = {
    'gvsu_web': 'Интернет-приёмная ГВСУ',
    'sk_web': 'Web-форма СК России',
    'president_admin': 'Управление Президента РФ',
}

def identify_layout(first_page: str) -> str:
    # Ignore possible copied form headings inside the statement.
    header = re.split(r'(?im)^\s*(?:Текст\s+обращения\s*:|Обращение\s*$)', label_shadow(first_page), maxsplit=1)[0]
    if PRESIDENT_BANNER.search(header):
        return 'president_admin'
    if WEB_FORM_BANNER.search(header):
        return 'sk_web'
    return 'gvsu_web'


WEB_LABELS = {
    'surname': r'Фамилия',
    'given_name': r'Имя',
    'patronymic': r'Отчество',
    'residence_region': r'Регион\s+проживания',
    'incident_region': r'Регион\s+происшествия',
    'response_method': r'Способ\s+получения\s+ответа',
    'postcode': r'(?:Почтовый\s+)?Индекс',
    'address': r'Почтовый\s+адрес',
    'occupation': r'Род\s+занятий(?:\s*\(должность\))?',
    'phone': r'(?:Контактный\s+)?Телефон',
    'organization': r'(?:Наименование\s+организации|Организация)',
    'ip': r'(?:[IІl1|И])?[РП]\s*[\-–—]?\s*адрес',
    'topic': r'Тема\s+обращения',
    'body': r'(?:Текст\s+)?Обращение',
}
PRESIDENT_LABELS = {
    'destination': r'Куда\s+поступило',
    'recipient': r'Адресат',
    'occupation': r'Социальное\s+положение',
    'author': r'Автор',
    'country': r'Страна',
    'residence_region': r'Регион',
    'postcode': r'Почтовый\s+индекс',
    'address': r'Адрес',
    'phone': r'Телефон',
    'topic': r'Тема\s+обращения',
    'body': r'Текст\s+обращения',
}
# The pattern is anchored to a complete label, or a label followed by a colon.
# Match a shadow but always copy original value characters (especially emails).
def form_label(line: str, labels: dict[str, str], standalone: bool) -> tuple[str, str] | None:
    raw = line.strip()
    suffix = r'(?:\s*[:：]\s*(?P<value>.*)|\s*[|.·;:]?\s*)' if standalone else r'\s*[:：]\s*(?P<value>.*)'
    email = re.fullmatch(r'[EeЕе]\s*[-–—]?\s*(?:mail|mаil|майл|таil|та\s*il|маil)' + suffix, raw, re.I)
    if email:
        return 'email', email.group('value') or ''
    for key, pattern in labels.items():
        match = re.fullmatch(pattern + suffix, label_shadow(raw), re.I)
        if match:
            start = match.start('value')
            return key, raw[start:] if start >= 0 else ''
    return None

def decorative_line(line: str) -> bool:
    # Asterisks on a scanned form are often recognized as ЖЖЖ, ыыы or OK.
    line = line.strip()
    if not line or not re.search(r'[\w@]', line):
        return True
    if re.fullmatch(r'[\W_\d]+', line):
        return not any(x.isdigit() for x in line)
    letters = re.findall(r'[A-Za-zА-Яа-яЁё]', line.casefold())
    if len(letters) >= 4 and len(set(letters)) == 1 and not re.search(r'\d|@', line):
        return True
    if re.search(r'([A-Za-zА-Яа-яЁё])\1{7,}', line.casefold()) and not re.search(r'\d|@', line):
        return True
    tokens = re.findall(r'[A-Za-zА-Яа-яЁё]+', line)
    if len(tokens) >= 4 and all(len(x) <= 3 for x in tokens) and all(re.fullmatch(r'[A-Za-zЖжЫы]+', x) for x in tokens) and not re.search(r'\d|@', line):
        return True
    if len(letters) >= 10 and not re.search(r'\d|@', line) and max(letters.count(x) for x in set(letters)) / len(letters) >= .7:
        return True
    return False

def strip_web_footer(page: str) -> str:
    # Only remove the known printed footer/receipt stamp near the page end,
    # never truncate the next page (the email can start there).
    lines = page.splitlines()
    for i, line in enumerate(lines):
        if i >= len(lines) - 8 and re.match(r'^\s*(?:[oо0]\s+)?Следственн\w+\s+комитет\s+Российск', line, re.I):
            return '\n'.join(lines[:i])
        if i >= len(lines) - 4 and re.match(r'^\s*\[?№\s*страниц', line, re.I):
            return '\n'.join(lines[:i])
    return page

def parse_blocks(lines: list[str], labels: dict[str,str], standalone: bool) -> dict[str, list[str]]:
    blocks: dict[str, list[str]] = {}
    key = None
    for line in lines:
        if key == 'body':
            if re.match(r'^\s*Письмо\s+сгенерировано\s+автоматически', line, re.I):
                break
            blocks[key].append(line)
            continue
        label = form_label(line, labels, standalone)
        if label:
            key, value = label
            # Repeated labels are ambiguous, not an invitation to overwrite.
            if key in blocks:
                key = None
                continue
            blocks[key] = [value]
        elif key is not None:
            blocks[key].append(line)
    return blocks

def block_value(block: list[str]) -> str:
    return clean('\n'.join(line for line in block if not decorative_line(line)))

def block_email(block: list[str]) -> str:
    # Require exactly one address in the labelled block; don't use the mail
    # sender, recipient, statement, or attached pages as a fallback.
    values = set()
    for line in block:
        for m in EMAIL_TOKEN.finditer(line):
            candidate = m.group()
            if EMAIL.fullmatch(candidate):
                values.add(candidate)
        compact = re.sub(r'\s+', '', line.strip())
        if EMAIL.fullmatch(compact):
            values.add(compact)
    return next(iter(values)) if len(values) == 1 else ''

def block_region(block: list[str]) -> str:
    value = block_value(block)
    if len(re.findall(r'[А-Яа-яЁё]', value)) < 3 or not re.fullmatch(r"[А-Яа-яЁё\s.()\-–—]+", value):
        return ''
    return value

def common_form_fields(blocks: dict[str,list[str]], form_type: str) -> dict[str,str]:
    fields = {'form_type': form_type}
    for key in ('surname','given_name','patronymic','address','occupation','organization','phone','topic','country','response_method','incident_region','recipient','destination'):
        if key in blocks:
            val = block_value(blocks[key])
            if key in ('surname','given_name','patronymic') and not NAME_PART.fullmatch(val):
                val = ''
            fields[key] = val
    if 'body' in blocks:
        body = blocks['body'][:]
        while body and decorative_line(body[0]):
            body.pop(0)
        fields['body'] = clean('\n'.join(body))
    if 'email' in blocks:
        fields['email'] = block_email(blocks['email'])
    if 'residence_region' in blocks:
        fields['residence_region'] = block_region(blocks['residence_region'])
    if 'postcode' in blocks:
        val = block_value(blocks['postcode'])
        fields['postcode'] = val if re.fullmatch(r'\d{6}',val) else ''
    return fields

def sk_web_fields(text: str) -> dict[str,str]:
    pages = text.split('\f')
    first = pages[0]
    banner = WEB_FORM_BANNER.search(label_shadow(first))
    section = '\n'.join(strip_web_footer(page) for page in [first[banner.end():] if banner else first, *pages[1:2]])
    fields = common_form_fields(parse_blocks(section.splitlines(), WEB_LABELS, True), 'sk_web')
    # This is the sender's/web service ID, not an EOS registration number.
    m = re.search(r'(?im)^\s*Тема\s*:\s*Обращение\s*\[\s*(\d+)\s*\]', label_shadow(first[:banner.start()] if banner else first))
    if m:
        fields['appeal_id'] = m[1]
    return fields

def president_fields(text: str) -> dict[str,str]:
    page = text.split('\f',1)[0]
    blocks = parse_blocks(page.splitlines(), PRESIDENT_LABELS, False)
    fields = common_form_fields(blocks, 'president_admin')
    # The form explicitly prints surname, given name and optional patronymic
    # together on the Author row. OCR may append the nearby barcode after '['.
    author = blocks.get('author', [''])[0]
    author = re.split(r'[\[|]', author, maxsplit=1)[0].strip()
    parts = author.split()
    if len(parts) in (2,3) and all(NAME_PART.fullmatch(x) for x in parts):
        fields.update(zip(('surname','given_name','patronymic'),parts))
    head = re.split(r'(?im)^\s*Текст\s+обращения\s*:',label_shadow(page), maxsplit=1)[0]
    m = re.search(r'(?im)^\s*Обращение\s*(?:№|N[оoеe°º]?|No\.?|Номер)\s*(\d+)\s+от\s+(\d{2}\.\d{2}\.\d{4})', head)
    if m:
        fields['appeal_id'],fields['source_date'] = m.groups()
    return fields

def fields_from_text(text: str) -> dict[str,str]:
    text = unicodedata.normalize('NFC',text.replace('\r\n','\n').replace('\r','\n'))
    layout = identify_layout(text.split('\f',1)[0])
    if layout == 'sk_web':
        return sk_web_fields(text)
    if layout == 'president_admin':
        return president_fields(text)
    fields = _legacy_fields_from_text(text)
    fields['form_type'] = layout
    return fields

def should_stop_form_ocr(chunks: list[str]) -> bool:
    layout = identify_layout(chunks[0])
    if layout == 'president_admin':
        return True
    if layout == 'sk_web':
        # The applicant form can continue onto page two. Stop as soon as the
        # statement heading is reached; do not OCR the appended documents.
        return len(chunks) >= 2 or any(
            form_label(line, WEB_LABELS, True) is not None and form_label(line, WEB_LABELS, True)[0] == 'body'
            for line in chunks[-1].splitlines()
        )
    return False


def address_attributes(address: str) -> dict[str, str]:
    """Split unambiguous comma-delimited components; keep the rest verbatim."""
    address = clean(address)
    if not address:
        return {}
    attrs: dict[str, str] = {}
    # Postal code is not mandatory; do not guess it from arbitrary digits.
    match = re.match(r'^(\d{6})(?:\s*[,;]\s*|\s+|$)', address)
    if match:
        attrs['postcode'] = match[1]
        address = address[match.end():].strip()
    parts = [p.strip() for p in address.split(',') if p.strip()]
    if parts and REGION.search(parts[0]):
        attrs['region'] = parts.pop(0)
        if parts and not STREET.match(parts[0]) and not re.search(r'\d', parts[0]):
            attrs['settlement'] = parts.pop(0)
    if parts:
        attrs['nontypical'] = ', '.join(parts)
    return attrs


def tsv_lines(tsv: str) -> list[list[dict]]:
    # Tesseract TSV is not CSV: literal quotes inside document words must not
    # be interpreted as CSV field quoting, otherwise whole rows can disappear.
    lines: dict[tuple[str, str, str, str], list[dict]] = {}
    for row in csv.DictReader(io.StringIO(tsv), delimiter='\t', quoting=csv.QUOTE_NONE):
        if row.get('level') != '5' or not (row.get('text') or '').strip():
            continue
        key = tuple(row[k] for k in ('page_num', 'block_num', 'par_num', 'line_num'))
        lines.setdefault(key, []).append(row)
    return [sorted(words, key=lambda word: int(word['left'])) for words in lines.values()]


def email_value_bbox(tsv: str) -> tuple[int, int, int, int] | None:
    """Find the value to the right of the applicant's e-mail label in OCR TSV."""
    label = re.compile(r'^\s*(?:[:：;|•·]\s*)*' + LABELS['email'] + r'\s*[:：]?\s*(?=\S|$)', re.I)
    for words in tsv_lines(tsv):
        line = ' '.join(word['text'] for word in words)
        match = label.match(label_shadow(line))
        if not match:
            continue
        # Crop from shortly after the final word of the label. The value in the
        # supplied layout is separated by a gap; retain a little space around it.
        positions = []
        pos = 0
        for word in words:
            end = pos + len(word['text'])
            positions.append((pos, end, word))
            pos = end + 1
        label_words = [word for start, end, word in positions if start < match.end() and end <= match.end()]
        if not label_words:
            continue
        last_label_word = label_words[-1]
        x0 = int(last_label_word['left']) + int(last_label_word['width']) + 2
        top = min(int(word['top']) for word in words)
        bottom = max(int(word['top']) + int(word['height']) for word in words)
        height = max(1, bottom - top)
        pad = max(4, height // 4)
        x1 = max(int(word['left']) + int(word['width']) for word in words) + max(20, height)
        if x1 <= x0 + max(25, height):
            continue  # no separate value box
        return (x0, max(0, top - pad), x1, bottom + pad)
    return None


def recognize_email(page, pix, tsv: str, *, executable: str, dpi: int) -> str | None:
    """Re-read only the e-mail value, in English. Never transliterate random OCR."""
    import pymupdf as fitz
    bbox = email_value_bbox(tsv)
    if not bbox:
        return None
    x0, y0, x1, y1 = bbox
    sx = page.rect.width / pix.width
    sy = page.rect.height / pix.height
    rect = fitz.Rect(page.rect.x0 + x0 * sx, page.rect.y0 + y0 * sy,
                     page.rect.x0 + min(x1, pix.width) * sx,
                     page.rect.y0 + min(y1, pix.height) * sy)
    if rect.is_empty:
        return None
    crop = page.get_pixmap(dpi=max(400, dpi), colorspace=fitz.csGRAY, clip=rect, alpha=False)
    # PSM 8 handles this single token; PSM 7 is a second independent read.
    candidates = []
    for psm in (8, 7):
        proc = subprocess.run([executable, 'stdin', 'stdout', '-l', 'eng', '--psm', str(psm)],
                              input=crop.tobytes('png'), capture_output=True, check=True, timeout=30)
        candidate = re.sub(r'\s+', '', proc.stdout.decode('utf-8', errors='replace'))
        if EMAIL.fullmatch(candidate):
            candidates.append(candidate)
    # Don't invent a value if the two recognitions disagree.
    if candidates and len(set(candidates)) == 1:
        return candidates[0]
    return None


def line_bounds(words: list[dict]) -> tuple[int, int]:
    return (min(int(w['top']) for w in words), max(int(w['top']) + int(w['height']) for w in words))


def email_from_english_page(russian_tsv: str, english_tsv: str) -> str | None:
    """Recover a unique valid e-mail from the applicant's row or just above their phone.

    This is anchored in the Russian OCR layout, never a global first-email lookup.
    """
    bbox = email_value_bbox(russian_tsv)
    windows: list[tuple[int, int]] = []
    if bbox:
        windows.append((bbox[1], bbox[3]))
    else:
        for words in tsv_lines(russian_tsv):
            line = label_shadow(' '.join(w['text'] for w in words))
            if re.match(r'^\s*(?:[:：;|•·]\s*)*' + LABELS['email'], line, re.I):
                top, bottom = line_bounds(words)
                height = max(1, bottom - top)
                windows.append((top - height // 2, bottom + height // 2))
                break
        if not windows:
            # Layout from the supplied internet-reception form: contact e-mail
            # immediately precedes the contact phone. Avoid unrelated mail headers.
            for words in tsv_lines(russian_tsv):
                line = label_shadow(' '.join(w['text'] for w in words))
                if re.match(r'^\s*(?:[:：;|•·]\s*)*' + LABELS['phone'], line, re.I):
                    top, bottom = line_bounds(words)
                    height = max(1, bottom - top)
                    windows.append((top - 4 * height, top))
                    break
    if not windows:
        return None
    pattern = re.compile(r"[A-Za-z0-9.!#$%&'*+/=?^_`{|}~-]+@[A-Za-z0-9-]+(?:\.[A-Za-z0-9-]+)+")
    candidates = set()
    for words in tsv_lines(english_tsv):
        top, bottom = line_bounds(words)
        center = (top + bottom) / 2
        if not any(low <= center <= high for low, high in windows):
            continue
        # First use intact address tokens. Then join only adjacent pieces around
        # '@' when the OCR splits an e-mail at typographical spaces.
        for i, word in enumerate(words):
            token = word['text'].strip(' ,;:()[]<>"')
            if EMAIL.fullmatch(token):
                candidates.add(token)
            elif '@' in token:
                for left_count, right_count in ((0, 1), (1, 0), (1, 1), (2, 0), (0, 2)):
                    start, end = max(0, i - left_count), min(len(words), i + right_count + 1)
                    group = words[start:end]
                    if len(group) < 2:
                        continue
                    # Exclude widely separated label words or other columns.
                    max_gap = max(int(w['height']) for w in group)
                    if any(int(b['left']) - (int(a['left']) + int(a['width'])) > max_gap for a, b in zip(group, group[1:])):
                        continue
                    combined = ''.join(w['text'] for w in group).strip(' ,;:()[]<>"')
                    if EMAIL.fullmatch(combined) and pattern.fullmatch(combined):
                        candidates.add(combined)
    if len(candidates) == 1:
        return candidates.pop()
    return None


def replace_email_value(text: str, value: str) -> str:
    for match in LABEL_PATTERN.finditer(label_shadow(text)):
        if match.lastgroup == 'email':
            end = text.find('\n', match.end())
            if end == -1:
                end = len(text)
            if text[match.end():end].strip():
                return text[:match.end()] + value + text[end:]
            # OCR may move the value onto the next line. Do not erase subsequent labels.
            return text[:match.end()] + value + text[match.end():]
    return text


def extract_pdf(path: Path, *, executable: str = 'tesseract', language: str = 'rus+eng', dpi: int = 300, psm: int = 6, stop_after=None) -> tuple[str, int, list[str]]:
    import pymupdf as fitz
    chunks: list[str] = []
    methods: list[str] = []
    checked_languages = False
    with fitz.open(path) as doc:
        if doc.needs_pass:
            raise ValueError('PDF защищён паролем')
        count = len(doc)
        for page in doc:
            text = page.get_text('text', sort=True).strip()
            # A tiny text layer (e.g. page number) does not make a scan searchable.
            if len(re.sub(r'\W', '', text)) >= 80:
                chunks.append(text)
                methods.append('text')
                if (stop_after(chunks, count) if stop_after is not None else should_stop_form_ocr(chunks)):
                    break
                continue
            try:
                if not checked_languages:
                    langs = subprocess.run([executable, '--list-langs'], capture_output=True, check=True, timeout=30)
                    available = set(langs.stdout.decode('utf-8', errors='replace').splitlines())
                    missing = set(language.split('+')) - available
                    if missing:
                        raise RuntimeError('Не установлены языки Tesseract: ' + ', '.join(sorted(missing)) + '. Установите языковые модели и проверьте tesseract --list-langs.')
                    checked_languages = True
                pix = page.get_pixmap(dpi=dpi, colorspace=fitz.csGRAY, alpha=False)
                proc = subprocess.run(
                    [executable, 'stdin', 'stdout', '-l', language, '--psm', str(psm)],
                    input=pix.tobytes('png'), capture_output=True, check=True, timeout=180,
                )
            except FileNotFoundError as e:
                raise RuntimeError('Tesseract не найден. Установите его и добавьте в PATH или задайте --tesseract.') from e
            except subprocess.CalledProcessError as e:
                detail = e.stderr.decode('utf-8', errors='replace').strip()
                raise RuntimeError(f'OCR не выполнен. Проверьте языки {language} (tesseract --list-langs). {detail}') from e
            except subprocess.TimeoutExpired as e:
                raise RuntimeError(f'OCR страницы {page.number + 1} превысил 180 секунд.') from e
            recognized = proc.stdout.decode('utf-8', errors='replace').strip('\f\r\n')
            current_fields = _legacy_fields_from_text(recognized) if identify_layout(chunks[0] if chunks else recognized) == 'gvsu_web' else {}
            if ('email' in current_fields and not EMAIL.fullmatch(current_fields['email']) and 'eng' in available):
                try:
                    tsv_proc = subprocess.run(
                        [executable, 'stdin', 'stdout', '-l', language, '--psm', str(psm), 'tsv'],
                        input=pix.tobytes('png'), capture_output=True, check=True, timeout=180,
                    )
                    russian_tsv = tsv_proc.stdout.decode('utf-8', errors='replace')
                    try:
                        fixed_email = recognize_email(page, pix, russian_tsv, executable=executable, dpi=dpi)
                    except (subprocess.SubprocessError, ValueError, RuntimeError):
                        fixed_email = None
                    if fixed_email:
                        recognized = replace_email_value(recognized, fixed_email)
                        methods.append('ocr_email_english')
                    else:
                        english_proc = subprocess.run(
                            [executable, 'stdin', 'stdout', '-l', 'eng', '--psm', str(psm), 'tsv'],
                            input=pix.tobytes('png'), capture_output=True, check=True, timeout=180,
                        )
                        fixed_email = email_from_english_page(russian_tsv, english_proc.stdout.decode('utf-8', errors='replace'))
                        if fixed_email:
                            recognized = replace_email_value(recognized, fixed_email)
                            methods.append('ocr_email_english_page')
                except (subprocess.SubprocessError, ValueError, RuntimeError):
                    # No valid secondary result: original text remains for manual review.
                    pass
            chunks.append(recognized)
            methods.append('ocr')
            if (stop_after(chunks, count) if stop_after is not None else should_stop_form_ocr(chunks)):
                break
    return '\n\f\n'.join(chunks), count, methods


def read_profile(path: Path | None) -> dict:
    if path is None:
        return {}
    data = json.loads(path.read_text(encoding='utf-8-sig'))
    if not isinstance(data, dict):
        raise ValueError('Профиль должен быть JSON-объектом')
    allowed = {'header', 'document', 'registration', 'addressee', 'expansion', 'stamp'}
    if set(data) - allowed:
        raise ValueError(f'Неизвестные секции профиля: {sorted(set(data) - allowed)}')
    for key in allowed:
        if key in data and not isinstance(data[key], dict):
            raise ValueError(f'Профиль: {key} должен быть объектом')
    return data


def selected(mapping: dict, keys: tuple[str, ...]) -> dict[str, str]:
    return {key: str(mapping[key]) for key in keys if mapping.get(key) not in (None, '')}


def build_passport(fields: dict[str, str], filename: str, pages: int, profile: dict | None = None) -> tuple[ET.ElementTree, list[str]]:
    profile = profile or {}
    warnings = []
    if not fields.get('surname') or not fields.get('given_name'):
        raise ValueError('Фамилия или имя заявителя не распознаны. Проверьте скан или передайте распознанный текст через --text.')
    for key in ('surname', 'given_name', 'patronymic'):
        if fields.get(key) and not NAME.fullmatch(fields[key]):
            warnings.append(f'Проверьте распознанное поле {key}: присутствуют нетипичные символы.')
    if not fields.get('patronymic'):
        warnings.append('Отчество не найдено (может отсутствовать).')
    full_name = ' '.join(fields[k] for k in ('surname', 'given_name', 'patronymic') if fields.get(k))
    root = ET.Element('passport')
    h = profile.get('header', {})
    header_attrs = {'standart': 'Стандарт ДОУ', 'version': '1.0', 'msg_type': '1'}
    header_attrs.update(selected(h, ('time', 'time2', 'msg_id', 'msg_acknow', 'from_org_id', 'from_organization', 'from_sys_id', 'from_system', 'from_system_details', 'to_organization')))
    ET.SubElement(root, 'header', header_attrs)
    d = profile.get('document', {})
    doc_attrs = {'kind': str(d.get('kind') or 'Обращения граждан'), 'pages': str(pages), 'collection': '0', 'type': '1'}
    if fields.get('topic'):
        doc_attrs['annotation'] = fields['topic']
    else:
        warnings.append('Тема обращения не найдена; annotation не заполнено.')
    doc_attrs.update(selected(d, ('UID', 'idnumber')))
    doc = ET.SubElement(root, 'document', doc_attrs)
    registration = profile.get('registration', {})
    # ID обращения в интернет-приёмной не является доказанным RegNumer ЭОС.
    reg = ET.SubElement(doc, 'RegNumer', selected(registration, ('regdate',)))
    if registration.get('number'):
        reg.text = str(registration['number'])
    else:
        warnings.append('Регистрационный номер ЭОС неизвестен: RegNumer оставлен пустым.')
    ET.SubElement(doc, 'Confident', {'flag': '1'})
    author = ET.SubElement(doc, 'Author', {'type': 'ф'})
    person = ET.SubElement(author, 'PrivatePerson')
    ET.SubElement(person, 'Name').text = full_name
    addr = address_attributes(fields.get('address', ''))
    for key, field in (('region', 'residence_region'), ('postcode', 'postcode')):
        value = fields.get(field, '')
        if value:
            if key in addr and clean(addr[key]).casefold() != clean(value).casefold():
                warnings.append(f'Поле адреса {key} не совпадает с отдельным полем анкеты; требуется проверка. В XML сохранено значение из почтового адреса.')
            else:
                addr[key] = value
    if addr:
        ET.SubElement(person, 'Address', addr)
        if not fields.get('address'):
            warnings.append('Полный почтовый адрес не указан; в XML только известные компоненты анкеты.')
    else:
        warnings.append('Почтовый адрес заявителя не найден.')
    phone = fields.get('phone', '')
    if phone and 10 <= len(re.findall(r'\d', phone)) <= 15 and re.fullmatch(r'[+\d\s()\-–]+', phone):
        ET.SubElement(person, 'Econtact', {'type': 'д'}).text = phone
    else:
        warnings.append('Телефон отсутствует или не прошёл проверку формата.')
    email = fields.get('email', '')
    if email and EMAIL.fullmatch(email):
        ET.SubElement(person, 'Econtact', {'type': 'п'}).text = email
    else:
        warnings.append('E-mail отсутствует или не прошёл проверку формата.')
    a = profile.get('addressee', {})
    if a.get('shortname') or a.get('fullname'):
        recipient = ET.SubElement(doc, 'Addressee', {'type': 'ю'})
        org = ET.SubElement(recipient, 'Organization', selected(a, ('fullname', 'shortname')))
        address = a.get('address') or {}
        if not isinstance(address, dict):
            raise ValueError('addressee.address должен быть объектом')
        recipient_address = selected(address, ('settlement', 'region', 'postcode', 'nontypical'))
        if recipient_address:
            ET.SubElement(org, 'Address', recipient_address)
        if a.get('email'):
            ET.SubElement(org, 'Econtact', {'type': 'п'}).text = str(a['email'])
        if a.get('official_name'):
            ET.SubElement(ET.SubElement(org, 'OfficialPerson'), 'Name').text = str(a['official_name'])
    else:
        warnings.append('Адресат ЭОС не задан; блок Addressee не создан. Получатель письма из PDF не приравнивается к адресату ЭОС.')
    expansion = ET.SubElement(root, 'Expansion', {'organization': 'ЭОС', 'exp_ver': '13.0'})
    e = profile.get('expansion', {})
    ET.SubElement(expansion, 'RC', selected(e, ('consists','rc_comment')))
    # The PDF is copied into the same output directory under this exact name.
    item = ET.SubElement(expansion, 'File', {'name': filename, 'location': 'out', 'description': filename, 'type': '1'})
    ET.SubElement(item, 'Confident', {'flag': '1'})
    ET.SubElement(expansion, 'File', {'name': 'passport.xml', 'description': 'Паспорт РК', 'location': 'out', 'type': '0'})
    missing = [k for k in ('msg_id','time','time2','from_org_id','from_sys_id','from_organization','to_organization','msg_acknow','from_system_details') if k not in header_attrs]
    if missing:
        warnings.append('Неизвестные служебные поля header: ' + ', '.join(missing))
    if 'idnumber' not in doc_attrs:
        warnings.append('idnumber документа неизвестен.')
    if not e.get('consists'):
        warnings.append('expansion/RC@consists неизвестно: требуется уточнение формата импорта.')
    return ET.ElementTree(root), warnings


def write_xml(tree: ET.ElementTree, path: Path) -> None:
    # Source examples use UTF-16LE BOM, CRLF and matched opening/closing tags.
    ET.indent(tree, space='\t')
    xml = ET.tostring(tree.getroot(), encoding='unicode', short_empty_elements=False)
    content = '<?xml version="1.0" encoding="UTF-16"?>\r\n' + xml.replace('\n', '\r\n') + '\r\n'
    path.write_bytes(content.encode('utf-16'))
    ET.parse(path)


# Registration stamp: 2892 twips wide in the provided Word template (51.0 mm),
# three centered lines at 8 pt. Coordinates refer to the displayed first page.
STAMP_OWNER = 'ГВСУ СК РОССИИ'
STAMP_WIDTH = 144.6
STAMP_HEIGHT = 28.5
TEST_STAMP_NUMBER = '00000-00-Ж'

def moscow_today() -> date:
    # Moscow uses UTC+3. Use zoneinfo where available, including Macs.
    try:
        from zoneinfo import ZoneInfo
        return datetime.now(ZoneInfo('Europe/Moscow')).date()
    except (ImportError, KeyError):
        return datetime.now(timezone(timedelta(hours=3))).date()


def stamp_values(profile: dict, pages: int, today: date | None = None) -> dict[str, str]:
    registration = profile.get('registration', {})
    settings = profile.get('stamp', {})
    owner = clean(str(settings.get('owner') or STAMP_OWNER))
    number = clean(str(registration.get('number') or TEST_STAMP_NUMBER))
    stamp_date = (today or moscow_today()).strftime('%d.%m.%Y')
    # Count the actual pages in the final, combined PDF, not the original appeal.
    if pages < 1:
        raise ValueError('Итоговый PDF должен содержать минимум одну страницу.')
    return {'owner': owner, 'date': stamp_date, 'number': number, 'consists': str(pages)}


def find_stamp_rect(page):
    """Find a free area in the lower-left margin, without hiding existing text."""
    import pymupdf as fitz
    bounds = page.rect
    # Template places the box approximately 22.5 mm from left and 5-6 mm
    # above the bottom edge. Keep these physical dimensions on normal pages.
    left = 63.8 if bounds.width >= 300 else max(10.0, bounds.width * 0.1)
    width = min(STAMP_WIDTH, bounds.width - left - 12)
    if width < 100 or bounds.height < 80:
        raise ValueError('Страница слишком мала для регистрационного штампа.')
    for shift in range(0, 76, 8):
        bottom = bounds.y1 - 15.0 - shift
        rect = fitz.Rect(bounds.x0 + left, bottom - STAMP_HEIGHT, bounds.x0 + left + width, bottom)
        if rect.y0 < bounds.y0 + 5:
            break
        # Moderate-resolution grayscale sample also detects scanned content.
        sample = page.get_pixmap(matrix=fitz.Matrix(1.5, 1.5), clip=rect,
                                 colorspace=fitz.csGRAY, alpha=False, annots=True)
        if not sample.width or not sample.height:
            continue
        values = sample.samples
        dark = sum(v < 175 for v in values)
        if dark / len(values) <= 0.003:
            return rect
    raise ValueError('В нижнем левом углу первой страницы нет свободного места для штампа; исходный PDF не изменён. Проверьте документ или используйте --no-stamp.')


def add_stamp(pdf: Path, target: Path, profile: dict, pages: int) -> dict[str, str]:
    """Stamp only the first page of a new output PDF. Input bytes stay untouched."""
    import pymupdf as fitz
    values = stamp_values(profile, pages)
    with fitz.open(pdf) as doc:
        if not len(doc):
            raise ValueError('Пустой PDF.')
        if doc.needs_pass:
            raise ValueError('PDF защищён паролем.')
        if doc.get_sigflags() > 0:
            raise ValueError('PDF содержит поля электронной подписи; нанесение штампа может её нарушить. Используйте --no-stamp или неподписанную копию.')
        page = doc[0]
        rect = find_stamp_rect(page)
        # Built-in Nimbus Roman font buffers include Cyrillic, are embedded,
        # and avoid installing a separate font on macOS, Windows or Linux.
        regular, bold = fitz.Font('tiro'), fitz.Font('tibo')
        page.insert_font(fontname='V3StampRegular', fontbuffer=regular.buffer)
        page.insert_font(fontname='V3StampBold', fontbuffer=bold.buffer)
        # Convert coordinates from what the reader sees to the underlying PDF
        # coordinates; this keeps the stamp upright on a rotated page as well.
        matrix = page.derotation_matrix
        rotation = page.rotation
        page.draw_rect(rect * matrix, color=(0, 0, 0), width=0.5, overlay=True)
        rows = [
            [(values['owner'], True)],
            [('Дата: ', False), (values['date'] or '__________', True), (' / Состав: ', False), (values['consists'] or '____', False)],
            [('№ ', False), (values['number'] or '________________', True)],
        ]
        for i, segments in enumerate(rows):
            fontsize = 8.0
            while fontsize > 6.0 and sum((bold if b else regular).text_length(t, fontsize=fontsize) for t, b in segments) > rect.width - 6:
                fontsize -= 0.25
            total = sum((bold if b else regular).text_length(t, fontsize=fontsize) for t,b in segments)
            if total > rect.width - 6:
                raise ValueError('Текст штампа не помещается в рамку; проверьте реквизиты.')
            x = rect.x0 + (rect.width - total) / 2
            y = rect.y0 + 8.2 + i * 8.7
            for text, is_bold in segments:
                font = bold if is_bold else regular
                name = 'V3StampBold' if is_bold else 'V3StampRegular'
                for char in text:
                    if not font.has_glyph(ord(char)):
                        raise ValueError(f'В штампе неподдерживаемый символ: {char!r}')
                point = fitz.Point(x, y) * matrix
                page.insert_text(point, text, fontsize=fontsize, fontname=name,
                                 color=(0,0,0), rotate=rotation, overlay=True)
                x += font.text_length(text, fontsize=fontsize)
            if i == 0:
                # Underline only the organization heading, as in the template.
                a = fitz.Point(rect.x0 + (rect.width-total)/2, y+1.1) * matrix
                b = fitz.Point(rect.x0 + (rect.width+total)/2, y+1.1) * matrix
                page.draw_line(a, b, color=(0,0,0), width=0.45, overlay=True)
        doc.save(target, garbage=3, deflate=True)
    with fitz.open(target) as stamped:
        if len(stamped) != pages or values['owner'] not in stamped[0].get_text():
            raise RuntimeError('Проверка сохранённого PDF со штампом не пройдена.')
    return values


IMAGE_EXTENSIONS = {'.jpg', '.jpeg', '.png', '.tif', '.tiff', '.bmp', '.webp'}
WORD_EXTENSIONS = {'.doc', '.docx', '.rtf', '.odt'}
ATTACHMENT_EXTENSIONS = {'.pdf'} | IMAGE_EXTENSIONS | WORD_EXTENSIONS


def natural_key(path: Path):
    return tuple((1, int(part)) if part.isdigit() else (0, part.casefold())
                 for part in re.split(r'(\d+)', path.name))


def folder_package(folder: Path, appeal_name: str | None = None) -> tuple[Path, list[Path]]:
    files = sorted((p for p in folder.iterdir() if p.is_file() and not p.name.startswith(('.', '~$'))), key=natural_key)
    pdfs = [f for f in files if f.suffix.lower() == '.pdf']
    if not pdfs:
        raise ValueError('В папке нет PDF с основным обращением.')
    if appeal_name:
        if Path(appeal_name).name != appeal_name:
            raise ValueError('--appeal должен содержать только имя файла из входной папки.')
        matches = [f for f in pdfs if f.name == appeal_name]
        if not matches:
            raise ValueError(f'В папке не найден PDF обращения: {appeal_name}')
        appeal = matches[0]
    else:
        exact = [f for f in pdfs if f.name.casefold() == 'обращение.pdf']
        if len(exact) == 1:
            appeal = exact[0]
        elif len(pdfs) == 1:
            appeal = pdfs[0]
        else:
            raise ValueError('В папке несколько PDF. Назовите основной файл «Обращение.pdf» или укажите --appeal "имя_обращения.pdf". Найдены: ' + ', '.join(f.name for f in pdfs))
    attachments = [f for f in files if f != appeal]
    unsupported = [f.name for f in attachments if f.suffix.lower() not in ATTACHMENT_EXTENSIONS]
    if unsupported:
        raise ValueError('Неподдерживаемые приложения (не пропускаются автоматически): ' + ', '.join(unsupported))
    # Don't silently lose an attachment nested in a subfolder.
    nested = [p.name for p in folder.iterdir() if p.is_dir() and not p.name.startswith('.')]
    if nested:
        # A previous output folder may live inside input; do not recurse into it.
        # Treat other subdirectories as an explicit input-layout error.
        raise ValueError('Во входном комплекте есть вложенные папки: ' + ', '.join(nested) + '. Поместите файлы приложений непосредственно во входную папку.')
    return appeal, attachments


def image_to_pdf(source: Path, target: Path) -> None:
    import pymupdf as fitz
    try:
        from PIL import Image, ImageOps, ImageSequence
    except ImportError as exc:
        raise RuntimeError('Для конвертации изображений установите Pillow: python3 -m pip install Pillow') from exc
    with Image.open(source) as image, fitz.open() as pdf:
        for frame in ImageSequence.Iterator(image):
            image_frame = ImageOps.exif_transpose(frame.copy())
            if image_frame.mode in ('RGBA', 'LA') or 'transparency' in image_frame.info:
                rgba = image_frame.convert('RGBA')
                bg = Image.new('RGBA', rgba.size, 'white')
                bg.alpha_composite(rgba)
                image_frame = bg.convert('RGB')
            else:
                image_frame = image_frame.convert('RGB')
            # A4 with orientation chosen to match the image; no cropping.
            width,height = (842.0,595.0) if image_frame.width > image_frame.height else (595.0,842.0)
            page = pdf.new_page(width=width,height=height)
            margin = 14.2  # 5 mm
            inner = fitz.Rect(margin,margin,width-margin,height-margin)
            stream = io.BytesIO()
            image_frame.save(stream,format='PNG')
            page.insert_image(inner,stream=stream.getvalue(),keep_proportion=True)
        if not len(pdf):
            raise ValueError(f'В изображении отсутствуют кадры: {source.name}')
        pdf.save(target,garbage=3,deflate=True)


def locate_soffice(explicit: str | None = None) -> str:
    if explicit:
        candidate = shutil.which(explicit) or (str(Path(explicit)) if Path(explicit).is_file() else None)
        if candidate:
            return candidate
        raise RuntimeError(f'LibreOffice не найден: {explicit}')
    for name in ('soffice','libreoffice'):
        if shutil.which(name):
            return shutil.which(name)
    for path in ('/Applications/LibreOffice.app/Contents/MacOS/soffice',
                 r'C:\Program Files\LibreOffice\program\soffice.exe',
                 r'C:\Program Files (x86)\LibreOffice\program\soffice.exe'):
        if Path(path).is_file():
            return path
    raise RuntimeError('Для преобразования Word требуется LibreOffice. На macOS: brew install --cask libreoffice. Или укажите путь --soffice.')


def word_to_pdf(source: Path, target: Path, executable: str | None = None) -> None:
    import pymupdf as fitz
    soffice = locate_soffice(executable)
    with tempfile.TemporaryDirectory(prefix='lo-',dir=target.parent) as tmp:
        work = Path(tmp).resolve()
        profile = (work/'profile').as_uri()
        output = work/'pdf'; output.mkdir()
        cmd = [soffice, f'-env:UserInstallation={profile}', '--headless', '--nologo', '--nodefault', '--norestore', '--convert-to', 'pdf', '--outdir', str(output), str(source.resolve())]
        try:
            run = subprocess.run(cmd,capture_output=True,timeout=180)
        except subprocess.TimeoutExpired as exc:
            raise RuntimeError(f'Конвертация {source.name} превысила 180 секунд.') from exc
        converted = output/(source.stem+'.pdf')
        if run.returncode != 0 or not converted.is_file():
            detail = (run.stdout + run.stderr).decode('utf-8',errors='replace')[-1000:]
            raise RuntimeError(f'Не удалось преобразовать {source.name} в PDF. {detail}')
        with fitz.open(converted) as doc:
            if not len(doc):
                raise RuntimeError(f'Пустой результат конвертации {source.name}')
        shutil.copy2(converted,target)


def assemble_pdf(appeal: Path, attachments: list[Path], target: Path, work: Path, soffice: str | None = None) -> tuple[int,list[dict],list[str]]:
    """Append every attachment in supplied order, preserving appearance and page count."""
    import pymupdf as fitz
    manifest: list[dict] = []
    warnings: list[str] = []
    with fitz.open(appeal) as result:
        if result.needs_pass or not len(result):
            raise ValueError('Обращение защищено паролем или не содержит страниц.')
        if attachments and result.get_sigflags() > 0:
            raise ValueError('Основной PDF содержит поля электронной подписи; объединение может нарушить подпись. Используйте неподписанную копию.')
        count = len(result)
        manifest.append({'filename':appeal.name,'kind':'appeal','start_page':1,'pages':count})
        for idx, source in enumerate(attachments):
            ext = source.suffix.lower()
            prepared = work/f'attachment_{idx:04d}.pdf'
            if ext == '.pdf':
                prepared = source
            elif ext in IMAGE_EXTENSIONS:
                image_to_pdf(source, prepared)
            elif ext in WORD_EXTENSIONS:
                word_to_pdf(source,prepared,soffice)
            else:
                raise ValueError(f'Неподдерживаемое приложение: {source.name}')
            try:
                with fitz.open(prepared) as attached:
                    if attached.needs_pass or not len(attached):
                        raise ValueError('защищён паролем или не содержит страниц')
                    if attached.get_sigflags() > 0:
                        warnings.append(f'Приложение {source.name}: исходная электронная подпись не переносится в объединённый PDF; оригинал сохранён.')
                    n = len(attached)
                    result.insert_pdf(attached, links=True, annots=True)
                    manifest.append({'filename':source.name,'kind':'attachment','start_page':count+1,'pages':n})
                    count += n
            except Exception as exc:
                raise RuntimeError(f'Не удалось добавить приложение {source.name}: {exc}') from exc
        if attachments:
            result.save(target,garbage=3,deflate=True)
        else:
            shutil.copy2(appeal,target)
    with fitz.open(target) as merged:
        if len(merged) != count:
            raise RuntimeError('Количество страниц объединённого PDF не совпадает с суммой страниц файлов.')
    return count, manifest, warnings


def convert(pdf: Path, out: Path, args: argparse.Namespace, profile: dict, *, attachments: list[Path] | None = None, package_name: str | None = None, prepared: tuple[str, int, list[str], dict[str, str]] | None = None, review_out: Path | None = None) -> tuple[Path, list[str]]:
    attachments = attachments or []
    package = out / (package_name or pdf.stem)
    if package.exists():
        raise FileExistsError(f'Папка уже существует: {package}. Укажите другой --out.')
    if prepared is not None:
        text, pages, methods, fields = prepared
    elif args.text:
        import pymupdf as fitz
        with fitz.open(pdf) as doc:
            pages = len(doc)
        text = args.text.read_text(encoding='utf-8-sig')
        methods = ['provided_text']
    else:
        # Only the main appeal is recognized. Attachment contents never enter XML field extraction.
        text, pages, methods = extract_pdf(pdf, executable=args.tesseract, language=args.lang, dpi=args.dpi, psm=args.psm)
    if prepared is None:
        fields = fields_from_text(text)
    print('Формат:', FORM_NAMES[fields.get('form_type','gvsu_web')])
    if not fields.get('surname') or not fields.get('given_name'):
        raise ValueError('Фамилия или имя заявителя не распознаны в основном обращении.')
    out.mkdir(parents=True, exist_ok=True)
    temp = Path(tempfile.mkdtemp(prefix='.draft-', dir=out))
    try:
        with tempfile.TemporaryDirectory(prefix='.assembly-',dir=temp) as td:
            work = Path(td)
            merged = work/'merged.pdf'
            total, manifest, merge_warnings = assemble_pdf(pdf, attachments, merged, work, getattr(args,'soffice',None))
            tree, warnings = build_passport(fields, pdf.name, total, profile)
            warnings.extend(merge_warnings)
            if 'ocr' in methods:
                warnings.append('OCR может ошибаться: проверьте ФИО, контакты и адрес перед импортом.')
            if getattr(args, 'no_stamp', False):
                shutil.copy2(merged, temp / pdf.name)
                stamp = None
            else:
                stamp = add_stamp(merged, temp / pdf.name, profile, total)
                if not profile.get('registration', {}).get('number'):
                    warnings.append(f'На штампе тестовый № {TEST_STAMP_NUMBER}; настоящий номер ЭОС неизвестен и не внесён в XML.')
                warnings.append('На штампе указана сегодняшняя дата по Москве; дата регистрации ЭОС в XML берётся только из подтверждённых реквизитов.')
            write_xml(tree, temp / 'passport.xml')
        temp.rename(package)
    except BaseException:
        shutil.rmtree(temp, ignore_errors=True)
        raise
    # Keep review report outside the payload for the import system.
    if not getattr(args,'no_review',False):
        review_dir = review_out if review_out is not None else out
        review_dir.mkdir(parents=True, exist_ok=True)
        review = review_dir / f'{package.name}.review.json'
        try:
            with review.open('x', encoding='utf-8') as f:
                json.dump({'status':'draft', 'source':pdf.name, 'pages':total, 'appeal_pages':pages, 'attachments':manifest[1:], 'manifest':manifest, 'methods':methods, 'stamp':stamp, 'extracted':{k:v for k,v in fields.items() if k != 'body'}, 'warnings':warnings}, f, ensure_ascii=False, indent=2)
        except FileExistsError:
            warnings.append(f'Существующий отчёт {review.name} не перезаписан.')
    return package / 'passport.xml', warnings


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(description='Локальный конвертер обращения PDF в черновой passport.xml (ЭОС)')
    p.add_argument('input', type=Path, help='PDF или папка с одним обращением и приложениями')
    p.add_argument('--out', type=Path, default=Path('output'), help='Каталог результата')
    p.add_argument('--profile', type=Path, help='JSON с подтверждёнными реквизитами ЭОС')
    p.add_argument('--text', type=Path, help='Вместо OCR: вручную проверенный UTF-8 текст, для одного PDF')
    p.add_argument('--tesseract', default='tesseract', help='Путь к исполняемому Tesseract')
    p.add_argument('--lang', default='rus+eng')
    p.add_argument('--dpi', type=int, default=300)
    p.add_argument('--psm', type=int, default=6)
    p.add_argument('--appeal', help='Имя основного PDF внутри папки, если PDF несколько')
    p.add_argument('--batch', action='store_true', help='Старый режим: каждый PDF в папке — отдельное обращение, без приложений')
    p.add_argument('--soffice', help='Путь к LibreOffice для преобразования Word')
    p.add_argument('--no-review', action='store_true', help='Не создавать отдельный диагностический JSON')
    p.add_argument('--no-stamp', action='store_true', help='Не наносить штамп на PDF')
    p.add_argument('--reg-number', help='Подтверждённый регистрационный номер ЭОС (в штамп и XML)')
    p.add_argument('--reg-date', help='Подтверждённая дата регистрации ГГГГ-ММ-ДД (только в XML; штамп всегда содержит текущую дату)')
    p.add_argument('--consists', help='Подтверждённое значение RC@consists (только в XML; штамп всегда содержит количество страниц итогового PDF)')
    args = p.parse_args(argv)
    try:
        profile = read_profile(args.profile)
        if args.reg_number is not None:
            profile.setdefault('registration', {})['number'] = args.reg_number
        if args.reg_date is not None:
            date.fromisoformat(args.reg_date)
            profile.setdefault('registration', {})['regdate'] = args.reg_date
        if args.consists is not None:
            profile.setdefault('expansion', {})['consists'] = args.consists
        if args.input.is_dir():
            if args.batch:
                if args.appeal:
                    raise ValueError('--appeal несовместим с --batch.')
                files = sorted((x for x in args.input.iterdir() if x.is_file() and x.suffix.lower() == '.pdf'), key=natural_key)
                jobs = [(f, [], None) for f in files]
            else:
                appeal, attachments = folder_package(args.input,args.appeal)
                jobs = [(appeal,attachments,args.input.resolve().name)]
        elif args.input.is_file() and args.input.suffix.lower() == '.pdf':
            if args.appeal or args.batch:
                raise ValueError('--appeal и --batch применяются только к входной папке.')
            jobs = [(args.input,[],None)]
        else:
            raise ValueError('Укажите существующий PDF или папку с обращением и приложениями.')
        if not jobs:
            raise ValueError('В папке нет PDF-файлов.')
        if args.text and len(jobs) != 1:
            raise ValueError('--text поддерживается только для одного обращения.')
        if len(jobs) > 1 and (profile.get('registration', {}).get('number') or profile.get('document', {}).get('idnumber') or profile.get('document', {}).get('UID') or profile.get('header', {}).get('msg_id')):
            raise ValueError('Нельзя использовать одинаковые идентификаторы/регномер для пакета разных документов. Преобразуйте отдельно с профилем каждого обращения.')
    except (ValueError, OSError) as exc:
        print(f'Ошибка: {exc}', file=sys.stderr)
        return 2
    failed = 0
    for pdf, attachments, package_name in jobs:
        try:
            print(f'Обращение: {pdf.name}; приложений: {len(attachments)}')
            path, warnings = convert(pdf, args.out, args, profile, attachments=attachments, package_name=package_name)
            print(f'Черновик: {path}')
            if not args.no_stamp:
                print(f'Итоговый PDF со штампом: {path.parent / pdf.name}')
            else:
                print(f'Итоговый PDF: {path.parent / pdf.name}')
            for warning in warnings:
                print(f'  ВНИМАНИЕ: {warning}')
        except Exception as exc:
            failed += 1
            print(f'Ошибка в {pdf.name}: {exc}', file=sys.stderr)
    return 1 if failed else 0


if __name__ == '__main__':
    raise SystemExit(main())
