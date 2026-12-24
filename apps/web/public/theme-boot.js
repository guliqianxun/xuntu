// Runs before the app module so the first paint already has the saved theme.
// A same-origin file, not inline: the desktop shell's CSP is `script-src 'self'` (#32).
(function () {
  try {
    var raw = localStorage.getItem('xuntu:preferences:v1');
    var parsed = raw ? JSON.parse(raw) : null;
    var mode =
      parsed &&
      parsed.version === 1 &&
      (parsed.themeMode === 'system' ||
        parsed.themeMode === 'light' ||
        parsed.themeMode === 'parchment' ||
        parsed.themeMode === 'dark')
        ? parsed.themeMode
        : 'system';
    var tone =
      parsed &&
      parsed.version === 1 &&
      (parsed.pdfPageTone === 'original' ||
        parsed.pdfPageTone === 'warm' ||
        parsed.pdfPageTone === 'dim')
        ? parsed.pdfPageTone
        : 'original';
    var prefersDark =
      typeof window.matchMedia === 'function' &&
      window.matchMedia('(prefers-color-scheme: dark)').matches;
    var resolved = mode === 'system' ? (prefersDark ? 'dark' : 'light') : mode;
    var root = document.documentElement;
    root.dataset.theme = resolved;
    root.dataset.pdfTone = tone;
    root.style.colorScheme = resolved === 'dark' ? 'dark' : 'light';
    if (
      parsed &&
      parsed.version === 1 &&
      parsed.theme &&
      parsed.theme.schema === 'xuntu-theme@1' &&
      parsed.theme.accentPreset &&
      parsed.theme.accentPreset !== 'default'
    ) {
      var snapRaw = localStorage.getItem('xuntu:theme-snapshot:v1');
      var snap = snapRaw ? JSON.parse(snapRaw) : null;
      var tokens =
        snap && snap.schema === 'xuntu-theme@1' && snap.tokens ? snap.tokens[resolved] : null;
      if (tokens && typeof tokens === 'object') {
        var allowed = [
          '--accent',
          '--accent-hover',
          '--accent-solid',
          '--accent-solid-hover',
          '--accent-soft',
          '--accent-soft-hover',
          '--accent-border',
          '--accent-ink',
          '--focus-ring',
          '--focus-glow',
          '--machine-selection-bg',
          '--ink-on-accent',
          '--brand-seal-bg',
          '--brand-seal-ink',
          '--brand-seal-node',
        ];
        var safeVal =
          /^(?:#[0-9a-fA-F]{6}|rgba?\(\s*\d{1,3}\s*,\s*\d{1,3}\s*,\s*\d{1,3}(?:\s*,\s*(?:0|1|0?\.\d+))?\s*\))$/;
        for (var i = 0; i < allowed.length; i++) {
          var key = allowed[i];
          var val = tokens[key];
          if (typeof val === 'string' && safeVal.test(val)) {
            root.style.setProperty(key, val);
          }
        }
      }
    }
    var meta = document.getElementById('xuntu-theme-color');
    if (meta) {
      meta.setAttribute(
        'content',
        resolved === 'dark' ? '#111715' : resolved === 'parchment' ? '#f2ece1' : '#f4f6f3',
      );
    }
  } catch (e) {
    /* Ignore storage or matchMedia errors before mount */
  }
})();
