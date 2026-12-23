// Where things are on the island. x runs west to east in metres, z runs north to south.
export const STOPS = {
  west: { name: "West Pier", x: -120, z: 0 },
  mid: { name: "Old Harbour", x: 0, z: 0 },
  east: { name: "East Lighthouse", x: 160, z: 0 },
};

export const STORES = {
  fishHall: { x: -10, z: 30, good: "fish" },
  saltShed: { x: -130, z: 20, good: "salt" },
  ropeWalk: { x: 140, z: 25, good: "rope" },
};

/** Distance along the ground between two places. */
export function distance(a, b) {
  return Math.hypot(a.x - b.x, a.z - b.z);
}

/** The stop nearest to a point. */
export function nearestStop(point) {
  let best = null;
  for (const [id, stop] of Object.entries(STOPS)) {
    const d = distance(stop, point);
    if (!best || d < best.d) best = { id, d };
  }
  return best.id;
}
