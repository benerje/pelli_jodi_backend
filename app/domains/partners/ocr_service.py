"""Biodata import helpers.

Image-to-text OCR is intentionally not done on the backend (Cloudflare Worker runtime
cannot run native OCR libs). The frontend extracts text (lightweight browser OCR) and
sends it here; we only parse/match fields deterministically.
"""

from __future__ import annotations

import json
import re
from datetime import datetime
from typing import Any

import httpx

from app.core.config import get_settings

MAX_IMAGE_BYTES = 8 * 1024 * 1024

def _extract_json_object(text: str) -> dict[str, Any] | None:
    text = (text or '').strip()
    if not text:
        return None
    try:
        obj = json.loads(text)
        return obj if isinstance(obj, dict) else None
    except Exception:
        pass
    m = re.search(r'```(?:json)?\s*(\{.*?\})\s*```', text, flags=re.S | re.I)
    if m:
        try:
            obj = json.loads(m.group(1))
            return obj if isinstance(obj, dict) else None
        except Exception:
            pass
    m = re.search(r'(\{.*\})', text, flags=re.S)
    if m:
        try:
            obj = json.loads(m.group(1))
            return obj if isinstance(obj, dict) else None
        except Exception:
            return None
    return None


def _groq_text_from_response(data: Any) -> str:
    if isinstance(data, str):
        return data
    if not isinstance(data, dict):
        return ''
    choices = data.get('choices')
    if isinstance(choices, list) and choices:
        c0 = choices[0] if isinstance(choices[0], dict) else {}
        msg = c0.get('message') if isinstance(c0, dict) else None
        if isinstance(msg, dict) and isinstance(msg.get('content'), str):
            return msg['content'].strip()
        # streaming-style fallback
        delta = c0.get('delta') if isinstance(c0, dict) else None
        if isinstance(delta, dict) and isinstance(delta.get('content'), str):
            return delta['content'].strip()
    return ''


async def parse_biodata_with_groq(text: str) -> dict[str, Any]:
    settings = get_settings()
    if not settings.groq_api_key:
        return {}
    prompt = (
        "You extract matrimony biodata from noisy OCR text. "
        "Return ONLY a valid JSON object (no markdown, no explanation).\n"
        "Keys (include when present): "
        "full_name, gender (male|female), date_of_birth (YYYY-MM-DD), height_cm (integer cm; convert 5'9\" etc), "
        "marital_status (never_married|divorced|widowed|awaiting_divorce), religion, community, sub_community, "
        "gothram, raasi, star, manglik_status (yes|no|anshik|dont_know), mother_tongue, "
        "highest_education, occupation, employer, annual_income_min (yearly INR number), annual_income_max (yearly INR number), "
        "city, state, country, family_location, father_occupation, mother_occupation, brothers (integer), sisters (integer), "
        "contact_number, about.\n"
        "Rules: use null or omit unknown values. Do not guess gender. Normalize dates to YYYY-MM-DD. "
        "For 'Un Married'/single use never_married. Map Rashi->raasi and Nakshatra->star. "
        "If address is present, extract city/state/family_location when clear (e.g. Visakhapatnam => state Andhra Pradesh). "
        "Extract father_occupation and mother_occupation when present. "
        "Keep occupation/education concise but complete.\n\nOCR TEXT:\n" + text[:12000]
    )
    payload = {
        'model': settings.groq_model,
        'messages': [
            {'role': 'system', 'content': 'You convert noisy matrimony biodata OCR text into structured JSON. Output JSON only.'},
            {'role': 'user', 'content': prompt},
        ],
        'temperature': 0,
        'max_completion_tokens': 1200,
        'top_p': 1,
        'stream': False,
    }
    headers = {
        'Content-Type': 'application/json',
        'Authorization': f'Bearer {settings.groq_api_key}',
    }
    try:
        async with httpx.AsyncClient(timeout=45.0) as client:
            res = await client.post(settings.groq_api_url, json=payload, headers=headers)
        if res.status_code >= 400:
            return {}
        data = res.json()
    except Exception:
        return {}
    out_text = _groq_text_from_response(data)
    obj = _extract_json_object(out_text)
    return obj or {}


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
    'annual_income': ['annual package', 'annual income', 'income', 'salary', 'package', 'ctc', 'lpa'],
    'city': ['current city', 'present job / city if any', 'present job/city if any', 'presenting residing', 'present residing', 'present location', 'residing at', 'city', 'native place', 'location'],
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


def _normalize_ocr_text(value: str) -> str:
    text = value.replace('\u00a0', ' ')
    # common OCR noise/separators
    text = text.replace('©', ':').replace('¦', ':').replace('|', ':')
    text = re.sub(r'[~=_]{2,}', ' ', text)
    text = re.sub(r'[•·`]+', ' ', text)
    return text


def _clean_line(value: str) -> str:
    value = _normalize_ocr_text(value)
    value = re.sub(r'\s+', ' ', value).strip()
    value = re.sub(r'^[^A-Za-z0-9(+]+', '', value).strip()  # leading junk
    value = value.strip(' :|-+=~\\/()[]{}')
    # cut off if another label leaks in
    value = re.split(r'\s{2,}(?=[A-Z][a-z]+\s*:)|\s+(?:Father|Mother|Brother|Sister|Contact|Phone|Present Location)\s*:', value)[0].strip()
    return value.strip(' :|-+=~\\/()[]{}')


def _line_value(line: str, labels: list[str]) -> str | None:
    line = _normalize_ocr_text(line)
    stripped = re.sub(r'^[^A-Za-z0-9]+', '', line).strip()
    candidates = [line, stripped] if stripped != line else [line]
    for candidate in candidates:
        lower = candidate.lower()
        for label in sorted(labels, key=len, reverse=True):
            patterns = [
                rf'^(?:and\s+)?{re.escape(label)}\s*[:\-\+=~]\s*(.+)$',
                rf'^(?:and\s+)?{re.escape(label)}\s{{2,}}(.+)$',
                rf'\b{re.escape(label)}\s*[:\-\+=~]\s*(.+)$',
            ]
            for pattern in patterns:
                match = re.search(pattern, lower, flags=re.I)
                if match:
                    raw = candidate[match.start(1):match.end(1)].strip() if match.lastindex else candidate[match.start():].strip()
                    raw = _clean_line(raw)
                    # ignore obvious OCR-garbage values
                    if raw and not re.fullmatch(r'[E]{2,}|[A-Z]{1,3}', raw):
                        return raw
    return None


def _find_labeled(text: str, key: str) -> str | None:
    labels = FIELD_LABELS.get(key, [])
    raw_lines = text.splitlines()
    lines = [_clean_line(line) for line in raw_lines]
    lines = [l for l in lines if l]
    for index, line in enumerate(lines):
        value = _line_value(line, labels)
        if value:
            return value
        lower = line.lower()
        for label in labels:
            if lower == label or lower == f'and {label}':
                for nxt in lines[index + 1 : index + 3]:
                    nxt_lower = nxt.lower()
                    if any(nxt_lower.startswith(l.lower()) and len(nxt_lower) <= len(l.lower()) + 3 for ls in FIELD_LABELS.values() for l in ls):
                        break
                    candidate = _clean_line(nxt)
                    if candidate:
                        return candidate
    # fallback: search for "label ... separator ... value" inside noisy lines
    normalized = _normalize_ocr_text(text)
    for label in sorted(labels, key=len, reverse=True):
        m = re.search(rf'(?:^|\n)[^A-Za-z0-9]*{re.escape(label)}\s*[:\-\+=~]\s*([^\n]+)', normalized, flags=re.I)
        if m:
            candidate = _clean_line(m.group(1))
            if candidate and not re.fullmatch(r'[E]{2,}|[A-Z]{1,3}', candidate):
                return candidate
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


def _coerce_int(value: Any) -> int | None:
    if value is None or isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        return int(value)
    if isinstance(value, str):
        m = re.search(r'-?\d+', value.replace(',', ''))
        if m:
            try:
                return int(m.group())
            except Exception:
                return None
    return None


def _normalize_llm_fields(obj: dict[str, Any]) -> dict[str, Any]:
    out: dict[str, Any] = {}
    if not isinstance(obj, dict):
        return out

    def s(key: str, limit: int) -> str | None:
        v = obj.get(key)
        if not isinstance(v, str):
            return None
        v = _clean_line(v)
        if not v or len(v) < 2:
            return None
        return v[:limit]

    name = s('full_name', 120)
    if name:
        out['full_name'] = name

    gender = s('gender', 10)
    if gender:
        g = gender.lower()
        if g in ('male', 'female'):
            out['gender'] = g

    dob = s('date_of_birth', 20)
    if dob:
        m = re.match(r'^(\d{4})-(\d{2})-(\d{2})$', dob)
        if m:
            try:
                dt = datetime(int(m.group(1)), int(m.group(2)), int(m.group(3))).date()
                if 1940 <= dt.year <= datetime.now().year:
                    out['date_of_birth'] = dt.isoformat()
            except Exception:
                pass
        else:
            parsed = _parse_dob(dob)
            if parsed:
                out['date_of_birth'] = parsed

    age = _coerce_int(obj.get('age'))
    if age and 18 <= age <= 90 and 'date_of_birth' not in out:
        out['age_hint'] = age

    h = _coerce_int(obj.get('height_cm'))
    if h and 120 <= h <= 230:
        out['height_cm'] = h
    else:
        hv = obj.get('height_cm') or obj.get('height')
        if isinstance(hv, str):
            parsed_h = _parse_height_cm(hv)
            if parsed_h:
                out['height_cm'] = parsed_h

    ms = s('marital_status', 40)
    if ms:
        key = ms.lower().replace(' ', '_').replace('-', '_')
        aliases = {'unmarried': 'never_married', 'never_married': 'never_married', 'single': 'never_married', 'divorced': 'divorced', 'widowed': 'widowed', 'awaiting_divorce': 'awaiting_divorce'}
        if key in aliases:
            out['marital_status'] = aliases[key]

    for key, limit in [
        ('mother_tongue', 64), ('religion', 80), ('community', 80), ('sub_community', 80), ('gothram', 80),
        ('raasi', 64), ('star', 64), ('highest_education', 120), ('occupation', 120), ('employer', 120),
        ('city', 80), ('state', 80), ('country', 80), ('father_occupation', 120), ('mother_occupation', 120),
        ('about', 2000), ('family_location', 160),
    ]:
        v = s(key, limit)
        if v:
            out[key] = v

    manglik = s('manglik_status', 20)
    if manglik:
        m = manglik.lower().replace(' ', '_')
        if m in ('yes', 'no', 'anshik', 'dont_know', "don't_know"):
            out['manglik_status'] = 'dont_know' if m == "don't_know" else m

    for key in ('annual_income_min', 'annual_income_max'):
        v = _coerce_int(obj.get(key))
        if v and 0 < v < 10_000_000_000:
            out[key] = v
    if 'annual_income_min' in out and 'annual_income_max' not in out:
        out['annual_income_max'] = out['annual_income_min']
    if 'annual_income_max' in out and 'annual_income_min' not in out:
        out['annual_income_min'] = out['annual_income_max']

    phone = s('contact_number', 32)
    if phone:
        digits = re.sub(r'\D', '', phone)
        if len(digits) >= 10:
            out['contact_number'] = digits[-10:]

    for key in ('brothers', 'sisters'):
        v = _coerce_int(obj.get(key))
        if v is not None and 0 <= v <= 20:
            out[key] = v

    return out


def parse_biodata_text(text: str) -> dict[str, Any]:
    """Extract partner-profile fields from raw biodata text (deterministic)."""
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
        ('siblings', 'siblings', 120),
        ('city', 'city', 80),
        ('family_location', 'family_location', 160),
        ('about', 'about', 2000),
    ]:
        value = _find_labeled(raw, key)
        if value:
            fields[dest] = value[:limit]

    manglik = _parse_manglik(raw)
    if manglik:
        fields['manglik_status'] = manglik

    income = _parse_income_number(raw)
    if income is not None:
        fields['annual_income_min'] = income
        fields['annual_income_max'] = income

    phone = _parse_phone(raw)
    if phone:
        fields['contact_number'] = phone

    # Age is useful for confidence/debugging on the client; don't force DOB.
    age_match = AGE_RE.search(raw)
    if age_match and 'date_of_birth' not in fields:
        try:
            fields['age_hint'] = int(age_match.group('age'))
        except Exception:
            pass

    # Avoid returning obviously noisy single-char values.
    return {k: v for k, v in fields.items() if not (isinstance(v, str) and len(v.strip()) < 2)}


async def parse_biodata_text_async(text: str) -> dict[str, Any]:
    """LLM-first extraction for noisy OCR text, merged with deterministic parsing."""
    raw = (text or '').strip()
    if not raw:
        return {}

    deterministic = parse_biodata_text(raw)
    try:
        llm_obj = await parse_biodata_with_groq(raw)
        llm_fields = _normalize_llm_fields(llm_obj)
    except Exception:
        llm_fields = {}

    # Prefer LLM (structured directly from noisy text). Use deterministic only to fill missing fields.
    merged = dict(llm_fields) if llm_fields else dict(deterministic)
    for k, v in deterministic.items():
        if k not in merged or merged[k] in (None, '', []):
            merged[k] = v
        # avoid obviously bad deterministic occupation captured from next label
        if k == 'occupation' and isinstance(merged.get(k), str) and merged[k].strip().lower() in {"mother's name", "father's name", 'mother name', 'father name', 'sisters', 'brothers'}:
            if isinstance(v, str) and v.strip().lower() not in {"mother's name", "father's name", 'mother name', 'father name', 'sisters', 'brothers'}:
                merged[k] = v
            else:
                merged.pop(k, None)

    if 'date_of_birth' in merged and 'age_hint' in merged:
        merged.pop('age_hint', None)
    return {k: v for k, v in merged.items() if not (isinstance(v, str) and len(v.strip()) < 2)}
