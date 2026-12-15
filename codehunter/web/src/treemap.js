// Lays the files of a repository out as a map: one block per folder (squarified, so blocks stay near-square),
// one tile per file inside its folder's block. Pure functions: easy to test, no drawing here.

export function squarify(items, x, y, w, h) {
  const total = items.reduce((s, i) => s + i.value, 0);
  if (!items.length || total <= 0 || w <= 0 || h <= 0) return [];
  const nodes = items.map((i) => ({ ...i, area: (i.value / total) * w * h }));
  const out = [];
  let rect = { x, y, w, h };
  let row = [];
  const sum = (r) => r.reduce((a, n) => a + n.area, 0);
  const worst = (r, side) => {
    const s = sum(r);
    const areas = r.map((n) => n.area);
    return Math.max((side * side * Math.max(...areas)) / (s * s), (s * s) / (side * side * Math.min(...areas)));
  };
  const place = (r) => {
    const s = sum(r);
    if (rect.w >= rect.h) {                              // a column on the left
      const cw = s / rect.h;
      let yy = rect.y;
      for (const n of r) { const hh = n.area / cw; out.push({ ...n, x: rect.x, y: yy, w: cw, h: hh }); yy += hh; }
      rect = { x: rect.x + cw, y: rect.y, w: rect.w - cw, h: rect.h };
    } else {                                             // a row on the top
      const rh = s / rect.w;
      let xx = rect.x;
      for (const n of r) { const ww = n.area / rh; out.push({ ...n, x: xx, y: rect.y, w: ww, h: rh }); xx += ww; }
      rect = { x: rect.x, y: rect.y + rh, w: rect.w, h: rect.h - rh };
    }
  };
  for (const n of nodes) {
    const side = Math.min(rect.w, rect.h);
    if (!row.length || worst([...row, n], side) <= worst(row, side)) row.push(n);
    else { place(row); row = [n]; }
  }
  if (row.length) place(row);
  return out;
}

// Folder of a path, one level deep; a folder that holds most of the project is split one level further.
export function groupFiles(paths) {
  const top = (p) => (p.includes("/") ? p.split("/")[0] : "");
  const groups = new Map();
  for (const p of paths) {
    const k = top(p);
    if (!groups.has(k)) groups.set(k, []);
    groups.get(k).push(p);
  }
  if (paths.length >= 30) {
    for (const [name, list] of [...groups]) {
      if (name && list.length > paths.length * 0.4) {
        groups.delete(name);
        for (const p of list) {
          const parts = p.split("/");
          const k = parts.length > 2 ? `${parts[0]}/${parts[1]}` : `${parts[0]}/`;
          if (!groups.has(k)) groups.set(k, []);
          groups.get(k).push(p);
        }
      }
    }
  }
  return [...groups].map(([name, list]) => ({ name: name || "(project root)", paths: list.sort() }))
    .sort((a, b) => b.paths.length - a.paths.length || a.name.localeCompare(b.name));
}

const TILE_AREA = 13000;                                  // room for one file on a small project
export const MAP_MAX_HEIGHT = 560;

export function layoutMap(paths) {
  const n = Math.max(1, paths.length);
  const width = Math.round(Math.min(1000, Math.max(440, Math.sqrt(n * TILE_AREA * 2.3))));
  const height = Math.round(Math.max(150, Math.min(MAP_MAX_HEIGHT, (n * TILE_AREA) / width)));
  const gap = 5;
  const groups = groupFiles(paths);
  const blocks = squarify(groups.map((g) => ({ ...g, value: g.paths.length })), 0, 0, width, height);
  const tiles = [];
  const folders = [];
  for (const b of blocks) {
    const pad = 4;
    const label = b.w > 70 && b.h > 46 ? 16 : 0;          // room for the folder name only when the block is big enough
    const ix = b.x + pad, iy = b.y + pad + label, iw = b.w - pad * 2, ih = b.h - pad * 2 - label;
    folders.push({ name: b.name, x: b.x + gap / 2, y: b.y + gap / 2, w: b.w - gap, h: b.h - gap, label: label > 0, count: b.paths.length });
    const count = b.paths.length;
    const cols = Math.max(1, Math.min(count, Math.round(Math.sqrt((count * iw) / Math.max(ih, 1)))));
    const rows = Math.ceil(count / cols);
    const cw = iw / cols, ch = ih / rows;
    b.paths.forEach((path, i) => {
      const cx = ix + (i % cols) * cw, cy = iy + Math.floor(i / cols) * ch;
      tiles.push({ path, folder: b.name, x: cx + 1.5, y: cy + 1.5, w: Math.max(2, cw - 3), h: Math.max(2, ch - 3) });
    });
  }
  return { width, height, tiles, folders };
}
