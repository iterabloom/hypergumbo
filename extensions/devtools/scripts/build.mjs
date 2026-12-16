// SPDX-License-Identifier: AGPL-3.0-or-later
//
// Builds the extension for Chrome and for Firefox from the one source tree
// in src/ (design §3.3): dist/chrome and dist/firefox.
//
// What differs between the two builds is only the manifest:
//   - Firefox gets browser_specific_settings.gecko (the fixed add-on id the
//     native-messaging host lists, the minimum version 128, and the data
//     collection declaration), and "devtools" under optional_permissions,
//     which avoids an install-time warning for the DevTools page;
//   - Chrome gets minimum_chrome_version 121, and no "devtools" permission,
//     which Chrome does not allow to be optional.
// Both list a service worker and background scripts; each browser uses its
// own kind and ignores the other.
//
// The background script and the relay content script are written as ES
// modules (so node --test can import their parts) but must run as classic
// scripts, so this file bundles them: each imported module becomes a
// function scope returning its exports, and imports become destructuring of
// those. It supports only what this code base uses (relative named imports
// and `export` before function/const/let/class) and fails the build on
// anything else rather than emit a broken file. The icons are drawn here as
// small PNGs, so the repository holds no binary files.

import fs from "node:fs";
import path from "node:path";
import zlib from "node:zlib";
import { fileURLToPath } from "node:url";

const HERE = path.dirname(fileURLToPath(import.meta.url));
const ROOT = path.resolve(HERE, "..");
const SRC = path.join(ROOT, "src");
const DIST = path.join(ROOT, "dist");
const MARKER = ".hypergumbo-build";
export const GECKO_ID = "backend-devtools@hypergumbo";
const BUNDLED = ["background.js", "observer_relay.js"];

const IMPORT_RE = /^import\s*\{([^}]*)\}\s*from\s*"(\.{1,2}\/[^"]+)";?[ \t]*$/gm;
const EXPORT_RE = /^export\s+((?:async\s+)?(?:function\*?|const|let|class)\s+([A-Za-z_$][\w$]*))/gm;

function rewriteImports(code, file, ids) {
  return code.replace(IMPORT_RE, (_m, names, spec) => {
    const dep = path.resolve(path.dirname(file), spec);
    const fields = names.split(",").map((s) => s.trim()).filter(Boolean).map((s) => {
      const m = /^([A-Za-z_$][\w$]*)(?:\s+as\s+([A-Za-z_$][\w$]*))?$/.exec(s);
      if (!m) throw new Error(`${file}: can't bundle import "${s}"`);
      return m[2] ? `${m[1]}: ${m[2]}` : m[1];
    });
    return `const { ${fields.join(", ")} } = ${ids.get(dep)};`;
  });
}

/** Bundle one entry file into a classic script. */
export function bundle(entry) {
  const order = [];
  const seen = new Set();
  const visit = (file, trail) => {
    if (trail.includes(file)) throw new Error(`import cycle: ${[...trail, file].join(" -> ")}`);
    if (seen.has(file)) return;
    const code = fs.readFileSync(file, "utf8");
    for (const m of code.matchAll(IMPORT_RE)) visit(path.resolve(path.dirname(file), m[2]), [...trail, file]);
    seen.add(file);
    order.push(file);
  };
  visit(entry, []);
  const ids = new Map(order.map((f, i) => [f, `__module${i}`]));
  const parts = ["(() => {", "\"use strict\";"];
  for (const file of order) {
    let code = fs.readFileSync(file, "utf8");
    code = rewriteImports(code, file, ids);
    if (file === entry) {
      code = code.replace(EXPORT_RE, "$1");
      parts.push(`// ---- ${path.relative(SRC, file)}`, code);
      continue;
    }
    const names = [...code.matchAll(EXPORT_RE)].map((m) => m[2]);
    code = code.replace(EXPORT_RE, "$1");
    parts.push(`// ---- ${path.relative(SRC, file)}`,
      `const ${ids.get(file)} = (() => {`, code, `return { ${names.join(", ")} };`, "})();");
  }
  parts.push("})();");
  const out = parts.join("\n");
  const leftover = /^\s*(import|export)\b/m.exec(out);
  if (leftover) throw new Error(`${entry}: can't bundle a statement starting "${leftover[1]}"`);
  return out;
}

export function manifestFor(browser, base) {
  const m = JSON.parse(JSON.stringify(base));
  if (browser === "firefox") {
    m.optional_permissions = [...m.optional_permissions, "devtools"];
    m.browser_specific_settings = {
      gecko: { id: GECKO_ID, strict_min_version: "128.0", data_collection_permissions: { required: ["none"] } },
    };
  } else if (browser === "chrome") {
    m.minimum_chrome_version = "121";
  } else {
    throw new Error(`unknown browser ${browser}`);
  }
  return m;
}

// --- icons: a filled rounded square with a light bar, as an RGBA PNG -------

const CRC_TABLE = Array.from({ length: 256 }, (_, n) => {
  let c = n;
  for (let k = 0; k < 8; k++) c = c & 1 ? 0xedb88320 ^ (c >>> 1) : c >>> 1;
  return c >>> 0;
});

function crc32(buf) {
  let c = 0xffffffff;
  for (const b of buf) c = CRC_TABLE[(c ^ b) & 0xff] ^ (c >>> 8);
  return (c ^ 0xffffffff) >>> 0;
}

function chunk(type, data) {
  const len = Buffer.alloc(4);
  len.writeUInt32BE(data.length);
  const td = Buffer.concat([Buffer.from(type, "ascii"), data]);
  const crc = Buffer.alloc(4);
  crc.writeUInt32BE(crc32(td));
  return Buffer.concat([len, td, crc]);
}

export function iconPng(size) {
  const rows = [];
  const r = Math.max(2, Math.round(size / 6));
  for (let y = 0; y < size; y++) {
    const row = [0];
    for (let x = 0; x < size; x++) {
      const dx = Math.max(r - x, x - (size - 1 - r), 0);
      const dy = Math.max(r - y, y - (size - 1 - r), 0);
      const inside = dx * dx + dy * dy <= r * r;
      const bar = y > size * 0.42 && y < size * 0.58 && x > size * 0.2 && x < size * 0.8;
      if (!inside) row.push(0, 0, 0, 0);
      else if (bar) row.push(255, 255, 255, 255);
      else row.push(46, 125, 50, 255);
    }
    rows.push(Buffer.from(row));
  }
  const ihdr = Buffer.alloc(13);
  ihdr.writeUInt32BE(size, 0);
  ihdr.writeUInt32BE(size, 4);
  ihdr[8] = 8;
  ihdr[9] = 6;
  return Buffer.concat([
    Buffer.from([0x89, 0x50, 0x4e, 0x47, 0x0d, 0x0a, 0x1a, 0x0a]),
    chunk("IHDR", ihdr),
    chunk("IDAT", zlib.deflateSync(Buffer.concat(rows))),
    chunk("IEND", Buffer.alloc(0)),
  ]);
}

// --- the build ---------------------------------------------------------------

function copyTree(from, to) {
  fs.mkdirSync(to, { recursive: true });
  for (const entry of fs.readdirSync(from, { withFileTypes: true })) {
    const src = path.join(from, entry.name);
    const dst = path.join(to, entry.name);
    if (entry.isDirectory()) copyTree(src, dst);
    else fs.copyFileSync(src, dst);
  }
}

function cleanOutput(dir) {
  // Removes only a folder this script made before (it holds the marker).
  if (!fs.existsSync(dir)) return;
  if (!dir.startsWith(DIST + path.sep) || !fs.existsSync(path.join(dir, MARKER))) {
    throw new Error(`${dir} exists and was not made by this build; move it away first`);
  }
  fs.rmSync(dir, { recursive: true });
}

export function build(browser, outRoot = DIST) {
  const out = path.join(outRoot, browser);
  if (outRoot === DIST) cleanOutput(out);
  copyTree(SRC, out);
  fs.rmSync(path.join(out, "manifest.base.json"));
  for (const entry of BUNDLED) fs.writeFileSync(path.join(out, entry), bundle(path.join(SRC, entry)));
  const base = JSON.parse(fs.readFileSync(path.join(SRC, "manifest.base.json"), "utf8"));
  const pkg = JSON.parse(fs.readFileSync(path.join(ROOT, "package.json"), "utf8"));
  base.version = pkg.version;
  fs.writeFileSync(path.join(out, "manifest.json"), `${JSON.stringify(manifestFor(browser, base), null, 2)}\n`);
  fs.mkdirSync(path.join(out, "icons"), { recursive: true });
  for (const size of [16, 48, 128]) fs.writeFileSync(path.join(out, "icons", `icon-${size}.png`), iconPng(size));
  fs.writeFileSync(path.join(out, MARKER), "made by scripts/build.mjs\n");
  return out;
}

if (process.argv[1] && path.resolve(process.argv[1]) === fileURLToPath(import.meta.url)) {
  const which = process.argv.slice(2);
  for (const browser of which.length ? which : ["chrome", "firefox"]) {
    console.log(`built ${path.relative(process.cwd(), build(browser))}`);
  }
}
