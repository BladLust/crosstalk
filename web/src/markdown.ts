import MarkdownIt from "markdown-it";
import { api } from "./api";
import { renderLatex } from "./math";

// Relative files go through the same server-side path checks as a file chip.
function resolveRef(file: string, raw: string, image: boolean) {
  if (raw.startsWith("#")) return raw;
  if (/^(https?:|\/\/)/i.test(raw) || (!image && /^mailto:/i.test(raw))) return raw;
  if (/^[a-z][a-z+.-]*:/i.test(raw)) return "";
  try {
    const base = new URL(file.split("/").map(encodeURIComponent).join("/"), "http://local/");
    const url = new URL(raw, base);
    const path = decodeURIComponent(url.pathname);
    return (!image && /\.(md|markdown)$/i.test(path) ? api.markdownUrl(path) : api.fileRawUrl(path)) + url.hash;
  } catch {
    return "";
  }
}

export function renderMarkdown(source: string, file: string) {
  const md = new MarkdownIt({ html: false, linkify: true });
  // Parse before Markdown can consume TeX backslashes and underscores.
  md.inline.ruler.before("escape", "math", (state, silent) => {
    const pos = state.pos;
    if (state.src[pos] !== "$") return false;
    const marker = state.src.startsWith("$$", pos) ? "$$" : "$";
    const start = pos + marker.length;
    if (marker === "$" && /\s/.test(state.src[start])) return false;
    let end = state.src.indexOf(marker, start);
    while (end >= start && state.src[end - 1] === "\\") end = state.src.indexOf(marker, end + 1);
    if (end <= start || end >= state.posMax) return false;
    const expr = state.src.slice(start, end);
    if (marker === "$" && (/\n|\s$/.test(expr) || /\d/.test(state.src[end + 1]))) return false;
    if (!silent) {
      const t = state.push("math", "span", 0);
      t.content = expr;
      t.markup = marker;
    }
    state.pos = end + marker.length;
    return true;
  });
  md.renderer.rules.math = (tokens, i) => renderLatex(tokens[i].content, tokens[i].markup === "$$");
  const ids = new Set<string>();
  md.core.ruler.push("document_links", (state) => {
    state.tokens.forEach((block, i) => {
      if (block.type === "heading_open") {
        const slug = state.tokens[i + 1].content.toLowerCase().trim()
          .replace(/[^\p{L}\p{N}_ -]/gu, "").replace(/ +/g, "-") || "section";
        let id = slug, n = 1;
        while (ids.has(id)) id = slug + "-" + n++;
        ids.add(id);
        block.attrSet("id", id);
      }
      for (const t of block.children ?? []) {
        const image = t.type === "image";
        if (!image && t.type !== "link_open") continue;
        const attr = image ? "src" : "href";
        const url = resolveRef(file, t.attrGet(attr) || "", image);
        t.attrSet(attr, url);
        if (image) {
          t.attrSet("loading", "lazy");
          t.attrSet("referrerpolicy", "no-referrer");
        }
        else if (!url.startsWith("#")) {
          t.attrSet("target", "_blank");
          t.attrSet("rel", "noopener noreferrer");
        }
      }
    });
  });
  return md.render(source);
}
