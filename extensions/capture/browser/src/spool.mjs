import { SPOOL_LIMIT } from "./config.mjs";
import { sha256Hex } from "./pkce.mjs";

export class SpoolFull extends Error {
  constructor(limit) {
    super(`the offline queue holds ${limit} captures; connect to the region to clear it`);
    this.name = "SpoolFull";
    this.code = "SPOOL_FULL";
  }
}

export function createSpool(store, { limit = SPOOL_LIMIT, digest = sha256Hex, now = Date.now } = {}) {
  let chain = Promise.resolve();

  function exclusive(task) {
    const run = chain.then(task);
    chain = run.catch(() => {});
    return run;
  }

  async function read() {
    return store.read("spool", []);
  }

  return {
    list() {
      return exclusive(read);
    },

    add(payload) {
      return exclusive(async () => {
        const key = await digest(JSON.stringify(payload));
        const entries = await read();
        if (entries.some((entry) => entry.key === key)) {
          return { key, queued: false };
        }
        if (entries.length >= limit) throw new SpoolFull(limit);
        entries.push({ key, payload, attempts: 0, queuedAt: now() });
        await store.write("spool", entries);
        return { key, queued: true };
      });
    },

    replay(send) {
      return exclusive(async () => {
        const summary = { sent: 0, refused: 0, kept: 0 };
        const keys = (await read()).map((entry) => entry.key);
        for (const key of keys) {
          const item = (await read()).find((entry) => entry.key === key);
          if (!item) continue;
          let verdict;
          try {
            verdict = await send(item.payload, item.key);
          } catch {
            verdict = "retry";
          }
          if (verdict === "sent" || verdict === "refused") {
            summary[verdict === "sent" ? "sent" : "refused"] += 1;
            await store.write(
              "spool",
              (await read()).filter((entry) => entry.key !== key),
            );
          } else {
            summary.kept += 1;
            await store.write(
              "spool",
              (await read()).map((entry) =>
                entry.key === key ? { ...entry, attempts: entry.attempts + 1 } : entry,
              ),
            );
          }
        }
        return summary;
      });
    },
  };
}
