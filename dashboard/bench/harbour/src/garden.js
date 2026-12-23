// The kitchen garden behind the harbour: a grid of beds that are dug, planted, grown and picked.
export const BED_SIZE = 2; // metres
export const CROPS = {
  beans: { days: 3, seasons: ["spring", "summer"], yield: 8 },
  kale: { days: 5, seasons: ["autumn", "winter"], yield: 10 },
  onions: { days: 4, seasons: ["spring", "autumn"], yield: 6 },
};
export const WITHER_DAYS = 4; // days a ripe bed waits before it withers

export function createGarden({ x = 0, z = 0, cols, rows }) {
  const beds = [];
  for (let r = 0; r < rows; r++) {
    for (let c = 0; c < cols; c++) beds.push({ col: c, row: r, state: "grass", crop: null, age: 0 });
  }
  return { x, z, cols, rows, beds };
}

/** The beds whose middle lies inside the area { x, z, w, h }. */
export function bedsIn(garden, area) {
  return garden.beds.filter((b) => {
    const mx = garden.x + (b.col + 0.5) * BED_SIZE;
    const mz = garden.z + (b.row + 0.5) * BED_SIZE;
    return mx >= area.x && mx <= area.x + area.w && mz >= area.z && mz <= area.z + area.h;
  });
}

/**
 * Uses a tool on every bed in the area. Tools: "spade", "seeds" (needs crop and season) and "basket".
 * `room` is how many kilos the basket still holds: a bed is only picked when all of it fits.
 * Returns { changed, kilos, kilosByCrop }.
 */
export function workBeds(garden, area, tool, { crop = null, season = "spring", purse = null, room = Infinity } = {}) {
  const result = { changed: 0, kilos: 0, kilosByCrop: {} };
  for (const bed of bedsIn(garden, area)) {
    if (tool === "spade") {
      if (bed.state === "grass" || bed.state === "stalks" || bed.state === "withered") {
        bed.state = "dug";
        bed.crop = null;
        bed.age = 0;
        result.changed++;
      }
    } else if (tool === "seeds") {
      if (bed.state === "dug" && CROPS[crop] && CROPS[crop].seasons.includes(season)) {
        bed.state = "planted";
        bed.crop = crop;
        bed.age = 0;
        result.changed++;
      }
    } else if (tool === "basket") {
      if (bed.state === "ripe") {
        const kilos = CROPS[bed.crop].yield;
        if (result.kilos + kilos > room) continue;
        result.kilos += kilos;
        result.kilosByCrop[bed.crop] = (result.kilosByCrop[bed.crop] || 0) + kilos;
        bed.state = "stalks";
        bed.crop = null;
        bed.age = 0;
        result.changed++;
      }
    }
  }
  return result;
}

/** Called once per midnight: planted beds grow, ripe beds wither after WITHER_DAYS. */
export function growOvernight(garden) {
  for (const bed of garden.beds) {
    if (bed.state === "planted") {
      bed.age++;
      if (bed.age >= CROPS[bed.crop].days) {
        bed.state = "ripe";
        bed.age = 0;
      }
    } else if (bed.state === "ripe") {
      bed.age++;
      if (bed.age >= WITHER_DAYS) {
        bed.state = "withered";
        bed.crop = null;
        bed.age = 0;
      }
    }
  }
}
