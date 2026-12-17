import { loadPreferences } from './app/app-preferences';
import { startLocale, t } from './app/i18n';

void startLocale(loadPreferences().locale).then(() => {
  document.title = t('寻途 Xuntu · 真理在寻找的路上');
  return import('./main');
});
