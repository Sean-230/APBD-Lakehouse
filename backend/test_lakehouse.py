"""Run from backend/: .venv/bin/python -m unittest -v  (uses a temporary warehouse)."""
import json
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import httpx
import pyarrow as pa

import chatbot
import lakehouse as L
import vector_store as V

_TMP = tempfile.TemporaryDirectory()
_ROOT = Path(_TMP.name)
for module, names in {
    L: {
        "ROOT_DIR": _ROOT,
        "WAREHOUSE_DIR": _ROOT / "warehouse",
        "ICEBERG_DIR": _ROOT / "warehouse" / "iceberg",
        "RAW_DIR": _ROOT / "warehouse" / "raw",
        "CATALOG_DB": _ROOT / "warehouse" / "catalog.db",
        "INGEST_LOG_PATH": _ROOT / "warehouse" / "ingest_log.json",
    },
    V: {
        "ROOT_DIR": _ROOT,
        "WAREHOUSE_DIR": _ROOT / "warehouse",
        "VECTOR_STORE_PATH": _ROOT / "warehouse" / "vectors.parquet",
    },
}.items():
    for name, value in names.items():
        setattr(module, name, value)


def rows(table: str) -> list[dict]:
    return L._read_table_arrow(L.get_catalog(), table).to_pylist()


class Base(unittest.TestCase):
    def setUp(self):
        L.reset_warehouse()


class Numbers(Base):
    def test_formats(self):
        for text, expected in {
            "1.500.000": 1500000, "1.500": 1500, "1,234.56": 1234.56, "1,234,567": 1234567,
            "Rp 2.000.000,50": 2000000.5, "12,5": 12.5, "0.125": 0.125, "84.10": 84.1, "-": None, "": None,
        }.items():
            self.assertEqual(L._to_float(text), expected, text)
        self.assertEqual(L._parse_fisik_real("84.125 (100.00)"), 84.125)
        self.assertEqual(L._parse_fisik_real("1,252.07 (100.00)"), 1252.07)
        self.assertEqual(L._parse_fisik_real("84,10"), 84.1)

    def test_unreadable_is_an_error_not_zero(self):
        for bad in ("abc", "12abc", "nan"):
            with self.assertRaises(ValueError):
                L._to_float(bad)


class Safety(Base):
    def test_sql_guard(self):
        for ok in ("SELECT 1", "WITH a AS (SELECT 1) SELECT * FROM a;", 'SELECT 1 AS "set"', "SHOW TABLES"):
            L._validate_readonly_sql(ok)
        for bad in ("", "DROP TABLE x", "SELECT 1; SELECT 2", "SELECT 1 --'\n; SELECT 2 --'", "SET threads=1"):
            with self.assertRaises(ValueError, msg=bad):
                L._validate_readonly_sql(bad)
        with self.assertRaises(Exception):
            L.run_duckdb_sql("SELECT * FROM read_csv('/etc/hosts')")

    def test_sql_truncation_and_timeout(self):
        res = L.run_duckdb_sql("SELECT * FROM range(900)")
        self.assertEqual((res["rowCount"], res["truncated"]), (500, True))
        with mock.patch.object(L, "SQL_TIMEOUT_S", 1), self.assertRaisesRegex(ValueError, "dihentikan"):
            L.run_duckdb_sql("SELECT count(*) FROM range(1000000000000) t(i) WHERE i % 7 = 3")

    def test_redirect_to_internal_address_is_never_requested(self):
        seen = []

        def handler(request):
            seen.append(request.url.host)
            return httpx.Response(302, headers={"location": "http://127.0.0.1:9/internal"})

        real = httpx.Client
        with mock.patch.object(
            L.httpx, "Client", lambda **kw: real(transport=httpx.MockTransport(handler), **kw)
        ), self.assertRaises(ValueError):
            L.ingest_web_url("http://93.184.216.34/start")
        self.assertEqual(seen, ["93.184.216.34"])
        with self.assertRaises(ValueError):
            L._validate_public_url("http://100.64.0.1/")


class Tables(Base):
    def test_stale_row_edit_is_refused(self):
        L._write_iceberg_table(L.get_catalog(), "bronze.t", pa.Table.from_pylist([{"n": "A"}, {"n": "B"}]))
        old = L.get_table_rows("bronze", "t")["snapshotId"]
        L.create_table_row("bronze", "t", {"n": "NEW"})
        with self.assertRaises(L.StaleTableError):
            L.delete_table_row("bronze", "t", 0, old)
        page = L.get_table_rows("bronze", "t")
        index = next(r["_row_idx"] for r in page["rows"] if r["n"] == "A")
        L.delete_table_row("bronze", "t", index, page["snapshotId"])
        self.assertEqual(sorted(r["n"] for r in rows("bronze.t")), ["B", "NEW"])

    def test_csv_semicolon_duplicate_headers_and_gold_sums(self):
        L.ingest_uploaded_file("belanja.csv", b"opd;kode;Nilai (Rp);Nilai Rp\nA;001;1.000;1\nA;002;2.500;2\nB;003;;3\n")
        self.assertEqual(rows("bronze.belanja_raw")[0]["nilai_rp_2"], "1")
        L.promote_bronze_to_silver("bronze.belanja_raw")
        self.assertEqual(rows("silver.belanja_clean")[0]["kode"], "001")
        L.promote_silver_to_gold("silver.belanja_clean")
        gold = {r["opd"]: r for r in rows("gold.belanja_summary")}
        self.assertEqual((gold["A"]["total_nilai_rp"], gold["A"]["total_nilai_rp_2"]), (3500, 3))

    def test_reupload_replaces_instead_of_duplicating(self):
        for _ in range(2):
            L.ingest_uploaded_file("pic.png", b"not really an image")
        self.assertEqual(len(rows("bronze.media_assets_raw")), 1)
        with self.assertRaises(ValueError):
            L.ingest_uploaded_file("old.xls", b"x")

    def test_missing_payments_are_null_and_all_stages_add_up(self):
        row = dict(
            kode_detail_kegiatan="", kode_sub_kegiatan="1", nama_sub_kegiatan="s", nama_subtitle="",
            nama_komponen="obat", nama_detil="", satuan="", volume=1.0, koefisien="", harga_satuan_rp=1,
            pajak_pct=0.0, anggaran_rasionalisasi_rp=0, sumber_dana="", rekening="", nama_rekening="",
            is_pendidikan=False, is_kesehatan=True, is_infrastruktur=False, is_stunting=False,
            is_miskin=False, is_inflasi=False,
        )
        data = [
            {**row, "nama_opd": "A", "tahap": "murni", "hasil_rp": 10},
            {**row, "nama_opd": "A", "tahap": "pak", "hasil_rp": 20},
            {**row, "nama_opd": "B", "tahap": "murni", "hasil_rp": 5},
        ]
        L._write_iceberg_table(L.get_catalog(), "silver.ebudgeting_rincian", pa.Table.from_pylist(data))
        L.rebuild_gold()
        opd = {r["nama_opd"]: r for r in rows("gold.apbd_opd_summary")}
        self.assertEqual((opd["A"]["alokasi_rp"], opd["B"]["alokasi_rp"]), (30, 5))
        self.assertEqual(sum(r["hasil_rp"] for r in rows("gold.ebudgeting_curated")), 35)
        self.assertEqual({r["tema"]: r["total_rp"] for r in rows("gold.apbd_tematik_prioritas")}["Kesehatan"], 35)
        self.assertIsNone(opd["A"]["sp2d_rp"])
        self.assertIsNone(L.get_overview_data()["totals"]["serapanPct"])

    def test_gold_rewrite_removes_old_vectors_and_audit_rows(self):
        base = dict(
            nama_opd="A", kode_sub_kegiatan="1", nama_sub_kegiatan="s", id_pekerjaan="1", nama_pekerjaan="p",
            alokasi_rp=100, penggunaan_dana_rp=0, rencana_fisik_pct=1.0, total_realisasi_rp=0, sp2d_rp=500,
            dq_flag="SP2D_OVER_ALOKASI",
        )
        L._write_iceberg_table(L.get_catalog(), "silver.monitoring_pekerjaan", pa.Table.from_pylist([base]))
        L.rebuild_gold()
        V._write_vectors([{"chunk_id": "x", "source": "gold.dq_anomaly_audit", "layer": "gold", "text": "old", "embedding": [1.0]}])
        snapshot = L.get_table_rows("silver", "monitoring_pekerjaan")["snapshotId"]
        L.update_table_row("silver", "monitoring_pekerjaan", 0, {"sp2d_rp": 50, "dq_flag": ""}, snapshot)
        self.assertEqual(rows("gold.dq_anomaly_audit"), [])
        self.assertEqual(V._read_existing_vectors(), [])


class QaRegressions(Base):
    def test_table_name_starting_with_a_digit_keeps_sql_working(self):
        L.ingest_uploaded_file("2026 Data Hibah.csv", b"penerima,nilai\nX,1000\nY,2000\n")
        self.assertEqual(L.run_duckdb_sql("SELECT 1")["rows"], [["1"]])
        self.assertEqual(L.run_duckdb_sql('SELECT count(*) FROM bronze."2026_data_hibah_raw"')["rows"], [["2"]])

    def test_editing_a_csv_row_updates_its_gold_and_keeps_other_vectors(self):
        L.ingest_uploaded_file("belanja.csv", b"opd,nilai\nA,10\nB,20\n")
        L.promote_bronze_to_silver("bronze.belanja_raw")
        L.promote_silver_to_gold("silver.belanja_clean")
        L._write_iceberg_table(L.get_catalog(), "gold.other", pa.Table.from_pylist([{"x": 1}]))
        V._write_vectors([{"chunk_id": "k", "source": "gold.other", "layer": "gold", "text": "t", "embedding": [1.0]}])
        page = L.get_table_rows("silver", "belanja_clean")
        index = next(r["_row_idx"] for r in page["rows"] if r["opd"] == "A")
        L.update_table_row("silver", "belanja_clean", index, {"nilai": 99}, page["snapshotId"])
        gold = {r["opd"]: r["total_nilai"] for r in rows("gold.belanja_summary")}
        self.assertEqual(gold["A"], 99)
        self.assertEqual([r["source"] for r in V._read_existing_vectors()], ["gold.other"])

    def test_rewriting_unchanged_gold_keeps_snapshot(self):
        data = pa.Table.from_pylist([{"x": 1}])
        first = L._write_iceberg_table(L.get_catalog(), "gold.same", data)
        self.assertEqual(L._write_iceberg_table(L.get_catalog(), "gold.same", data)["snapshot_id"], first["snapshot_id"])

    def test_only_select_can_be_saved_as_gold(self):
        with self.assertRaises(ValueError):
            L.save_sql_as_gold("DESCRIBE SELECT 1", "x")
        self.assertEqual(L.save_sql_as_gold("SELECT 1 AS a", "ok")["table"], "gold.ok")

    def test_money_labels(self):
        self.assertEqual(chatbot.fmt_rupiah(491558472638), "Rp 491,56 Miliar")
        self.assertEqual(chatbot.fmt_rupiah(9586156578193), "Rp 9,59 Triliun")
        out = chatbot._label_money({"columns": ["id_x", "alokasi_rp"], "rows": [["12345678", "930250224427"]]})
        self.assertEqual(out["rows"][0], ["12345678", "930250224427 (Rp 930.250.224.427 = Rp 930,25 Miliar)"])

    def test_rare_query_words_outrank_common_ones(self):
        texts = ["anggaran BOS sekolah"] * 500 + ["Gambar OCR Anggaran Posyandu 2026"]
        scores = V._keyword_scores("anggaran posyandu", texts)
        self.assertEqual(int(scores.argmax()), 500)

    def test_monitoring_dq_flags_distinguish_overbudget_and_penggunaan_dana(self):
        raw = [
            # Normal BLUD package: placeholder alokasi 50jt, real plan 7.02M, SP2D 6.96M (99.1%) -> CLEAN
            {
                "perangkat_daerah": "RSUD Eka Candrarini",
                "id_sub_kegiatan_raw": "1 02 02 2 02 0001 (10)",
                "nama_sub_kegiatan_raw": "Pelayanan Kesehatan (PPKm: dr. A)",
                "id_pakerjaan": "1",
                "nama_pakerjaan": "Belanja Obat 1 RSUD Eka Candrarini",
                "metode_pekerjaan": "e-Purchasing",
                "alokasi_rp": 50_000_000,
                "penggunaan_dana_rp": 7_021_307_828,
                "rencana_fisik_pct": "14,042.62",
                "realisasi_fisik_pct": "99.06 (99.06)",
                "total_realisasi_rp": 6_955_290_699,
                "sp2d_rp": 6_955_290_699,
                "rekanan": "",
                "nilai_kontrak_rp": 0,
                "_periode_raw": "2026",
            },
            # True overbudget: SP2D exceeds BOTH alokasi (50jt) and penggunaan_dana (722.44jt)
            {
                "perangkat_daerah": "RSUD Eka Candrarini",
                "id_sub_kegiatan_raw": "1 02 02 2 02 0001 (10)",
                "nama_sub_kegiatan_raw": "Pelayanan Kesehatan (PPKm: dr. A)",
                "id_pakerjaan": "2",
                "nama_pakerjaan": "Belanja Bahan Kimia Kefarmasian 1",
                "metode_pekerjaan": "e-Purchasing",
                "alokasi_rp": 50_000_000,
                "penggunaan_dana_rp": 722_440_658,
                "rencana_fisik_pct": "1,444.88",
                "realisasi_fisik_pct": "100.00",
                "total_realisasi_rp": 862_127_502,
                "sp2d_rp": 862_127_502,
                "rekanan": "",
                "nilai_kontrak_rp": 0,
                "_periode_raw": "2026",
            },
            # SP2D above penggunaan_dana but still within alokasi -> SP2D_OVER_PENGGUNAAN_DANA
            {
                "perangkat_daerah": "RSUD Eka Candrarini",
                "id_sub_kegiatan_raw": "1 02 02 2 02 0001 (10)",
                "nama_sub_kegiatan_raw": "Pelayanan Kesehatan (PPKm: dr. A)",
                "id_pakerjaan": "3",
                "nama_pakerjaan": "Pengadaan CT Scan 128 Slice",
                "metode_pekerjaan": "e-Purchasing",
                "alokasi_rp": 14_400_000_000,
                "penggunaan_dana_rp": 1_050_000_000,
                "rencana_fisik_pct": "7.29",
                "realisasi_fisik_pct": "100.00",
                "total_realisasi_rp": 14_400_000_000,
                "sp2d_rp": 14_400_000_000,
                "rekanan": "",
                "nilai_kontrak_rp": 14_400_000_000,
                "_periode_raw": "2026",
            },
            # True physical progress > 100%
            {
                "perangkat_daerah": "Dinas Kesehatan",
                "id_sub_kegiatan_raw": "1 02 02 2 01 0001 (11)",
                "nama_sub_kegiatan_raw": "Layanan Dasar",
                "id_pakerjaan": "4",
                "nama_pakerjaan": "Paket Fisik Lebih",
                "metode_pekerjaan": "Tender",
                "alokasi_rp": 100_000_000,
                "penggunaan_dana_rp": 100_000_000,
                "rencana_fisik_pct": "100.00",
                "realisasi_fisik_pct": "105.50",
                "total_realisasi_rp": 90_000_000,
                "sp2d_rp": 90_000_000,
                "rekanan": "",
                "nilai_kontrak_rp": 0,
                "_periode_raw": "2026",
            },
        ]
        L._write_iceberg_table(L.get_catalog(), "bronze.monitoring_pd_raw", pa.Table.from_pylist(raw))
        L.promote_bronze_to_silver("bronze.monitoring_pd_raw")
        L.rebuild_gold()

        silver_by_id = {r["id_pekerjaan"]: r for r in rows("silver.monitoring_pekerjaan")}
        self.assertEqual(silver_by_id["1"]["dq_flag"], "")
        self.assertEqual(silver_by_id["2"]["dq_flag"], "OVERBUDGET")
        self.assertEqual(silver_by_id["3"]["dq_flag"], "SP2D_OVER_PENGGUNAAN_DANA")
        self.assertEqual(silver_by_id["4"]["dq_flag"], "FISIK_OVER_100")

        audit = rows("gold.dq_anomaly_audit")
        self.assertEqual([r["id_pekerjaan"] for r in audit], ["2", "3", "4"])
        self.assertEqual(audit[0]["pagu_efektif_rp"], 722_440_658)
        self.assertEqual(audit[0]["selisih_overbudget_rp"], 862_127_502 - 722_440_658)

    def test_subkegiatan_summary_preserves_all_opds_when_both_sources_exist(self):
        mon = [
            {
                "nama_opd": "Dinas Pendidikan",
                "kode_sub_kegiatan": "1.01.02.2.01.0001",
                "nama_sub_kegiatan": "Pengelolaan SD",
                "id_pekerjaan": "1",
                "nama_pekerjaan": "BOS SD",
                "alokasi_rp": 1_000_000,
                "penggunaan_dana_rp": 900_000,
                "rencana_fisik_pct": 90.0,
                "realisasi_fisik_pct": 80.0,
                "total_realisasi_rp": 800_000,
                "sp2d_rp": 800_000,
                "dq_flag": "",
            },
            {
                "nama_opd": "Dinas Kesehatan",
                "kode_sub_kegiatan": "1.02.02.2.01.0001",
                "nama_sub_kegiatan": "Layanan Puskesmas",
                "id_pekerjaan": "2",
                "nama_pekerjaan": "Operasional Puskesmas",
                "alokasi_rp": 2_000_000,
                "penggunaan_dana_rp": 1_500_000,
                "rencana_fisik_pct": 75.0,
                "realisasi_fisik_pct": 60.0,
                "total_realisasi_rp": 1_200_000,
                "sp2d_rp": 1_200_000,
                "dq_flag": "",
            },
        ]
        eb = [
            {
                "nama_opd": "Dinas Pendidikan",
                "kode_detail_kegiatan": "d1",
                "kode_sub_kegiatan": "1.01.02.2.01.0001",
                "nama_sub_kegiatan": "Pengelolaan SD",
                "nama_subtitle": "BOS",
                "nama_komponen": "Buku",
                "nama_detil": "",
                "satuan": "paket",
                "volume": 1.0,
                "koefisien": "1",
                "harga_satuan_rp": 1_000_000,
                "pajak_pct": 0.0,
                "hasil_rp": 1_000_000,
                "anggaran_rasionalisasi_rp": 1_000_000,
                "sumber_dana": "DAK Non Fisik",
                "rekening": "5.1",
                "nama_rekening": "Belanja Barang",
                "tahap": "PAK",
                "is_pendidikan": True,
                "is_kesehatan": False,
                "is_infrastruktur": False,
                "is_stunting": False,
                "is_miskin": False,
                "is_inflasi": False,
            }
        ]
        L._write_iceberg_table(L.get_catalog(), "silver.monitoring_pekerjaan", pa.Table.from_pylist(mon))
        L._write_iceberg_table(L.get_catalog(), "silver.ebudgeting_rincian", pa.Table.from_pylist(eb))
        L.rebuild_gold()

        sub = {r["nama_opd"]: r for r in rows("gold.apbd_subkegiatan_summary")}
        self.assertEqual(set(sub.keys()), {"Dinas Pendidikan", "Dinas Kesehatan"})
        self.assertEqual(sub["Dinas Kesehatan"]["total_anggaran_rp"], 2_000_000)
        self.assertEqual(sub["Dinas Kesehatan"]["total_sp2d_rp"], 1_200_000)
        self.assertEqual(sub["Dinas Pendidikan"]["sumber_dana"], "DAK Non Fisik")
        self.assertEqual(sub["Dinas Pendidikan"]["jumlah_komponen"], 1)

    def test_web_scraper_resolves_relative_links(self):
        html = '<html><head><title>Dokumen</title></head><body><a href="/files/rka-dinkes.pdf">RKA Dinkes</a></body></html>'
        real = httpx.Client

        def handler(request):
            return httpx.Response(200, text=html, headers={"content-type": "text/html"})

        with mock.patch.object(
            L.httpx, "Client", lambda **kw: real(transport=httpx.MockTransport(handler), **kw)
        ):
            L.ingest_web_url("http://93.184.216.34/portal/index.html")
        saved = rows("bronze.web_harvest_raw")
        self.assertEqual(saved[0]["link_href"], "http://93.184.216.34/files/rka-dinkes.pdf")

    def test_promote_empty_monitoring_raises_clean_error(self):
        L._write_iceberg_table(
            L.get_catalog(),
            "bronze.monitoring_pd_raw",
            pa.Table.from_pylist([{"perangkat_daerah": ""}]),
        )
        with self.assertRaises(ValueError):
            L.promote_bronze_to_silver("bronze.monitoring_pd_raw")

    def test_vector_score_bounded_and_excludes_dq_audit(self):
        L._write_iceberg_table(L.get_catalog(), "gold.apbd_opd_summary", pa.Table.from_pylist([{"nama_opd": "Dinas Kesehatan", "alokasi_rp": 100}]))
        L._write_iceberg_table(L.get_catalog(), "gold.dq_anomaly_audit", pa.Table.from_pylist([{"nama_opd": "Dinas Kesehatan", "dq_flag": "OVERBUDGET"}]))

        class FakeEmbedder:
            def embed(self, texts, batch_size=32):
                return [[1.0, 0.0, 0.0] for _ in texts]

        with mock.patch.object(V, "_get_embedder", lambda: FakeEmbedder()):
            rebuilt = V.rebuild_all_vectors()
            self.assertEqual(rebuilt["tablesIndexed"], ["gold.apbd_opd_summary"])
            res = V.search_vectors("Dinas Kesehatan", top_k=5)
            self.assertEqual(len(res["results"]), 1)
            self.assertLessEqual(res["results"][0]["score"], 1.0)
            self.assertGreaterEqual(res["results"][0]["score"], 0.0)


class ModelFallback(unittest.TestCase):
    def test_busy_model_is_skipped_on_the_next_call(self):
        calls = []

        def handler(request):
            model = json.loads(request.content)["model"]
            calls.append(model)
            if model == "busy":
                raise httpx.ReadTimeout("hang")
            return httpx.Response(200, json={"choices": [{"message": {"content": "ok"}}]})

        real = httpx.Client
        chatbot._model_busy_until.clear()
        with mock.patch.object(chatbot.httpx, "Client", lambda **kw: real(transport=httpx.MockTransport(handler), **kw)):
            chatbot._call_llm("k", ["busy", "good"], [])
            chatbot._call_llm("k", ["busy", "good"], [])
        self.assertEqual(calls, ["busy", "good", "good"])


class Language(unittest.TestCase):
    def test_english_questions_get_a_hint(self):
        self.assertTrue(chatbot._with_language_hint("What is the total budget of Dinas Kesehatan?").endswith("(Answer in English.)"))
        self.assertEqual(chatbot._with_language_hint("berapa anggaran dinas kesehatan"), "berapa anggaran dinas kesehatan")
        self.assertEqual(chatbot._with_language_hint("total anggaran dinas pendidikan"), "total anggaran dinas pendidikan")


class Vectors(Base):
    def test_every_row_is_indexed(self):
        table = pa.Table.from_pylist([{"nama": f"item {i}"} for i in range(900)])
        self.assertEqual(len(V._build_chunks_for_table("gold.big", table)), 900)


class ChatbotBoundary(Base):
    def setUp(self):
        super().setUp()
        self.bronze = pa.Table.from_pylist([{"nama_opd": "Dinas Kesehatan", "alokasi_rp": 987654321}])
        L._write_iceberg_table(L.get_catalog(), "bronze.monitoring_pd_raw", self.bronze)

    def test_chat_sql_cannot_reach_bronze(self):
        L._write_iceberg_table(L.get_catalog(), "silver.ok", pa.Table.from_pylist([{"x": 1}]))
        allowed = ("silver", "gold")
        with self.assertRaisesRegex(Exception, "does not exist"):
            L.run_duckdb_sql("SELECT * FROM bronze.monitoring_pd_raw", allowed_namespaces=allowed)
        listed = L.run_duckdb_sql(
            "SELECT * FROM information_schema.tables WHERE table_schema = 'bronze'", allowed_namespaces=allowed
        )
        self.assertEqual(listed["rowCount"], 0)
        self.assertEqual(L.run_duckdb_sql("SELECT x FROM silver.ok", allowed_namespaces=allowed)["rows"], [["1"]])
        with self.assertRaisesRegex(Exception, "does not exist"):
            chatbot._execute_tool("run_sql_query", {"query": "SELECT * FROM bronze.monitoring_pd_raw"})

    def test_admin_sql_still_reads_bronze(self):
        res = L.run_duckdb_sql("SELECT alokasi_rp FROM bronze.monitoring_pd_raw")
        self.assertEqual(res["rows"], [["987654321"]])
        self.assertEqual(L.save_sql_as_gold("SELECT * FROM bronze.monitoring_pd_raw", "dari_bronze")["table"], "gold.dari_bronze")

    def test_metadata_queries_show_no_internal_names(self):
        for query in (
            "SHOW TABLES",
            "SHOW ALL TABLES",
            "SELECT * FROM information_schema.tables",
            "SELECT table_name FROM duckdb_tables() UNION ALL SELECT view_name FROM duckdb_views()",
        ):
            self.assertNotIn("__tbl", str(L.run_duckdb_sql(query)["rows"]), query)
        self.assertEqual(L.run_duckdb_sql("SHOW TABLES")["rows"], [])

    def test_raw_only_or_empty_warehouse_answers_without_the_model(self):
        self.assertFalse(L.get_overview_data()["readyForAnalysis"])

        def no_model(*a, **k):
            raise AssertionError("the model must not be called")

        def ask(question):
            with mock.patch.object(chatbot, "_call_llm", no_model), mock.patch.object(
                chatbot, "_get_llm_config", lambda: ("key", ["m"])
            ):
                return chatbot.chat_with_lakehouse(question)

        res = ask("Berapa anggaran Dinas Kesehatan?")
        self.assertIn("belum selesai diproses", res["answer"])
        self.assertEqual(res["sqlUsed"], [])
        self.assertNotRegex(res["answer"], r"(?i)\d|bronze|silver|gold|iceberg|duckdb|lakehouse|monitoring|_rp")
        self.assertIn("no data ready", ask("What is the total budget of Dinas Kesehatan?")["answer"])
        L.reset_warehouse()
        self.assertIn("belum ada data yang diunggah", ask("Berapa anggaran Dinas Kesehatan?")["answer"])

    def test_curated_data_makes_the_chat_ready(self):
        L._write_iceberg_table(L.get_catalog(), "silver.ok", pa.Table.from_pylist([{"x": 1}]))
        self.assertTrue(L.get_overview_data()["readyForAnalysis"])
        self.assertNotIn("totals", chatbot._execute_tool("get_lakehouse_overview", {}))
        prompt = chatbot._build_system_prompt(L.get_catalog_summary()["tables"], V.get_vector_stats())
        self.assertIn("silver.ok", prompt)
        self.assertNotIn("bronze.monitoring_pd_raw", prompt)

    def test_search_results_carry_no_table_names(self):
        hit = {"chunkId": "k", "source": "gold.x", "layer": "gold", "score": 0.5, "text": "[gold.x] nama: A"}
        with mock.patch.object(chatbot, "search_vectors", lambda *a, **k: {"results": [hit]}):
            out = chatbot._execute_tool("search_vector_knowledge", {"query": "a"})
        self.assertEqual(out, {"results": [{"text": "nama: A", "score": 0.5}]})

    def test_internal_names_are_removed_from_answers(self):
        leaky = (
            "Dari `gold.dq_anomaly_audit` dan __tbl_bronze_monitoring_pd_raw: sp2d_rp > pagu_efektif_rp, "
            "dq_flag = 'OVERBUDGET', SP2D_OVER_PENGGUNAAN_DANA, SP2D_OVER_ALOKASI, total_alokasi, "
            'silver."2026_x". Apache Iceberg, DuckDB, Data Lakehouse, Vector Index, layer Bronze.\n'
            "```sql\nSELECT * FROM gold.apbd_opd_summary\n```"
        )
        self.assertNotRegex(
            chatbot._hide_internals(leaky),
            r"(?i)gold|silver|bronze|__tbl|\w_\w|iceberg|duckdb|lakehouse|vector|select",
        )
        fine = (
            "**Rp 7,02 Miliar** (Overbudget) harga emas gold. [RKA_Dinkes.pdf](https://x.id/a_b/gold.pdf) "
            "https://x.id/rka_2026 SuraLake"
        )
        self.assertEqual(chatbot._hide_internals(fine), fine)


class Chat(Base):
    TEXT_CALL = (
        "<tool_call>\n<function=run_sql_query>\n<parameter=query>\nSELECT 42 AS n\n</parameter>\n"
        "<parameter=reason>\ntes\n</parameter>\n</function>\n</tool_call>"
    )

    def setUp(self):
        super().setUp()  # without curated data the chat answers before calling the model
        L._write_iceberg_table(L.get_catalog(), "silver.t", pa.Table.from_pylist([{"x": 1}]))

    def ask(self, replies):
        queue = iter(replies)
        fake = lambda *a, **k: ({"choices": [{"message": {"content": next(queue)}}]}, "m")
        with mock.patch.object(chatbot, "_call_llm", fake), mock.patch.object(
            chatbot, "_get_llm_config", lambda: ("key", ["m"])
        ):
            return chatbot.chat_with_lakehouse("obat?")

    def test_tool_call_written_as_text_is_executed(self):
        res = self.ask([self.TEXT_CALL, "Totalnya 42."])
        self.assertEqual(res["answer"], "Totalnya 42.")
        self.assertEqual(res["sqlUsed"][0]["rowCount"], 1)

    def test_tool_markup_never_reaches_the_user(self):
        res = self.ask([self.TEXT_CALL] * 5)
        self.assertNotIn("<", res["answer"])
        json.dumps(res)


class CloudVercelMode(Base):
    def test_auto_seed_bootstraps_and_reset_stays_empty(self):
        seed_dir = _ROOT / "seed_test"
        tables_dir = seed_dir / "tables"
        tables_dir.mkdir(parents=True, exist_ok=True)
        import pyarrow.parquet as pq

        pq.write_table(pa.Table.from_pylist([{"nama_opd": "Dinas Kesehatan", "alokasi_rp": 100}]), tables_dir / "gold__apbd_opd_summary.parquet")
        pq.write_table(
            pa.Table.from_pylist([{"chunk_id": "c1", "source": "gold.apbd_opd_summary", "layer": "gold", "text": "Dinas Kesehatan", "embedding": [1.0, 0.0]}]),
            seed_dir / "vectors.parquet",
        )
        (seed_dir / "ingest_log.json").write_text('[{"id": "seed-1"}]', encoding="utf-8")

        with mock.patch.object(L, "SEED_DIR", seed_dir), mock.patch.dict(L.os.environ, {"AUTO_SEED": "1"}):
            L.reset_warehouse()  # reset marks .no_seed so it stays empty
            self.assertEqual(L.get_catalog_summary()["tables"], [])
            # Fresh warehouse without .no_seed auto-seeds cleanly
            (L.WAREHOUSE_DIR / ".no_seed").unlink(missing_ok=True)
            L.CATALOG_DB.unlink(missing_ok=True)
            tables = L.get_catalog_summary()["tables"]
            self.assertEqual([t["name"] for t in tables], ["gold.apbd_opd_summary"])
            self.assertEqual(tables[0]["rows"], 1)
            self.assertTrue((L.WAREHOUSE_DIR / "vectors.parquet").exists())
            self.assertEqual(L.read_ingest_logs(), [{"id": "seed-1"}])

    def test_gemini_embedder_batches_requests(self):
        seen = []

        def handler(request):
            body = json.loads(request.content)
            seen.append(len(body["requests"]))
            return httpx.Response(
                200,
                json={"embeddings": [{"values": [0.1] * V.GEMINI_EMBED_DIM} for _ in body["requests"]]},
            )

        real = httpx.Client
        with mock.patch.object(V.httpx, "Client", lambda **kw: real(transport=httpx.MockTransport(handler), **kw)):
            emb = V._GeminiEmbedder(api_key="test-key")
            vecs = emb.embed(["satu", "dua"])
        self.assertEqual(seen, [2])
        self.assertEqual(len(vecs), 2)
        self.assertEqual(len(vecs[0]), V.GEMINI_EMBED_DIM)

    def test_drop_table_removes_vectors_and_clear_all_vectors_works(self):
        L._write_iceberg_table(L.get_catalog(), "gold.a", pa.Table.from_pylist([{"nama": "A"}]))
        L._write_iceberg_table(L.get_catalog(), "gold.b", pa.Table.from_pylist([{"nama": "B"}]))
        V._write_vectors(
            [
                {"chunk_id": "1", "source": "gold.a", "layer": "gold", "text": "a", "embedding": [1.0, 0.0]},
                {"chunk_id": "2", "source": "gold.b", "layer": "gold", "text": "b", "embedding": [0.0, 1.0]},
            ]
        )
        res = L.drop_iceberg_table("gold", "a")
        self.assertEqual(res["vectorsRemoved"], 1)
        stats = V.get_vector_stats()
        self.assertEqual(stats["totalChunks"], 1)
        self.assertEqual([s["source"] for s in stats["sources"]], ["gold.b"])

        cleared = V.clear_all_vectors()
        self.assertEqual((cleared["vectorsRemoved"], cleared["totalChunks"]), (1, 0))
        self.assertEqual(V.get_vector_stats()["totalChunks"], 0)

    def test_get_table_rows_fast_slice_preserves_row_idx(self):
        L._write_iceberg_table(L.get_catalog(), "silver.paged", pa.Table.from_pylist([{"v": i} for i in range(10)]))
        page = L.get_table_rows("silver", "paged", limit=3, offset=4, search="")
        self.assertEqual(page["totalRows"], 10)
        self.assertEqual(page["filteredRows"], 10)
        self.assertEqual([(r["_row_idx"], r["v"]) for r in page["rows"]], [(4, 4), (5, 5), (6, 6)])

    def test_image_upload_outside_root_dir(self):
        outside = Path(_TMP.name) / "vercel_tmp_sim"
        png_1x1 = (
            b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR\x00\x00\x00\x01\x00\x00\x00\x01"
            b"\x08\x06\x00\x00\x00\x1f\x15c4\x00\x00\x00\nIDATx\x9cc\x00\x01\x00"
            b"\x00\x05\x00\x01\r\n-\xb4\x00\x00\x00\x00IEND\xaeB`\x82"
        )
        with mock.patch.object(L, "ROOT_DIR", Path(_TMP.name) / "code_bundle"), mock.patch.object(
            L, "WAREHOUSE_DIR", outside
        ), mock.patch.object(L, "ICEBERG_DIR", outside / "iceberg"), mock.patch.object(
            L, "RAW_DIR", outside / "raw"
        ), mock.patch.object(L, "CATALOG_DB", outside / "catalog.db"), mock.patch.object(
            L, "INGEST_LOG_PATH", outside / "ingest_log.json"
        ), mock.patch.object(V, "extract_image_ocr", return_value=""):
            res = L.ingest_uploaded_file("sample.png", png_1x1)
        self.assertEqual(res["target_table"], "bronze.media_assets_raw")
        self.assertEqual(res["rows_extracted"], 1)

    def test_replace_mode_handles_none_keys(self):
        cat = L.get_catalog()
        first = pa.Table.from_pylist([{"k": "a", "v": 1}])
        L._write_iceberg_table(cat, "bronze.nullable_key", first, mode="replace", key="k")
        second = pa.Table.from_pylist([{"k": None, "v": 2}], schema=first.schema)
        L._write_iceberg_table(cat, "bronze.nullable_key", second, mode="replace", key="k")
        self.assertEqual(len(rows("bronze.nullable_key")), 2)

    def test_blob_sync_cross_instance_and_reset(self):
        import blob_sync

        remote: dict[str, bytes] = {}
        get_calls: list[str] = []

        def fake_put(pathname, data, *, content_type="application/octet-stream"):
            remote[pathname] = bytes(data)

        def fake_get(pathname, *, no_cache=False):
            get_calls.append(pathname)
            return remote.get(pathname)

        def fake_list(prefix):
            return sorted(k for k in remote if k.startswith(prefix))

        def fake_delete(paths):
            for p in paths:
                remote.pop(p, None)

        inst_a = Path(_TMP.name) / "inst_a"
        inst_b = Path(_TMP.name) / "inst_b"

        def point_to(base: Path):
            return mock.patch.multiple(
                L,
                WAREHOUSE_DIR=base,
                ICEBERG_DIR=base / "iceberg",
                RAW_DIR=base / "raw",
                CATALOG_DB=base / "catalog.db",
                INGEST_LOG_PATH=base / "ingest_log.json",
            ), mock.patch.multiple(
                V,
                WAREHOUSE_DIR=base,
                VECTOR_STORE_PATH=base / "vectors.parquet",
            )

        blob_sync.reset_local_state()
        p_a1, p_a2 = point_to(inst_a)
        with mock.patch.dict(L.os.environ, {"BLOB_READ_WRITE_TOKEN": "vercel_blob_rw_TESTSTORE_secret"}), mock.patch.object(
            blob_sync, "_blob_put", fake_put
        ), mock.patch.object(blob_sync, "_blob_get", fake_get), mock.patch.object(
            blob_sync, "_blob_list", fake_list
        ), mock.patch.object(blob_sync, "_blob_delete", fake_delete):
            with p_a1, p_a2:
                L.ingest_uploaded_file("data.csv", b"opd,nilai\nDinas A,100\nDinas B,200\n")
                L.promote_bronze_to_silver("bronze.data_raw")
                L.promote_silver_to_gold("silver.data_clean")
                with mock.patch.object(V, "_embed_chunks", lambda chunks: [
                    {"chunk_id": "1", "source": "gold.data_summary", "layer": "gold", "text": "Dinas A", "embedding": [1.0, 0.0]}
                ]):
                    V.index_table_to_vectors("gold.data_summary")

            # Instance B starts with empty local disk and pulls state pushed by Instance A.
            p_b1, p_b2 = point_to(inst_b)
            with p_b1, p_b2:
                get_calls.clear()
                self.assertTrue(blob_sync.pull_if_newer())
                self.assertEqual(
                    sorted(t["name"] for t in L.get_catalog_summary()["tables"]),
                    ["bronze.data_raw", "gold.data_summary", "silver.data_clean"],
                )
                self.assertEqual(V.get_vector_stats()["totalChunks"], 1)
                self.assertEqual(len(L.read_ingest_logs()), 1)

                # Warm container check: unchanged manifest skips downloading bundle tar.gz again.
                bundle_reads_before = sum(1 for p in get_calls if p.startswith("state/bundles/"))
                self.assertFalse(blob_sync.pull_if_newer())
                bundle_reads_after = sum(1 for p in get_calls if p.startswith("state/bundles/"))
                self.assertEqual(bundle_reads_before, bundle_reads_after)

            # Reset on Instance A marks manifest empty; Instance B wipes cleanly on pull.
            p_a1, p_a2 = point_to(inst_a)
            with p_a1, p_a2:
                L.reset_warehouse()
            p_b1, p_b2 = point_to(inst_b)
            with p_b1, p_b2:
                self.assertTrue(blob_sync.pull_if_newer())
                self.assertEqual(L.get_catalog_summary()["tables"], [])
                self.assertEqual(V.get_vector_stats()["totalChunks"], 0)

    def test_api_cache_control_no_store(self):
        from fastapi.testclient import TestClient
        import main

        client = TestClient(main.app)
        resp = client.get("/api/overview")
        self.assertEqual(resp.status_code, 200)
        self.assertIn("no-store", resp.headers.get("cache-control", ""))

    def test_sql_only_gold_tables_skipped_and_guarded(self):
        cat = L.get_catalog()
        L._write_iceberg_table(cat, "gold.apbd_opd_summary", pa.Table.from_pylist([{"nama_opd": "Dinas A", "alokasi_rp": 100}]))
        L._write_iceberg_table(cat, "gold.dq_anomaly_audit", pa.Table.from_pylist([{"nama_opd": "Dinas A", "dq_flag": "OVERBUDGET"}]))
        L._write_iceberg_table(cat, "gold.apbd_subkegiatan_summary", pa.Table.from_pylist([{"nama_opd": "Dinas A", "total_anggaran_rp": 100}]))

        fake_embed = lambda chunks: [
            {"chunk_id": f"c{i}", "source": c["source"], "layer": c["layer"], "text": c["text"], "embedding": [1.0, 0.0]}
            for i, c in enumerate(chunks)
        ]
        with mock.patch.object(V, "_embed_chunks", fake_embed):
            rebuilt = V.rebuild_all_vectors()
        self.assertEqual(rebuilt["tablesIndexed"], ["gold.apbd_opd_summary"])
        self.assertEqual(
            rebuilt["skippedSqlTables"],
            ["gold.apbd_subkegiatan_summary", "gold.dq_anomaly_audit"],
        )
        stats = V.get_vector_stats()
        self.assertEqual(
            set(stats["sqlOnlyTables"]),
            {"gold.apbd_subkegiatan_summary", "gold.dq_anomaly_audit", "gold.ebudgeting_curated"},
        )
        with self.assertRaisesRegex(ValueError, "SQL"):
            V.index_table_to_vectors("gold.apbd_subkegiatan_summary")


class GlossaryEngine(Base):
    def setUp(self):
        super().setUp()
        import glossary as G

        G.glossary_path().unlink(missing_ok=True)

    def tearDown(self):
        import glossary as G

        G.glossary_path().unlink(missing_ok=True)

    def test_glossary_default_crud_and_reset(self):
        import glossary as G

        default_g = G.load_glossary()
        self.assertTrue(default_g["strictJoinGuard"])
        self.assertGreaterEqual(len(default_g["relations"]), 3)
        self.assertGreaterEqual(len(default_g["terms"]), 4)

        rel_res = G.upsert_relation(
            {
                "leftTable": "gold.data_a",
                "leftColumn": "kode",
                "rightTable": "gold.data_b",
                "rightColumn": "kode_x",
                "relationType": "allow_join",
                "note": "Gabung berdasarkan kode.",
            }
        )
        rel_id = rel_res["relation"]["id"]
        self.assertEqual(G.load_glossary()["relations"][0]["id"], rel_id)

        term_res = G.upsert_term(
            {
                "term": "PAD Kota",
                "table": "gold.data_a",
                "column": "nilai",
                "definition": "Pendapatan asli daerah murni.",
                "doNotConfuseWith": "Belanja Bapenda",
            }
        )
        term_id = term_res["term"]["id"]
        self.assertIn("PAD Kota", G.format_glossary_for_prompt())

        G.delete_relation(rel_id)
        G.delete_term(term_id)
        self.assertEqual(len(G.load_glossary()["relations"]), len(default_g["relations"]))

        G.update_glossary_settings(False)
        self.assertFalse(G.load_glossary()["strictJoinGuard"])
        G.reset_glossary()
        self.assertTrue(G.load_glossary()["strictJoinGuard"])

    def test_glossary_strict_join_guard_blocks_unregistered_and_forbidden(self):
        import glossary as G

        # Registered default relation works cleanly
        G.validate_chat_sql_relations(
            "SELECT * FROM silver.monitoring_pekerjaan m JOIN silver.ebudgeting_rincian e ON m.kode_sub_kegiatan = e.kode_sub_kegiatan"
        )
        # Single-table query always works cleanly
        G.validate_chat_sql_relations("SELECT * FROM gold.apbd_opd_summary WHERE nama_opd = 'gold.fake_table'")

        # Unregistered pair blocked under strictJoinGuard=True
        with self.assertRaisesRegex(ValueError, "belum memiliki relasi resmi"):
            G.validate_chat_sql_relations(
                "SELECT * FROM gold.apbd_opd_summary a JOIN gold.custom_pendapatan b ON a.nama_opd = b.unit"
            )

        # Explicitly forbidden pair blocked even when strictJoinGuard=False
        G.update_glossary_settings(False)
        G.upsert_relation(
            {
                "leftTable": "gold.apbd_opd_summary",
                "rightTable": "gold.custom_pendapatan",
                "relationType": "forbid_join",
                "note": "Belanja vs pendapatan adalah sumber terpisah.",
            }
        )
        with self.assertRaisesRegex(ValueError, "Dilarang oleh Glossary"):
            G.validate_chat_sql_relations(
                "SELECT * FROM gold.apbd_opd_summary a JOIN gold.custom_pendapatan b ON a.nama_opd = b.unit"
            )

    def test_glossary_preserved_on_warehouse_reset(self):
        import glossary as G

        G.upsert_term(
            {
                "term": "Aturan Custom Reset",
                "definition": "Harus tetap ada walau warehouse dikosongkan.",
            }
        )
        L.reset_warehouse()
        loaded = G.load_glossary()
        self.assertTrue(any(t["term"] == "Aturan Custom Reset" for t in loaded["terms"]))

    def test_glossary_draft_validates_against_real_catalog(self):
        import glossary as G

        cat = L.get_catalog()
        L._write_iceberg_table(cat, "silver.tbl_a", pa.Table.from_pylist([{"kode_unit": "01"}]))
        L._write_iceberg_table(cat, "silver.tbl_b", pa.Table.from_pylist([{"kode_b": "01"}]))

        fake_reply = json.dumps(
            {
                "kind": "relation",
                "relation": {
                    "leftTable": "silver.tbl_a",
                    "leftColumn": "kode_unit",
                    "rightTable": "silver.tbl_b",
                    "rightColumn": "kolom_halusinasi",
                    "relationType": "compare_only",
                    "note": "Bandingkan per unit.",
                },
                "term": {},
                "warnings": [],
            }
        )
        with mock.patch.object(chatbot, "_get_llm_config", return_value=("k", ["m"])), mock.patch.object(
            chatbot, "_call_llm", return_value=({"choices": [{"message": {"content": fake_reply}}]}, "m")
        ):
            draft = G.draft_glossary_from_text("Hubungkan tbl_a dengan tbl_b")

        self.assertEqual(draft["kind"], "relation")
        self.assertEqual(draft["relation"]["leftColumn"], "kode_unit")
        self.assertEqual(draft["relation"]["rightColumn"], "")
        self.assertTrue(any("kolom_halusinasi" in w for w in draft["warnings"]))

    def test_glossary_api_endpoints(self):
        from fastapi.testclient import TestClient
        import main

        client = TestClient(main.app)
        g0 = client.get("/api/glossary")
        self.assertEqual(g0.status_code, 200)
        self.assertIn("relations", g0.json())

        r_add = client.post(
            "/api/glossary/terms",
            json={
                "term": "Tes API",
                "table": "",
                "column": "",
                "definition": "Definisi lewat endpoint.",
                "doNotConfuseWith": "Hal lain",
            },
        )
        self.assertEqual(r_add.status_code, 200)
        tid = r_add.json()["term"]["id"]

        r_set = client.put("/api/glossary/settings", json={"strictJoinGuard": False})
        self.assertEqual(r_set.status_code, 200)
        self.assertFalse(r_set.json()["glossary"]["strictJoinGuard"])

        r_del = client.delete(f"/api/glossary/terms/{tid}")
        self.assertEqual(r_del.status_code, 200)

        r_rst = client.post("/api/glossary/reset")
        self.assertEqual(r_rst.status_code, 200)
        self.assertTrue(r_rst.json()["glossary"]["strictJoinGuard"])


if __name__ == "__main__":
    unittest.main()
