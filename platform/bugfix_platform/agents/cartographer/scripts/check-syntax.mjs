// 改码后的基础语法检查：JS / TS / JSX / TSX / Vue 单文件组件。
//
// 只做「能不能解析」，不做类型检查和 lint —— 那两项由各仓自己的 tsc / eslint 负责。
// 存在的理由：出现过改码后多一个括号、少一个逗号，整个文件报错、页面直接显示不出来。
//
// 用法：node check-syntax.mjs <仓根> <文件列表json> [--base <基准json>] [--deps <源仓目录>]
//   <文件列表json>：要检查的文件（相对仓根），JSON 数组。
//   --base：改动前同样命令的输出。给了就只报新增问题（存量问题不算失败）。
//   --deps：从哪个目录开始向上找业务仓的 node_modules。默认用仓根；被检查的文件在
//           隔离 worktree 里时传源仓目录。
// 输出：JSON 对象 { files: { "<路径>": ["<行:列> <消息>", ...] }, added: [...], uncheckedTemplates: [...] }。
//       uncheckedTemplates：装了 TypeScript 但没有与该仓 Vue 版本匹配的编译器、
//       因而没检查模板的 .vue 文件。
// 退出码：0 = 没有新增问题；1 = 有新增问题；2 = 无法执行适用的语法检查。

import { readFileSync, statSync } from "node:fs";
import { spawnSync } from "node:child_process";
import * as nodeModule from "node:module";
import { createRequire } from "node:module";
import { dirname, join, resolve } from "node:path";

function isFile(path) {
  return statSync(path, { throwIfNoEntry: false })?.isFile();
}

// Resolve package-local tools before hoisted dependencies. Never use a compiler
// from another repository above the supplied source root.
function projectTools(deps, rel) {
  const dirs = [];
  const root = resolve(deps);
  let dir = dirname(resolve(root, rel));
  for (;;) {
    dirs.push(dir);
    if (dir === root) break;
    if (dirname(dir) === dir) throw new Error("file outside repository");
    dir = dirname(dir);
  }
  function find(name, metadata = false) {
    for (const folder of dirs) {
      const path = join(folder, "node_modules", name, "package.json");
      if (isFile(path)) return metadata ? readJson(path) : createRequire(path)(dirname(path));
    }
    return null;
  }
  const pkgDir = dirs.find((p) => isFile(join(p, "package.json")));
  const pkg = pkgDir && readJson(join(pkgDir, "package.json"));
  const ts = find("typescript");
  const babel = ts ? null : find("@babel/parser");
  const compilers = { vue3: null, vue2: null };
  if (extOf(rel) === ".vue") {
    const version = find("vue", true)?.version || pkg?.dependencies?.vue || pkg?.devDependencies?.vue;
    const major = String(version || "").match(/^[~^]?([23])(?:\.|$)/)?.[1];
    if (major !== "2") {
      const sfc = find("vue/compiler-sfc") || find("@vue/compiler-sfc");
      if (isVue3Compiler(sfc)) compilers.vue3 = sfc;
    }
    if (!compilers.vue3 && major !== "3") compilers.vue2 = find("vue-template-compiler");
  }
  return { ts, babel, pkg, compilers };
}

function nativeSyntax(tools, code, fileName, offset) {
  const kind = SCRIPT_KIND[extOf(fileName)];
  if (tools.babel) {
    const plugins = [];
    if (kind === "TS" || kind === "TSX") plugins.push("typescript");
    if (kind !== "TS") plugins.push("jsx");
    try {
      tools.babel.parse(code, { sourceType: "unambiguous", plugins });
      return [];
    } catch (error) {
      if (!error.loc) throw error;
      return [`${error.loc.line + offset}:${error.loc.column + 1} ${error.message}`];
    }
  }
  if (kind === "TS" && typeof nodeModule.stripTypeScriptTypes === "function") {
    try {
      nodeModule.stripTypeScriptTypes(code, { mode: "transform" });
      return [];
    } catch (error) {
      if (error.code === "ERR_INVALID_TYPESCRIPT_SYNTAX" || error instanceof SyntaxError) return [error.message];
      throw error;
    }
  }
  if (kind !== "JS") throw new Error("syntax parser not found for " + fileName);
  const ext = extOf(fileName);
  const mode = ext === ".cjs" || (ext !== ".mjs" && tools.pkg?.type === "commonjs") ? "commonjs" : "module";
  const result = spawnSync(process.execPath, ["--check", "--input-type=" + mode],
    { input: code, encoding: "utf8", timeout: 15000 });
  if (result.status === 0) return [];
  const message = result.stderr?.match(/SyntaxError: [^\n]+/);
  if (!message) throw new Error("node syntax check unavailable");
  return [message[0]];
}

function parseScript(tools, code, fileName, lineOffset) {
  const { ts } = tools;
  if (!ts) return nativeSyntax(tools, code, fileName, lineOffset);
  const kind = SCRIPT_KIND[extOf(fileName)] || "TS";
  const file = ts.createSourceFile(fileName, code, ts.ScriptTarget.Latest, true, ts.ScriptKind[kind]);
  return file.parseDiagnostics.map((d) => {
    const { line, character } = file.getLineAndCharacterOfPosition(d.start);
    return `${line + 1 + lineOffset}:${character + 1} ${ts.flattenDiagnosticMessageText(d.messageText, " ")}`;
  });
}

function extOf(name) {
  const dot = name.lastIndexOf(".");
  return dot < 0 ? "" : name.slice(dot).toLowerCase();
}

const SCRIPT_KIND = { ".js": "JS", ".mjs": "JS", ".cjs": "JS", ".jsx": "JSX", ".ts": "TS", ".cts": "TS", ".mts": "TS", ".tsx": "TSX" };

function countLines(text) {
  let lines = 0;
  for (let i = 0; i < text.length; i += 1) if (text.charCodeAt(i) === 10) lines += 1;
  return lines;
}

// 模板结构检查依赖与业务仓 Vue 版本匹配的编译器：Vue 2 → vue-template-compiler，
// Vue 3 → @vue/compiler-sfc。用错版本会把另一版的合法写法（如 <template functional>）
// 报成错误，所以两套接口分开适配，且只在业务仓确实装了对应版本时才检查模板。
function templateProblems(sfc, vue2, text, rel) {
  if (sfc) {
    const { errors } = sfc.parse(text, { filename: rel });
    return errors.map((e) => `template ${e.loc?.start?.line ?? "?"}:${e.loc?.start?.column ?? "?"} ${e.message}`);
  }
  if (vue2) {
    const block = vue2.parseComponent(text).template;
    if (!block) return [];
    const line = countLines(text.slice(0, block.start)) + 1;
    return vue2.compile(block.content).errors.map((e) => `template ${line}:1 ${e}`);
  }
  return null;
}

function scriptBlocks(sfc, vue2, text) {
  if (sfc) {
    const { descriptor } = sfc.parse(text, { filename: "x.vue" });
    return [descriptor.script, descriptor.scriptSetup]
      .filter(Boolean)
      .map((b) => ({ content: b.content, lang: b.lang, lineOffset: b.loc.start.line - 1 }));
  }
  const d = vue2.parseComponent(text);
  return [d.script, d.scriptSetup]
    .filter(Boolean)
    .map((b) => ({ content: b.content, lang: b.lang, lineOffset: countLines(text.slice(0, b.start)) }));
}

// 只有 Vue 3 的 @vue/compiler-sfc 才返回 { descriptor, errors }。Vue 2.7 的依赖树里也有一个
// 同名包，但它的 parse() 直接返回 descriptor（没有 errors，也没有 loc），接口不同，不能当 Vue 3 用。
function isVue3Compiler(sfc) {
  if (!sfc || typeof sfc.parse !== "function") return false;
  try {
    return Boolean(sfc.parse("<template><div/></template>", { filename: "x.vue" }).descriptor);
  } catch {
    return false;
  }
}

export function checkFile(tools, root, rel) {
  const { compilers } = tools;
  if (!isFile(join(root, rel))) throw new Error("missing candidate: " + rel);
  const text = readFileSync(join(root, rel), "utf8");
  if (extOf(rel) !== ".vue") return { problems: parseScript(tools, text, rel, 0), templateChecked: true };
  const sfc = compilers.vue3;
  const splitter = sfc || compilers.vue2;
  if (!splitter) return { problems: [], templateChecked: false };
  const template = templateProblems(compilers.vue3, compilers.vue2, text, rel);
  const problems = (template || []).concat(
    ...scriptBlocks(compilers.vue3, compilers.vue2, text).map((b) => {
      const lang = b.lang || (tools.ts || tools.babel ? "jsx" : "js");
      if (!["js", "jsx", "ts", "tsx"].includes(lang)) throw new Error("unknown Vue script language");
      return parseScript(tools, b.content, rel + "." + lang, b.lineOffset);
    }),
  );
  return { problems, templateChecked: template !== null };
}

function readJson(path) {
  return path ? JSON.parse(readFileSync(path, "utf8")) : null;
}

// 比对时去掉「行:列」：改动在存量问题上方增删行，它的位置会顺延，按原文比会被误判成新增。
// 按问题文本计数，改动后同一问题出现得比改动前多才算新增。
function withoutPosition(problem) {
  return problem.replace(/^(template )?(\d+|\?):(\d+|\?) /, "$1");
}

function addedProblems(current, base) {
  const out = [];
  for (const [file, problems] of Object.entries(current)) {
    const before = new Map();
    for (const problem of (base && base.files && base.files[file]) || []) {
      const key = withoutPosition(problem);
      before.set(key, (before.get(key) || 0) + 1);
    }
    for (const problem of problems) {
      const key = withoutPosition(problem);
      const left = before.get(key) || 0;
      if (left > 0) before.set(key, left - 1);
      else out.push({ file, problem });
    }
  }
  return out;
}

function main(argv) {
  const [root, listPath, ...rest] = argv;
  if (!root || !listPath) {
    process.stderr.write("usage: node check-syntax.mjs <repo root> <file list json> [--base <json>] [--deps <dir>]\n");
    return 2;
  }
  const baseIndex = rest.indexOf("--base");
  // 被检查的文件常在隔离 worktree 里，那里没有 node_modules；--deps 指出源仓位置，
  // 解析器从那里向上找。只认这一个来源，不向别处兜底。
  const depsIndex = rest.indexOf("--deps");
  const deps = depsIndex >= 0 ? rest[depsIndex + 1] : root;
  const files = {};
  const uncheckedTemplates = [];
  for (const rel of readJson(listPath)) {
    const result = checkFile(projectTools(deps, rel), root, rel);
    files[rel] = result.problems;
    if (!result.templateChecked) uncheckedTemplates.push(rel);
  }
  const added = addedProblems(files, baseIndex >= 0 ? readJson(rest[baseIndex + 1]) : null);
  process.stdout.write(JSON.stringify({ files, added, uncheckedTemplates }) + "\n");
  return added.length ? 1 : 0;
}

try {
  process.exitCode = main(process.argv.slice(2));
} catch (error) {
  process.stderr.write("syntax check unavailable: " + error.message + "\n");
  process.exitCode = 2;
}
