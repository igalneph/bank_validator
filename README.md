# OCR Validation MVP

## Stack
- Frontend: React (Vite)
- Backend: FastAPI
- OCR: Tesseract (`pytesseract`) + `pdf2image`
- Validation data: `info.csv` and `suppliers.csv`

## Run Backend
```bash
cd /Users/igalneph/Documents/Dev/eToro/Code
source .venv/bin/activate
pip install -r requirements.txt
uvicorn backend.app:app --reload --host 0.0.0.0 --port 8000
```

## Run Frontend
```bash
cd /Users/igalneph/Documents/Dev/eToro/Code/frontend
npm install
npm run dev
```

Open [http://localhost:5173](http://localhost:5173).

## API
`POST /analyze?lang=eng+heb&psm=6` with multipart field `file`.

Response shape:
- `bank.found`, `bank.details`, `bank.status`
- `supplier.found`, `supplier.details`, `supplier.status`
- `text` (raw OCR text)
