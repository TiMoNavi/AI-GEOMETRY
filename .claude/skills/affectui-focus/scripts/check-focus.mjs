#!/usr/bin/env node
// affectUI focus check – finds keyboard focus problems in a project's own code, so every ring looks the same:
//
//   :focus-visible { outline: 2px solid var(--focus); outline-offset: 2px; }   (outside – the default)
//                                              outline-offset: -2px;           (inside – rows, cells, options in a
//                                                                               scroller, segments in a track)
//
// Always an outline (it follows the element's radius), never a box-shadow ring; only on :focus-visible, never on a
// click; text inputs, textareas and search fields get no ring – their edge firms up on :focus-within.
//
//   node check-focus.mjs [dir …]        dirs default to src, app, components, pages (those that exist)
//   node check-focus.mjs --json [dir]   machine-readable findings
//
// Exit code 1 when anything is found. Reads files only; changes nothing. Skips node_modules, build output and the
// installed affectUI items (components/ui), which bring their own ring.

import { existsSync, readFileSync, readdirSync, statSync } from "node:fs";
import { extname, join, relative } from "node:path";

const args = process.argv.slice(2);
const JSON_OUT = args.includes("--json");
const root = process.cwd();
const dirs = args.filter((a) => !a.startsWith("--"));
const roots = (dirs.length ? dirs : ["src", "app", "components", "pages"]).map((d) => join(root, d)).filter((d) => existsSync(d));

const SKIP = /(^|\/)(node_modules|dist|build|\.next|\.git|out|coverage|components\/ui)(\/|$)/;
const EXT = new Set([".css", ".scss", ".tsx", ".jsx", ".ts", ".js", ".vue", ".svelte"]);

const files = [];
const walk = (d) => {
  for (const name of readdirSync(d)) {
    const p = join(d, name);
    if (SKIP.test(relative(root, p))) continue;
    const s = statSync(p);
    if (s.isDirectory()) walk(p);
    else if (EXT.has(extname(name))) files.push(p);
  }
};
roots.forEach(walk);

const findings = [];
const colors = new Map(); // ring colour → first place it was seen

/** Flat CSS rules – good enough for stylesheets and CSS held in template strings */
const rules = (src) => {
  const out = [];
  const re = /([^{}]+)\{([^{}]*)\}/g;
  let m;
  while ((m = re.exec(src))) out.push({ sel: m[1].replace(/\/\*[\s\S]*?\*\//g, "").trim(), body: m[2], index: m.index + m[1].length });
  return out;
};

for (const file of files) {
  const src = readFileSync(file, "utf8");
  const rel = relative(root, file);
  const lineOf = (i) => src.slice(0, i).split("\n").length;
  const add = (i, rule, msg) => findings.push({ file: rel, line: lineOf(i), rule, msg });
  const isCssish = /\.(css|scss|vue|svelte)$/.test(file) || /css`|<style|styled\.|css\s*=\s*`/.test(src);

  if (isCssish) {
    const all = rules(src);
    // A ring moved onto a child or a pseudo-element (".tab:focus-visible::before", ".handle:focus-visible .knob")
    const ringElsewhere = (sel) =>
      sel.split(",").every((part) => {
        const base = part.trim();
        return all.some((r) => r.sel.split(",").some((o) => { const t = o.trim(); return t !== base && t.startsWith(base) && /^(\s|::?)/.test(t.slice(base.length)); }) && /(?:^|[;\s])outline:\s*(?!none|0)/.test(r.body));
      });
    for (const { sel, body, index } of all) {
      if (!/:focus\b(?!-within)|:focus-visible/.test(sel)) continue;
      // Text fields get no ring – checkboxes, radios and ranges do; :not(input …) excludes them, it doesn't name them
      const named = sel.replace(/:not\([^)]*\)/g, "").replace(/input\[type="?(checkbox|radio|range|button|submit|reset)"?\]/g, "");
      const textField = /\b(input|textarea)\b|\[contenteditable|search/i.test(named);
      const outline = body.match(/(?:^|[;\s])outline:\s*([^;]+)/)?.[1].trim();
      const offset = body.match(/outline-offset:\s*([^;]+)/)?.[1].trim();
      // A ring is a spread of 2px or more (or a second layer); a single 1px spread is a field's firmer edge, not a ring
      const spreads = [...(body.match(/box-shadow:([^;]*)/)?.[1] ?? "").matchAll(/\b0 0 0 ([0-9.]+)(px|rem)/g)].map((m) => parseFloat(m[1]) * (m[2] === "rem" ? 16 : 1));
      const shadowRing = spreads.some((w) => w >= 2) || spreads.length > 1;
      const plainFocus = /:focus\b(?!-visible|-within)/.test(sel);

      if (plainFocus && !textField && (outline || shadowRing) && !/^(none|0)$/.test(outline ?? ""))
        add(index, "focus-visible", `ring on :focus shows on every click – use :focus-visible (${sel})`);
      if (outline && /^(none|0)$/.test(outline) && !shadowRing && !textField && /:focus-visible/.test(sel) && !ringElsewhere(sel))
        add(index, "removed", `focus ring removed on :focus-visible with nothing in its place (${sel})`);
      if (shadowRing && textField) add(index, "text-field", `ring on a text field – firm up its edge on :focus-within instead (${sel})`);
      else if (shadowRing) add(index, "outline", `box-shadow ring – use an outline, it follows the radius (${sel})`);
      if (outline && !/^(none|0)$/.test(outline)) {
        const [w, style, ...rest] = outline.split(/\s+/);
        if (textField) add(index, "text-field", `ring on a text field – firm up its edge on :focus-within instead (${sel})`);
        else if (w !== "2px" || style !== "solid") add(index, "width", `outline ${outline} – use 2px solid (${sel})`);
        const color = rest.join(" ");
        if (color && !colors.has(color)) colors.set(color, `${rel}:${lineOf(index)}`);
      }
      if (offset && !["2px", "-2px", "0", "0px"].includes(offset)) add(index, "offset", `outline-offset ${offset} – use 2px, or -2px in scrollers (${sel})`);
    }
  }

  if (/\.(tsx|jsx|vue|svelte|html)$/.test(file)) {
    // Tailwind: rings on focus instead of focus-visible, outlines removed without a replacement
    for (const m of src.matchAll(/className=(?:"([^"]*)"|\{`([^`]*)`\})/g)) {
      const cls = m[1] ?? m[2] ?? "";
      if (/(^|\s)focus:(ring|outline)-(?!none)/.test(cls)) add(m.index, "focus-visible", `focus:ring/outline shows on click – use focus-visible:outline-2`);
      if (/(^|\s)focus(-visible)?:outline-none\b/.test(cls) && !/focus-visible:(outline-2|outline-solid|outline\b)/.test(cls))
        add(m.index, "removed", `outline-none on focus with no focus-visible outline in its place`);
      if (/focus-visible:ring-/.test(cls)) add(m.index, "outline", `focus-visible:ring is a box-shadow – use focus-visible:outline-2 focus-visible:outline-offset-2`);
    }
    // Positive tabindex breaks the page order
    for (const m of src.matchAll(/tab[iI]ndex=\{?["']?([1-9]\d*)/g)) add(m.index, "tabindex", `tabIndex=${m[1]} – use 0 or -1 and the DOM order`);
    // Clickable elements a keyboard can't reach
    for (const m of src.matchAll(/<(div|span|li|img|td|tr)\b([^>]*?)\bonClick=/g)) {
      const attrs = m[2] + src.slice(m.index, m.index + 400).split(">")[0];
      if (!/\brole=/.test(attrs) || !/tab[iI]ndex/.test(attrs) || !/onKey(Down|Up)/.test(attrs))
        add(m.index, "keyboard", `<${m[1]} onClick> without role, tabIndex and a key handler – use a <button> or <a>`);
    }
  }
}

if (colors.size > 1) findings.push({ file: "", line: 0, rule: "color", msg: `${colors.size} different ring colours – use one focus variable: ${[...colors].map(([c, at]) => `${c} (${at})`).join(", ")}` });

if (JSON_OUT) console.log(JSON.stringify({ files: files.length, findings }, null, 2));
else if (!findings.length) console.log(`✓ Focus: ${files.length} files, nothing found`);
else {
  console.log(`✗ Focus: ${findings.length} finding(s) in ${files.length} files\n`);
  for (const f of findings) console.log(`  ${f.file ? `${f.file}:${f.line}` : "project"}  [${f.rule}]  ${f.msg}`);
}
process.exit(findings.length ? 1 : 0);
