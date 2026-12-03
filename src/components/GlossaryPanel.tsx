"use client";

import React, { useCallback, useEffect, useMemo, useState } from "react";
import {
  AlertTriangle,
  BookOpen,
  Link2,
  Loader2,
  Pencil,
  Play,
  RotateCcw,
  ShieldCheck,
  Sparkles,
  Trash2,
} from "lucide-react";
import { useLakehouse } from "@/components/LakehouseContext";
import {
  deleteGlossaryRelation,
  deleteGlossaryTerm,
  draftGlossaryFromText,
  fetchGlossary,
  resetGlossary,
  saveGlossaryRelation,
  saveGlossaryTerm,
  updateGlossarySettings,
  type CatalogTable,
  type GlossaryRelation,
  type GlossaryRelationType,
  type GlossaryResponse,
  type GlossaryTerm,
} from "@/lib/api";

interface GlossaryPanelProps {
  tables: CatalogTable[];
  onTestSql: (sql: string) => void;
}

const RELATION_LABELS: Record<
  GlossaryRelationType,
  { label: string; badgeClass: string; desc: string }
> = {
  compare_only: {
    label: "Boleh JOIN · Perbandingan",
    badgeClass: "bg-[#edf0f2] text-[#364149]",
    desc: "Boleh dicocokkan per key, dilarang menjumlahkan nominal antar sumber.",
  },
  allow_join: {
    label: "Boleh JOIN · Gabung Data",
    badgeClass: "bg-[#e3f2ed] text-[#125142]",
    desc: "Relasi resmi aktif untuk menggabungkan kedua tabel.",
  },
  forbid_join: {
    label: "Dilarang JOIN",
    badgeClass: "bg-[var(--pill-negative-bg)] text-[var(--pill-negative-ink)]",
    desc: "Melarang tegas AI menghubungkan atau men-JOIN dua tabel ini.",
  },
};

function quoteSqlTable(fullName: string): string {
  const parts = fullName.split(".", 2);
  if (parts.length !== 2) return fullName;
  const [ns, name] = parts;
  return /^[a-z_][a-z0-9_]*$/.test(name) ? fullName : `${ns}."${name}"`;
}

export function GlossaryPanel({ tables, onTestSql }: GlossaryPanelProps) {
  const { refreshTick } = useLakehouse();
  const [glossary, setGlossary] = useState<GlossaryResponse | null>(null);
  const [loading, setLoading] = useState(true);
  const [busy, setBusy] = useState(false);
  const [subTab, setSubTab] = useState<"relations" | "terms">("relations");
  const [notice, setNotice] = useState<{ type: "ok" | "err"; text: string } | null>(null);

  // AI Natural-Language Draft state
  const [draftInput, setDraftInput] = useState("");
  const [drafting, setDrafting] = useState(false);
  const [draftWarnings, setDraftWarnings] = useState<string[]>([]);

  // Structured Relation Form state
  const [editingRelId, setEditingRelId] = useState<string | null>(null);
  const [leftTable, setLeftTable] = useState("");
  const [leftColumn, setLeftColumn] = useState("");
  const [rightTable, setRightTable] = useState("");
  const [rightColumn, setRightColumn] = useState("");
  const [relationType, setRelationType] = useState<GlossaryRelationType>("compare_only");
  const [relNote, setRelNote] = useState("");

  // Structured Term Form state
  const [editingTermId, setEditingTermId] = useState<string | null>(null);
  const [termName, setTermName] = useState("");
  const [termTable, setTermTable] = useState("");
  const [termColumn, setTermColumn] = useState("");
  const [termDefinition, setTermDefinition] = useState("");
  const [termAvoid, setTermAvoid] = useState("");

  const load = useCallback(async () => {
    try {
      const data = await fetchGlossary();
      setGlossary(data);
    } catch (err) {
      setNotice({
        type: "err",
        text: err instanceof Error ? err.message : "Gagal memuat Glossary.",
      });
    } finally {
      setLoading(false);
    }
  }, []);

  useEffect(() => {
    load();
  }, [load, refreshTick]);

  const tableMap = useMemo(() => {
    const m = new Map<string, string[]>();
    tables.forEach((t) => m.set(t.name, t.columns.map((c) => c.name)));
    return m;
  }, [tables]);

  const tableOptions = useMemo(() => tables.map((t) => t.name), [tables]);

  const getColumnOptions = (tblName: string, currentCol: string) => {
    const cols = tableMap.get(tblName) ?? [];
    if (currentCol && !cols.includes(currentCol)) {
      return [currentCol, ...cols];
    }
    return cols;
  };

  const resetRelForm = () => {
    setEditingRelId(null);
    setLeftTable("");
    setLeftColumn("");
    setRightTable("");
    setRightColumn("");
    setRelationType("compare_only");
    setRelNote("");
  };

  const resetTermForm = () => {
    setEditingTermId(null);
    setTermName("");
    setTermTable("");
    setTermColumn("");
    setTermDefinition("");
    setTermAvoid("");
  };

  const handleToggleStrict = async () => {
    if (!glossary || busy) return;
    setBusy(true);
    setNotice(null);
    try {
      const res = await updateGlossarySettings(!glossary.strictJoinGuard);
      setGlossary(res.glossary);
      setNotice({
        type: "ok",
        text: res.glossary.strictJoinGuard
          ? "Whitelist JOIN Ketat diaktifkan: Chatbot dilarang men-JOIN tabel tanpa relasi resmi."
          : "Whitelist JOIN Ketat dimatikan: Hanya pasangan Dilarang JOIN yang diblokir.",
      });
    } catch (err) {
      setNotice({ type: "err", text: err instanceof Error ? err.message : "Gagal memperbarui aturan." });
    } finally {
      setBusy(false);
    }
  };

  const handleResetDefault = async () => {
    if (busy) return;
    if (!window.confirm("Kembalikan seluruh Glossary & Relasi ke bawaan default APBD Surabaya?")) {
      return;
    }
    setBusy(true);
    setNotice(null);
    try {
      const res = await resetGlossary();
      setGlossary(res.glossary);
      resetRelForm();
      resetTermForm();
      setDraftWarnings([]);
      setNotice({ type: "ok", text: "Glossary dikembalikan ke aturan bawaan." });
    } catch (err) {
      setNotice({ type: "err", text: err instanceof Error ? err.message : "Gagal reset Glossary." });
    } finally {
      setBusy(false);
    }
  };

  const handleAiDraft = async (e: React.FormEvent) => {
    e.preventDefault();
    if (!draftInput.trim() || drafting) return;
    setDrafting(true);
    setNotice(null);
    setDraftWarnings([]);
    try {
      const res = await draftGlossaryFromText(draftInput.trim());
      setDraftWarnings(res.warnings || []);
      if (res.kind === "relation") {
        setSubTab("relations");
        setEditingRelId(null);
        setLeftTable(res.relation.leftTable);
        setLeftColumn(res.relation.leftColumn);
        setRightTable(res.relation.rightTable);
        setRightColumn(res.relation.rightColumn);
        setRelationType(res.relation.relationType);
        setRelNote(res.relation.note);
      } else {
        setSubTab("terms");
        setEditingTermId(null);
        setTermName(res.term.term);
        setTermTable(res.term.table);
        setTermColumn(res.term.column);
        setTermDefinition(res.term.definition);
        setTermAvoid(res.term.doNotConfuseWith);
      }
      setNotice({
        type: "ok",
        text: `Draft ${res.kind === "relation" ? "Relasi Tabel" : "Istilah Glossary"} siap direview pada formulir di bawah. Periksa tabel/kolom lalu klik Simpan.`,
      });
    } catch (err) {
      setNotice({
        type: "err",
        text: err instanceof Error ? err.message : "Gagal membuat draft dengan AI.",
      });
    } finally {
      setDrafting(false);
    }
  };

  const handleSaveRelation = async (e: React.FormEvent) => {
    e.preventDefault();
    if (busy) return;
    setBusy(true);
    setNotice(null);
    try {
      const res = await saveGlossaryRelation({
        id: editingRelId ?? undefined,
        leftTable,
        leftColumn,
        rightTable,
        rightColumn,
        relationType,
        note: relNote,
      });
      setGlossary(res.glossary);
      setNotice({
        type: "ok",
        text: editingRelId
          ? "Relasi tabel berhasil diperbarui."
          : `Relasi ${leftTable} ↔ ${rightTable} disimpan ke Glossary AI.`,
      });
      resetRelForm();
      setDraftWarnings([]);
    } catch (err) {
      setNotice({ type: "err", text: err instanceof Error ? err.message : "Gagal menyimpan relasi." });
    } finally {
      setBusy(false);
    }
  };

  const handleDeleteRelation = async (rel: GlossaryRelation) => {
    if (busy) return;
    if (!window.confirm(`Hapus relasi ${rel.leftTable} ↔ ${rel.rightTable}?`)) return;
    setBusy(true);
    setNotice(null);
    try {
      const res = await deleteGlossaryRelation(rel.id);
      setGlossary(res.glossary);
      if (editingRelId === rel.id) resetRelForm();
      setNotice({ type: "ok", text: "Relasi dihapus dari Glossary." });
    } catch (err) {
      setNotice({ type: "err", text: err instanceof Error ? err.message : "Gagal menghapus relasi." });
    } finally {
      setBusy(false);
    }
  };

  const handleSaveTerm = async (e: React.FormEvent) => {
    e.preventDefault();
    if (busy) return;
    setBusy(true);
    setNotice(null);
    try {
      const res = await saveGlossaryTerm({
        id: editingTermId ?? undefined,
        term: termName,
        table: termTable,
        column: termColumn,
        definition: termDefinition,
        doNotConfuseWith: termAvoid,
      });
      setGlossary(res.glossary);
      setNotice({
        type: "ok",
        text: editingTermId
          ? `Istilah "${termName}" diperbarui.`
          : `Istilah "${termName}" ditambahkan ke Glossary AI.`,
      });
      resetTermForm();
      setDraftWarnings([]);
    } catch (err) {
      setNotice({ type: "err", text: err instanceof Error ? err.message : "Gagal menyimpan istilah." });
    } finally {
      setBusy(false);
    }
  };

  const handleDeleteTerm = async (t: GlossaryTerm) => {
    if (busy) return;
    if (!window.confirm(`Hapus istilah "${t.term}" dari Glossary?`)) return;
    setBusy(true);
    setNotice(null);
    try {
      const res = await deleteGlossaryTerm(t.id);
      setGlossary(res.glossary);
      if (editingTermId === t.id) resetTermForm();
      setNotice({ type: "ok", text: `Istilah "${t.term}" dihapus.` });
    } catch (err) {
      setNotice({ type: "err", text: err instanceof Error ? err.message : "Gagal menghapus istilah." });
    } finally {
      setBusy(false);
    }
  };

  const buildSampleJoinSql = (rel: GlossaryRelation) => {
    const leftRef = quoteSqlTable(rel.leftTable);
    const rightRef = quoteSqlTable(rel.rightTable);
    return `SELECT a."${rel.leftColumn}", COUNT(*) AS cocok_baris
FROM ${leftRef} a
JOIN ${rightRef} b
  ON a."${rel.leftColumn}" = b."${rel.rightColumn}"
GROUP BY 1
LIMIT 15;`;
  };

  const renderTableSelect = (
    value: string,
    onChange: (nextTable: string) => void,
    placeholder: string
  ) => {
    const opts = value && !tableOptions.includes(value) ? [value, ...tableOptions] : tableOptions;
    return (
      <select
        value={value}
        onChange={(e) => onChange(e.target.value)}
        className="h-9 px-2.5 rounded-md border border-[var(--control)] bg-white font-mono-code text-[12px] text-[var(--text)]"
      >
        <option value="">{placeholder}</option>
        {opts.map((name) => (
          <option key={name} value={name}>
            {name}
            {!tableMap.has(name) ? " (belum diunggah)" : ""}
          </option>
        ))}
      </select>
    );
  };

  const renderColumnSelect = (
    tblName: string,
    value: string,
    onChange: (nextCol: string) => void,
    placeholder: string,
    disabled = false
  ) => {
    const cols = getColumnOptions(tblName, value);
    return (
      <select
        value={value}
        disabled={disabled || !tblName}
        onChange={(e) => onChange(e.target.value)}
        className="h-9 px-2.5 rounded-md border border-[var(--control)] bg-white font-mono-code text-[12px] text-[var(--text)] disabled:bg-[var(--ground)] disabled:text-[var(--faint)]"
      >
        <option value="">{!tblName ? "Pilih tabel dulu..." : placeholder}</option>
        {cols.map((col) => (
          <option key={col} value={col}>
            {col}
          </option>
        ))}
      </select>
    );
  };

  if (loading && !glossary) {
    return (
      <section className="bg-white border border-[var(--border)] rounded-lg p-6 text-[13px] text-[var(--faint)]">
        Memuat Glossary &amp; Relasi Data...
      </section>
    );
  }

  return (
    <div className="flex flex-col gap-5">
      {/* Top Guard & Settings Strip */}
      <section className="bg-[var(--ground)] border border-[var(--border)] rounded-lg p-4 flex flex-col lg:flex-row lg:items-center justify-between gap-3">
        <div className="flex items-start gap-2.5">
          <ShieldCheck className="w-5 h-5 text-[var(--accent)] shrink-0 mt-0.5" />
          <div>
            <div className="text-[14px] font-semibold text-[var(--text)]">
              Anti-Halusinasi AI: Whitelist Relasi &amp; Glossary Konteks
            </div>
            <p className="text-[12px] text-[var(--muted)] mt-0.5">
              {glossary?.strictJoinGuard
                ? "Mode Ketat AKTIF — Chatbot AI dilarang mengasumsikan atau men-JOIN dua tabel yang tidak terdaftar di daftar Relasi."
                : "Mode Ketat NONAKTIF — Chatbot AI hanya memblokir pasangan berstatus Dilarang JOIN."}
            </p>
          </div>
        </div>
        <div className="flex flex-wrap items-center gap-2 shrink-0">
          <button
            type="button"
            disabled={busy || !glossary}
            onClick={handleToggleStrict}
            aria-pressed={Boolean(glossary?.strictJoinGuard)}
            className={`h-8 px-3 rounded-md border text-[12px] font-medium cursor-pointer transition-colors disabled:opacity-50 ${
              glossary?.strictJoinGuard
                ? "border-[#b7e4c7] bg-[#f2f8f6] text-[#125142] hover:bg-[#e3f2ed]"
                : "border-[var(--control)] bg-white text-[var(--text)] hover:bg-[var(--raised)]"
            }`}
          >
            {glossary?.strictJoinGuard ? "Whitelist JOIN Ketat: Aktif" : "Whitelist JOIN Ketat: Nonaktif"}
          </button>
          <button
            type="button"
            disabled={busy}
            onClick={handleResetDefault}
            className="inline-flex items-center gap-1.5 h-8 px-3 rounded-md border border-[var(--control)] bg-white text-[12px] font-medium text-[var(--muted)] hover:text-[var(--text)] hover:bg-[var(--raised)] cursor-pointer disabled:opacity-50"
          >
            <RotateCcw className="w-3.5 h-3.5" />
            <span>Reset ke Bawaan</span>
          </button>
        </div>
      </section>

      {notice && (
        <div
          className={`rounded-md border px-3.5 py-2.5 text-[13px] ${
            notice.type === "ok"
              ? "bg-[var(--pill-positive-bg)] border-[#b7e4c7] text-[var(--pill-positive-ink)]"
              : "bg-[var(--pill-negative-bg)] border-[#f5c2c0] text-[var(--pill-negative-ink)]"
          }`}
        >
          {notice.text}
        </div>
      )}

      {/* AI Natural Language Draft Box */}
      <section className="bg-white border border-[var(--border)] rounded-lg p-5">
        <div className="flex items-center gap-2 mb-1">
          <Sparkles className="w-4 h-4 text-[var(--accent)]" />
          <h2 className="text-[15px] font-semibold">Buat Draft dengan Bahasa Sehari-hari</h2>
        </div>
        <p className="text-[13px] text-[var(--muted)] mb-3">
          Tulis relasi tabel/kolom atau konteks aturan bisnis (AI akan mengisi form di bawah untuk Anda review sebelum disimpan).
        </p>
        <form onSubmit={handleAiDraft} className="flex flex-col sm:flex-row gap-2">
          <input
            type="text"
            maxLength={1500}
            value={draftInput}
            onChange={(e) => setDraftInput(e.target.value)}
            placeholder='Contoh: "Tabel ebudgeting kolom kode_sub_kegiatan berelasi dengan monitoring kolom kode_sub_kegiatan hanya untuk perbandingan"'
            className="flex-1 h-9 px-3 rounded-md border border-[var(--control)] bg-[var(--ground)] text-[13px] text-[var(--text)] focus:outline-none focus:border-[var(--accent)]"
          />
          <button
            type="submit"
            disabled={drafting || !draftInput.trim()}
            className="inline-flex items-center justify-center gap-1.5 h-9 px-4 rounded-md bg-[var(--accent)] text-white text-[13px] font-medium hover:opacity-90 disabled:opacity-50 cursor-pointer shrink-0"
          >
            {drafting ? <Loader2 className="w-3.5 h-3.5 animate-spin" /> : <Sparkles className="w-3.5 h-3.5" />}
            <span>{drafting ? "Menyusun..." : "Buat Draft dengan AI"}</span>
          </button>
        </form>

        {draftWarnings.length > 0 && (
          <div className="mt-3 rounded-md border border-[#f3d69b] bg-[var(--pill-warning-bg)] px-3.5 py-2.5 text-[12px] text-[var(--pill-warning-ink)] flex items-start gap-2">
            <AlertTriangle className="w-4 h-4 shrink-0 mt-0.5" />
            <ul className="list-disc pl-4 space-y-0.5">
              {draftWarnings.map((w, idx) => (
                <li key={idx}>{w}</li>
              ))}
            </ul>
          </div>
        )}
      </section>

      {/* Sub-Tabs: Relations vs Business Terms */}
      <div className="flex items-center gap-5 border-b border-[var(--border)]" role="tablist">
        <button
          type="button"
          role="tab"
          aria-selected={subTab === "relations"}
          onClick={() => setSubTab("relations")}
          className={`pb-2.5 pt-1 -mb-px text-[14px] font-medium border-b-2 inline-flex items-center gap-1.5 cursor-pointer ${
            subTab === "relations"
              ? "border-[var(--accent)] text-[var(--text)]"
              : "border-transparent text-[var(--muted)] hover:text-[var(--text)]"
          }`}
        >
          <Link2 className="w-3.5 h-3.5" />
          <span>Relasi Antar Tabel ({glossary?.relations.length ?? 0})</span>
        </button>
        <button
          type="button"
          role="tab"
          aria-selected={subTab === "terms"}
          onClick={() => setSubTab("terms")}
          className={`pb-2.5 pt-1 -mb-px text-[14px] font-medium border-b-2 inline-flex items-center gap-1.5 cursor-pointer ${
            subTab === "terms"
              ? "border-[var(--accent)] text-[var(--text)]"
              : "border-transparent text-[var(--muted)] hover:text-[var(--text)]"
          }`}
        >
          <BookOpen className="w-3.5 h-3.5" />
          <span>Kamus Istilah &amp; Konteks ({glossary?.terms.length ?? 0})</span>
        </button>
      </div>

      {subTab === "relations" ? (
        <div className="grid grid-cols-1 lg:grid-cols-12 gap-5 items-start">
          {/* Form Tambah / Edit Relasi */}
          <section className="lg:col-span-5 bg-white border border-[var(--border)] rounded-lg p-5">
            <h3 className="text-[15px] font-semibold mb-3">
              {editingRelId ? "Edit Relasi Tabel" : "Tambah Relasi Tabel & Kolom"}
            </h3>
            <form onSubmit={handleSaveRelation} className="flex flex-col gap-3">
              <div className="flex flex-col gap-1">
                <label className="text-[12px] font-medium text-[var(--muted)]">Tabel A</label>
                {renderTableSelect(
                  leftTable,
                  (next) => {
                    setLeftTable(next);
                    setLeftColumn("");
                  },
                  "Pilih Tabel A..."
                )}
              </div>

              <div className="flex flex-col gap-1">
                <label className="text-[12px] font-medium text-[var(--muted)]">Kolom A</label>
                {renderColumnSelect(
                  leftTable,
                  leftColumn,
                  setLeftColumn,
                  relationType === "forbid_join" ? "Opsional untuk Dilarang JOIN..." : "Pilih Kolom A..."
                )}
              </div>

              <div className="flex flex-col gap-1">
                <label className="text-[12px] font-medium text-[var(--muted)]">Status Relasi</label>
                <select
                  value={relationType}
                  onChange={(e) => setRelationType(e.target.value as GlossaryRelationType)}
                  className="h-9 px-2.5 rounded-md border border-[var(--control)] bg-white text-[13px] text-[var(--text)]"
                >
                  {(Object.keys(RELATION_LABELS) as GlossaryRelationType[]).map((k) => (
                    <option key={k} value={k}>
                      {RELATION_LABELS[k].label}
                    </option>
                  ))}
                </select>
                <span className="text-[11px] text-[var(--faint)]">
                  {RELATION_LABELS[relationType].desc}
                </span>
              </div>

              <div className="flex flex-col gap-1">
                <label className="text-[12px] font-medium text-[var(--muted)]">Tabel B</label>
                {renderTableSelect(
                  rightTable,
                  (next) => {
                    setRightTable(next);
                    setRightColumn("");
                  },
                  "Pilih Tabel B..."
                )}
              </div>

              <div className="flex flex-col gap-1">
                <label className="text-[12px] font-medium text-[var(--muted)]">Kolom B</label>
                {renderColumnSelect(
                  rightTable,
                  rightColumn,
                  setRightColumn,
                  relationType === "forbid_join" ? "Opsional untuk Dilarang JOIN..." : "Pilih Kolom B..."
                )}
              </div>

              <div className="flex flex-col gap-1">
                <label className="text-[12px] font-medium text-[var(--muted)]">
                  Catatan / Batasan untuk AI
                </label>
                <textarea
                  rows={3}
                  value={relNote}
                  onChange={(e) => setRelNote(e.target.value)}
                  placeholder="Jelaskan cara menggabungkan dan hal yang dilarang (mis: jangan menjumlahkan nominal kedua sumber)."
                  className="p-2.5 rounded-md border border-[var(--control)] bg-[var(--ground)] text-[13px] text-[var(--text)] focus:outline-none focus:border-[var(--accent)]"
                />
              </div>

              <div className="flex items-center gap-2 pt-1">
                <button
                  type="submit"
                  disabled={busy}
                  className="h-9 px-4 rounded-md bg-[var(--primary)] text-[var(--primary-ink)] text-[13px] font-medium hover:bg-[#2a2d30] disabled:opacity-50 cursor-pointer"
                >
                  {editingRelId ? "Simpan Perubahan" : "Simpan Relasi"}
                </button>
                {editingRelId && (
                  <button
                    type="button"
                    onClick={resetRelForm}
                    className="h-9 px-3 rounded-md border border-[var(--control)] bg-white text-[13px] text-[var(--muted)] hover:text-[var(--text)] cursor-pointer"
                  >
                    Batal
                  </button>
                )}
              </div>
            </form>
          </section>

          {/* Daftar Relasi */}
          <section className="lg:col-span-7 bg-white border border-[var(--border)] rounded-lg p-5 flex flex-col gap-3">
            <h3 className="text-[15px] font-semibold">Daftar Relasi Terdaftar</h3>
            {!glossary || glossary.relations.length === 0 ? (
              <p className="text-[13px] text-[var(--faint)]">
                Belum ada relasi terdaftar. Semua tabel diperlakukan terpisah oleh Chatbot AI.
              </p>
            ) : (
              glossary.relations.map((rel) => {
                const meta = RELATION_LABELS[rel.relationType];
                const canTest =
                  rel.relationType !== "forbid_join" &&
                  Boolean(rel.leftColumn) &&
                  Boolean(rel.rightColumn) &&
                  tableMap.has(rel.leftTable) &&
                  tableMap.has(rel.rightTable);
                return (
                  <div
                    key={rel.id}
                    className="border border-[var(--rule)] rounded-lg p-3.5 flex flex-col gap-2 bg-[var(--ground)]/40"
                  >
                    <div className="flex flex-wrap items-center justify-between gap-2">
                      <span className={`text-[11px] font-medium px-2 py-0.5 rounded ${meta.badgeClass}`}>
                        {meta.label}
                      </span>
                      <div className="flex items-center gap-1.5">
                        {canTest && (
                          <button
                            type="button"
                            onClick={() => onTestSql(buildSampleJoinSql(rel))}
                            className="inline-flex items-center gap-1 h-7 px-2 rounded border border-[var(--control)] bg-white text-[11px] font-medium text-[var(--accent)] hover:border-[var(--accent)] cursor-pointer"
                            title="Masukkan query contoh JOIN ke SQL Editor"
                          >
                            <Play className="w-3 h-3" />
                            <span>Uji di SQL Editor</span>
                          </button>
                        )}
                        <button
                          type="button"
                          onClick={() => {
                            setEditingRelId(rel.id);
                            setLeftTable(rel.leftTable);
                            setLeftColumn(rel.leftColumn);
                            setRightTable(rel.rightTable);
                            setRightColumn(rel.rightColumn);
                            setRelationType(rel.relationType);
                            setRelNote(rel.note);
                          }}
                          className="p-1.5 rounded text-[var(--muted)] hover:bg-[var(--raised)] cursor-pointer"
                          title="Edit relasi"
                        >
                          <Pencil className="w-3.5 h-3.5" />
                        </button>
                        <button
                          type="button"
                          disabled={busy}
                          onClick={() => handleDeleteRelation(rel)}
                          className="p-1.5 rounded text-[var(--muted)] hover:text-[var(--negative)] hover:bg-[var(--pill-negative-bg)] cursor-pointer"
                          title="Hapus relasi"
                        >
                          <Trash2 className="w-3.5 h-3.5" />
                        </button>
                      </div>
                    </div>

                    <div className="font-mono-code text-[12px] text-[var(--text)] flex flex-wrap items-center gap-1.5">
                      <span className="bg-white border border-[var(--border)] px-2 py-0.5 rounded">
                        {rel.leftTable}
                        {rel.leftColumn ? `.${rel.leftColumn}` : ""}
                      </span>
                      <span className="text-[var(--faint)]">↔</span>
                      <span className="bg-white border border-[var(--border)] px-2 py-0.5 rounded">
                        {rel.rightTable}
                        {rel.rightColumn ? `.${rel.rightColumn}` : ""}
                      </span>
                    </div>

                    {rel.note && (
                      <p className="text-[12px] text-[var(--muted)] leading-relaxed">{rel.note}</p>
                    )}
                  </div>
                );
              })
            )}
          </section>
        </div>
      ) : (
        <div className="grid grid-cols-1 lg:grid-cols-12 gap-5 items-start">
          {/* Form Tambah / Edit Istilah */}
          <section className="lg:col-span-5 bg-white border border-[var(--border)] rounded-lg p-5">
            <h3 className="text-[15px] font-semibold mb-3">
              {editingTermId ? "Edit Istilah & Konteks" : "Tambah Istilah / Parameter Bisnis"}
            </h3>
            <form onSubmit={handleSaveTerm} className="flex flex-col gap-3">
              <div className="flex flex-col gap-1">
                <label className="text-[12px] font-medium text-[var(--muted)]">Istilah / Parameter</label>
                <input
                  type="text"
                  required
                  value={termName}
                  onChange={(e) => setTermName(e.target.value)}
                  placeholder="Contoh: Realisasi / Pendapatan / Target PAD"
                  className="h-9 px-3 rounded-md border border-[var(--control)] bg-white text-[13px] text-[var(--text)]"
                />
              </div>

              <div className="flex flex-col gap-1">
                <label className="text-[12px] font-medium text-[var(--muted)]">
                  Tabel Rujukan (Opsional)
                </label>
                {renderTableSelect(
                  termTable,
                  (next) => {
                    setTermTable(next);
                    setTermColumn("");
                  },
                  "Umum / tidak terikat tabel tertentu"
                )}
              </div>

              <div className="flex flex-col gap-1">
                <label className="text-[12px] font-medium text-[var(--muted)]">
                  Kolom Rujukan (Opsional)
                </label>
                {renderColumnSelect(termTable, termColumn, setTermColumn, "Semua kolom / umum")}
              </div>

              <div className="flex flex-col gap-1">
                <label className="text-[12px] font-medium text-[var(--muted)]">
                  Definisi &amp; Penjelasan Konteks AI
                </label>
                <textarea
                  rows={3}
                  required
                  value={termDefinition}
                  onChange={(e) => setTermDefinition(e.target.value)}
                  placeholder="Jelaskan arti pasti istilah/kolom ini dan kapan harus dipakai AI..."
                  className="p-2.5 rounded-md border border-[var(--control)] bg-[var(--ground)] text-[13px] text-[var(--text)] focus:outline-none focus:border-[var(--accent)]"
                />
              </div>

              <div className="flex flex-col gap-1">
                <label className="text-[12px] font-medium text-[var(--muted)]">
                  Larangan Asumsi (&ldquo;Jangan disamakan dengan...&rdquo;)
                </label>
                <input
                  type="text"
                  value={termAvoid}
                  onChange={(e) => setTermAvoid(e.target.value)}
                  placeholder="Contoh: Jangan disamakan dengan realisasi fisik (%)"
                  className="h-9 px-3 rounded-md border border-[var(--control)] bg-white text-[13px] text-[var(--text)]"
                />
              </div>

              <div className="flex items-center gap-2 pt-1">
                <button
                  type="submit"
                  disabled={busy}
                  className="h-9 px-4 rounded-md bg-[var(--primary)] text-[var(--primary-ink)] text-[13px] font-medium hover:bg-[#2a2d30] disabled:opacity-50 cursor-pointer"
                >
                  {editingTermId ? "Simpan Perubahan" : "Simpan Istilah"}
                </button>
                {editingTermId && (
                  <button
                    type="button"
                    onClick={resetTermForm}
                    className="h-9 px-3 rounded-md border border-[var(--control)] bg-white text-[13px] text-[var(--muted)] hover:text-[var(--text)] cursor-pointer"
                  >
                    Batal
                  </button>
                )}
              </div>
            </form>
          </section>

          {/* Daftar Istilah */}
          <section className="lg:col-span-7 bg-white border border-[var(--border)] rounded-lg p-5 flex flex-col gap-3">
            <h3 className="text-[15px] font-semibold">Daftar Istilah &amp; Parameter Aktif</h3>
            {!glossary || glossary.terms.length === 0 ? (
              <p className="text-[13px] text-[var(--faint)]">Belum ada istilah glossary tercatat.</p>
            ) : (
              glossary.terms.map((t) => (
                <div
                  key={t.id}
                  className="border border-[var(--rule)] rounded-lg p-3.5 flex flex-col gap-1.5 bg-[var(--ground)]/40"
                >
                  <div className="flex items-start justify-between gap-2">
                    <div className="flex flex-wrap items-center gap-2">
                      <span className="text-[14px] font-semibold text-[var(--text)]">{t.term}</span>
                      {t.table && (
                        <span className="font-mono-code text-[11px] px-2 py-0.5 rounded bg-white border border-[var(--border)] text-[var(--muted)]">
                          {t.table}
                          {t.column ? `.${t.column}` : ""}
                        </span>
                      )}
                    </div>
                    <div className="flex items-center gap-1 shrink-0">
                      <button
                        type="button"
                        onClick={() => {
                          setEditingTermId(t.id);
                          setTermName(t.term);
                          setTermTable(t.table);
                          setTermColumn(t.column);
                          setTermDefinition(t.definition);
                          setTermAvoid(t.doNotConfuseWith);
                        }}
                        className="p-1.5 rounded text-[var(--muted)] hover:bg-[var(--raised)] cursor-pointer"
                        title="Edit istilah"
                      >
                        <Pencil className="w-3.5 h-3.5" />
                      </button>
                      <button
                        type="button"
                        disabled={busy}
                        onClick={() => handleDeleteTerm(t)}
                        className="p-1.5 rounded text-[var(--muted)] hover:text-[var(--negative)] hover:bg-[var(--pill-negative-bg)] cursor-pointer"
                        title="Hapus istilah"
                      >
                        <Trash2 className="w-3.5 h-3.5" />
                      </button>
                    </div>
                  </div>
                  <p className="text-[13px] text-[var(--muted)] leading-relaxed">{t.definition}</p>
                  {t.doNotConfuseWith && (
                    <div className="text-[12px] text-[var(--pill-negative-ink)] bg-[var(--pill-negative-bg)] rounded px-2.5 py-1 w-fit">
                      Jangan disamakan dengan: {t.doNotConfuseWith}
                    </div>
                  )}
                </div>
              ))
            )}
          </section>
        </div>
      )}
    </div>
  );
}
