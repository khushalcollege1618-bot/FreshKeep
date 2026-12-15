
import re
import calendar
from datetime import date, datetime, timedelta

import pytesseract
from PIL import Image, ImageOps, ImageEnhance, ImageFilter


# ============================================================
# TESSERACT CONFIGURATION
# ============================================================

pytesseract.pytesseract.tesseract_cmd = (
    r"C:\Program Files\Tesseract-OCR\tesseract.exe"
)


# ============================================================
# DATE UTILITIES
# ============================================================

MONTHS = {
    "jan": 1, "january": 1,
    "feb": 2, "february": 2,
    "mar": 3, "march": 3,
    "apr": 4, "april": 4,
    "may": 5,
    "jun": 6, "june": 6,
    "jul": 7, "july": 7,
    "aug": 8, "august": 8,
    "sep": 9, "sept": 9, "september": 9,
    "oct": 10, "october": 10,
    "nov": 11, "november": 11,
    "dec": 12, "december": 12
}


def normalize_date(day, month, year):
    """Convert extracted date values into YYYY-MM-DD."""

    try:
        day = int(day)
        month = int(month)
        year = int(year)

        if year < 100:
            year += 2000 if year <= 49 else 1900

        return date(year, month, day).isoformat()

    except (ValueError, TypeError):
        return None


def extract_dates(text):
    """Extract common numeric and text-based dates."""

    dates = []

    # DD/MM/YYYY, DD-MM-YYYY, DD.MM.YYYY
    numeric_pattern = (
        r"\b(\d{1,2})[./-](\d{1,2})[./-](\d{2,4})\b"
    )

    for match in re.finditer(numeric_pattern, text):
        day, month, year = match.groups()
        result = normalize_date(day, month, year)

        if result and result not in dates:
            dates.append(result)

    # DD MMM YYYY or DD-MMM-YYYY
    text_pattern = (
        r"\b(\d{1,2})[\s./-]+"
        r"([A-Za-z]{3,9})[\s,./-]+(\d{2,4})\b"
    )

    for match in re.finditer(text_pattern, text, re.IGNORECASE):
        day, month_text, year = match.groups()

        month = MONTHS.get(month_text.lower())

        if month:
            result = normalize_date(day, month, year)

            if result and result not in dates:
                dates.append(result)

    return sorted(dates)


def find_date_near_keywords(text, keywords):
    """Find a date close to a manufacturing or expiry label."""

    lines = text.splitlines()

    for index, line in enumerate(lines):
        if any(keyword in line.lower() for keyword in keywords):

            nearby_text = " ".join(
                lines[index:min(index + 3, len(lines))]
            )

            dates = extract_dates(nearby_text)

            if dates:
                return dates[0]

    return None


# ============================================================
# EXPIRY DATE CALCULATION
# ============================================================

def calculate_expiry(manufacturing_date, best_before_value,
                     best_before_unit):
    """
    Calculate expiry from manufacturing date and Best Before duration.

    Returns a Python date object or None.
    """

    if not manufacturing_date or not best_before_value:
        return None

    try:
        if isinstance(manufacturing_date, str):
            manufacturing_date = date.fromisoformat(
                manufacturing_date
            )

        duration = int(best_before_value)
        unit = str(best_before_unit).lower().strip()

        if duration <= 0:
            return None

        if unit in ("day", "days"):
            return manufacturing_date + timedelta(days=duration)

        if unit in ("week", "weeks"):
            return manufacturing_date + timedelta(
                weeks=duration
            )

        if unit in ("month", "months"):
            total_months = (
                manufacturing_date.year * 12
                + manufacturing_date.month - 1
                + duration
            )

            year = total_months // 12
            month = total_months % 12 + 1

            day = min(
                manufacturing_date.day,
                calendar.monthrange(year, month)[1]
            )

            return date(year, month, day)

        if unit in ("year", "years"):
            year = manufacturing_date.year + duration

            day = min(
                manufacturing_date.day,
                calendar.monthrange(
                    year, manufacturing_date.month
                )[1]
            )

            return date(year, manufacturing_date.month, day)

    except (ValueError, TypeError, OverflowError):
        return None

    return None


# ============================================================
# BEST BEFORE EXTRACTION
# ============================================================

def extract_best_before(text):
    """Extract Best Before duration and its unit."""

    patterns = [
        r"best\s*before\s*[:\-]?\s*(\d{1,3})\s*"
        r"(days?|weeks?|months?|years?)",

        r"consume\s*within\s*[:\-]?\s*(\d{1,3})\s*"
        r"(days?|weeks?|months?|years?)",

        r"shelf\s*life\s*[:\-]?\s*(\d{1,3})\s*"
        r"(days?|weeks?|months?|years?)",

        r"(\d{1,3})\s*"
        r"(days?|weeks?|months?|years?)\s*"
        r"(?:from|after)\s*(?:manufacturing|mfg)"
    ]

    for pattern in patterns:
        match = re.search(pattern, text, re.IGNORECASE)

        if match:
            return int(match.group(1)), match.group(2).lower()

    return None, None


# ============================================================
# MRP EXTRACTION
# ============================================================

def extract_mrp(text):
    """Extract MRP / maximum retail price."""

    patterns = [
        r"(?:MRP|M\.R\.P\.|MAXIMUM\s+RETAIL\s+PRICE)"
        r"\s*(?:RS\.?|INR|₹)?\s*[:\-]?\s*"
        r"(\d{1,7}(?:[,.]\d{1,2})?)",

        r"(?:RS\.?|INR|₹)\s*"
        r"(\d{1,7}(?:[,.]\d{1,2})?)"
    ]

    for pattern in patterns:
        match = re.search(pattern, text, re.IGNORECASE)

        if match:
            try:
                return float(
                    match.group(1).replace(",", "")
                )
            except ValueError:
                continue

    return None


# ============================================================
# IMAGE PREPROCESSING
# ============================================================

def preprocess_image(image):
    """Improve image quality before OCR."""

    image = ImageOps.exif_transpose(image)
    image = ImageOps.grayscale(image)

    image = ImageOps.autocontrast(image)

    image = ImageEnhance.Contrast(image).enhance(2.0)

    image = ImageEnhance.Sharpness(image).enhance(2.0)

    image = image.filter(ImageFilter.MedianFilter(size=3))

    # Enlarge smaller label images.
    if image.width < 1500:
        scale = 1500 / image.width

        new_size = (
            1500,
            int(image.height * scale)
        )

        image = image.resize(
            new_size,
            Image.Resampling.LANCZOS
        )

    return image


# ============================================================
# MAIN OCR FUNCTION
# ============================================================

def run_ocr(image_path):
    """
    Read text from a product label image.

    Returns extracted text as a string.
    """

    try:
        with Image.open(image_path) as original:
            image = preprocess_image(original.copy())

            # First OCR attempt.
            config = "--oem 3 --psm 6"

            text = pytesseract.image_to_string(
                image,
                lang="eng",
                config=config
            )

            # Retry using a different page segmentation mode
            # if the first attempt returns very little text.
            if len(text.strip()) < 5:
                text = pytesseract.image_to_string(
                    image,
                    lang="eng",
                    config="--oem 3 --psm 11"
                )

            return text.strip()

    except pytesseract.TesseractNotFoundError as error:
        raise RuntimeError(
            "Tesseract OCR was not found. Check its installation "
            "and executable path."
        ) from error

    except pytesseract.TesseractError as error:
        raise RuntimeError(
            f"Tesseract OCR failed: {error}"
        ) from error

    except Exception as error:
        raise RuntimeError(
            f"Unable to process image: {error}"
        ) from error


# ============================================================
# OCR TEXT ANALYSIS
# ============================================================

def suggest_fields(text):
    """
    Analyse OCR text and suggest product information.

    Returns:
        manufacturing_date
        printed_expiry_date
        best_before_value
        best_before_unit
        calculated_expiry_date
        mrp
        warnings
    """

    text = text or ""

    cleaned_text = re.sub(
        r"[ \t]+",
        " ",
        text
    )

    manufacturing_date = find_date_near_keywords(
        cleaned_text,
        [
            "mfg",
            "mfd",
            "manufacturing date",
            "date of manufacture",
            "manufactured on",
            "manufactured date"
        ]
    )

    printed_expiry_date = find_date_near_keywords(
        cleaned_text,
        [
            "exp",
            "expiry",
            "expires",
            "expiry date",
            "use by",
            "use before",
            "best before date"
        ]
    )

    best_before_value, best_before_unit = (
        extract_best_before(cleaned_text)
    )

    mrp = extract_mrp(cleaned_text)

    calculated_expiry_date = None

    if manufacturing_date and best_before_value:
        calculated = calculate_expiry(
            date.fromisoformat(manufacturing_date),
            best_before_value,
            best_before_unit
        )

        if calculated:
            calculated_expiry_date = calculated.isoformat()

    warnings = []

    if not manufacturing_date:
        warnings.append(
            "Manufacturing date could not be detected. "
            "Please enter it manually."
        )

    if not printed_expiry_date and not calculated_expiry_date:
        warnings.append(
            "Expiry date could not be detected or calculated. "
            "Please verify the package."
        )

    if not best_before_value:
        warnings.append(
            "Best Before duration was not detected."
        )

    if mrp is None:
        warnings.append(
            "MRP could not be detected. Please enter it manually."
        )

    return {
        "manufacturing_date": manufacturing_date,
        "printed_expiry_date": printed_expiry_date,
        "best_before_value": best_before_value,
        "best_before_unit": best_before_unit,
        "calculated_expiry_date": calculated_expiry_date,
        "mrp": mrp,
        "warnings": warnings
    }
