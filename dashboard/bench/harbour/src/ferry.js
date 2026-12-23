// The ferry sails West Pier -> Old Harbour -> East Lighthouse -> Old Harbour -> West Pier, all day long.
import { STOPS } from "./places.js";

export const FERRY_SPEED = 4; // metres per game minute
export const DOCK_MINUTES = { west: 15, mid: 10, east: 20 };
export const ROUTE = ["west", "mid", "east", "mid"];

/** The ferry starts at West Pier and has just docked. */
export function createFerry() {
  return { leg: 0, status: "docked", at: "west", to: "mid", x: STOPS.west.x, wait: DOCK_MINUTES.west, trips: 0 };
}

function sail(ferry) {
  ferry.status = "sailing";
  ferry.at = null;
}

function dock(ferry) {
  ferry.x = STOPS[ferry.to].x;
  ferry.leg = (ferry.leg + 1) % ROUTE.length;
  ferry.at = ROUTE[ferry.leg];
  ferry.to = ROUTE[(ferry.leg + 1) % ROUTE.length];
  ferry.status = "docked";
  ferry.wait = DOCK_MINUTES[ferry.at];
  if (ferry.leg === 0) ferry.trips += 1;
}

/** Moves the ferry on by game minutes. Left-over minutes carry on into the next part of the trip. */
export function stepFerry(ferry, minutes) {
  let left = minutes;
  while (left > 1e-9) {
    if (ferry.status === "docked") {
      const used = Math.min(left, ferry.wait);
      ferry.wait -= used;
      left -= used;
      if (ferry.wait <= 1e-9) sail(ferry);
      continue;
    }
    const target = STOPS[ferry.to].x;
    // The direction follows from where the stop lies: Old Harbour is east of West Pier but west of the lighthouse.
    const dir = target >= ferry.x ? 1 : -1;
    const need = Math.max(0, (target - ferry.x) * dir) / FERRY_SPEED;
    const used = Math.min(left, need);
    ferry.x += dir * FERRY_SPEED * used;
    left -= used;
    if (used >= need) dock(ferry);
  }
  return ferry;
}
