import { CONTEXT_CHARS } from "./config.mjs";

export function quote(exact, before, after) {
  return {
    exact,
    prefix: before.slice(-CONTEXT_CHARS),
    suffix: after.slice(0, CONTEXT_CHARS),
  };
}

export function locate(text, selector) {
  const exact = selector?.exact || "";
  if (!exact) return -1;
  const prefix = selector.prefix || "";
  const suffix = selector.suffix || "";
  let best = -1;
  let bestScore = -1;
  for (let at = text.indexOf(exact); at !== -1; at = text.indexOf(exact, at + 1)) {
    const score =
      trailingMatch(text.slice(0, at), prefix) +
      leadingMatch(text.slice(at + exact.length), suffix);
    if (score > bestScore) {
      best = at;
      bestScore = score;
    }
  }
  return best;
}

function trailingMatch(text, context) {
  let matched = 0;
  while (
    matched < context.length &&
    matched < text.length &&
    text[text.length - 1 - matched] === context[context.length - 1 - matched]
  ) {
    matched += 1;
  }
  return matched;
}

function leadingMatch(text, context) {
  let matched = 0;
  while (matched < context.length && matched < text.length && text[matched] === context[matched]) {
    matched += 1;
  }
  return matched;
}
