import { useState } from "react";

const API_BASE = "http://localhost:8000";

function ResultCard({ title, data }) {
  const statusClass = (data?.status || "").toLowerCase().replace(/\s+/g, "-");

  return (
    <section className="card">
      <div className="card-head">
        <h2>{title}</h2>
        <span className={`status-chip ${statusClass}`}>{data?.status ?? "N/A"}</span>
      </div>
      <p className="meta-row">
        <span>Found</span>
        <strong>{String(data?.found ?? false)}</strong>
      </p>
      {data?.details && (
        <pre>{JSON.stringify(data.details, null, 2)}</pre>
      )}
    </section>
  );
}

export default function App() {
  const [file, setFile] = useState(null);
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState("");
  const [result, setResult] = useState(null);

  const onSubmit = async (event) => {
    event.preventDefault();
    if (!file) {
      setError("Please choose a PDF/JPG/PNG file.");
      return;
    }

    setLoading(true);
    setError("");
    setResult(null);

    try {
      const formData = new FormData();
      formData.append("file", file);

      const params = new URLSearchParams({ lang: "eng+heb", psm: "6" });
      const response = await fetch(`${API_BASE}/analyze?${params.toString()}`, {
        method: "POST",
        body: formData
      });

      const payload = await response.json();
      if (!response.ok) {
        throw new Error(payload.detail || "Request failed");
      }

      setResult(payload);
    } catch (err) {
      setError(err.message || "Unexpected error");
    } finally {
      setLoading(false);
    }
  };

  return (
    <main className="container">
      <header className="hero">
        <h1>OCR Bank/Supplier Validator</h1>
        <p>Upload an invoice or payment document and validate bank + supplier details.</p>
      </header>

      <form onSubmit={onSubmit} className="card form-card">
        <label htmlFor="file-input">Upload file</label>
        <input
          id="file-input"
          type="file"
          accept=".pdf,.png,.jpg,.jpeg"
          onChange={(event) => setFile(event.target.files?.[0] ?? null)}
        />
        <button type="submit" disabled={loading}>
          {loading ? "Analyzing..." : "Analyze"}
        </button>
      </form>

      {error && <p className="error">{error}</p>}

      {result && (
        <>
          <div className="grid">
            <ResultCard title="Bank Validation" data={result.bank} />
            <ResultCard title="Supplier Validation" data={result.supplier} />
          </div>
          <section className="card">
            <h2>Raw OCR Text</h2>
            <pre className="ocr-text">{result.text}</pre>
          </section>
        </>
      )}
    </main>
  );
}
