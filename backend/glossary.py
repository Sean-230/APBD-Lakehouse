from __future__ import annotations

import copy
import itertools
import json
import os
import re
import uuid
from pathlib import Path
from typing import Any

VALID_RELATION_TYPES = ("compare_only", "allow_join", "forbid_join")

DEFAULT_GLOSSARY: dict[str, Any] = {
    "version": 1,
    "strictJoinGuard": True,
    "relations": [
        {
            "id": "rel-mon-eb-subkeg",
            "leftTable": "silver.monitoring_pekerjaan",
            "leftColumn": "kode_sub_kegiatan",
            "rightTable": "silver.ebudgeting_rincian",
            "rightColumn": "kode_sub_kegiatan",
            "relationType": "compare_only",
            "note": (
                "Hanya untuk perbandingan per kode_sub_kegiatan dan OPD. "
                "DILARANG menjumlahkan nominal anggaran kedua sumber karena Monitoring adalah pagu/realisasi paket "
                "sedangkan eBudgeting adalah rincian komponen (bisa termasuk gaji/tunjangan)."
            ),
        },
        {
            "id": "rel-gold-opd-eb",
            "leftTable": "gold.apbd_opd_summary",
            "leftColumn": "nama_opd",
            "rightTable": "gold.ebudgeting_curated",
            "rightColumn": "nama_opd",
            "relationType": "compare_only",
            "note": (
                "Boleh dibandingkan per nama_opd, jangan menjumlahkan alokasi_rp dengan hasil_rp. "
                "Perhatikan bahwa eBudgeting mungkin hanya mencakup sebagian OPD."
            ),
        },
        {
            "id": "rel-gold-opd-audit",
            "leftTable": "gold.apbd_opd_summary",
            "leftColumn": "nama_opd",
            "rightTable": "gold.dq_anomaly_audit",
            "rightColumn": "nama_opd",
            "relationType": "compare_only",
            "note": (
                "gold.dq_anomaly_audit hanya berisi baris paket bermasalah (subset dari Monitoring), "
                "bukan total anggaran baru untuk ditambahkan ke ringkasan OPD."
            ),
        },
    ],
    "terms": [
        {
            "id": "term-realisasi",
            "term": "Realisasi / Serapan",
            "table": "gold.apbd_opd_summary",
            "column": "progress_realisasi_rp",
            "definition": (
                "Istilah 'Realisasi' tanpa keterangan berarti Progress Realisasi (Rp) dan persentase serapannya. "
                "Realisasi SP2D hanya dipakai bila diminta atau sebagai pembanding berlabel jelas."
            ),
            "doNotConfuseWith": "realisasi_fisik_pct (persentase progres fisik lapangan, bukan nilai Rupiah penyerapan)",
        },
        {
            "id": "term-pendapatan",
            "term": "Pendapatan Daerah",
            "table": "",
            "column": "",
            "definition": (
                "Data Monitoring PD, eBudgeting, dan RKA yang saat ini tersedia hanya memuat anggaran belanja, "
                "belum memuat data pendapatan daerah."
            ),
            "doNotConfuseWith": "Anggaran belanja Badan Pendapatan Daerah (Bapenda) — itu pos pengeluaran OPD, bukan pendapatan kota",
        },
        {
            "id": "term-alokasi-vs-eb",
            "term": "Alokasi Monitoring vs eBudgeting",
            "table": "gold.apbd_subkegiatan_summary",
            "column": "total_ebudgeting_rp",
            "definition": (
                "total_anggaran_rp berasal dari Monitoring PD, sedangkan total_ebudgeting_rp berasal dari eBudgeting. "
                "Kolom tahap (murni, revisi, pak) menandai tahap terakhir tiap baris diubah sehingga total eBudgeting = jumlah semua tahap."
            ),
            "doNotConfuseWith": "Menjumlahkan total_anggaran_rp + total_ebudgeting_rp sebagai satu anggaran gabungan",
        },
        {
            "id": "term-rsud-blud",
            "term": "RSUD / BLUD",
            "table": "silver.monitoring_pekerjaan",
            "column": "penggunaan_dana_rp",
            "definition": (
                "RSUD berstatus BLUD sehingga sebagian pencairan tidak melewati SP2D reguler dan alokasi_rp "
                "paket multi-item (mis. obat/farmasi) sering memakai rencana operasional di penggunaan_dana_rp."
            ),
            "doNotConfuseWith": "Menganggap SP2D > alokasi_rp sebagai overbudget jika masih <= penggunaan_dana_rp",
        },
    ],
}

_SQL_COMMENTS_AND_STRINGS_RE = re.compile(
    r"--[^\n]*|/\*[\s\S]*?\*/|'(?:''|[^'])*'",
    re.MULTILINE,
)
_QUALIFIED_TABLE_RE = re.compile(
    r"\b(bronze|silver|gold)\.(?:\"([^\"]+)\"|([a-zA-Z0-9_]+))",
    re.IGNORECASE,
)


def glossary_path() -> Path:
    import lakehouse as L

    return L.WAREHOUSE_DIR / "glossary.json"


def _normalize_glossary(raw: Any) -> dict[str, Any]:
    if not isinstance(raw, dict):
        return copy.deepcopy(DEFAULT_GLOSSARY)
    relations: list[dict[str, Any]] = []
    for r in raw.get("relations") or []:
        if not isinstance(r, dict):
            continue
        rel_type = str(r.get("relationType") or "compare_only")
        if rel_type not in VALID_RELATION_TYPES:
            rel_type = "compare_only"
        left_t = str(r.get("leftTable") or "").strip()
        right_t = str(r.get("rightTable") or "").strip()
        if not left_t or not right_t:
            continue
        relations.append(
            {
                "id": str(r.get("id") or f"rel-{uuid.uuid4().hex[:8]}"),
                "leftTable": left_t,
                "leftColumn": str(r.get("leftColumn") or "").strip(),
                "rightTable": right_t,
                "rightColumn": str(r.get("rightColumn") or "").strip(),
                "relationType": rel_type,
                "note": str(r.get("note") or "").strip(),
            }
        )

    terms: list[dict[str, Any]] = []
    for t in raw.get("terms") or []:
        if not isinstance(t, dict):
            continue
        term_name = str(t.get("term") or "").strip()
        definition = str(t.get("definition") or "").strip()
        if not term_name or not definition:
            continue
        terms.append(
            {
                "id": str(t.get("id") or f"term-{uuid.uuid4().hex[:8]}"),
                "term": term_name,
                "table": str(t.get("table") or "").strip(),
                "column": str(t.get("column") or "").strip(),
                "definition": definition,
                "doNotConfuseWith": str(t.get("doNotConfuseWith") or "").strip(),
            }
        )

    return {
        "version": int(raw.get("version") or 1),
        "strictJoinGuard": bool(raw.get("strictJoinGuard", True)),
        "relations": relations,
        "terms": terms,
    }


def load_glossary() -> dict[str, Any]:
    path = glossary_path()
    if not path.exists():
        return copy.deepcopy(DEFAULT_GLOSSARY)
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        return _normalize_glossary(data)
    except Exception:
        return copy.deepcopy(DEFAULT_GLOSSARY)


def save_glossary(data: dict[str, Any]) -> dict[str, Any]:
    import blob_sync
    import lakehouse as L

    normalized = _normalize_glossary(data)
    with blob_sync.synced_mutation():
        L.ensure_warehouse()
        path = glossary_path()
        tmp = path.with_suffix(".tmp")
        tmp.write_text(json.dumps(normalized, indent=2, ensure_ascii=False), encoding="utf-8")
        os.replace(tmp, path)
    return normalized


def upsert_relation(payload: dict[str, Any]) -> dict[str, Any]:
    left_table = str(payload.get("leftTable") or "").strip()
    right_table = str(payload.get("rightTable") or "").strip()
    left_col = str(payload.get("leftColumn") or "").strip()
    right_col = str(payload.get("rightColumn") or "").strip()
    rel_type = str(payload.get("relationType") or "compare_only").strip()
    note = str(payload.get("note") or "").strip()
    rel_id = str(payload.get("id") or "").strip() or f"rel-{uuid.uuid4().hex[:8]}"

    if not left_table or not right_table:
        raise ValueError("Tabel A dan Tabel B wajib dipilih.")
    if left_table.lower() == right_table.lower():
        raise ValueError("Tabel A dan Tabel B harus berbeda.")
    if rel_type not in VALID_RELATION_TYPES:
        raise ValueError(f"Jenis relasi tidak valid: {rel_type}")
    if rel_type != "forbid_join" and (not left_col or not right_col):
        raise ValueError("Kolom A dan Kolom B wajib diisi untuk relasi JOIN.")

    item = {
        "id": rel_id,
        "leftTable": left_table,
        "leftColumn": left_col,
        "rightTable": right_table,
        "rightColumn": right_col,
        "relationType": rel_type,
        "note": note,
    }

    current = load_glossary()
    relations = current["relations"]
    replaced = False
    for i, existing in enumerate(relations):
        if existing["id"] == rel_id:
            relations[i] = item
            replaced = True
            break
    if not replaced:
        relations.insert(0, item)

    saved = save_glossary(current)
    return {"relation": item, "glossary": saved}


def delete_relation(rel_id: str) -> dict[str, Any]:
    clean_id = rel_id.strip()
    if not clean_id:
        raise ValueError("ID relasi tidak boleh kosong.")
    current = load_glossary()
    before = len(current["relations"])
    current["relations"] = [r for r in current["relations"] if r["id"] != clean_id]
    if len(current["relations"]) == before:
        raise ValueError(f"Relasi '{clean_id}' tidak ditemukan.")
    saved = save_glossary(current)
    return {"deletedId": clean_id, "glossary": saved}


def upsert_term(payload: dict[str, Any]) -> dict[str, Any]:
    term_name = str(payload.get("term") or "").strip()
    definition = str(payload.get("definition") or "").strip()
    table = str(payload.get("table") or "").strip()
    column = str(payload.get("column") or "").strip()
    do_not_confuse = str(payload.get("doNotConfuseWith") or "").strip()
    term_id = str(payload.get("id") or "").strip() or f"term-{uuid.uuid4().hex[:8]}"

    if not term_name:
        raise ValueError("Nama istilah atau parameter wajib diisi.")
    if not definition:
        raise ValueError("Definisi / penjelasan konteks wajib diisi.")

    item = {
        "id": term_id,
        "term": term_name,
        "table": table,
        "column": column,
        "definition": definition,
        "doNotConfuseWith": do_not_confuse,
    }

    current = load_glossary()
    terms = current["terms"]
    replaced = False
    for i, existing in enumerate(terms):
        if existing["id"] == term_id:
            terms[i] = item
            replaced = True
            break
    if not replaced:
        terms.insert(0, item)

    saved = save_glossary(current)
    return {"term": item, "glossary": saved}


def delete_term(term_id: str) -> dict[str, Any]:
    clean_id = term_id.strip()
    if not clean_id:
        raise ValueError("ID istilah tidak boleh kosong.")
    current = load_glossary()
    before = len(current["terms"])
    current["terms"] = [t for t in current["terms"] if t["id"] != clean_id]
    if len(current["terms"]) == before:
        raise ValueError(f"Istilah '{clean_id}' tidak ditemukan.")
    saved = save_glossary(current)
    return {"deletedId": clean_id, "glossary": saved}


def update_glossary_settings(strict_join_guard: bool) -> dict[str, Any]:
    current = load_glossary()
    current["strictJoinGuard"] = bool(strict_join_guard)
    saved = save_glossary(current)
    return {"glossary": saved}


def reset_glossary() -> dict[str, Any]:
    saved = save_glossary(copy.deepcopy(DEFAULT_GLOSSARY))
    return {"glossary": saved}


def extract_qualified_tables(query: str) -> list[str]:
    """Extract distinct bronze/silver/gold table identifiers outside SQL comments & strings."""
    stripped = _SQL_COMMENTS_AND_STRINGS_RE.sub(" ", query)
    found: set[str] = set()
    for ns, quoted, bare in _QUALIFIED_TABLE_RE.findall(stripped):
        tbl = quoted or bare
        found.add(f"{ns.lower()}.{tbl.lower()}")
    return sorted(found)


def validate_chat_sql_relations(query: str, glossary: dict[str, Any] | None = None) -> None:
    """Block AI SQL queries that join forbidden or unregistered table pairs."""
    g = glossary if glossary is not None else load_glossary()
    tables = extract_qualified_tables(query)
    if len(tables) <= 1:
        return

    strict = bool(g.get("strictJoinGuard", True))
    relations = g.get("relations") or []

    for a, b in itertools.combinations(tables, 2):
        pair = {a.lower(), b.lower()}
        matches = [
            r
            for r in relations
            if {str(r.get("leftTable", "")).lower(), str(r.get("rightTable", "")).lower()} == pair
        ]
        forbidden = [r for r in matches if r.get("relationType") == "forbid_join"]
        if forbidden:
            note = forbidden[0].get("note") or "Kedua tabel berasal dari sumber atau tingkat agregasi berbeda."
            raise ValueError(
                f"Dilarang oleh Glossary: tabel {a} dan {b} tidak boleh di-JOIN ({note}). "
                "Jalankan query terpisah untuk masing-masing tabel dan jelaskan perbedaannya."
            )
        allowed = [
            r for r in matches if r.get("relationType") in ("allow_join", "compare_only")
        ]
        if strict and not allowed:
            raise ValueError(
                f"Ditolak oleh Glossary: tabel {a} dan {b} belum memiliki relasi resmi. "
                "Jangan mengasumsikan keduanya terhubung atau melakukan JOIN — "
                "jalankan query terpisah untuk masing-masing tabel dan jelaskan secara terpisah bahwa kedua sumber tidak terhubung langsung."
            )


def format_glossary_for_prompt(glossary: dict[str, Any] | None = None) -> str:
    g = glossary if glossary is not None else load_glossary()
    lines: list[str] = ["GLOSSARY & ATURAN RELASI DATA (WAJIB DIPATUHI):"]

    terms = g.get("terms") or []
    if terms:
        lines.append("1. Kamus Istilah & Konteks Bisnis:")
        for t in terms:
            scope = ""
            if t.get("table"):
                scope = f" [rujukan: {t['table']}" + (f".{t['column']}" if t.get("column") else "") + "]"
            avoid = f" | JANGAN disamakan dengan: {t['doNotConfuseWith']}" if t.get("doNotConfuseWith") else ""
            lines.append(f"   - {t['term']}{scope}: {t['definition']}{avoid}")

    relations = g.get("relations") or []
    allowed = [r for r in relations if r.get("relationType") in ("allow_join", "compare_only")]
    forbidden = [r for r in relations if r.get("relationType") == "forbid_join"]

    if allowed:
        lines.append("2. Relasi Tabel yang Diizinkan (whitelist):")
        for r in allowed:
            kind = "BOLEH JOIN (Hanya Perbandingan)" if r["relationType"] == "compare_only" else "BOLEH JOIN"
            note = f" — {r['note']}" if r.get("note") else ""
            lines.append(
                f"   - [{kind}] {r['leftTable']}.{r['leftColumn']} <-> {r['rightTable']}.{r['rightColumn']}{note}"
            )
    else:
        lines.append("2. Relasi Tabel yang Diizinkan: (belum ada — semua tabel dianggap berdiri sendiri).")

    if forbidden:
        lines.append("3. Relasi yang Dilarang Keras:")
        for r in forbidden:
            cols = (
                f" ({r['leftColumn']} vs {r['rightColumn']})"
                if r.get("leftColumn") or r.get("rightColumn")
                else ""
            )
            note = f" — {r['note']}" if r.get("note") else ""
            lines.append(f"   - [DILARANG JOIN] {r['leftTable']} vs {r['rightTable']}{cols}{note}")

    if g.get("strictJoinGuard", True):
        lines.append(
            "4. ATURAN ZERO-ASSUMPTION (WAJIB): Jangan pernah mengasumsikan dua tabel/dataset terhubung "
            "atau melakukan JOIN untuk pasangan tabel di luar daftar whitelist di atas. "
            "Jika pengguna menanyakan keduanya sekaligus, jalankan query terpisah dan jelaskan terus terang bahwa kedua sumber tidak terhubung langsung."
        )

    return "\n".join(lines)


def _extract_json_object(raw_text: str) -> dict[str, Any]:
    text = raw_text.strip()
    fenced = re.search(r"```(?:json)?\s*([\s\S]*?)\s*```", text, flags=re.IGNORECASE)
    if fenced:
        text = fenced.group(1).strip()
    start = text.find("{")
    end = text.rfind("}")
    if start == -1 or end <= start:
        raise ValueError("AI tidak mengembalikan format JSON yang valid.")
    parsed = json.loads(text[start : end + 1])
    if not isinstance(parsed, dict):
        raise ValueError("Format draft glossary tidak valid.")
    return parsed


def draft_glossary_from_text(instruction: str) -> dict[str, Any]:
    """Use Gemini to convert a natural-language rule into a schema-verified Glossary draft (never auto-saved)."""
    import chatbot
    import lakehouse as L

    clean = instruction.strip()
    if not clean:
        raise ValueError("Tulis instruksi relasi atau konteks glossary terlebih dahulu.")
    if len(clean) > 1500:
        raise ValueError("Instruksi terlalu panjang (maksimal 1.500 karakter).")

    api_key, models = chatbot._get_llm_config()
    if not api_key:
        raise ValueError("GEMINI_API_KEY belum dikonfigurasi.")

    cat = L.get_catalog_summary()
    schema_map: dict[str, set[str]] = {}
    schema_lines: list[str] = []
    for t in cat["tables"]:
        cols = [c["name"] for c in t["columns"]]
        schema_map[t["name"]] = set(cols)
        schema_lines.append(f"- {t['name']}: {', '.join(cols)}")

    schema_text = "\n".join(schema_lines) if schema_lines else "(belum ada tabel terdaftar di katalog)"

    system_prompt = f"""Kamu membantu admin membuat draft entri Glossary & Relasi Data Lakehouse APBD Surabaya dalam format JSON murni.

Daftar tabel dan kolom yang BENAR-BENAR ADA saat ini:
{schema_text}

Tugas:
Berdasarkan kalimat pengguna, tentukan apakah itu:
1) "kind": "relation" (mendefinisikan hubungan atau larangan JOIN antara 2 tabel & kolomnya), atau
2) "kind": "term" (mendefinisikan istilah bisnis, parameter khusus, atau peringatan agar AI tidak keliru).

Kembalikan HANYA 1 objek JSON valid dengan struktur persis:
{{
  "kind": "relation" | "term",
  "relation": {{
    "leftTable": "nama_tabel_persis_dari_katalog",
    "leftColumn": "nama_kolom_persis",
    "rightTable": "nama_tabel_persis_dari_katalog",
    "rightColumn": "nama_kolom_persis",
    "relationType": "compare_only" | "allow_join" | "forbid_join",
    "note": "penjelasan aturan relasi"
  }},
  "term": {{
    "term": "nama istilah/parameter",
    "table": "nama_tabel_opsional_atau_kosong",
    "column": "nama_kolom_opsional_atau_kosong",
    "definition": "penjelasan tegas untuk AI",
    "doNotConfuseWith": "hal yang dilarang disamakan (opsional)"
  }},
  "warnings": ["catatan jika ada tabel/kolom yang tidak ditemukan di katalog"]
}}

Aturan wajib:
- Gunakan HANYA nama tabel dan kolom persis dari daftar di atas; jangan mengarang nama kolom. Jika tabel belum ada, isi string kosong "" lalu jelaskan di "warnings".
- Untuk gabungan 2 sumber anggaran berbeda (mis. Monitoring vs eBudgeting), default ke "compare_only" kecuali pengguna eksplisit meminta penggabungan penuh."""

    messages = [
        {"role": "system", "content": system_prompt},
        {"role": "user", "content": clean},
    ]
    data, used_model = chatbot._call_llm(api_key, models, messages, use_tools=False)
    content = (data.get("choices") or [{}])[0].get("message", {}).get("content") or ""
    parsed = _extract_json_object(content)

    kind = parsed.get("kind") if parsed.get("kind") in ("relation", "term") else "term"
    warnings = [str(w).strip() for w in (parsed.get("warnings") or []) if str(w).strip()]

    raw_rel = parsed.get("relation") if isinstance(parsed.get("relation"), dict) else {}
    left_t = str(raw_rel.get("leftTable") or "").strip()
    left_c = str(raw_rel.get("leftColumn") or "").strip()
    right_t = str(raw_rel.get("rightTable") or "").strip()
    right_c = str(raw_rel.get("rightColumn") or "").strip()
    rel_type = str(raw_rel.get("relationType") or "compare_only")
    if rel_type not in VALID_RELATION_TYPES:
        rel_type = "compare_only"

    def _verify_table_col(tbl_name: str, col_name: str, label: str) -> tuple[str, str]:
        if not tbl_name:
            return "", ""
        if tbl_name not in schema_map:
            warnings.append(f"{label} tabel '{tbl_name}' belum ada di katalog — pilih manual dari dropdown.")
            return "", ""
        if col_name and col_name not in schema_map[tbl_name]:
            warnings.append(
                f"Kolom '{col_name}' tidak ditemukan di {tbl_name} — pilih kolom yang benar dari dropdown."
            )
            return tbl_name, ""
        return tbl_name, col_name

    if kind == "relation":
        left_t, left_c = _verify_table_col(left_t, left_c, "Sumber A")
        right_t, right_c = _verify_table_col(right_t, right_c, "Sumber B")

    raw_term = parsed.get("term") if isinstance(parsed.get("term"), dict) else {}
    term_t = str(raw_term.get("table") or "").strip()
    term_c = str(raw_term.get("column") or "").strip()
    if kind == "term" and term_t:
        term_t, term_c = _verify_table_col(term_t, term_c, "Rujukan")

    # Deduplicate warnings preserving order
    unique_warnings = list(dict.fromkeys(warnings))

    return {
        "kind": kind,
        "model": used_model,
        "warnings": unique_warnings,
        "relation": {
            "leftTable": left_t,
            "leftColumn": left_c,
            "rightTable": right_t,
            "rightColumn": right_c,
            "relationType": rel_type,
            "note": str(raw_rel.get("note") or clean).strip(),
        },
        "term": {
            "term": str(raw_term.get("term") or clean[:60]).strip(),
            "table": term_t,
            "column": term_c,
            "definition": str(raw_term.get("definition") or clean).strip(),
            "doNotConfuseWith": str(raw_term.get("doNotConfuseWith") or "").strip(),
        },
    }
