/*
 * Applied before first paint so a dark-theme user never sees a white flash, and
 * a scaled user never sees one frame at 100%.
 *
 * A classic script (not a module) on purpose: modules are deferred, which runs
 * after the first paint. This file must stay tiny and dependency-free.
 *
 * The class lands on <html> synchronously, and `tokens.css` scopes dark mode with
 * `:root.theme-dark`. Putting it on <body> would need a DOMContentLoaded handler,
 * which fires *after* CSS is applied — exactly the flash this file exists to
 * prevent.
 *
 * Keep the storage keys in sync with `src/lib/stores/ui.ts`.
 */
(function () {
  var STORAGE_KEY = 'lunarshroud_theme';
  var preference = 'system';
  try {
    var saved = localStorage.getItem(STORAGE_KEY);
    if (saved === 'light' || saved === 'dark' || saved === 'system') preference = saved;
  } catch (error) {
    /* localStorage unavailable: fall back to the system preference */
  }

  var dark = preference === 'dark';
  if (preference === 'system') {
    try {
      dark = window.matchMedia('(prefers-color-scheme: dark)').matches;
    } catch (error) {
      dark = false;
    }
  }

  if (dark) document.documentElement.classList.add('theme-dark');
  document.documentElement.style.colorScheme = dark ? 'dark' : 'light';

  /*
   * UI scale, for the same reason as the theme: `app.css` reads
   * `--ui-scale` from the root font-size, so waiting for the React tree to fetch
   * config would paint one frame at 100% and then jump. The clamped range is
   * duplicated from `UI_SCALE_RANGE` in `backend/config.py` on purpose — this
   * file cannot import anything, and a stored value outside it is corruption
   * that must degrade rather than blow the layout up.
   *
   * Nothing is set when the value is absent or unusable: `var(--ui-scale, 1)` in
   * the CSS is the fallback, so an unset property is already correct.
   */
  var SCALE_KEY = 'lunarshroud_ui_scale';
  var SCALE_MIN = 0.8;
  var SCALE_MAX = 1.4;
  try {
    var rawScale = localStorage.getItem(SCALE_KEY);
    if (rawScale !== null) {
      var scale = parseFloat(rawScale);
      if (isFinite(scale)) {
        if (scale < SCALE_MIN) scale = SCALE_MIN;
        if (scale > SCALE_MAX) scale = SCALE_MAX;
        document.documentElement.style.setProperty('--ui-scale', String(scale));
      }
    }
  } catch (error) {
    /* localStorage unavailable: the CSS fallback of 1 is already in effect */
  }
})();
