// Visitors walk around the island between their arrival and their departure. Only some of them can be drawn.
export const MAX_DRAWN = 80;

/** A visitor is out from `arrive` up to (not including) `leave`, in minutes of the day. */
export function isOut(visitor, minute) {
  return minute >= visitor.arrive && minute < visitor.leave;
}

/**
 * The indexes of the visitors to draw: those who are out now, nearest to the camera first, at most `limit`.
 * Without a camera ({ x, z }) they stay in list order.
 */
export function visitorsToDraw(visitors, minute, camera, limit = MAX_DRAWN) {
  const out = [];
  for (let i = 0; i < visitors.length; i++) {
    if (isOut(visitors[i], minute)) out.push(i);
  }
  if (camera) {
    const far = (i) => (visitors[i].x - camera.x) ** 2 + (visitors[i].z - camera.z) ** 2;
    out.sort((a, b) => far(a) - far(b) || a - b);
  }
  return out.slice(0, limit);
}

export function countOut(visitors, minute) {
  return visitors.reduce((n, v) => n + (isOut(v, minute) ? 1 : 0), 0);
}
