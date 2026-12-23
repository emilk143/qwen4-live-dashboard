// The player's settings, kept as JSON text in a storage object with getItem and setItem.
export const SETTINGS_KEY = "harbour-settings";
export const DEFAULT_SETTINGS = {
  musicVolume: 0.6,
  soundVolume: 0.8,
  quality: "high",
  invertCamera: false,
  uiScale: 1,
};

export function saveSettings(storage, settings) {
  storage.setItem(SETTINGS_KEY, JSON.stringify(settings));
}

/** The stored settings laid over the defaults, so an older save still works. Damaged text gives the defaults. */
export function loadSettings(storage) {
  let stored = null;
  try {
    stored = JSON.parse(storage.getItem(SETTINGS_KEY));
  } catch {
    stored = null;
  }
  if (!stored || typeof stored !== "object" || Array.isArray(stored)) return { ...DEFAULT_SETTINGS };
  return { ...DEFAULT_SETTINGS, ...stored };
}
