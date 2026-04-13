from __future__ import annotations

import re
import shutil
import subprocess
import csv
import json
import difflib
from pathlib import Path
from typing import Iterable

import pytesseract
from pdf2image import convert_from_path
from pdf2image.exceptions import PDFInfoNotInstalledError
from PIL import Image

SUPPORTED_EXTENSIONS = {".pdf", ".jpg", ".jpeg", ".png"}


def _normalize_text(text: str) -> str:
    """Apply basic regex cleanup to make OCR output more readable."""
    text = text.replace("\r\n", "\n").replace("\r", "\n")
    text = re.sub(r"[ \t]+", " ", text)
    text = re.sub(r"\n{3,}", "\n\n", text)
    return text.strip()


def _digits_only(value: str) -> str:
    return re.sub(r"\D+", "", value)


def _norm_code(value: str) -> str:
    digits = _digits_only(value)
    return str(int(digits)) if digits else ""


def _installed_tesseract_languages() -> set[str]:
    result = subprocess.run(
        ["tesseract", "--list-langs"],
        check=True,
        capture_output=True,
        text=True,
    )
    return {
        line.strip()
        for line in result.stdout.splitlines()
        if line.strip() and not line.lower().startswith("list of available languages")
    }


def _validate_requested_languages(lang: str) -> None:
    requested = {part.strip() for part in lang.split("+") if part.strip()}
    installed = _installed_tesseract_languages()
    missing = sorted(requested - installed)
    if missing:
        missing_str = ", ".join(missing)
        installed_str = ", ".join(sorted(installed)) or "none"
        raise RuntimeError(
            f"Missing Tesseract language model(s): {missing_str}. "
            f"Installed languages: {installed_str}. "
            "For Hebrew on macOS install language data, then retry. "
            "Example: 'brew install tesseract-lang'."
        )


def _extract_from_images(images: Iterable[Image.Image], lang: str, psm: int) -> str:
    config = f"--oem 3 --psm {psm}"
    chunks: list[str] = []

    try:
        for image in images:
            chunks.append(pytesseract.image_to_string(image, lang=lang, config=config))
    except pytesseract.TesseractNotFoundError as exc:
        raise RuntimeError(
            "Tesseract binary was not found in PATH. Install it first "
            "(macOS: 'brew install tesseract')."
        ) from exc

    return "\n".join(chunks)


def _find_first_match(text: str, patterns: list[str]) -> str | None:
    for pattern in patterns:
        match = re.search(pattern, text, flags=re.IGNORECASE)
        if match:
            return _digits_only(match.group(1))
    return None


def _find_number_tokens(text: str, min_len: int = 1, max_len: int = 12) -> list[tuple[str, int]]:
    tokens: list[tuple[str, int]] = []
    for match in re.finditer(rf"\d{{{min_len},{max_len}}}", text):
        tokens.append((_norm_code(match.group(0)), match.start()))
    return tokens


def _normalize_name(value: str) -> str:
    value = value.strip().lower()
    value = re.sub(r"[\"'׳״\.\-_,:/()]+", " ", value)
    value = re.sub(r"\s+", " ", value)
    return value.strip()


def _name_similarity(a: str, b: str) -> float:
    return difflib.SequenceMatcher(a=_normalize_name(a), b=_normalize_name(b)).ratio()


def _extract_bank_branch_account(text: str) -> tuple[str | None, str | None, str | None]:
    bank = _find_first_match(
        text,
        [
            r"(?:bank(?:\s*code)?|בנק)\s*[:\-]?\s*(\d{1,3})",
        ],
    )
    branch = _find_first_match(
        text,
        [
            r"(?:branch(?:\s*code)?|סניף)\s*[:\-]?\s*(\d{1,4})",
        ],
    )
    account = _find_first_match(
        text,
        [
            r"(?:account(?:\s*(?:number|no))?|חשבון)\s*[:\-]?\s*(\d{5,12})",
        ],
    )

    # Fallback: find nearby numeric triplet like "12 532 123456".
    if not (bank and branch and account):
        triplet = re.search(
            r"\b(\d{1,3})\D{0,12}(\d{1,4})\D{0,20}(\d{5,12})\b",
            text,
            flags=re.IGNORECASE,
        )
        if triplet:
            bank = bank or _digits_only(triplet.group(1))
            branch = branch or _digits_only(triplet.group(2))
            account = account or _digits_only(triplet.group(3))

    return bank, branch, account


def _infer_bank_branch_account_from_numbers(
    text: str, pairs: set[tuple[str, str]]
) -> tuple[str | None, str | None, str | None]:
    tokens = _find_number_tokens(text, min_len=1, max_len=12)
    if not tokens:
        return None, None, None

    positions_by_value: dict[str, list[int]] = {}
    for value, pos in tokens:
        positions_by_value.setdefault(value, []).append(pos)

    candidate_pairs: list[tuple[str, str, int]] = []
    for bank, branch in pairs:
        if bank in positions_by_value and branch in positions_by_value:
            distance = min(abs(bp - sp) for bp in positions_by_value[bank] for sp in positions_by_value[branch])
            candidate_pairs.append((bank, branch, distance))

    if not candidate_pairs:
        return None, None, None

    candidate_pairs.sort(key=lambda item: item[2])
    bank, branch, _ = candidate_pairs[0]

    pair_positions = positions_by_value[bank] + positions_by_value[branch]
    account_candidates = [
        (value, pos)
        for value, pos in tokens
        if 5 <= len(value) <= 12 and value not in {bank, branch}
    ]
    if not account_candidates:
        return bank, branch, None

    account_value, _ = min(
        account_candidates,
        key=lambda item: min(abs(item[1] - p) for p in pair_positions),
    )
    return bank, branch, account_value


def _extract_supplier_id_and_name(text: str) -> tuple[str | None, str | None]:
    supplier_id = _find_first_match(
        text,
        [
            r"(?:business\s*id|vat|tax\s*id|ח[\"']?פ|עוסק(?:\s*מורשה)?)\s*[:\-]?\s*(\d{8,10})",
        ],
    )

    name: str | None = None
    for pattern in [
        r"(?:supplier|beneficiary|שם\s*ספק|שם\s*מוטב|מוטב)\s*[:\-]?\s*([^\n]{2,80})",
        r"(?:name)\s*[:\-]?\s*([^\n]{2,80})",
    ]:
        match = re.search(pattern, text, flags=re.IGNORECASE)
        if match:
            candidate = match.group(1).strip(" -:\t")
            if len(candidate) >= 2:
                name = candidate
                break

    return supplier_id, name


def _load_bank_branch_pairs(csv_path: str | Path) -> tuple[set[tuple[str, str]], set[str]]:
    pairs: set[tuple[str, str]] = set()
    banks: set[str] = set()
    with Path(csv_path).open("r", encoding="utf-8") as f:
        reader = csv.DictReader(f)
        required = {"bank_code", "branch_code"}
        if not required.issubset(set(reader.fieldnames or [])):
            raise ValueError("CSV must include columns: bank_code, branch_code")
        for row in reader:
            bank = _norm_code(row["bank_code"])
            branch = _norm_code(row["branch_code"])
            if bank and branch:
                banks.add(bank)
                pairs.add((bank, branch))
    return pairs, banks


def _load_suppliers(csv_path: str | Path) -> dict[str, str]:
    suppliers: dict[str, str] = {}
    with Path(csv_path).open("r", encoding="utf-8") as f:
        reader = csv.DictReader(f)
        required = {"business_id", "supplier_name"}
        if not required.issubset(set(reader.fieldnames or [])):
            raise ValueError("Suppliers CSV must include: business_id, supplier_name")
        for row in reader:
            supplier_id = _digits_only(row["business_id"])
            supplier_name = (row["supplier_name"] or "").strip()
            if supplier_id and supplier_name:
                suppliers[supplier_id] = supplier_name
    return suppliers


def extract_and_validate_bank_details(text: str, csv_path: str | Path) -> dict:
    pairs, banks = _load_bank_branch_pairs(csv_path)
    candidates = [_extract_bank_branch_account(text), _infer_bank_branch_account_from_numbers(text, pairs)]

    def _evaluate(candidate: tuple[str | None, str | None, str | None]) -> tuple[int, dict]:
        bank, branch, account = candidate
        if not (bank and branch and account):
            return 0, {"found": False, "bank_details": None, "status": "Not Found"}

        bank_n = _norm_code(bank)
        branch_n = _norm_code(branch)
        account_n = _digits_only(account)
        if (bank_n, branch_n) in pairs:
            return 3, {
                "found": True,
                "bank_details": {"bank": bank_n, "branch": branch_n, "account": account_n},
                "status": "Verified",
            }
        if bank_n in banks:
            return 2, {
                "found": True,
                "bank_details": {"bank": bank_n, "branch": branch_n, "account": account_n},
                "status": "Invalid Branch",
            }
        return 1, {
            "found": True,
            "bank_details": {"bank": bank_n, "branch": branch_n, "account": account_n},
            "status": "Not Found",
        }

    best_score = -1
    best_result = {"found": False, "bank_details": None, "status": "Not Found"}
    for candidate in candidates:
        score, result = _evaluate(candidate)
        if score > best_score:
            best_score = score
            best_result = result

    return best_result


def extract_and_validate_supplier_details(
    text: str, suppliers_csv_path: str | Path, threshold: float = 0.6
) -> dict:
    supplier_id, extracted_name = _extract_supplier_id_and_name(text)
    suppliers = _load_suppliers(suppliers_csv_path)
    if not supplier_id:
        for token, _ in _find_number_tokens(text, min_len=8, max_len=10):
            if token in suppliers:
                supplier_id = token
                break
    if not supplier_id:
        return {
            "found": False,
            "supplier_details": None,
            "status": "Not Found",
        }

    official_name = suppliers.get(supplier_id)
    if not official_name:
        return {
            "found": True,
            "supplier_details": {
                "id_type": "VAT",
                "id_number": supplier_id,
                "extracted_name": extracted_name,
                "official_name": None,
                "name_match": False,
                "name_score": 0.0,
            },
            "status": "Not Found",
        }

    if not extracted_name:
        return {
            "found": True,
            "supplier_details": {
                "id_type": "VAT",
                "id_number": supplier_id,
                "extracted_name": None,
                "official_name": official_name,
                "name_match": False,
                "name_score": 0.0,
            },
            "status": "Name Mismatch",
        }

    score = _name_similarity(extracted_name, official_name)
    is_match = score >= threshold
    return {
        "found": True,
        "supplier_details": {
            "id_type": "VAT",
            "id_number": supplier_id,
            "extracted_name": extracted_name,
            "official_name": official_name,
            "name_match": is_match,
            "name_score": round(score, 3),
        },
        "status": "Verified" if is_match else "Name Mismatch",
    }


def build_validation_result(
    text: str, bank_csv_path: str | Path, suppliers_csv_path: str | Path
) -> dict:
    bank_result = extract_and_validate_bank_details(text, bank_csv_path)
    supplier_result = extract_and_validate_supplier_details(text, suppliers_csv_path)

    if not bank_result["found"]:
        return {
            "found": False,
            "bank_details": None,
            "supplier_details": supplier_result.get("supplier_details"),
            "status": "Not Found",
        }

    final_status = bank_result["status"]
    if final_status == "Verified" and supplier_result["status"] == "Name Mismatch":
        final_status = "Name Mismatch"
    elif final_status == "Verified" and supplier_result["status"] == "Not Found":
        final_status = "Supplier Not Found"

    return {
        "found": True,
        "bank_details": bank_result["bank_details"],
        "supplier_details": supplier_result.get("supplier_details"),
        "status": final_status,
    }


def extract_text_from_file(file_path: str | Path, lang: str = "eng", psm: int = 6) -> str:
    """
    Extract text from PDF/JPG/JPEG/PNG using Tesseract OCR and return one string.

    Args:
        file_path: Path to input file.
        lang: Tesseract language code (e.g. 'eng', 'heb', 'eng+heb').
        psm: Page segmentation mode for Tesseract.

    Returns:
        OCR text as a single normalized string.
    """
    path = Path(file_path)
    if not path.exists():
        raise FileNotFoundError(f"File not found: {path}")

    suffix = path.suffix.lower()
    if suffix not in SUPPORTED_EXTENSIONS:
        supported = ", ".join(sorted(SUPPORTED_EXTENSIONS))
        raise ValueError(f"Unsupported file type '{suffix}'. Supported: {supported}")

    if shutil.which("tesseract") is None:
        raise RuntimeError(
            "Tesseract binary was not found in PATH. Install it first "
            "(macOS: 'brew install tesseract')."
        )
    _validate_requested_languages(lang)

    if suffix == ".pdf":
        # Requires Poppler installed on the system for pdf2image.
        if shutil.which("pdfinfo") is None:
            raise RuntimeError(
                "Poppler is required for PDF OCR and 'pdfinfo' was not found in PATH. "
                "Install it first (macOS: 'brew install poppler')."
            )
        try:
            images = convert_from_path(str(path), dpi=300)
        except PDFInfoNotInstalledError as exc:
            raise RuntimeError(
                "Poppler is required for PDF OCR. Install it and ensure 'pdfinfo' is in PATH "
                "(macOS: 'brew install poppler')."
            ) from exc
        raw_text = _extract_from_images(images, lang=lang, psm=psm)
    else:
        with Image.open(path) as image:
            raw_text = _extract_from_images([image], lang=lang, psm=psm)

    return _normalize_text(raw_text)


if __name__ == "__main__":
    import argparse

    parser = argparse.ArgumentParser(description="OCR extract text from PDF/JPG/PNG")
    parser.add_argument("file", help="Input file path")
    parser.add_argument("--lang", default="eng", help="Tesseract language, e.g. eng or eng+heb")
    parser.add_argument("--psm", type=int, default=6, help="Tesseract page segmentation mode")
    parser.add_argument(
        "--csv",
        default="info.csv",
        help="Path to bank/branch CSV with columns: bank_code, branch_code",
    )
    parser.add_argument(
        "--suppliers-csv",
        default="suppliers.csv",
        help="Path to suppliers CSV with columns: business_id, supplier_name",
    )

    args = parser.parse_args()

    text = extract_text_from_file(args.file, lang=args.lang, psm=args.psm)
    result = build_validation_result(text, args.csv, args.suppliers_csv)
    print(json.dumps(result, ensure_ascii=False, indent=2))
