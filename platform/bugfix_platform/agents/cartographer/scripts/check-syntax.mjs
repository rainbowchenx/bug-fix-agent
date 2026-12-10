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
// 退出码：0 = 没有新增问题；1 = 有新增问题；2 = 脚本自身跑不起来（仓里没装 TypeScript）。

import { readFileSync } from "node:fs";
import { createRequire } from "node:module";
import { dirname, join, resolve } from "node:path";

function isFile(path) {
  try {
    readFileSync(path);
    return true;
  } catch {
    return false;
  }
}

function loadFrom(startDirs, name) {
  // 只用业务仓自己装的版本（解析口径与该仓一致）。平台不内置解析器：
  // 仓里没装就是没装，由调用方按「检查无法执行」记录，不假装检查过。
  for (const start of startDirs) {
    const found = resolveUp(start, name);
    if (found) return found;
  }
  return null;
}

// 从 ``start`` 起沿目录向上找 ``node_modules/<name>``。
function resolveUp(start, name) {
  let dir = resolve(start);
  for (;;) {
    const pkg = join(dir, "node_modules", name);
    if (isFile(join(pkg, "package.json"))) {
      try {
        return createRequire(join(pkg, "package.json"))(name);
      } catch {
        return null;
      }
    }
    const parent = dirname(dir);
    if (parent === dir) return null;
    dir = parent;
  }
}

function parseScript(ts, code, fileName, lineOffset) {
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

const SCRIPT_KIND = { ".js": "JS", ".mjs": "JS", ".cjs": "JS", ".jsx": "JSX", ".ts": "TS", ".tsx": "TSX" };

// .vue 的 <script> 段按 TSX 解析：业务代码常在 .vue 里写 JSX（return <p>…</p>），
// 按 TS 解析会把它们全部误报成语法错误。TSX 是 TS 的超集，普通 JS / TS 代码同样适用。
function vueScriptProblems(ts, content, rel, lineOffset) {
  return parseScript(ts, content, rel + ".tsx", lineOffset);
}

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
      .map((b) => ({ content: b.content, lineOffset: b.loc.start.line - 1 }));
  }
  const d = vue2.parseComponent(text);
  return [d.script, d.scriptSetup]
    .filter(Boolean)
    .map((b) => ({ content: b.content, lineOffset: countLines(text.slice(0, b.start)) }));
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

export function checkFile(ts, compilers, root, rel) {
  // 补丁新建的文件在改动前的源仓里不存在：基准里它没有问题。
  if (!isFile(join(root, rel))) return { problems: [], templateChecked: true };
  const text = readFileSync(join(root, rel), "utf8");
  if (extOf(rel) !== ".vue") return { problems: parseScript(ts, text, rel, 0), templateChecked: true };
  const sfc = compilers.vue3;
  const splitter = sfc || compilers.vue2;
  if (!splitter) return { problems: [], templateChecked: false };
  const template = templateProblems(compilers.vue3, compilers.vue2, text, rel);
  const problems = (template || []).concat(
    ...scriptBlocks(compilers.vue3, compilers.vue2, text).map((b) => vueScriptProblems(ts, b.content, rel, b.lineOffset)),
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
  const ts = loadFrom([deps], "typescript");
  if (!ts) {
    process.stderr.write("syntax check unavailable: parser not found (typescript)\n");
    return 2;
  }
  // Vue 编译器只认业务仓自己装的版本：版本不符会把另一版的合法写法报成错误。
  const sfc = loadFrom([deps], "@vue/compiler-sfc");
  const compilers = {
    vue3: isVue3Compiler(sfc) ? sfc : null,
    vue2: loadFrom([deps], "vue-template-compiler"),
  };
  const files = {};
  const uncheckedTemplates = [];
  for (const rel of readJson(listPath)) {
    const result = checkFile(ts, compilers, root, rel);
    files[rel] = result.problems;
    if (!result.templateChecked) uncheckedTemplates.push(rel);
  }
  const added = addedProblems(files, baseIndex >= 0 ? readJson(rest[baseIndex + 1]) : null);
  process.stdout.write(JSON.stringify({ files, added, uncheckedTemplates }) + "\n");
  return added.length ? 1 : 0;
}

process.exitCode = main(process.argv.slice(2));
