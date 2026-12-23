// node --permission --allow-fs-read=<bench> --allow-fs-read=<dir> grade.mjs <id> <dir>  -> one JSON line
import path from "node:path"; import fs from "node:fs"; import { pathToFileURL } from "node:url"; import { TASKS } from "./tasks.mjs";
const [id, dir] = process.argv.slice(2); const t = TASKS.find((x) => x.id === id); const res = []; const ok = (n, v, d = "") => res.push([n, !!v, String(d ?? "").slice(0, 200)]);
const log = console.log; console.log = console.warn = console.error = () => {};
try {
  let m; const text = fs.existsSync(path.join(dir, "answer.txt")) ? fs.readFileSync(path.join(dir, "answer.txt"), "utf8") : "";
  if (t.kind === "write") m = await import(pathToFileURL(path.join(dir, "answer.mjs")).href);
  else if (t.kind === "fix") { m = (p) => import(pathToFileURL(path.join(dir, p)).href); m.dir = dir; m.text = text; }
  else m = { text };
  await t.grade(m, ok);
} catch (e) { ok("ran without error", false, e && e.message); }
const pass = res.length > 0 && res.every((r) => r[1]);
log(JSON.stringify({ pass, good: res.filter((r) => r[1]).length, total: res.length, failed: res.filter((r) => !r[1]).map((r) => r[0] + (r[2] ? " (" + r[2] + ")" : "")) })); process.exit(0);
