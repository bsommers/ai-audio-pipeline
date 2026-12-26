/**
 * md-viewer.ts: full-fidelity GitHub-flavoured Markdown viewer for a GitHub Pages docs hub.
 *
 * Renders what github.com renders: GFM tables, task lists, strikethrough, autolinks,
 * heading anchors (GitHub slugs), footnotes, alerts (> [!NOTE]), syntax-highlighted code,
 * Mermaid diagrams, KaTeX math ($…$, $$…$$), YAML front matter as a table, and sanitized raw
 * HTML (<details>, <kbd>, <sup>, <img width>, <picture>). Every document gets View raw,
 * Download .md, View on GitHub and Copy Markdown controls.
 */
import { Marked, type Tokens } from "marked";
import { gfmHeadingId, getHeadingList } from "marked-gfm-heading-id";
import markedFootnote from "marked-footnote";
import markedAlert from "marked-alert";
import { markedHighlight } from "marked-highlight";
import markedKatex from "marked-katex-extension";
import hljs from "highlight.js/lib/common";
import DOMPurify from "dompurify";

interface ViewerConfig {
  repo: string; // OWNER/REPO
  branch: string; // main
  docsRoot: string; // docs/ (path of the Pages root inside the repo)
}

const $ = <T extends HTMLElement>(id: string): T | null => document.getElementById(id) as T | null;

function readConfig(root: HTMLElement): ViewerConfig {
  const docsRoot = (root.dataset.docsRoot ?? "docs/").replace(/^\/+/, "");
  return {
    repo: root.dataset.repo ?? "",
    branch: root.dataset.branch ?? "main",
    docsRoot: docsRoot && !docsRoot.endsWith("/") ? docsRoot + "/" : docsRoot,
  };
}

/* ---------- paths ---------- */

/** Accept only a relative .md path inside the Pages root: no scheme, no absolute path, no "..". */
export function normalizeDocPath(input: string | null | undefined, docsRoot = "docs/"): string | null {
  if (!input) return null;
  let p = decodeURIComponent(input).trim().replace(/^\.?\/+/, "");
  if (docsRoot && p.startsWith(docsRoot)) p = p.slice(docsRoot.length);
  if (!/\.(md|markdown)$/i.test(p)) return null;
  if (p.includes("://") || p.startsWith("/") || p.split("/").includes("..")) return null;
  return p;
}

/** Resolve `href` against the directory of `basePath`; returns null when it escapes the root. */
export function resolveRelative(basePath: string, href: string): string | null {
  const stack = basePath.split("/").slice(0, -1);
  for (const part of href.split("/")) {
    if (part === "" || part === ".") continue;
    if (part === "..") {
      if (!stack.length) return null;
      stack.pop();
    } else stack.push(part);
  }
  return stack.join("/");
}

const isExternal = (href: string) => /^[a-z][a-z0-9+.-]*:/i.test(href) || href.startsWith("//");

/* ---------- Markdown pipeline ---------- */

function escapeHtml(s: string): string {
  return s.replace(/[&<>"']/g, (c) => `&#${c.charCodeAt(0)};`);
}

/** Split YAML front matter off; GitHub shows it as a table, so do the same (flat keys only). */
export function splitFrontMatter(src: string): { meta: [string, string][]; body: string } {
  const m = /^---\r?\n([\s\S]*?)\r?\n---\r?\n?/.exec(src);
  if (!m) return { meta: [], body: src };
  const meta: [string, string][] = [];
  for (const line of m[1].split(/\r?\n/)) {
    const kv = /^([A-Za-z0-9_.-]+):\s*(.*)$/.exec(line);
    if (kv) meta.push([kv[1], kv[2]]);
    else if (meta.length && line.trim()) meta[meta.length - 1][1] += " " + line.trim();
  }
  return { meta, body: src.slice(m[0].length) };
}

function buildMarked(): Marked {
  const md = new Marked(
    markedHighlight({
      emptyLangClass: "hljs",
      langPrefix: "hljs language-",
      highlight(code, lang) {
        if (lang === "mermaid") return code; // rendered later by Mermaid; leave untouched
        const language = hljs.getLanguage(lang) ? lang : "plaintext";
        return hljs.highlight(code, { language }).value;
      },
    }),
  );
  md.use({ gfm: true, breaks: false });
  md.use(gfmHeadingId());
  md.use(markedFootnote());
  md.use(markedAlert());
  md.use(markedKatex({ throwOnError: false, nonStandard: true }));
  md.use({
    renderer: {
      code(token: Tokens.Code): string | false {
        if ((token.lang ?? "").trim() === "mermaid") {
          return `<pre class="mermaid">${escapeHtml(token.text)}</pre>\n`;
        }
        return false; // fall through to marked-highlight
      },
    },
  });
  return md;
}

const marked = buildMarked();

/** Markdown → sanitized HTML string. Pure; unit-testable with jsdom. */
export function renderMarkdown(src: string): string {
  const { meta, body } = splitFrontMatter(src);
  let html = marked.parse(body, { async: false }) as string;
  if (meta.length) {
    const rows = meta.map(([k, v]) => `<tr><th>${escapeHtml(k)}</th><td>${escapeHtml(v)}</td></tr>`).join("");
    html = `<table class="front-matter"><tbody>${rows}</tbody></table>\n` + html;
  }
  return DOMPurify.sanitize(html, {
    USE_PROFILES: { html: true, svg: true, mathMl: true }, // alerts use SVG icons; KaTeX emits MathML
    ADD_TAGS: ["details", "summary", "picture", "source", "kbd", "samp", "var"],
    ADD_ATTR: ["align", "open", "srcset", "media", "data-footnotes", "data-footnote-ref", "data-footnote-backref", "aria-hidden", "aria-label"],
    FORBID_TAGS: ["style", "form", "iframe", "object", "embed"],
  });
}

/* ---------- DOM post-processing ---------- */

function rewriteLinks(body: HTMLElement, docPath: string, cfg: ViewerConfig, open: (p: string, hash?: string) => void) {
  const blobBase = cfg.repo ? `https://github.com/${cfg.repo}/blob/${cfg.branch}/` : "";
  body.querySelectorAll<HTMLAnchorElement>("a[href]").forEach((a) => {
    const href = a.getAttribute("href") ?? "";
    if (href.startsWith("#")) {
      a.addEventListener("click", (ev) => {
        ev.preventDefault();
        scrollToAnchor(href.slice(1));
        history.replaceState(null, "", `?doc=${encodeURIComponent(docPath)}${href}`);
      });
      return;
    }
    if (isExternal(href)) {
      if (/^https?:/i.test(href)) Object.assign(a, { target: "_blank", rel: "noopener noreferrer" });
      return;
    }
    const [pathPart, hash] = href.split("#", 2);
    const resolved = resolveRelative(docPath, pathPart);
    const doc = resolved && normalizeDocPath(resolved, cfg.docsRoot);
    if (doc) {
      a.href = `?doc=${encodeURIComponent(doc)}${hash ? "#" + hash : ""}`;
      a.addEventListener("click", (ev) => {
        ev.preventDefault();
        open(doc, hash);
      });
    } else if (resolved === null && blobBase) {
      // Points above the Pages root (e.g. ../src/main.rs): show it on GitHub instead of a 404.
      const repoPath = resolveRelative(cfg.docsRoot + docPath, pathPart);
      if (repoPath) a.href = blobBase + repoPath + (hash ? "#" + hash : "");
    } else if (resolved) {
      a.href = resolved + (hash ? "#" + hash : ""); // non-md asset inside docs/: serve from Pages
    }
  });
  // Relative images/sources are relative to the .md file, not to index.html.
  body.querySelectorAll<HTMLImageElement | HTMLSourceElement>("img[src], source[srcset]").forEach((el) => {
    const attr = el.tagName === "IMG" ? "src" : "srcset";
    const v = el.getAttribute(attr) ?? "";
    if (!v || isExternal(v) || v.startsWith("data:")) return;
    const r = resolveRelative(docPath, v);
    if (r !== null) el.setAttribute(attr, r);
    else if (cfg.repo) {
      const repoPath = resolveRelative(cfg.docsRoot + docPath, v);
      if (repoPath) el.setAttribute(attr, `https://raw.githubusercontent.com/${cfg.repo}/${cfg.branch}/${repoPath}`);
    }
    if (el instanceof HTMLImageElement) el.loading = "lazy";
  });
}

function addCopyButtons(body: HTMLElement) {
  body.querySelectorAll<HTMLPreElement>("pre:not(.mermaid)").forEach((pre) => {
    const btn = document.createElement("button");
    btn.type = "button";
    btn.className = "md-copy-code";
    btn.textContent = "Copy";
    btn.addEventListener("click", async () => {
      await navigator.clipboard.writeText(pre.querySelector("code")?.textContent ?? pre.textContent ?? "");
      btn.textContent = "Copied";
      setTimeout(() => (btn.textContent = "Copy"), 1200);
    });
    pre.prepend(btn);
  });
}

async function renderMermaid(body: HTMLElement) {
  const nodes = body.querySelectorAll<HTMLElement>("pre.mermaid");
  if (!nodes.length) return;
  const { default: mermaid } = await import("mermaid");
  const dark = matchMedia("(prefers-color-scheme: dark)").matches || document.documentElement.dataset.theme === "dark";
  mermaid.initialize({ startOnLoad: false, securityLevel: "strict", theme: dark ? "dark" : "default" });
  try {
    await mermaid.run({ nodes: Array.from(nodes) });
  } catch (err) {
    console.warn("mermaid:", err);
  }
}

function buildToc(toc: HTMLElement | null) {
  if (!toc) return;
  const items = getHeadingList().filter((h) => h.level >= 2 && h.level <= 3);
  toc.hidden = items.length < 3;
  toc.innerHTML = items
    .map((h) => `<a class="toc-h${h.level}" href="#${escapeHtml(h.id)}">${escapeHtml(h.raw)}</a>`)
    .join("");
  toc.querySelectorAll("a").forEach((a) =>
    a.addEventListener("click", (ev) => {
      ev.preventDefault();
      scrollToAnchor(a.getAttribute("href")!.slice(1));
    }),
  );
}

function scrollToAnchor(id: string) {
  const el = document.getElementById(decodeURIComponent(id)) ?? document.getElementById("user-content-" + id);
  el?.scrollIntoView({ behavior: "smooth", block: "start" });
}

/* ---------- viewer ---------- */

export function initViewer(): void {
  const root = $("md-viewer");
  const body = $("md-body");
  if (!root || !body) return;
  const cfg = readConfig(root);
  let currentSource = "";

  async function openDoc(input: string, hash?: string, push = true) {
    const doc = normalizeDocPath(input, cfg.docsRoot);
    if (!doc) return;
    const name = doc.split("/").pop()!;
    const rawUrl = cfg.repo ? `https://raw.githubusercontent.com/${cfg.repo}/${cfg.branch}/${cfg.docsRoot}${doc}` : doc;
    $("md-title")!.textContent = doc;
    Object.assign($<HTMLAnchorElement>("md-raw") ?? {}, { href: rawUrl });
    const dl = $<HTMLAnchorElement>("md-download");
    if (dl) { dl.href = doc; dl.download = name; }
    const gh = $<HTMLAnchorElement>("md-github");
    if (gh) { gh.href = cfg.repo ? `https://github.com/${cfg.repo}/blob/${cfg.branch}/${cfg.docsRoot}${doc}` : doc; gh.hidden = !cfg.repo; }

    root!.hidden = false;
    root!.setAttribute("aria-busy", "true");
    body!.innerHTML = `<p class="md-status">Loading <code>${escapeHtml(doc)}</code>…</p>`;
    if (push) history.pushState({ doc }, "", `?doc=${encodeURIComponent(doc)}${hash ? "#" + hash : ""}`);
    try {
      const res = await fetch(doc, { cache: "no-cache" });
      if (!res.ok) throw new Error(`${res.status} ${res.statusText}`);
      currentSource = await res.text();
      body!.innerHTML = renderMarkdown(currentSource);
      rewriteLinks(body!, doc, cfg, (p, h) => openDoc(p, h));
      addCopyButtons(body!);
      buildToc($("md-toc"));
      document.title = `${name} · ${document.title.split(" · ").pop()}`;
      await renderMermaid(body!);
      if (hash) scrollToAnchor(hash);
      else root!.scrollIntoView({ behavior: "smooth", block: "start" });
    } catch (err) {
      body!.innerHTML = `<p class="md-status md-error">Could not load <code>${escapeHtml(doc)}</code>: ${escapeHtml(String(err))}. <a href="${escapeHtml(doc)}">Open the raw file</a>.</p>`;
    } finally {
      root!.removeAttribute("aria-busy");
    }
  }

  $("md-copy")?.addEventListener("click", () => navigator.clipboard.writeText(currentSource));
  document.querySelectorAll<HTMLElement>("[data-md]").forEach((el) =>
    el.addEventListener("click", (ev) => {
      ev.preventDefault();
      openDoc(el.dataset.md!);
    }),
  );
  const fromUrl = () => {
    const q = new URLSearchParams(location.search).get("doc") ?? /^#doc=(.+)$/.exec(location.hash)?.[1];
    if (q) openDoc(q, location.hash.startsWith("#doc=") ? undefined : location.hash.slice(1) || undefined, false);
    else root.hidden = true;
  };
  addEventListener("popstate", fromUrl);
  fromUrl();
}

if (typeof document !== "undefined") {
  if (document.readyState === "loading") document.addEventListener("DOMContentLoaded", initViewer);
  else initViewer();
}
