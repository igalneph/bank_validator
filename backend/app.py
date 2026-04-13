from __future__ import annotations

import re
import tempfile
from pathlib import Path

from fastapi import FastAPI, File, HTTPException, Query, UploadFile
from fastapi.middleware.cors import CORSMiddleware

from backend.ocr_extractor import (
    extract_and_validate_bank_details,
    extract_and_validate_supplier_details,
    extract_text_from_file,
)

BASE_DIR = Path(__file__).resolve().parent.parent
BANK_CSV_PATH = BASE_DIR / "info.csv"
SUPPLIERS_CSV_PATH = BASE_DIR / "suppliers.csv"

app = FastAPI(title="OCR Validation API", version="0.1.0")

app.add_middleware(
    CORSMiddleware,
    allow_origins=["http://localhost:5173", "http://127.0.0.1:5173"],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)


@app.get("/health")
def health() -> dict[str, str]:
    return {"status": "ok"}


def _normalize_lang_param(lang: str) -> str:
    # Query strings decode '+' as space unless encoded, so accept both.
    return "+".join(part for part in re.split(r"[+\s]+", lang.strip()) if part)


@app.post("/analyze")
async def analyze_file(
    file: UploadFile = File(...),
    lang: str = Query("eng+heb"),
    psm: int = Query(6),
) -> dict:
    suffix = Path(file.filename or "").suffix.lower()
    if suffix not in {".pdf", ".jpg", ".jpeg", ".png"}:
        raise HTTPException(status_code=400, detail="Supported file types: PDF/JPG/JPEG/PNG")

    try:
        with tempfile.NamedTemporaryFile(delete=False, suffix=suffix) as tmp:
            tmp_path = Path(tmp.name)
            content = await file.read()
            tmp.write(content)

        normalized_lang = _normalize_lang_param(lang)
        text = extract_text_from_file(tmp_path, lang=normalized_lang, psm=psm)
        bank_result = extract_and_validate_bank_details(text, BANK_CSV_PATH)
        supplier_result = extract_and_validate_supplier_details(text, SUPPLIERS_CSV_PATH)

        return {
            "text": text,
            "bank": {
                "found": bank_result["found"],
                "details": bank_result.get("bank_details"),
                "status": bank_result["status"],
            },
            "supplier": {
                "found": supplier_result["found"],
                "details": supplier_result.get("supplier_details"),
                "status": supplier_result["status"],
            },
        }
    except RuntimeError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except Exception as exc:  # pragma: no cover
        raise HTTPException(status_code=500, detail=f"Unexpected error: {exc}") from exc
    finally:
        if "tmp_path" in locals() and tmp_path.exists():
            tmp_path.unlink()
