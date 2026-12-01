# SuraLake — APBD Surabaya AI & Data Lakehouse

**SuraLake** adalah platform **Data Lakehouse** dan **Asisten AI** untuk mengelola, membersihkan, mengaudit, memvisualisasikan, serta menanyakan data **APBD Kota Surabaya** (Monitoring Realisasi/SP2D, eBudgeting, dokumen PDF RKA, gambar/OCR, CSV, dan hasil scraping portal resmi `surabaya.go.id`).

Seluruh siklus data mengikuti **Medallion Architecture** berbasis **Apache Iceberg**:

```
Upload / Web Scrape  ──►  1. BRONZE (Mentah)  ──►  2. SILVER (Bersih)  ──►  3. GOLD (Kurasi/Ringkasan)  ──►  4. VECTOR AI (Gold-only)
                                                                                     │                                 │
                                                                                     ▼                                 ▼
                                                                           Dashboard Visual & SQL              Hybrid Gemini Chatbot
```

---

## Fitur Utama & Halaman

| Rute | Halaman | Fungsi |
| :--- | :--- | :--- |
| **`/`** | **SuraLake AI Chatbot** | Antarmuka tanya-jawab publik berbasis **Google Gemini** yang terhubung secara *hybrid* ke **DuckDB SQL** (untuk hitungan angka eksak) dan **Vector Search lokal** (untuk pencarian semantik teks/dokumen/rincian kegiatan). |
| **`/panel`** | **Ikhtisar APBD (Visual)** | Dashboard ramah non-teknis: Donut Ring serapan kota, batang perbandingan 8 dinas anggaran terbesar, sorotan serapan terendah & tertinggi, grafik anggaran prioritas (Pendidikan, Kemiskinan, Stunting, Infrastruktur), serta switch **Kartu Visual / Tabel Detail**. |
| **`/panel/catalog`** | **Katalog Iceberg, Pipeline Visual & CRUD** | Papan alur visual interaktif 4 tahap (**Bronze → Silver → Gold → Vector AI**), *lineage highlighting*, *progress stepper*, uji *semantic search* langsung, riwayat snapshot Apache Iceberg, serta **CRUD lengkap** (tambah/edit/hapus baris & hapus tabel). |
| **`/panel/ingest`** | **Unified Ingestion & Web Scraper** | Upload berkas `.xlsx`, `.csv`, `.pdf`, dan gambar (`.png`, `.jpg`, `.webp` dengan ekstraksi teks **RapidOCR** otomatis), serta web scraper URL (mis. `surabaya.go.id`) yang masuk ke layer **Bronze**. |
| **`/panel/sql`** | **DuckDB SQL Explorer** | Eksekusi query `SELECT` / `WITH` langsung atas seluruh tabel `bronze.*`, `silver.*`, dan `gold.*`, export CSV, serta simpan hasil query sebagai tabel `gold.*` baru. |

---

## Tech Stack

- **Frontend:** Next.js 15 (App Router), React 19, TypeScript, Tailwind CSS v4, Lucide Icons, IBM Plex Sans & IBM Plex Mono.
- **Backend API:** Python, FastAPI, Uvicorn, Pydantic, HTTPX, BeautifulSoup4, OpenPyXL, PDFPlumber.
- **Data Lakehouse & Query Engine:**
  - **Apache Iceberg (`PyIceberg`)** + **PyArrow** — penyimpanan file **Parquet** terversi (*snapshots*, ACID, evolusi skema) dengan SQLite Catalog lokal (`warehouse/catalog.db`).
  - **DuckDB** — mesin analitik SQL super cepat (*in-memory*, *read-only sandboxed*) untuk transformasi Silver → Gold, SQL Explorer, dan tool-calling AI.
- **AI, Vector Search & OCR:**
  - **Google Gemini API** (`gemini-3.8-flash` dengan fallback `gemini-3.5-flash` & `gemini-3.5-flash-lite`, lewat endpoint kompatibel OpenAI) + *Tool Calling*.
  - **FastEmbed (`paraphrase-multilingual-MiniLM-L12-v2`, ONNX)** — embedding lokal gratis tanpa kuota API, disimpan di `warehouse/vectors.parquet` (khusus layer **Gold**).
  - **RapidOCR (`rapidocr-onnxruntime`)** — ekstraksi teks lokal dari berkas gambar `PNG`/`JPG`/`WEBP`.

---

## Struktur Proyek

```text
APBD Lakehouse/
├── backend/
│   ├── main.py              # FastAPI endpoints (Ingest, CRUD, Transform, SQL, Vector, Chat)
│   ├── lakehouse.py         # PyIceberg Catalog, Medallion ETL, DuckDB sandbox, SSRF guard
│   ├── vector_store.py      # FastEmbed lokal, RapidOCR, cosine similarity search (Gold-only)
│   ├── chatbot.py           # Gemini AI Agent (Hybrid DuckDB SQL + Vector Search tools)
│   ├── requirements.txt     # Dependensi Python
│   └── .env                 # API key Gemini (lokal, gitignored)
├── src/
│   ├── app/
│   │   ├── page.tsx         # Halaman utama: Chatbot APBD (/)
│   │   └── panel/
│   │       ├── layout.tsx   # Shell & Sidebar khusus /panel
│   │       ├── page.tsx     # Dashboard Visual Ikhtisar APBD (/panel)
│   │       ├── catalog/     # Visual Medallion Canvas, CRUD, & Snapshot (/panel/catalog)
│   │       ├── ingest/      # Upload Multi-Format & URL Scraper (/panel/ingest)
│   │       └── sql/         # DuckDB SQL Explorer & Simpan ke Gold (/panel/sql)
│   ├── components/
│   │   ├── AppShell.tsx
│   │   ├── LakehouseContext.tsx
│   │   └── MedallionFlowCanvas.tsx
│   └── lib/
│       └── api.ts           # Typed API client ke FastAPI
└── warehouse/               # Penyimpanan data lokal (otomatis dibuat, gitignored)
    ├── catalog.db           # SQLite Apache Iceberg Catalog
    ├── iceberg/             # File Parquet & metadata (bronze/, silver/, gold/)
    ├── raw/                 # Arsip berkas mentah hasil upload
    ├── vectors.parquet      # Vector index lokal dari layer Gold
    └── ingest_log.json      # Riwayat ingest & scraping
```

---

## Cara Menjalankan Program (Lokal)

### Prasyarat
- **Node.js** `>= 20` & **npm**
- **Python** `>= 3.11` (disarankan `3.12`)
- **Gemini API Key** (buat di [aistudio.google.com/apikey](https://aistudio.google.com/apikey); bentuknya diawali `AIza…`)

### 1. Konfigurasi Environment Backend
Buat file `backend/.env`:

```env
GEMINI_API_KEY=AIza_isi_api_key_gemini_anda
GEMINI_MODEL=gemini-3.8-flash
```

> **Belum ada login.** `/` (chatbot) dan `/panel` terbuka untuk siapa saja yang bisa membuka alamat frontend. Jalankan hanya di jaringan yang dipercaya, mis. `npm run dev -- -H 127.0.0.1` agar hanya bisa dibuka dari komputer ini.

### 2. Jalankan Backend (FastAPI — Port `8000`)
```bash
cd backend
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt

uvicorn main:app --port 8000 --reload
```

### 3. Jalankan Frontend (Next.js — Port `3000`)
Buka terminal baru di root proyek:

```bash
npm install
npm run dev
```

### 4. Akses Aplikasi
- **Chatbot AI (Publik):** [http://localhost:3000](http://localhost:3000)
- **Panel Lakehouse (Admin/Analis):** [http://localhost:3000/panel](http://localhost:3000/panel)
- **Swagger API Docs (FastAPI):** [http://localhost:8000/docs](http://localhost:8000/docs)

---

### Menjalankan Test Backend
```bash
cd backend && .venv/bin/python -m unittest -v
```

### Deploy 100% di Vercel (Next.js + FastAPI Serverless)

Proyek ini mendukung **100% deployment di Vercel** (tanpa server eksternal):
- **`api/index.py` & root `requirements.txt`:** Menjalankan FastAPI + PyIceberg + DuckDB langsung di Vercel Python Runtime.
- **Embeddings & OCR Cloud:** Saat `EMBED_BACKEND=gemini` (otomatis aktif di Vercel), embedding memakai **Gemini Embedding API (`gemini-embedding-001`, 384 dimensi)** dan OCR gambar memakai **Gemini Vision**, sehingga tidak perlu mengemas ONNX Runtime (~470 MB).
- **Pre-Seeded Data (`seed_warehouse/`):** Pada cold-start Vercel, `/tmp/suralake_warehouse` otomatis diisi seluruh tabel APBD Surabaya + Vector Index siap pakai dalam hitungan detik *(catatan: upload/edit baru di `/panel` tersimpan di `/tmp` selama instance aktif dan kembali ke dataset awal saat cold start, serta batas body Vercel Function 4,5 MB)*.
- **Environment Variables di Vercel:** `GEMINI_API_KEY`, `GEMINI_MODEL=gemini-3.5-flash-lite`, `EMBED_BACKEND=gemini` (jangan set `BACKEND_URL` agar `/api/*` ditangani langsung oleh `api/index.py` via `vercel.json`).

### Alternatif: Vercel (Frontend) + Railway (Backend Persistent Volume)

Jika butuh upload > 4,5 MB atau penyimpanan permanen lintas restart di `/panel`, pisahkan frontend (Vercel) dan backend (Railway + Volume `/data`):

1. **Backend di Railway (`backend/`):**
   - Buat project baru di Railway → **Deploy from GitHub repo** (`Sean-230/APBD-Lakehouse`).
   - Di **Settings → Source**, set **Root Directory** ke `backend` (Railway otomatis memakai `backend/Dockerfile` & `backend/railway.json`).
   - Di **Storage / Volumes**, attach Persistent Volume dengan mount path `/data`.
   - Set **Variables**:
     - `GEMINI_API_KEY`: API key Gemini Anda
     - `GEMINI_MODEL`: `gemini-3.5-flash-lite` *(atau `gemini-3.8-flash`)*
     - `WAREHOUSE_DIR`: `/data/warehouse`
     - `FASTEMBED_CACHE_PATH`: `/data/models`
     - `CORS_ORIGINS`: URL domain Vercel Anda (opsional, karena `/api/*` di-proxy oleh Next.js)
   - Generate domain publik Railway (mis. `https://suralake-backend.up.railway.app`).
2. **Frontend di Vercel (Root Repo):**
   - Set Environment Variable **`BACKEND_URL`** = URL Railway Anda (tanpa `/` di akhir).
   - **Redeploy** Vercel setelah mengubah `BACKEND_URL`, karena `next.config.ts` membaca `BACKEND_URL` di `rewrites()` saat build.

### Catatan untuk Docker / Server
- Publikasikan **hanya port frontend** bila dijalankan di host internal.
- Di container frontend, set `BACKEND_URL` **saat build**, lalu build ulang image setelah memperbarui kode.
- Belum ada login: pertimbangkan menambah autentikasi sebelum membuka `/panel` ke publik.
- Jalankan backend dengan **satu worker** uvicorn (`--workers 1`).
- Index vector untuk ±10.000 baris butuh sekitar 2 menit dan 1,5 GB RAM; sediakan minimal 2 GB RAM untuk service backend.

---

## Alur Penggunaan Data

1. Buka **`/panel/ingest`**, unggah berkas (`Monitoring Semua PD.xlsx`, `Tabel eBudgeting.xlsx`, CSV, PDF, gambar) atau masukkan URL web → data masuk ke **1. BRONZE**.
2. Buka **`/panel/catalog`**, pada papan visual klik **“Ke Silver →”** untuk membersihkan, menormalisasi kode, dan menandai anomali data → masuk ke **2. SILVER**.
3. Klik **“Ke Gold →”** pada kartu Silver untuk menyusun data mart ringkasan & detail terkurasi (eBudgeting menjumlahkan semua `tahap`, karena kolom itu menandai tahap terakhir tiap baris diubah) → masuk ke **3. GOLD**.
4. Klik **“Ke Vector →”** (atau **“Index Semua Gold ke Vector”**) agar data Gold terindeks ke **4. VECTOR AI**. Satu baris menjadi satu *chunk* (teks PDF/OCR yang panjang menjadi beberapa chunk). Setelah tabel Gold berubah, index ulang karena vector lamanya dihapus otomatis.
5. Buka **`/`** dan tanyakan apa saja soal APBD Surabaya ke **SuraLake AI**.

---

## Keamanan & Penyimpanan Lokal

- **Data & Rahasia Aman di Lokal:** Folder `warehouse/` dan berkas `backend/.env` sudah masuk `.gitignore`.
- **SQL Read-Only Sandbox:** Query di SQL Explorer & AI Tool divalidasi hanya 1 statement `SELECT`/`WITH` serta menjalankan `SET enable_external_access = false` di DuckDB, dengan batas waktu 30 detik dan maksimal 500 baris hasil.
- **Proteksi SSRF:** Web scraper otomatis memblokir `localhost`, loopback, dan alamat IP jaringan internal/privat.
- **Gold-Only Vector Governance:** Hanya tabel di layer `gold.*` yang diizinkan masuk ke Vector Store; menghapus tabel Gold otomatis membersihkan vector terkait.
