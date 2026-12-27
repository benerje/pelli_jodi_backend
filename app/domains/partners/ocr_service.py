"""Biodata OCR/import helpers.

Uses PaddleOCR (open source) when available to extract text from uploaded biodata
images/screenshots. The extracted text is then heuristically mapped to partner
profile form fields. The parser is intentionally deterministic and safe: it only
returns fields it can confidently recognize.
"""

from __future__ import annotations

import io
import re
from dataclasses import dataclass
from datetime import datetime
from typing import Any

from fastapi import HTTPException

MAX_IMAGE_BYTES = 8 * 1024 * 1024
ALLOWED_IMAGE_TYPES = {
    'image/jpeg': 'jpg',
    'image/jpg': 'jpg',
    'image/png': 'png',
    'image/webp': 'webp',
    'image/bmp': 'bmp',
    'image/tiff': 'tiff',
}

# ---------------------------------------------------------------------------
# OCR

_PADDLE_OCR = None


def _get_paddle_ocr():
    global _PADDLE_OCR
    if _PADDLE_OCR is not None:
        return _PADDLE_OCR
    try:
        from paddleocr import PaddleOCR  # type: ignore
    except Exception as exc:  # pragma: no cover - optional dependency
        raise HTTPException(
            status_code=503,
            detail=(
                'Photo text extraction is unavailable because PaddleOCR is not installed on the server. '
                'You can still paste the biodata text and use Extract details.'
            ),
        ) from exc
    # English covers most Indian biodata text; PaddleOCR downloads models on first use.
    _PADDLE_OCR = PaddleOCR(use_angle_cls=True, lang='en', show_log=False)
    return _PADDLE_OCR


def extract_text_from_image(content: bytes, content_type: str | None = None) -> str:
    if not content:
        raise HTTPException(status_code=400, detail='Upload a biodata image to extract text from.')
    if len(content) > MAX_IMAGE_BYTES:
        raise HTTPException(status_code=413, detail='Image is too large. Use an image up to 8 MB.')
    if content_type and content_type not in ALLOWED_IMAGE_TYPES:
        raise HTTPException(status_code=400, detail='Unsupported image type. Upload a JPG, PNG, WebP, BMP or TIFF image.')

    try:
        from PIL import Image  # type: ignore
        import numpy as np  # type: ignore
    except Exception as exc:  # pragma: no cover
        raise HTTPException(status_code=503, detail='Image processing libraries are unavailable on the server.') from exc

    try:
        image = Image.open(io.BytesIO(content)).convert('RGB')
    except Exception as exc:
        raise HTTPException(status_code=400, detail='Could not read the uploaded image.') from exc

    # Keep OCR reasonably fast for mobile screenshots / biodata photos.
    max_side = 2200
    if max(image.size) > max_side:
        scale = max_side / float(max(image.size))
        image = image.resize((max(1, int(image.size[0] * scale)), max(1, int(image.size[1] * scale))))

    ocr = _get_paddle_ocr()
    result = ocr.ocr(np.array(image), cls=True)
    lines: list[str] = []
    for page in result or []:
        for item in page or []:
            try:
                text = str(item[1][0]).strip()
                score = float(item[1][1])
            except Exception:
                continue
            if text and score >= 0.35:
                lines.append(text)
    # Preserve order but remove exact duplicates.
    seen: set[str] = set()
    ordered: list[str] = []
    for line in lines:
        key = line.lower()
        if key in seen:
            continue
        seen.add(key)
        ordered.append(line)
    return '\n'.join(ordered).strip()


# ---------------------------------------------------------------------------
# Parsing

HEIGHT_RE = re.compile(
    r"(?P<feet>[4-7])\s*(?:ft|feet|foot|'|’|\.)\s*(?P<inches>[0-9]|1[01])?(?:\s*(?P<frac>1/2|1/4|3/4))?\s*(?:in|inch|inches|\"|”)?",
    re.I,
)
HEIGHT_CM_RE = re.compile(r"(?P<cm>1[0-9]{2}|2[0-4][0-9]|250)\s*cm\b", re.I)
AGE_RE = re.compile(r"\b(?P<age>[1-9][0-9])\s*(?:years?|yrs?|y\.o\.?)\b", re.I)
DOB_RE = re.compile(
    r"\b(?P<d>[0-3]?\d)[\-/\.\s](?P<m>[01]?\d|jan|feb|mar|apr|may|jun|jul|aug|sep|sept|oct|nov|dec)[\-/\.\s](?P<y>19\d{2}|20\d{2})\b",
    re.I,
)
INCOME_RE = re.compile(r"(?:₹|rs\.?|inr)?\s*(?P<num>\d+(?:[.,]\d+)?)\s*(?P<unit>lakh|lakhs|lac|lacs|crore|crores|lpa|k)\b", re.I)

MONTHS = {
    'jan': 1, 'feb': 2, 'mar': 3, 'apr': 4, 'may': 5, 'jun': 6,
    'jul': 7, 'aug': 8, 'sep': 9, 'sept': 9, 'oct': 10, 'nov': 11, 'dec': 12,
}

MARITAL_MAP = {
    'never married': 'never_married',
    'unmarried': 'never_married',
    'single': 'never_married',
    'divorced': 'divorced',
    'widowed': 'widowed',
    'widow': 'widowed',
    'widower': 'widowed',
    'awaiting divorce': 'awaiting_divorce',
    'separated': 'awaiting_divorce',
}

GENDER_MAP = {
    'male': 'male',
    'boy': 'male',
    'groom': 'male',
    'man': 'male',
    'female': 'female',
    'girl': 'female',
    'bride': 'female',
    'woman': 'female',
}

MANGLIK_MAP = {
    'non manglik': 'no',
    'non-manglik': 'no',
    'no manglik': 'no',
    'not manglik': 'no',
    'manglik': 'yes',
    'anshik manglik': 'anshik',
    'partial manglik': 'anshik',
    "don't know": 'dont_know',
    'dont know': 'dont_know',
    'unknown': 'dont_know',
}

FIELD_LABELS = {
    'full_name': ['full name', 'name', 'candidate name', 'bride name', 'groom name', 'profile name'],
    'date_of_birth': ['dob', 'date of birth', 'birth date', 'd.o.b'],
    'age': ['age'],
    'height_cm': ['height'],
    'gender': ['gender', 'sex'],
    'marital_status': ['marriage status', 'marital status'],
    'mother_tongue': ['mother tongue', 'mother language'],
    'religion': ['religion'],
    'community': ['cast', 'caste', 'community'],
    'sub_community': ['sub caste', 'sub-caste', 'sub community', 'mother maiden'],
    'gothram': ['gothram', 'gotra', 'gothra'],
    'star': ['nakshatram', 'nakshatra', 'star'],
    'raasi': ['raasi', 'rasi', 'zodiac'],
    'manglik_status': ['manglik', 'mangalik', 'chevvai', 'dosham'],
    'highest_education': ['qualification', 'education', 'highest education', 'degree'],
    'occupation': ['occupation (business/job)', 'occupation', 'profession', 'job', 'working as', 'employed as', 'designation'],
    'employer': ['company', 'employer', 'organization', 'working at'],
    'annual_income': ['income', 'salary', 'annual income', 'package', 'ctc'],
    'city': ['present job / city if any', 'present job/city if any', 'presenting residing', 'present residing', 'residing at', 'city', 'native place', 'location'],
    'state': ['state'],
    'country': ['country'],
    'family_type': ['family type'],
    'father_name_job': ['father name & job', 'father name and job', 'father details'],
    'mother_name_job': ['mother name & if job', 'mother name and if job', 'mother name & job', 'mother details'],
    'father_occupation': ['father occupation', "father's occupation"],
    'mother_occupation': ['mother occupation', "mother's occupation"],
    'brothers_position': ['brothers position', 'brother position', 'brothers'],
    'sisters_position': ['sisters position', 'sister position', 'sisters'],
    'contact_number': ['contact phone numbers', 'contact number', 'contact no', 'phone no', 'phone', 'mobile', 'mobile no', 'contact'],
    'contact_person': ['contact person name', 'contact person'],
    'about': ['any other information', 'requirements', 'about', 'description', 'bio', 'expectations'],
}


def _clean_line(value: str) -> str:
    return re.sub(r'\s+', ' ', value.replace('\u00a0', ' ')).strip(' :|-')


def _line_value(line: str, labels: list[str]) -> str | None:
    lower = line.lower()
    for label in sorted(labels, key=len, reverse=True):
        patterns = [
            rf'^(?:and\s+)?(?:{re.escape(label)})\s*[:\-]\s*(.+)$',
            rf'^(?:and\s+)?(?:{re.escape(label)})\s+(.+)$',
        ]
        for pattern in patterns:
            match = re.match(pattern, lower, flags=re.I)
            if match:
                raw = line[match.start(1):].strip(' :|-')
                return _clean_line(raw)
    for label in sorted(labels, key=len, reverse=True):
        idx = lower.find(label.lower() + ':')
        if idx != -1 and idx <= 20:
            raw = line[idx + len(label) + 1 :].strip(' :|-')
            if raw:
                return _clean_line(raw)
    return None


def _find_labeled(text: str, key: str) -> str | None:
    labels = FIELD_LABELS.get(key, [])
    lines = text.splitlines()
    for i, raw_line in enumerate(lines):
        line = _clean_line(raw_line)
        if not line:
            continue
        value = _line_value(line, labels)
        if value:
            return value
        # Label present but value is on next line (e.g. "Contact phone numbers :" then next line)
        lower = line.lower().rstrip(':').strip()
        for label in labels:
            ll = label.lower()
            if lower == ll or lower == f'and {ll}':
                # look ahead for next non-empty line that is not another label
                for j in range(i + 1, min(i + 3, len(lines))):
                    nxt = _clean_line(lines[j])
                    if not nxt:
                        continue
                    nxt_lower = nxt.lower()
                    if any(nxt_lower.startswith(l.lower() + ' :') or nxt_lower.startswith(l.lower() + ':') or nxt_lower == l.lower() or nxt_lower == f'and {l.lower()}' for ls in FIELD_LABELS.values() for l in ls):
                        break
                    return nxt
    return None


def _parse_dob(text: str) -> str | None:
    labeled = _find_labeled(text, 'date_of_birth')
    source = labeled or text
    match = DOB_RE.search(source)
    if not match:
        # try yyyy-mm-dd
        iso = re.search(r'\b(19\d{2}|20\d{2})[\-/](0?[1-9]|1[0-2])[\-/](0?[1-9]|[12]\d|3[01])\b', source)
        if iso:
            y, m, d = int(iso.group(1)), int(iso.group(2)), int(iso.group(3))
            try:
                return datetime(y, m, d).date().isoformat()
            except ValueError:
                return None
        return None
    day = int(match.group('d'))
    month_raw = match.group('m').lower()
    month = MONTHS.get(month_raw[:4]) or MONTHS.get(month_raw[:3])
    if month is None:
        try:
            month = int(month_raw)
        except ValueError:
            return None
    year = int(match.group('y'))
    try:
        dob = datetime(year, month, day).date()
    except ValueError:
        return None
    if dob.year < 1940 or dob > datetime.now().date():
        return None
    return dob.isoformat()


def _parse_height_cm(text: str) -> int | None:
    labeled = _find_labeled(text, 'height_cm')
    source = labeled or text
    feet_match = HEIGHT_RE.search(source)
    if feet_match:
        feet = int(feet_match.group('feet'))
        inches = int(feet_match.group('inches') or 0)
        frac = {'1/2': 0.5, '1/4': 0.25, '3/4': 0.75}.get((feet_match.group('frac') or '').strip(), 0.0)
        cm = round((feet * 12 + inches + frac) * 2.54)
        if 120 <= cm <= 220:
            return cm
    cm_match = HEIGHT_CM_RE.search(source)
    if cm_match:
        cm = int(cm_match.group('cm'))
        if 120 <= cm <= 220:
            return cm
    # Handle formats like 5.2 1/2" or 5.2"
    dot = re.search(r"\b([4-7])\.(?:\s*)([0-9]|1[01])(?:\s*(1/2|1/4|3/4))?\s*\"?", source)
    if dot:
        feet = int(dot.group(1))
        inches = int(dot.group(2))
        frac = {'1/2': 0.5, '1/4': 0.25, '3/4': 0.75}.get((dot.group(3) or '').strip(), 0.0)
        cm = round((feet * 12 + inches + frac) * 2.54)
        if 120 <= cm <= 220:
            return cm
    return None


def _parse_gender(text: str) -> str | None:
    labeled = _find_labeled(text, 'gender')
    source = (labeled or text).lower()
    # explicit labeled value first
    if labeled:
        for key, value in GENDER_MAP.items():
            if re.search(rf'\b{re.escape(key)}\b', labeled.lower()):
                return value
    for key, value in GENDER_MAP.items():
        if re.search(rf'\b{re.escape(key)}\b', source):
            return value
    return None


def _parse_marital_status(text: str) -> str | None:
    labeled = _find_labeled(text, 'marital_status')
    source = (labeled or text).lower()
    for key, value in MARITAL_MAP.items():
        if key in source:
            return value
    return None


def _parse_manglik(text: str) -> str | None:
    labeled = _find_labeled(text, 'manglik_status')
    source = (labeled or '').lower()
    for key, value in MANGLIK_MAP.items():
        if key in source:
            return value
    # Avoid false-positive from "manglik" appearing in labels.
    return None


def _parse_income_number(text: str) -> int | None:
    labeled = _find_labeled(text, 'annual_income')
    source = labeled or text
    match = INCOME_RE.search(source)
    if not match:
        # plain number like 1200000
        plain = re.search(r'(?:income|salary|package|ctc)[^\d]{0,20}(\d{5,8})', source, re.I)
        if plain:
            return int(plain.group(1))
        return None
    num = float(match.group('num').replace(',', ''))
    unit = match.group('unit').lower()
    if unit in ('lakh', 'lakhs', 'lac', 'lacs', 'lpa'):
        return int(num * 100000)
    if unit in ('crore', 'crores'):
        return int(num * 10000000)
    if unit == 'k':
        return int(num * 1000)
    return None


def _parse_phone(text: str) -> str | None:
    labeled = _find_labeled(text, 'contact_number')
    source = labeled or text
    match = re.search(r'(?<!\d)(?:\+91[\-\s]?)?[6-9]\d{9}(?!\d)', source)
    if match:
        digits = re.sub(r'\D', '', match.group(0))
        if len(digits) == 12 and digits.startswith('91'):
            digits = digits[2:]
        return digits
    return None


def _parse_name(text: str) -> str | None:
    labeled = _find_labeled(text, 'full_name')
    if labeled:
        value = re.sub(r'^(mr|ms|mrs|shri|smt|kumari)\.?\s+', '', labeled, flags=re.I).strip()
        if 2 <= len(value) <= 80:
            return value
    # Fallback: first non-empty line that looks like a name (no digits, not a known label).
    for raw in text.splitlines()[:8]:
        line = _clean_line(raw)
        if not line or len(line) < 3 or len(line) > 60:
            continue
        if any(ch.isdigit() for ch in line):
            continue
        lower = line.lower()
        if any(lower.startswith(label) for labels in FIELD_LABELS.values() for label in labels):
            continue
        if lower in {'biodata', 'bio data', 'marriage biodata', 'matrimonial profile', 'profile'}:
            continue
        words = line.split()
        if 1 <= len(words) <= 5 and all(re.match(r"^[A-Za-z.'-]+$", w) for w in words):
            return line
    return None


def _pick_location_parts(text: str) -> dict[str, str]:
    out: dict[str, str] = {}
    city = _find_labeled(text, 'city')
    state = _find_labeled(text, 'state')
    country = _find_labeled(text, 'country')
    if city:
        # "Hyderabad, Telangana" style
        parts = [p.strip() for p in re.split(r'[,/|]', city) if p.strip()]
        if parts:
            out['city'] = parts[0][:80]
        if len(parts) > 1 and not state:
            out['state'] = parts[1][:80]
    if state:
        out['state'] = state[:80]
    if country:
        out['country'] = country[:64]
    return out


def _count_people(value: str | None) -> int | None:
    if not value:
        return None
    lower = value.lower().strip()
    if not lower or lower in {'none', 'no', 'nil', 'na', 'n/a', '-'}:
        return 0
    m = re.search(r'\b(\d+)\b', lower)
    if m:
        return max(0, min(10, int(m.group(1))))
    # "younger sister, ..." / "elder brother, ..." implies at least 1
    if any(word in lower for word in ['brother', 'sister', 'younger', 'elder']):
        # count comma-separated segments that look like people
        parts = [p.strip() for p in re.split(r'[;,\n]+', value) if p.strip()]
        return max(1, min(10, len(parts)))
    return None


def _split_name_job(value: str | None) -> tuple[str | None, str | None]:
    if not value:
        return None, None
    parts = [p.strip() for p in re.split(r'\s*[,\-–]\s*|\s{2,}', value, maxsplit=1) if p.strip()]
    if not parts:
        return None, None
    if len(parts) == 1:
        return parts[0], parts[0]
    return parts[0], parts[1]


def _extract_horoscope_notes(text: str) -> str | None:
    notes = []
    for label, key in [('POB', r'pob|place of birth|birth place'), ('TOB', r'tob|time of birth|birth time'), ('Padam', r'padam|pada'), ('Blood group', r'blood group')]:
        m = re.search(rf'(?:{key})\s*[:\-]\s*([^\n]+)', text, re.I)
        if m:
            val = _clean_line(m.group(1))
            if val:
                notes.append(f'{label}: {val}')
    return '; '.join(notes)[:1000] if notes else None


def parse_biodata_text(text: str) -> dict[str, Any]:
    """Extract partner-profile fields from raw biodata text."""
    raw = (text or '').strip()
    if not raw:
        return {}

    fields: dict[str, Any] = {}

    name = _parse_name(raw)
    if name:
        fields['full_name'] = name

    dob = _parse_dob(raw)
    if dob:
        fields['date_of_birth'] = dob

    height_cm = _parse_height_cm(raw)
    if height_cm:
        fields['height_cm'] = height_cm

    gender = _parse_gender(raw)
    if gender:
        fields['gender'] = gender

    marital = _parse_marital_status(raw)
    if marital:
        fields['marital_status'] = marital

    for key, dest, limit in [
        ('mother_tongue', 'mother_tongue', 64),
        ('religion', 'religion', 80),
        ('community', 'community', 80),
        ('sub_community', 'sub_community', 80),
        ('gothram', 'gothram', 80),
        ('star', 'star', 64),
        ('raasi', 'raasi', 64),
        ('highest_education', 'highest_education', 120),
        ('occupation', 'occupation', 120),
        ('employer', 'employer', 120),
        ('family_type', 'family_type', 64),
        ('father_occupation', 'father_occupation', 120),
        ('mother_occupation', 'mother_occupation', 120),
        ('about', 'about', 2000),
        ('contact_person', 'contact_person_name', 120),
    ]:
        value = _find_labeled(raw, key)
        if value:
            fields[dest] = value[:limit]

    # Father/mother combined lines like "Name, occupation"
    father_name_job = _find_labeled(raw, 'father_name_job')
    if father_name_job:
        _, father_job = _split_name_job(father_name_job)
        if father_job and 'father_occupation' not in fields:
            fields['father_occupation'] = father_job[:120]
        if 'family_details_notes' not in fields:
            fields['family_details_notes'] = f"Father: {father_name_job}"[:300]
    mother_name_job = _find_labeled(raw, 'mother_name_job')
    if mother_name_job:
        _, mother_job = _split_name_job(mother_name_job)
        if mother_job and 'mother_occupation' not in fields:
            fields['mother_occupation'] = mother_job[:120]

    brothers = _count_people(_find_labeled(raw, 'brothers_position'))
    sisters = _count_people(_find_labeled(raw, 'sisters_position'))
    if brothers is not None:
        fields['brothers'] = brothers
    if sisters is not None:
        fields['sisters'] = sisters

    horoscope_notes = _extract_horoscope_notes(raw)
    if horoscope_notes:
        fields['horoscope_notes'] = horoscope_notes

    manglik = _parse_manglik(raw)
    if manglik:
        fields['manglik_status'] = manglik

    income = _parse_income_number(raw)
    if income:
        fields['annual_income_min'] = income
        fields['annual_income_max'] = income

    phone = _parse_phone(raw)
    if phone:
        fields['contact_number'] = phone

    location = _pick_location_parts(raw)
    fields.update(location)
    if location.get('city'):
        fields.setdefault('family_location', location['city'])

    # If DOB missing but age present, don't guess DOB; age is still useful as hint.
    age_value = _find_labeled(raw, 'age')
    if age_value:
        age_match = re.search(r'\b([1-9][0-9])\b', age_value)
        if age_match:
            age = int(age_match.group(1))
            if 18 <= age <= 80:
                fields['age_hint'] = age

    # Remove empty strings
    return {k: v for k, v in fields.items() if v not in (None, '', [])}
