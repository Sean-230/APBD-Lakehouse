"use client";

export interface SpeechRecognitionAlternativeLike {
  transcript: string;
  confidence: number;
}

export interface SpeechRecognitionResultLike {
  isFinal: boolean;
  length: number;
  [index: number]: SpeechRecognitionAlternativeLike;
}

export interface SpeechRecognitionResultListLike {
  length: number;
  [index: number]: SpeechRecognitionResultLike;
}

export interface SpeechRecognitionEventLike {
  resultIndex: number;
  results: SpeechRecognitionResultListLike;
}

export interface SpeechRecognitionErrorEventLike {
  error: string;
  message?: string;
}

export interface SpeechRecognitionLike {
  lang: string;
  continuous: boolean;
  interimResults: boolean;
  onstart: (() => void) | null;
  onresult: ((event: SpeechRecognitionEventLike) => void) | null;
  onerror: ((event: SpeechRecognitionErrorEventLike) => void) | null;
  onend: (() => void) | null;
  start: () => void;
  stop: () => void;
  abort: () => void;
}

type SpeechRecognitionCtor = new () => SpeechRecognitionLike;

interface SpeechWindow extends Window {
  SpeechRecognition?: SpeechRecognitionCtor;
  webkitSpeechRecognition?: SpeechRecognitionCtor;
}

export interface SpeakCallbacks {
  onStart?: () => void;
  onEnd?: () => void;
  onError?: () => void;
}

const EN_WORDS = new Set([
  "the",
  "is",
  "are",
  "and",
  "of",
  "to",
  "for",
  "budget",
  "total",
  "realization",
  "please",
  "which",
]);

const ID_WORDS = new Set([
  "yang",
  "dan",
  "di",
  "untuk",
  "dari",
  "anggaran",
  "dinas",
  "rp",
  "rupiah",
  "persen",
  "serapan",
  "adalah",
]);

let speakGeneration = 0;
// Holding a reference prevents Chromium from GC-ing utterances mid-playback before onend fires.
let activeUtterance: SpeechSynthesisUtterance | null = null;

export function getSpeechRecognitionCtor(): SpeechRecognitionCtor | null {
  if (typeof window === "undefined") return null;
  const w = window as SpeechWindow;
  return w.SpeechRecognition ?? w.webkitSpeechRecognition ?? null;
}

export function isSpeechRecognitionSupported(): boolean {
  return getSpeechRecognitionCtor() !== null;
}

export function isSpeechSynthesisSupported(): boolean {
  return (
    typeof window !== "undefined" &&
    "speechSynthesis" in window &&
    typeof SpeechSynthesisUtterance !== "undefined"
  );
}

/** Convert Markdown answers into clean, natural spoken text for TTS. */
export function prepareSpeechText(markdown: string): string {
  if (!markdown) return "";

  let text = markdown
    // Remove fenced code blocks completely so SQL/code is never read aloud.
    .replace(/```[\s\S]*?```/g, " ")
    // Replace Markdown links [Label](https://...) with just Label.
    .replace(/\[([^\]]+)\]\(https?:\/\/[^\s)]+\)/g, "$1")
    // Strip angle-bracket or bare URLs.
    .replace(/<https?:\/\/[^\s>]+>/g, " ")
    .replace(/https?:\/\/[^\s)\]]+/g, " ")
    // Remove Markdown table separator rows (| --- | --- |) and horizontal rules.
    .replace(/^\s*\|?[\s:-]+\|[\s|:-]*$/gm, " ")
    .replace(/^\s*(?:-{3,}|\*{3,}|_{3,})\s*$/gm, " ");

  // Turn table row pipes into pauses so table rows read naturally.
  text = text
    .split("\n")
    .map((line) => {
      const trimmed = line.trim();
      if (!trimmed) return "";
      if (trimmed.includes("|")) {
        return trimmed
          .replace(/^\||\|$/g, "")
          .split("|")
          .map((c) => c.trim())
          .filter(Boolean)
          .join(", ");
      }
      return trimmed
        .replace(/^#{1,6}\s+/, "")
        .replace(/^>\s?/, "")
        .replace(/^[-*•]\s+/, "")
        .replace(/^\d+\.\s+/, "");
    })
    .filter(Boolean)
    .join(". ");

  return text
    // Strip inline formatting (**bold**, *italic*, `code`).
    .replace(/\*\*(.*?)\*\*/g, "$1")
    .replace(/\*(.*?)\*/g, "$1")
    .replace(/`([^`]*)`/g, "$1")
    // Expand Indonesian currency & percentage notations for natural pronunciation.
    .replace(/Rp\.?\s*(\d+(?:[.,]\d+)*)\s*(?:Triliun|T)\b/gi, "$1 triliun rupiah")
    .replace(/Rp\.?\s*(\d+(?:[.,]\d+)*)\s*(?:Miliar|M)\b/gi, "$1 miliar rupiah")
    .replace(/Rp\.?\s*(\d+(?:[.,]\d+)*)\s*(?:Juta|jt)\b/gi, "$1 juta rupiah")
    .replace(/Rp\.?\s*(\d+(?:[.,]\d+)*)\s*(?:Ribu|rb)\b/gi, "$1 ribu rupiah")
    .replace(/Rp\.?\s*(\d+(?:[.,]\d+)*)\b/gi, "$1 rupiah")
    .replace(/(\d)%/g, "$1 persen")
    .replace(/\s*\.\s*\./g, ".")
    .replace(/\s+/g, " ")
    .trim();
}

/** Split text into <= maxLen chunks to avoid Chromium's ~15s silent cutoff on long utterances. */
export function splitSpeechChunks(text: string, maxLen = 220): string[] {
  const clean = text.replace(/\s+/g, " ").trim();
  if (!clean) return [];
  if (clean.length <= maxLen) return [clean];

  const sentences = clean
    .split(/(?<=[.!?;])\s+/)
    .map((s) => s.trim())
    .filter(Boolean);

  const chunks: string[] = [];
  let current = "";

  const pushPiece = (piece: string) => {
    if (!piece) return;
    if (piece.length <= maxLen) {
      if (!current) {
        current = piece;
      } else if (current.length + 1 + piece.length <= maxLen) {
        current = `${current} ${piece}`;
      } else {
        chunks.push(current);
        current = piece;
      }
      return;
    }

    if (current) {
      chunks.push(current);
      current = "";
    }

    const words = piece.split(/\s+/);
    for (const word of words) {
      if (word.length > maxLen) {
        if (current) {
          chunks.push(current);
          current = "";
        }
        for (let i = 0; i < word.length; i += maxLen) {
          chunks.push(word.slice(i, i + maxLen));
        }
      } else if (!current) {
        current = word;
      } else if (current.length + 1 + word.length <= maxLen) {
        current = `${current} ${word}`;
      } else {
        chunks.push(current);
        current = word;
      }
    }
  };

  for (const sentence of sentences) {
    if (sentence.length <= maxLen) {
      pushPiece(sentence);
    } else {
      const clauses = sentence
        .split(/(?<=,)\s+/)
        .map((c) => c.trim())
        .filter(Boolean);
      for (const clause of clauses) {
        pushPiece(clause);
      }
    }
  }

  if (current) chunks.push(current);
  return chunks;
}

export function detectSpeechLang(text: string): "id-ID" | "en-US" {
  const words = text.toLowerCase().match(/[a-z]+/g) ?? [];
  let en = 0;
  let id = 0;
  for (const w of words) {
    if (EN_WORDS.has(w)) en += 1;
    if (ID_WORDS.has(w)) id += 1;
  }
  return en >= 3 && en > id ? "en-US" : "id-ID";
}

export function pickVoice(lang: string): SpeechSynthesisVoice | null {
  if (!isSpeechSynthesisSupported()) return null;
  const voices = window.speechSynthesis.getVoices();
  if (voices.length === 0) return null;

  const lower = lang.toLowerCase();
  const base = lower.split("-")[0];

  return (
    voices.find((v) => v.lang.toLowerCase() === lower) ??
    voices.find((v) => v.lang.toLowerCase().startsWith(`${base}-`)) ??
    voices.find((v) => v.lang.toLowerCase() === base) ??
    null
  );
}

export function stopSpeaking(): void {
  speakGeneration += 1;
  activeUtterance = null;
  if (isSpeechSynthesisSupported()) {
    window.speechSynthesis.cancel();
  }
}

export function speakText(markdown: string, callbacks: SpeakCallbacks = {}): boolean {
  if (!isSpeechSynthesisSupported()) {
    callbacks.onEnd?.();
    return false;
  }

  const spoken = prepareSpeechText(markdown);
  const chunks = splitSpeechChunks(spoken, 220);
  if (chunks.length === 0) {
    callbacks.onEnd?.();
    return false;
  }

  const gen = ++speakGeneration;
  activeUtterance = null;
  window.speechSynthesis.cancel();

  const lang = detectSpeechLang(spoken);
  const voice = pickVoice(lang);
  let started = false;

  const speakIndex = (idx: number) => {
    if (gen !== speakGeneration) return;
    if (idx >= chunks.length) {
      activeUtterance = null;
      callbacks.onEnd?.();
      return;
    }

    const utterance = new SpeechSynthesisUtterance(chunks[idx]);
    utterance.lang = lang;
    utterance.rate = 1.0;
    if (voice) utterance.voice = voice;

    utterance.onstart = () => {
      if (gen !== speakGeneration) return;
      if (!started) {
        started = true;
        callbacks.onStart?.();
      }
    };

    utterance.onend = () => {
      if (gen !== speakGeneration) return;
      speakIndex(idx + 1);
    };

    utterance.onerror = () => {
      if (gen !== speakGeneration) return;
      activeUtterance = null;
      callbacks.onError?.();
    };

    activeUtterance = utterance;
    if (!started) {
      started = true;
      callbacks.onStart?.();
    }
    window.speechSynthesis.speak(utterance);
  };

  speakIndex(0);
  return true;
}

export function formatSpeechError(code: string): string {
  switch (code) {
    case "not-allowed":
    case "service-not-allowed":
      return "Izin mikrofon ditolak browser. Aktifkan izin mikrofon di pengaturan situs lalu coba lagi.";
    case "no-speech":
      return "Tidak ada suara yang terdeteksi. Coba bicara lebih dekat ke mikrofon.";
    case "audio-capture":
      return "Mikrofon tidak ditemukan atau sedang dipakai aplikasi lain.";
    case "network":
      return "Layanan transkripsi suara browser mengalami gangguan jaringan.";
    case "aborted":
      return "";
    default:
      return "Gagal merekam suara. Silakan coba lagi atau ketik pertanyaan langsung.";
  }
}
