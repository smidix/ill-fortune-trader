import "server-only";
import { promises as fs } from "fs";
import path from "path";

// Small JSON file store on the app server (C:\trader\web\.data on the Windows server).
// Used for UI state that isn't trading data: chart drawings and the workspace layout.
const DIR = path.join(process.cwd(), ".data");
const SAFE = /^[A-Za-z0-9._-]{1,64}$/;
const queue = new Map<string, Promise<unknown>>();

function file(name: string) {
  if (!SAFE.test(name)) throw new Error("bad key");
  return path.join(DIR, `${name}.json`);
}

export async function readJson<T>(name: string, fallback: T): Promise<T> {
  try {
    return JSON.parse(await fs.readFile(file(name), "utf8")) as T;
  } catch {
    return fallback;
  }
}

/** Serialised read-modify-write per file, written atomically via a temp file. */
export async function updateJson<T>(name: string, fallback: T, fn: (cur: T) => T): Promise<T> {
  const prev = queue.get(name) ?? Promise.resolve();
  const next = prev.then(async () => {
    const cur = await readJson(name, fallback);
    const val = fn(cur);
    await fs.mkdir(DIR, { recursive: true });
    const tmp = `${file(name)}.${process.pid}.tmp`;
    await fs.writeFile(tmp, JSON.stringify(val));
    await fs.rename(tmp, file(name));
    return val;
  });
  queue.set(name, next.catch(() => undefined));
  return next;
}
