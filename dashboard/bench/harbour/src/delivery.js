// Goods go from the stores to the market, by boat (big loads) or by cart (small loads).
// The harbour office keeps books: for every good, sent = arrived + onTheWay at any moment.
export const KEEP_IN_STORE = 8; // a store never sends its last units
export const CART_MAX = 6;
export const BOAT_MAX = 25;
export const BOAT_FROM = 40; // from this stock on, the load goes by boat
export const CARTS = 3;
export const TRAVEL_MINUTES = { cart: 35, boat: 90 };

export function createDelivery() {
  return { market: {}, sent: {}, arrived: {}, onTheWay: {}, carts: [], boats: [], delivered: 0 };
}

function bump(book, good, qty) {
  book[good] = (book[good] || 0) + qty;
}

/** What a store with this much stock sends next: { by, qty }, or null when it keeps everything. */
export function planLoad(stock) {
  const spare = stock - KEEP_IN_STORE;
  if (spare <= 0) return null;
  if (stock >= BOAT_FROM) return { by: "boat", qty: Math.min(BOAT_MAX, Math.floor(spare / 3)) };
  return { by: "cart", qty: Math.min(CART_MAX, spare) };
}

/** Sends one load of a good when a carrier is free. Returns the units sent. */
export function send(delivery, store, good) {
  const plan = planLoad(store[good] || 0);
  if (!plan || plan.qty <= 0) return 0;
  const line = plan.by === "boat" ? delivery.boats : delivery.carts;
  if (plan.by === "boat" ? line.length >= 1 : line.length >= CARTS) return 0;
  store[good] -= plan.qty;
  line.push({ good, qty: plan.qty, left: TRAVEL_MINUTES[plan.by] });
  bump(delivery.sent, good, plan.qty);
  bump(delivery.onTheWay, good, plan.qty);
  return plan.qty;
}

function unloadBoat(delivery, boat) {
  bump(delivery.market, boat.good, boat.qty);
  bump(delivery.arrived, boat.good, boat.qty);
  bump(delivery.onTheWay, boat.good, -boat.qty);
  delivery.delivered++;
}

function unloadCart(delivery, cart) {
  bump(delivery.market, cart.good, cart.qty);
  bump(delivery.arrived, cart.good, cart.qty);
  bump(delivery.onTheWay, cart.good, -cart.qty);
  delivery.delivered++;
}

/** Moves every carrier on by game minutes and unloads those that arrive. */
export function stepDelivery(delivery, minutes) {
  for (const boat of delivery.boats) boat.left -= minutes;
  for (const cart of delivery.carts) cart.left -= minutes;
  for (const boat of delivery.boats.filter((b) => b.left <= 0)) unloadBoat(delivery, boat);
  for (const cart of delivery.carts.filter((c) => c.left <= 0)) unloadCart(delivery, cart);
  delivery.boats = delivery.boats.filter((b) => b.left > 0);
  delivery.carts = delivery.carts.filter((c) => c.left > 0);
  return delivery;
}
