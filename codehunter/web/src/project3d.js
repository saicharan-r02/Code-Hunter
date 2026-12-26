// World axes: x right, y up, z toward the viewer.
export function projector({ yaw, pitch, scale, cx, cy }) {
  const cos = Math.cos(yaw), sin = Math.sin(yaw), cp = Math.cos(pitch), sp = Math.sin(pitch);
  return (x, y, z) => {
    const rx = x * cos - z * sin;
    const rz = x * sin + z * cos;
    return [cx + rx * scale, cy + (rz * sp - y * cp) * scale, rz * cp + y * sp];
  };
}

export const ease = (current, target, dt, speed = 7) => current + (target - current) * (1 - Math.exp(-speed * dt));

const rgb = (colour) => {
  if (colour.startsWith("rgb")) return colour.match(/\d+/g).slice(0, 3).map(Number);
  const h = colour.trim().replace("#", "");
  const full = h.length === 3 ? h.split("").map((c) => c + c).join("") : h;
  return [0, 2, 4].map((i) => parseInt(full.slice(i, i + 2), 16) || 0);
};
export function mix(a, b, t) {
  const x = rgb(a), y = rgb(b);
  return `rgb(${x.map((v, i) => Math.round(v + (y[i] - v) * t)).join(",")})`;
}

export function inside(point, polygon) {
  let hit = false;
  for (let i = 0, j = polygon.length - 1; i < polygon.length; j = i, i += 1) {
    const [xi, yi] = polygon[i], [xj, yj] = polygon[j];
    if (yi > point[1] !== yj > point[1] && point[0] < ((xj - xi) * (point[1] - yi)) / (yj - yi) + xi) hit = !hit;
  }
  return hit;
}
