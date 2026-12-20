import type { MarkedExtension, Tokens } from "marked";

type Katex = (typeof import("katex"))["default"];
let katex: Katex | null = null;
let loading: Promise<void> | null = null;

export function loadMath(): Promise<void> {
  loading ??= Promise.all([import("katex"), import("katex/dist/katex.min.css")])
    .then(([module]) => {
      katex = module.default;
      if (typeof document !== "undefined") fillPending(document);
    })
    .catch(() => {
      loading = null;
    });
  return loading;
}

function fillPending(root: ParentNode): void {
  root.querySelectorAll<HTMLElement>("[data-tex]:not([data-typeset])").forEach(fill);
}

function fill(holder: HTMLElement): void {
  holder.innerHTML = typeset(holder.dataset.tex ?? "", holder.dataset.display === "true");
  holder.dataset.typeset = "true";
}

const ENVIRONMENTS =
  "equation|align|aligned|gather|gathered|alignat|multline|split|eqnarray|CD|cases|matrix|pmatrix|bmatrix|vmatrix|Vmatrix";

const BLOCK_PATTERNS: RegExp[] = [
  /^ {0,3}\$\$([\s\S]+?)\$\$[ \t]*(?:\n|$)/,
  /^ {0,3}\\\[([\s\S]+?)\\\][ \t]*(?:\n|$)/,
  new RegExp(String.raw`^ {0,3}(\\begin\{(${ENVIRONMENTS})\*?\}[\s\S]+?\\end\{\2\*?\})[ \t]*(?:\n|$)`),
];

const INLINE_DISPLAY: RegExp[] = [/^\$\$((?:\\[\s\S]|[^\\$])+?)\$\$/, /^\\\[([\s\S]+?)\\\]/];
const INLINE_PAREN = /^\\\(([\s\S]+?)\\\)/;
const INLINE_DOLLAR = /^\$((?:\\[\s\S]|[^\\$])+?)\$(?!\d)/;

function blockMatch(source: string): RegExpExecArray | null {
  for (const pattern of BLOCK_PATTERNS) {
    const match = pattern.exec(source);
    if (match) return match;
  }
  return null;
}

function inlineMatch(source: string): { raw: string; tex: string; display: boolean } | null {
  for (const pattern of INLINE_DISPLAY) {
    const match = pattern.exec(source);
    if (match) return { raw: match[0], tex: match[1], display: true };
  }
  const paren = INLINE_PAREN.exec(source);
  if (paren) return { raw: paren[0], tex: paren[1], display: false };
  const dollar = INLINE_DOLLAR.exec(source);
  if (dollar && !/^\s|\s$/.test(dollar[1]) && !/\n\s*\n/.test(dollar[1])) {
    return { raw: dollar[0], tex: dollar[1], display: false };
  }
  return null;
}

export const mathExtension: MarkedExtension = {
  extensions: [
    {
      name: "mathBlock",
      level: "block",
      start(source: string) {
        const candidates = /(?:^|\n)( {0,3})(?:\$\$|\\\[|\\begin\{)/g;
        for (let found = candidates.exec(source); found; found = candidates.exec(source)) {
          const at = found.index + (found[0].startsWith("\n") ? 1 : 0);
          if (blockMatch(source.slice(at))) return at;
        }
        return undefined;
      },
      tokenizer(source: string) {
        const match = blockMatch(source);
        if (!match) return undefined;
        return { type: "mathBlock", raw: match[0], tex: match[1].trim() };
      },
      renderer(token: Tokens.Generic) {
        return `${placeholder(String(token.tex), true, "div")}\n`;
      },
    },
    {
      name: "mathInline",
      level: "inline",
      start(source: string) {
        const index = source.search(/\$|\\\(|\\\[/);
        return index < 0 ? undefined : index;
      },
      tokenizer(source: string) {
        const match = inlineMatch(source);
        if (!match) return undefined;
        return { type: "mathInline", raw: match.raw, tex: match.tex.trim(), display: match.display };
      },
      renderer(token: Tokens.Generic) {
        return placeholder(String(token.tex), Boolean(token.display), "span");
      },
    },
  ],
};

function placeholder(tex: string, display: boolean, tag: "div" | "span"): string {
  return `<${tag} class="math math--${display ? "display" : "inline"}" data-tex="${escapeAttribute(
    tex,
  )}"${display ? ' data-display="true"' : ""}></${tag}>`;
}

const OPTIONS = {
  throwOnError: false,
  trust: false,
  strict: "ignore" as const,
  output: "htmlAndMathml" as const,
  maxSize: 20,
  maxExpand: 1000,
};

const cache = new Map<string, string>();
const CACHE_LIMIT = 500;

export function typeset(tex: string, display: boolean): string {
  const source = repairJsonEscapes(tex);
  const key = `${display ? "D" : "I"}${source}`;
  const hit = cache.get(key);
  if (hit !== undefined) return hit;
  if (!katex) {
    void loadMath();
    return `<code class="math-pending">${escapeAttribute(display ? `$$${tex}$$` : `$${tex}$`)}</code>`;
  }
  let html: string;
  try {
    html = katex.renderToString(source, { ...OPTIONS, displayMode: display });
  } catch {
    html = `<code class="math-error">${escapeAttribute(display ? `$$${tex}$$` : `$${tex}$`)}</code>`;
  }
  if (cache.size >= CACHE_LIMIT) cache.delete(cache.keys().next().value as string);
  cache.set(key, html);
  return html;
}

export function renderMath(html: string): string {
  if (!html.includes("data-tex=")) return html;
  const template = document.createElement("template");
  template.innerHTML = html;
  if (!katex) {
    void loadMath();
    template.content.querySelectorAll<HTMLElement>("[data-tex]").forEach((holder) => {
      const tex = holder.dataset.tex ?? "";
      holder.textContent = holder.dataset.display === "true" ? `$$${tex}$$` : `$${tex}$`;
    });
    return template.innerHTML;
  }
  template.content.querySelectorAll<HTMLElement>("[data-tex]").forEach(fill);
  return template.innerHTML;
}

function repairJsonEscapes(tex: string): string {
  return tex.replace(/\f/g, "\\f").replace(/\x08/g, "\\b").replace(/\t(?=[a-zA-Z])/g, "\\t");
}

function escapeAttribute(value: string): string {
  return value.replace(/[&<>"']/g, (character) => `&#${character.charCodeAt(0)};`);
}
