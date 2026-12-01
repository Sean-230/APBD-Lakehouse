"use client";

import React, { useCallback, useEffect, useRef, useState } from "react";
import { Check, Copy, Mic, MicOff, RotateCcw, Send, Sparkles, Square, Volume2, VolumeX } from "lucide-react";
import { sendChatMessage } from "@/lib/api";
import {
  formatSpeechError,
  getSpeechRecognitionCtor,
  isSpeechRecognitionSupported,
  isSpeechSynthesisSupported,
  speakText,
  stopSpeaking,
  type SpeechRecognitionLike,
} from "@/lib/voice";

const VOICE_STORAGE_KEY = "suralake_voice_output";

interface ChatMessage {
  id: string;
  role: "user" | "assistant";
  content: string;
  error?: boolean;
  retry?: string;
}

// PRD F1: clicking a card sends its title as the question.
const STARTER_PROMPTS = [
  { title: "Anggaran", hint: "Alokasi dan realisasi per Perangkat Daerah dan sub kegiatan." },
  { title: "Pendapatan", hint: "Ketersediaan data pendapatan daerah." },
  {
    title: "Anggaran dan realisasinya per kecamatan",
    hint: "Total alokasi, realisasi, dan persentase tiap kecamatan.",
  },
  {
    title: "Analisa kebutuhan untuk periode berikutnya",
    hint: "Analisis indikatif dari penyerapan anggaran, bukan keputusan resmi.",
  },
];

const CHAT_TIMEOUT_MS = 150_000;

function formatUrlLabel(url: string): string {
  try {
    const parsed = new URL(url);
    const lastSeg = parsed.pathname.split("/").pop() || "";
    try {
      return decodeURIComponent(lastSeg) || parsed.hostname;
    } catch {
      return lastSeg || parsed.hostname;
    }
  } catch {
    return url;
  }
}

/** Lightweight safe formatter for assistant markdown (bold, italic, inline code, links, lists, rules, tables). */
function MessageBody({ text }: { text: string }) {
  const lines = text.split("\n");
  const blocks: React.ReactNode[] = [];
  let i = 0;

  const renderInline = (line: string, keyPrefix: string, depth = 0): React.ReactNode => {
    const parts = line.split(
      /(\[[^\]]+\]\(https?:\/\/[^\s)]+\)|<https?:\/\/[^\s>]+>|https?:\/\/[^\s<>|)]*[^\s<>|).,;:!?]|\*\*(?:(?!\*\*).)+\*\*|`[^`]+`|\*[^*\s](?:[^*]*[^*\s])?\*)/g
    );
    return parts.map((part, idx) => {
      // Links: [label](url), <url> or a bare url. Only http(s) can match, so javascript: links never render.
      const md = part.match(/^\[([^\]]+)\]\((https?:\/\/[^\s)]+)\)$/);
      const url = md ? md[2] : part.match(/^<?(https?:\/\/[^\s>]+)>?$/)?.[1];
      if (url) {
        return (
          <a
            key={`${keyPrefix}-${idx}`}
            href={url}
            target="_blank"
            rel="noopener noreferrer"
            title={url}
            className="text-[var(--accent)] font-medium underline underline-offset-2 break-all hover:opacity-80"
          >
            {md ? md[1] : formatUrlLabel(url)}
          </a>
        );
      }
      if (part.length > 4 && part.startsWith("**") && part.endsWith("**")) {
        const inner = part.slice(2, -2);
        return (
          <strong key={`${keyPrefix}-${idx}`} className="font-semibold text-[var(--text)]">
            {depth < 3 ? renderInline(inner, `${keyPrefix}-${idx}-b`, depth + 1) : inner}
          </strong>
        );
      }
      if (part.length > 2 && part.startsWith("`") && part.endsWith("`")) {
        return (
          <code
            key={`${keyPrefix}-${idx}`}
            className="font-mono-code text-[12px] px-1 py-0.5 rounded bg-[var(--ground)] border border-[var(--border)]"
          >
            {part.slice(1, -1)}
          </code>
        );
      }
      if (part.length > 2 && part.startsWith("*") && part.endsWith("*")) {
        const inner = part.slice(1, -1);
        return (
          <em key={`${keyPrefix}-${idx}`}>
            {depth < 3 ? renderInline(inner, `${keyPrefix}-${idx}-i`, depth + 1) : inner}
          </em>
        );
      }
      return <React.Fragment key={`${keyPrefix}-${idx}`}>{part}</React.Fragment>;
    });
  };

  while (i < lines.length) {
    const line = lines[i].trimEnd();

    // Markdown table block
    if (line.trim().startsWith("|") && /^\s*\|?\s*:?-+:?\s*\|/.test(lines[i + 1] ?? "")) {
      const headerCells = line
        .trim()
        .replace(/^\||\|$/g, "")
        .split("|")
        .map((c) => c.trim());
      i += 2;
      const bodyRows: string[][] = [];
      while (i < lines.length && lines[i].trim().startsWith("|")) {
        bodyRows.push(
          lines[i]
            .trim()
            .replace(/^\||\|$/g, "")
            .split("|")
            .map((c) => c.trim())
        );
        i += 1;
      }
      blocks.push(
        <div
          key={`tbl-${i}`}
          className="overflow-x-auto my-2 border border-[var(--border)] rounded-md"
        >
          <table className="w-full border-collapse text-[13px]">
            <thead>
              <tr className="bg-[var(--ground)] border-b border-[var(--border)]">
                {headerCells.map((h, hi) => (
                  <th key={hi} className="text-left font-medium px-3 py-2 text-[var(--muted)]">
                    {renderInline(h, `th-${i}-${hi}`)}
                  </th>
                ))}
              </tr>
            </thead>
            <tbody>
              {bodyRows.map((row, ri) => (
                <tr key={ri} className="border-b border-[var(--rule)] last:border-b-0">
                  {row.map((cell, ci) => (
                    <td key={ci} className={`px-3 py-2 tabular-nums ${/^\**Rp/.test(cell) ? "whitespace-nowrap" : ""}`}>
                      {renderInline(cell, `td-${i}-${ri}-${ci}`)}
                    </td>
                  ))}
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      );
      continue;
    }

    // Blockquote: show the quoted text as a normal paragraph with a side line
    if (line.trim().startsWith(">")) {
      const quoted: string[] = [];
      while (i < lines.length && lines[i].trim().startsWith(">")) {
        quoted.push(lines[i].trim().replace(/^>\s?/, ""));
        i += 1;
      }
      blocks.push(
        <div key={`q-${i}`} className="border-l-2 border-[var(--border)] pl-3 my-1.5 text-[var(--muted)]">
          {quoted.map((q, idx) => (
            <p key={idx} className="my-0.5">
              {renderInline(q, `q-${i}-${idx}`)}
            </p>
          ))}
        </div>
      );
      continue;
    }

    // Horizontal rule
    if (/^(-{3,}|\*{3,}|_{3,})$/.test(line.trim())) {
      blocks.push(<hr key={`hr-${i}`} className="my-3 border-0 border-t border-[var(--border)]" />);
      i += 1;
      continue;
    }

    // Bullet list
    if (/^[-*•]\s+/.test(line.trim())) {
      const items: string[] = [];
      while (i < lines.length && /^[-*•]\s+/.test(lines[i].trim())) {
        items.push(lines[i].trim().replace(/^[-*•]\s+/, ""));
        i += 1;
      }
      blocks.push(
        <ul key={`ul-${i}`} className="list-disc pl-5 my-1.5 space-y-1">
          {items.map((it, idx) => (
            <li key={idx}>{renderInline(it, `li-${i}-${idx}`)}</li>
          ))}
        </ul>
      );
      continue;
    }

    // Numbered list (preserves start number and nests immediate sub-bullets under each item)
    if (/^\d+\.\s+/.test(line.trim())) {
      const startMatch = line.trim().match(/^(\d+)\.\s+/);
      const startNum = startMatch ? Number(startMatch[1]) : 1;
      const items: { text: string; subBullets: string[] }[] = [];
      while (i < lines.length && /^\d+\.\s+/.test(lines[i].trim())) {
        const text = lines[i].trim().replace(/^\d+\.\s+/, "");
        i += 1;
        const subBullets: string[] = [];
        while (i < lines.length) {
          const rawNext = lines[i];
          const trimmedNext = rawNext.trim();
          if (/^[-*•]\s+/.test(trimmedNext)) {
            subBullets.push(trimmedNext.replace(/^[-*•]\s+/, ""));
            i += 1;
          } else if (
            !trimmedNext &&
            i + 1 < lines.length &&
            (/^\s+[-*•]\s+/.test(lines[i + 1]) || /^\d+\.\s+/.test(lines[i + 1].trim()))
          ) {
            i += 1;
            if (/^\d+\.\s+/.test(lines[i].trim())) break;
          } else {
            break;
          }
        }
        items.push({ text, subBullets });
      }
      blocks.push(
        <ol key={`ol-${i}`} start={startNum} className="list-decimal pl-5 my-1.5 space-y-1.5">
          {items.map((it, idx) => (
            <li key={idx}>
              <span>{renderInline(it.text, `oli-${i}-${idx}`)}</span>
              {it.subBullets.length > 0 && (
                <ul className="list-disc pl-5 mt-1 space-y-0.5">
                  {it.subBullets.map((sb, sbi) => (
                    <li key={sbi}>{renderInline(sb, `olis-${i}-${idx}-${sbi}`)}</li>
                  ))}
                </ul>
              )}
            </li>
          ))}
        </ol>
      );
      continue;
    }

    // Heading
    if (/^#{1,6}\s+/.test(line.trim())) {
      blocks.push(
        <div key={`h-${i}`} className="font-semibold text-[15px] text-[var(--text)] mt-2.5 mb-1">
          {renderInline(line.trim().replace(/^#{1,6}\s+/, ""), `hd-${i}`)}
        </div>
      );
      i += 1;
      continue;
    }

    if (!line.trim()) {
      i += 1;
      continue;
    }

    blocks.push(
      <p key={`p-${i}`} className="my-1 leading-relaxed">
        {renderInline(line, `p-${i}`)}
      </p>
    );
    i += 1;
  }

  return <div className="text-[14px] text-[var(--text)]">{blocks}</div>;
}

export default function ChatbotHomePage() {
  const [messages, setMessages] = useState<ChatMessage[]>([]);
  const [input, setInput] = useState("");
  const [sending, setSending] = useState(false);
  const [copiedId, setCopiedId] = useState("");
  const [sttSupported, setSttSupported] = useState(false);
  const [ttsSupported, setTtsSupported] = useState(false);
  const [voiceOutputEnabled, setVoiceOutputEnabled] = useState(true);
  const [listening, setListening] = useState(false);
  const [interimTranscript, setInterimTranscript] = useState("");
  const [voiceError, setVoiceError] = useState<string | null>(null);
  const [speakingMsgId, setSpeakingMsgId] = useState<string | null>(null);

  const bottomRef = useRef<HTMLDivElement>(null);
  const lastRef = useRef<HTMLDivElement>(null);
  const abortRef = useRef<AbortController | null>(null);
  const recognitionRef = useRef<SpeechRecognitionLike | null>(null);
  const voiceEnabledRef = useRef(true);

  useEffect(() => {
    setSttSupported(isSpeechRecognitionSupported());
    const canSpeak = isSpeechSynthesisSupported();
    setTtsSupported(canSpeak);
    if (canSpeak) {
      window.speechSynthesis.getVoices();
    }
    try {
      const saved = window.localStorage.getItem(VOICE_STORAGE_KEY);
      if (saved === "0") {
        setVoiceOutputEnabled(false);
        voiceEnabledRef.current = false;
      }
    } catch {
      // Ignore storage access restrictions
    }
    return () => {
      stopSpeaking();
      recognitionRef.current?.abort();
    };
  }, []);

  useEffect(() => {
    voiceEnabledRef.current = voiceOutputEnabled;
  }, [voiceOutputEnabled]);

  useEffect(() => {
    // A new answer is read from its first line; otherwise follow the bottom.
    if (!sending && messages.at(-1)?.role === "assistant") {
      lastRef.current?.scrollIntoView({ behavior: "smooth", block: "start" });
    } else if (messages.length > 0) {
      bottomRef.current?.scrollIntoView({ behavior: "smooth" });
    }
  }, [messages, sending]);

  const stopListening = useCallback(() => {
    if (recognitionRef.current) {
      try {
        recognitionRef.current.stop();
      } catch {
        // Ignore if recognition already stopped
      }
    }
    setListening(false);
    setInterimTranscript("");
  }, []);

  const stopAudioOutput = useCallback(() => {
    stopSpeaking();
    setSpeakingMsgId(null);
  }, []);

  const playMessage = useCallback(
    (msgId: string, content: string) => {
      if (speakingMsgId === msgId) {
        stopAudioOutput();
        return;
      }
      stopListening();
      speakText(content, {
        onStart: () => setSpeakingMsgId(msgId),
        onEnd: () => setSpeakingMsgId((cur) => (cur === msgId ? null : cur)),
        onError: () => setSpeakingMsgId((cur) => (cur === msgId ? null : cur)),
      });
    },
    [speakingMsgId, stopAudioOutput, stopListening]
  );

  const toggleVoiceOutput = () => {
    const next = !voiceOutputEnabled;
    setVoiceOutputEnabled(next);
    voiceEnabledRef.current = next;
    try {
      window.localStorage.setItem(VOICE_STORAGE_KEY, next ? "1" : "0");
    } catch {
      // Ignore storage errors
    }
    if (!next) {
      stopAudioOutput();
    }
  };

  const toggleListening = () => {
    if (sending) return;
    if (listening) {
      stopListening();
      return;
    }

    const Ctor = getSpeechRecognitionCtor();
    if (!Ctor) {
      setVoiceError("Browser ini belum mendukung input suara. Gunakan Chrome, Edge, atau Safari.");
      return;
    }

    stopAudioOutput();
    setVoiceError(null);
    setInterimTranscript("");

    try {
      const rec = new Ctor();
      rec.lang = "id-ID";
      rec.continuous = false;
      rec.interimResults = true;

      rec.onstart = () => {
        setListening(true);
      };

      rec.onresult = (event) => {
        let finalText = "";
        let interim = "";
        for (let idx = event.resultIndex; idx < event.results.length; idx += 1) {
          const result = event.results[idx];
          const transcript = result[0]?.transcript ?? "";
          if (result.isFinal) {
            finalText += transcript;
          } else {
            interim += transcript;
          }
        }
        setInterimTranscript(interim.trim());
        const cleanFinal = finalText.trim();
        if (cleanFinal) {
          setInput((prev) => (prev.trimEnd() ? `${prev.trimEnd()} ${cleanFinal}` : cleanFinal));
        }
      };

      rec.onerror = (event) => {
        const msg = formatSpeechError(event.error);
        if (msg) setVoiceError(msg);
        setListening(false);
        setInterimTranscript("");
        recognitionRef.current = null;
      };

      rec.onend = () => {
        setListening(false);
        setInterimTranscript("");
        recognitionRef.current = null;
      };

      recognitionRef.current = rec;
      rec.start();
    } catch {
      setListening(false);
      setVoiceError("Gagal mengaktifkan mikrofon. Pastikan izin mikrofon diberikan.");
    }
  };

  const handleReset = () => {
    stopListening();
    stopAudioOutput();
    setVoiceError(null);
    abortRef.current?.abort();
    abortRef.current = null;
    setSending(false);
    setMessages([]);
  };

  const handleCopy = async (m: ChatMessage) => {
    try {
      await navigator.clipboard.writeText(m.content);
      setCopiedId(m.id);
    } catch {
      setCopiedId("");
    }
  };

  const handleSend = async (customText?: string) => {
    const text = (customText ?? input).trim();
    if (!text || sending) return;

    stopListening();
    stopAudioOutput();
    setVoiceError(null);

    const userMsg: ChatMessage = {
      id: `u-${Date.now()}`,
      role: "user",
      content: text,
    };
    const nextHistory = messages
      .filter((m) => !m.error)
      .slice(-8)
      .map((m) => ({ role: m.role, content: m.content.slice(0, 20000) }));
    setMessages((prev) => [...prev, userMsg]);
    if (!customText) setInput("");
    setSending(true);

    const controller = new AbortController();
    abortRef.current = controller;
    const timer = setTimeout(() => controller.abort(), CHAT_TIMEOUT_MS);

    try {
      const res = await sendChatMessage(text, nextHistory, controller.signal);
      if (abortRef.current !== controller) return;
      const assistantMsgId = `a-${Date.now()}`;
      setMessages((prev) => [
        ...prev,
        {
          id: assistantMsgId,
          role: "assistant",
          content: res.answer,
        },
      ]);
      if (voiceEnabledRef.current && isSpeechSynthesisSupported()) {
        speakText(res.answer, {
          onStart: () => setSpeakingMsgId(assistantMsgId),
          onEnd: () => setSpeakingMsgId((cur) => (cur === assistantMsgId ? null : cur)),
          onError: () => setSpeakingMsgId((cur) => (cur === assistantMsgId ? null : cur)),
        });
      }
    } catch (err) {
      if (abortRef.current !== controller) return; // chat was reset while waiting
      setMessages((prev) => [
        ...prev,
        {
          id: `e-${Date.now()}`,
          role: "assistant",
          content: controller.signal.aborted
            ? "Jawaban terlalu lama. Silakan coba lagi."
            : err instanceof Error
              ? err.message
              : "Gagal menghubungi server chatbot. Silakan coba lagi.",
          error: true,
          retry: text,
        },
      ]);
    } finally {
      clearTimeout(timer);
      if (abortRef.current === controller) setSending(false);
    }
  };

  const onKeyDown = (e: React.KeyboardEvent<HTMLTextAreaElement>) => {
    if (e.key === "Enter" && !e.shiftKey) {
      e.preventDefault();
      handleSend();
    }
  };

  return (
    <div className="min-h-[100svh] flex flex-col bg-[var(--ground)]">
      {/* Top navigation bar */}
      <header className="h-12 px-4 md:px-6 flex items-center justify-between gap-3 bg-[var(--ground)] border-b border-[var(--border)] sticky top-0 z-20">
        <div className="flex items-center gap-2.5">
          <svg width="22" height="22" viewBox="0 0 24 24" fill="none" aria-hidden="true">
            <path
              d="M12 3L3 7.5L12 12L21 7.5L12 3Z"
              stroke="#166553"
              strokeWidth="1.8"
              strokeLinejoin="round"
            />
            <path
              d="M3 12L12 16.5L21 12"
              stroke="#166553"
              strokeWidth="1.8"
              strokeLinecap="round"
              strokeLinejoin="round"
            />
            <path
              d="M3 16.5L12 21L21 16.5"
              stroke="#166553"
              strokeWidth="1.8"
              strokeLinecap="round"
              strokeLinejoin="round"
            />
          </svg>
          <span className="text-[14px] font-semibold tracking-[-0.01em]">SuraLake AI</span>
        </div>

        <div className="flex items-center gap-2">
          {ttsSupported && (
            <button
              type="button"
              onClick={toggleVoiceOutput}
              aria-pressed={voiceOutputEnabled}
              title={
                voiceOutputEnabled
                  ? "Matikan output suara otomatis chatbot"
                  : "Aktifkan output suara otomatis chatbot"
              }
              className={`inline-flex items-center gap-1.5 h-8 px-2.5 rounded-md border text-[13px] font-medium cursor-pointer transition-colors ${
                voiceOutputEnabled
                  ? "border-[#b7e4c7] bg-[#f2f8f6] text-[#125142] hover:bg-[#e3f2ed]"
                  : "border-[var(--control)] bg-white text-[var(--muted)] hover:bg-[var(--raised)]"
              }`}
            >
              {voiceOutputEnabled ? (
                <Volume2 className="w-3.5 h-3.5" />
              ) : (
                <VolumeX className="w-3.5 h-3.5" />
              )}
              <span className="hidden sm:inline">
                {voiceOutputEnabled ? "Suara Aktif" : "Suara Mati"}
              </span>
            </button>
          )}
          {messages.length > 0 && (
            <button
              type="button"
              onClick={handleReset}
              aria-label="Chat baru"
              className="inline-flex items-center gap-1.5 h-8 px-2.5 rounded-md border border-[var(--control)] bg-white text-[13px] font-medium text-[var(--text)] hover:bg-[var(--raised)] cursor-pointer"
            >
              <RotateCcw className="w-3.5 h-3.5" />
              <span className="hidden sm:inline">Chat Baru</span>
            </button>
          )}
        </div>
      </header>

      {/* Main chat canvas */}
      <main className="flex-1 flex flex-col w-full max-w-[900px] mx-auto px-4 py-6">
        {messages.length === 0 ? (
          <div className="my-auto flex flex-col gap-6 py-4">
            <div className="flex flex-col gap-2">
              <div className="inline-flex items-center gap-1.5 text-[12px] font-medium text-[var(--accent)] w-fit">
                <Sparkles className="w-3.5 h-3.5" />
                <span>Asisten Anggaran Pemerintah Kota Surabaya</span>
              </div>
              <h1 className="text-[24px] leading-8 font-semibold tracking-[-0.015em] text-[var(--text)]">
                Apa yang ingin Anda ketahui tentang:
              </h1>
              <p className="text-[13px] text-[var(--muted)]">
                Pilih topik, atau tulis pertanyaan Anda sendiri dengan bahasa sehari-hari.
              </p>
            </div>

            {/* Starter prompt cards */}
            <div className="grid grid-cols-1 sm:grid-cols-2 gap-3">
              {STARTER_PROMPTS.map((item) => (
                <button
                  key={item.title}
                  type="button"
                  onClick={() => handleSend(item.title)}
                  disabled={sending}
                  className="text-left bg-white border border-[var(--border)] rounded-lg p-4 hover:border-[var(--accent)] hover:bg-[#fafcfb] transition-colors cursor-pointer flex flex-col gap-1"
                >
                  <span className="text-[14px] font-semibold text-[var(--text)]">
                    {item.title}
                  </span>
                  <span className="text-[13px] text-[var(--muted)] leading-snug">
                    {item.hint}
                  </span>
                </button>
              ))}
            </div>
          </div>
        ) : (
          <div role="log" aria-live="polite" className="flex-1 flex flex-col gap-4 pb-6">
            {messages.map((m, idx) => (
              <div
                key={m.id}
                ref={idx === messages.length - 1 ? lastRef : undefined}
                className={`flex scroll-mt-16 ${m.role === "user" ? "justify-end" : "justify-start"}`}
              >
                {m.role === "user" ? (
                  <div className="max-w-[82%] whitespace-pre-wrap break-words bg-[var(--primary)] text-[var(--primary-ink)] rounded-2xl rounded-br-sm px-4 py-2.5 text-[14px] leading-relaxed">
                    {m.content}
                  </div>
                ) : (
                  <div
                    className={`w-full max-w-[92%] bg-white border rounded-2xl rounded-bl-sm px-4 py-3.5 ${
                      m.error
                        ? "border-[#f5c2c0] bg-[var(--pill-negative-bg)]"
                        : "border-[var(--border)]"
                    }`}
                  >
                    <MessageBody text={m.content} />
                    {m.retry ? (
                      <button
                        type="button"
                        onClick={() => handleSend(m.retry)}
                        disabled={sending}
                        className="mt-2 inline-flex items-center gap-1.5 text-[12px] font-medium text-[var(--accent)] disabled:opacity-40 cursor-pointer"
                      >
                        <RotateCcw className="w-3.5 h-3.5" />
                        Coba lagi
                      </button>
                    ) : (
                      <div className="mt-2 pt-2 border-t border-[var(--rule)] flex items-center justify-between gap-3">
                        <button
                          type="button"
                          onClick={() => handleCopy(m)}
                          className="inline-flex items-center gap-1.5 text-[12px] text-[var(--muted)] hover:text-[var(--text)] cursor-pointer"
                        >
                          {copiedId === m.id ? <Check className="w-3.5 h-3.5" /> : <Copy className="w-3.5 h-3.5" />}
                          {copiedId === m.id ? "Tersalin" : "Salin jawaban"}
                        </button>
                        {ttsSupported && (
                          <button
                            type="button"
                            onClick={() => playMessage(m.id, m.content)}
                            className={`inline-flex items-center gap-1.5 h-7 px-2.5 rounded-md border text-[12px] font-medium cursor-pointer transition-colors ${
                              speakingMsgId === m.id
                                ? "border-[#b7e4c7] bg-[#f2f8f6] text-[#125142]"
                                : "border-[var(--border)] bg-[var(--ground)] text-[var(--muted)] hover:text-[var(--text)] hover:border-[var(--control)]"
                            }`}
                          >
                            {speakingMsgId === m.id ? (
                              <>
                                <Square className="w-3 h-3 fill-current" />
                                <span>Berhenti</span>
                              </>
                            ) : (
                              <>
                                <Volume2 className="w-3.5 h-3.5" />
                                <span>Dengarkan</span>
                              </>
                            )}
                          </button>
                        )}
                      </div>
                    )}
                  </div>
                )}
              </div>
            ))}

            {sending && (
              <div className="flex justify-start">
                <div className="bg-white border border-[var(--border)] rounded-2xl rounded-bl-sm px-4 py-3 text-[13px] text-[var(--muted)] flex items-center gap-2">
                  <span className="w-2 h-2 rounded-full bg-[var(--accent)] animate-pulse" />
                  <span>Sedang mencari dan menghitung data APBD...</span>
                </div>
              </div>
            )}
            <div ref={bottomRef} />
          </div>
        )}
      </main>

      {/* Bottom sticky composer */}
      <footer className="sticky bottom-0 bg-[var(--ground)] border-t border-[var(--border)] px-4 py-3">
        {(listening || voiceError) && (
          <div className="w-full max-w-[900px] mx-auto mb-2">
            {listening ? (
              <div className="rounded-lg border border-[#b7e4c7] bg-[#f2f8f6] px-3 py-1.5 text-[12px] text-[#125142] flex items-center gap-2">
                <span className="w-2 h-2 rounded-full bg-[var(--negative)] animate-pulse shrink-0" />
                <span className="font-medium shrink-0">Mendengarkan...</span>
                {interimTranscript && (
                  <span className="truncate text-[var(--text)]">{interimTranscript}</span>
                )}
              </div>
            ) : (
              <div className="rounded-lg border border-[#f5c2c0] bg-[var(--pill-negative-bg)] px-3 py-1.5 text-[12px] text-[var(--pill-negative-ink)] flex items-center justify-between gap-2">
                <span>{voiceError}</span>
                <button
                  type="button"
                  onClick={() => setVoiceError(null)}
                  className="text-[11px] font-medium underline cursor-pointer shrink-0"
                >
                  Tutup
                </button>
              </div>
            )}
          </div>
        )}
        <form
          onSubmit={(e) => {
            e.preventDefault();
            handleSend();
          }}
          className="w-full max-w-[900px] mx-auto flex items-end gap-2 bg-white border border-[var(--control)] rounded-xl p-2 focus-within:border-[var(--accent)]"
        >
          <textarea
            rows={1}
            maxLength={2000}
            value={input}
            onChange={(e) => setInput(e.target.value)}
            onKeyDown={onKeyDown}
            aria-label="Pertanyaan"
            placeholder="Tulis pertanyaan tentang anggaran Surabaya..."
            className="flex-1 resize-none [field-sizing:content] border-0 bg-transparent px-2 py-1.5 text-[16px] sm:text-[14px] text-[var(--text)] placeholder:text-[var(--faint)] focus:outline-none max-h-32"
          />
          <button
            type="button"
            onClick={toggleListening}
            disabled={sending || !sttSupported}
            aria-label={listening ? "Hentikan rekam suara" : "Bicara ke teks"}
            aria-pressed={listening}
            title={
              !sttSupported
                ? "Input suara didukung di Chrome, Edge, atau Safari"
                : listening
                  ? "Klik untuk berhenti merekam"
                  : "Ucapkan pertanyaan (suara ke teks)"
            }
            className={`h-9 w-9 rounded-lg border inline-flex items-center justify-center transition-colors shrink-0 ${
              !sttSupported
                ? "border-[var(--border)] bg-[var(--ground)] text-[var(--faint)] opacity-50 cursor-not-allowed"
                : listening
                  ? "border-[var(--negative)] bg-[var(--pill-negative-bg)] text-[var(--negative)] cursor-pointer"
                  : "border-[var(--control)] bg-white text-[var(--text)] hover:bg-[var(--raised)] cursor-pointer"
            } disabled:opacity-40`}
          >
            {listening ? <MicOff className="w-4 h-4" /> : <Mic className="w-4 h-4" />}
          </button>
          <button
            type="submit"
            disabled={sending || !input.trim()}
            aria-label="Kirim pesan"
            className="h-9 px-3.5 rounded-lg bg-[var(--primary)] text-[var(--primary-ink)] text-[13px] font-medium inline-flex items-center gap-1.5 hover:bg-[#2a2d30] disabled:opacity-40 cursor-pointer shrink-0"
          >
            <Send className="w-3.5 h-3.5" />
            <span className="hidden sm:inline">Kirim</span>
          </button>
        </form>
        <div className="w-full max-w-[900px] mx-auto mt-1.5 text-[11px] text-[var(--faint)] px-1 flex items-center justify-between gap-2">
          <span>
            Pertanyaan dikirim ke layanan AI (Google Gemini) untuk dijawab. Jangan tulis data pribadi, dan periksa
            kembali angka penting.
          </span>
          {sttSupported && <span className="hidden sm:inline shrink-0">Klik ikon mikrofon untuk bicara</span>}
        </div>
      </footer>
    </div>
  );
}
