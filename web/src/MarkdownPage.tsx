import { useEffect, useState } from "react";
import { api } from "./api";
import { readStoredLanguage, tr } from "./i18n";
import {
  countMarkdownStats,
  formatWordCountLabel,
  formatWordCountTitle,
  renderMarkdown,
  type MarkdownWordStats,
} from "./markdown";
import "./markdown.css";

export default function MarkdownPage() {
  const lang = readStoredLanguage();
  const path = new URLSearchParams(location.search).get("path") || "";
  const name = path.split("/").pop() || "Markdown";
  const [html, setHtml] = useState<string>();
  const [stats, setStats] = useState<MarkdownWordStats | null>(null);
  const [error, setError] = useState("");
  useEffect(() => {
    document.title = name;
    setHtml(undefined);
    setStats(null);
    setError("");
    const ac = new AbortController();
    async function load() {
      if (!/\.(markdown|md)$/i.test(path)) {
        throw new Error(tr(lang, "不是 Markdown 文件", "Not a Markdown file"));
      }
      const res = await fetch(api.fileRawUrl(path), { signal: ac.signal, cache: "no-store" });
      if (!res.ok) throw new Error((await res.json().catch(() => null))?.detail || "HTTP " + res.status);
      const raw = await res.text();
      setHtml(renderMarkdown(raw, path));
      setStats(countMarkdownStats(raw));
    }
    load().catch(e => { if (!ac.signal.aborted) setError(String(e.message)); });
    return () => ac.abort();
  }, [path, name, lang]);
  useEffect(() => {
    if (html && location.hash) {
      try { document.getElementById(decodeURIComponent(location.hash.slice(1)))?.scrollIntoView(); }
      catch { /* Ignore malformed fragment. */ }
    }
  }, [html]);
  return <main className="document">
    <header>
      <strong title={path}>{name}</strong>
      {html !== undefined && (
        <div className="document-header-meta">
          {stats && (
            <span
              className="document-word-count"
              title={formatWordCountTitle(stats, lang)}
              aria-label={formatWordCountTitle(stats, lang)}
            >
              {formatWordCountLabel(stats, lang)}
            </span>
          )}
          <a href={api.fileRawUrl(path)} target="_blank" rel="noopener noreferrer">
            {tr(lang, "查看原文 ↗", "View raw ↗")}
          </a>
        </div>
      )}
    </header>
    {error ? <p role="alert">{error}</p> : html === undefined ? <p>{tr(lang, "读取中…", "Loading…")}</p> :
      <article dangerouslySetInnerHTML={{ __html: html }} />}
  </main>;
}
