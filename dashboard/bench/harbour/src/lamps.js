// The lighthouse puzzle: lamps send beams over a grid, buoys want a beam of their own colour.
//   lamp   { x, y, dir, colour }          dir is "N", "E", "S" or "W"
//   piece  { x, y, type, turn, colour }   "mirror" turns a beam, "splitter" turns it and also lets it through,
//                                         "glass" gives it a new colour, "rock" stops it
//   buoy   { x, y, colour }               lit when a beam of exactly its colour reaches it
export const STEP = { N: [0, -1], E: [1, 0], S: [0, 1], W: [-1, 0] };
const TURN = {
  "/": { N: "E", E: "N", S: "W", W: "S" },
  "\\": { N: "W", W: "N", S: "E", E: "S" },
};

export function createLevel({ width, height, lamps = [], pieces = [], buoys = [] }) {
  return { width, height, lamps, pieces, buoys };
}

function pieceAt(level, x, y) {
  return level.pieces.find((p) => p.x === x && p.y === y) || null;
}

/** Follows every beam. Returns { cells, lit }: the cells passed (with direction and colour) and the indexes of the lit buoys. */
export function traceBeams(level) {
  const queue = level.lamps.map((l) => ({ x: l.x, y: l.y, dir: l.dir, colour: l.colour }));
  // A beam that was already followed through a cell, in the same direction and colour, is not followed again.
  // This also ends beams that run in a circle.
  const seen = new Set();
  const cells = [];
  while (queue.length) {
    let { x, y, dir, colour } = queue.shift();
    for (;;) {
      x += STEP[dir][0];
      y += STEP[dir][1];
      if (x < 0 || y < 0 || x >= level.width || y >= level.height) break;
      const key = x + "," + y + "," + dir + "," + colour;
      if (seen.has(key)) break;
      seen.add(key);
      cells.push({ x, y, dir, colour });
      const piece = pieceAt(level, x, y);
      if (!piece) continue;
      if (piece.type === "rock") break;
      if (piece.type === "glass") colour = piece.colour;
      if (piece.type === "splitter") queue.push({ x, y, dir: TURN[piece.turn][dir], colour });
      if (piece.type === "mirror") dir = TURN[piece.turn][dir];
    }
  }
  const lit = [];
  level.buoys.forEach((b, i) => {
    if (cells.some((c) => c.x === b.x && c.y === b.y && c.colour === b.colour)) lit.push(i);
  });
  return { cells, lit };
}

export function isSolved(level) {
  return traceBeams(level).lit.length === level.buoys.length;
}
