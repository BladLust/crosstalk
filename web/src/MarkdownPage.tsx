import { useEffect, useState } from "react";
import { api } from "./api";
import { readStoredLanguage, tr } from "./i18n";
import { renderMarkdown } from "./markdown";
import "./markdown.css";

export default function MarkdownPage() {
  const lang = readStoredLanguage();
  const path = new URLSearchParams(location.search).get("path") || "";
  const name = path.split("/").pop() || "Markdown";
  const [html, setHtml] = useState<string>();
  const [error, setError] = useState("");
  useEffect(() => {
    document.title = name;
    const ac = new AbortController();
    async function load() {
      if (!/\.(markdown|md)$/i.test(path)) {
        throw new Error(tr(lang, "不是 Markdown 文件", "Not a Markdown file"));
      }
      const res = await fetch(api.fileRawUrl(path), { signal: ac.signal, cache: "no-store" });
      if (!res.ok) throw new Error((await res.json().catch(() => null))?.detail || "HTTP " + res.status);
      setHtml(renderMarkdown(await res.text(), path));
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
    <header title={path}>
      <strong>{name}</strong>
      {html !== undefined && (
        <a href={api.fileRawUrl(path)} target="_blank" rel="noopener noreferrer">
          {tr(lang, "查看原文 ↗", "View raw ↗")}
        </a>
      )}
    </header>
    {error ? <p role="alert">{error}</p> : html === undefined ? <p>{tr(lang, "读取中…", "Loading…")}</p> :
      <article dangerouslySetInnerHTML={{ __html: html }} />}
  </main>;
}
