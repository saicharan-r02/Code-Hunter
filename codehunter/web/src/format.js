// Small words for times and counts, shared by the pages.
export const ago = (seconds) => {
  const s = Math.max(0, Math.round(Date.now() / 1000 - seconds));
  if (s < 45) return "just now";
  const units = [["day", 86400], ["hour", 3600], ["minute", 60]];
  for (const [name, size] of units) if (s >= size) { const n = Math.round(s / size); return `${n} ${name}${n > 1 ? "s" : ""} ago`; }
  return "just now";
};
export const plural = (n, word) => `${n} ${word}${n === 1 ? "" : "s"}`;
