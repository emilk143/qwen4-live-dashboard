// Merchant ships buy goods from the island's stores. A ship can only pay with the gold it has on board.
export const PRICES = { fish: 3, salt: 2, rope: 5 };

export function createShip(gold = 100) {
  return { gold, cargo: { fish: 0, salt: 0, rope: 0 } };
}

export function createIsland() {
  return { gold: 50, stock: { fish: 0, salt: 0, rope: 0 } };
}

/**
 * Sells up to `units` of a good to the ship. The amount is limited by the stock and by what the ship can pay.
 * Returns the units really sold. Nothing may appear or disappear: stock + cargo and both gold piles stay constant.
 */
export function sellToShip(island, ship, good, units) {
  const price = PRICES[good];
  const stock = island.stock[good] || 0;
  if (!price || units <= 0) return 0;
  const wanted = Math.min(units, stock);
  const sold = Math.min(wanted, Math.floor(ship.gold / price));
  if (sold <= 0) return 0;
  island.stock[good] = stock - sold;
  ship.cargo[good] += sold;
  ship.gold -= sold * price;
  island.gold += sold * price;
  return sold;
}

/** Sells the same number of units of every good, dearest good first. */
export function loadShip(island, ship, unitsEach) {
  const goods = Object.keys(PRICES).sort((a, b) => PRICES[b] - PRICES[a]);
  const out = {};
  for (const good of goods) out[good] = sellToShip(island, ship, good, unitsEach);
  return out;
}
