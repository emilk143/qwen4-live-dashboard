// The island clock. One in-game day has 1440 minutes and starts at midnight.
export const MINUTES_IN_DAY = 1440;
export const REAL_SECONDS_PER_DAY = 180; // at speed 1
export const SPEEDS = [1, 3, 10];
export const NIGHT_START = 18 * 60;
export const NIGHT_END = 6 * 60;
export const SEASONS = ["spring", "summer", "autumn", "winter"];
export const DAYS_PER_SEASON = 12;

/** A new game starts on day 1 at 06:00. */
export function createClock() {
  return { day: 1, minutes: 360, speed: 1 };
}

/**
 * Moves the clock on by real seconds. `minutes` wraps at 1440, one day is added per midnight crossed.
 * Returns { gameMinutes, midnights }.
 */
export function advance(clock, realSeconds) {
  const gameMinutes = realSeconds * (MINUTES_IN_DAY / REAL_SECONDS_PER_DAY) * clock.speed;
  const total = clock.minutes + gameMinutes;
  const midnights = Math.floor(total / MINUTES_IN_DAY);
  clock.day += midnights;
  clock.minutes = total - Math.floor(total / MINUTES_IN_DAY) * MINUTES_IN_DAY;
  return { gameMinutes, midnights };
}

export function setSpeed(clock, speed) {
  if (!SPEEDS.includes(speed)) return false;
  clock.speed = speed;
  return true;
}

/** Night is from 18:00 up to 06:00. */
export function isNight(clock) {
  return clock.minutes >= NIGHT_START || clock.minutes < NIGHT_END;
}

export function seasonOf(day) {
  return SEASONS[Math.floor((day - 1) / DAYS_PER_SEASON) % SEASONS.length];
}

/** 0 = low water, 1 = high water. High water comes every 720 minutes, 50 minutes later each day. */
export function tideAt(day, minutes) {
  const phase = (minutes - (day - 1) * 50) / 720;
  return 0.5 + 0.5 * Math.cos(phase * 2 * Math.PI);
}

export function clockText(clock) {
  const m = Math.floor(clock.minutes);
  return String(Math.floor(m / 60)).padStart(2, "0") + ":" + String(m % 60).padStart(2, "0");
}
