import { useEffect, useRef, useState, type ReactNode } from 'react';
import {
  Badge,
  ChoiceCardGroup,
  ModalDialog,
  SectionBlock,
  SegmentedTabs,
  SurfaceCard,
  type ChoiceCardOption,
} from '../ui';
import { HIGHLIGHT_COLORS } from '../reader/highlight-editor-state';
import { AppearanceSettings } from './AppearanceSettings';
import { XuntuBrandMark, XunzhiMark } from './BrandMarks';
import { XunzhiHead } from './XunzhiFigure';
import { DataMigrationPanel } from './DataMigrationPanel';
import { LicensePanel } from './LicensePanel';
import { UpdatePanel } from './UpdatePanel';
import { updateToolbarLabel, useDesktopUpdate } from './desktop-updates';
import { OPEN_SETTINGS_EVENT, ServerSettings, type SettingsSection } from './ServerSettings';
import { fetchAppInfoCached, getCachedAppInfo, type AppInfoData as AppInfo } from './runtime-cache';
import {
  OPEN_ZOTERO_IMPORT_EVENT,
  applyThemeToDocument,
  nextQuickThemeMode,
  resolveThemeMode,
  type AppPreferences,
  type PdfPageTone,
  type ResolvedTheme,
  type ThemeMode,
  type TranslationTarget,
} from './app-preferences';
import { LOCALE_NAMES, type LocaleSetting } from './i18n';
import { runViewTransition } from '../ui/view-transition';
import './app-toolbar.css';

type Panel = 'account' | 'settings';

type ToolbarIconKind = Panel | 'analytics' | 'help' | 'update';

function ToolbarIcon({ kind }: { kind: ToolbarIconKind }) {
  const shapes: Record<ToolbarIconKind, ReactNode> = {
    update: <path d="M12 4v11m-4.5-4.5L12 15l4.5-4.5M5 20h14" />,
    analytics: (
      <>
        <path d="M4 19h16" />
        <rect x="6" y="11" width="3" height="8" rx="1" />
        <rect x="11" y="7" width="3" height="12" rx="1" />
        <rect x="16" y="4" width="3" height="15" rx="1" />
      </>
    ),
    account: (
      <>
        <circle cx="12" cy="8" r="3.5" />
        <path d="M5 21v-2a7 7 0 0 1 14 0v2" />
      </>
    ),
    settings: (
      <>
        <path d="M4 6h16M4 12h16M4 18h16" />
        <circle cx="8" cy="6" r="2" />
        <circle cx="16" cy="12" r="2" />
        <circle cx="10" cy="18" r="2" />
      </>
    ),
    help: (
      <>
        <circle cx="12" cy="12" r="9" />
        <path d="M9.6 9.4a2.6 2.6 0 0 1 4.8 1.3c0 1.7-2.4 2.1-2.4 3.5" />
        <circle cx="12" cy="17.2" r="0.6" fill="currentColor" stroke="none" />
      </>
    ),
  };
  return (
    <svg
      viewBox="0 0 24 24"
      fill="none"
      stroke="currentColor"
      strokeWidth="1.6"
      strokeLinecap="round"
      strokeLinejoin="round"
      aria-hidden="true"
    >
      {shapes[kind]}
    </svg>
  );
}

function ThemeQuickIcon({ resolved }: { resolved: ResolvedTheme }) {
  return (
    <svg
      viewBox="0 0 24 24"
      fill="none"
      stroke="currentColor"
      strokeWidth="1.65"
      strokeLinecap="round"
      strokeLinejoin="round"
      aria-hidden="true"
    >
      {resolved === 'dark' ? (
        <path d="M20.5 14.5A8.5 8.5 0 1 1 9.5 3.5a6.8 6.8 0 0 0 11 11Z" />
      ) : resolved === 'parchment' ? (
        <>
          <path d="M12 5c-2.8-1.6-5.5-1.6-8-.8v13.6c2.5-.8 5.2-.8 8 .8 2.8-1.6 5.5-1.6 8-.8V4.2c-2.5-.8-5.2-.8-8 .8Z" />
          <path d="M12 5v13.6" />
        </>
      ) : (
        <>
          <circle cx="12" cy="12" r="4" />
          <path d="M12 3v2M12 19v2M4.9 4.9l1.4 1.4M17.7 17.7l1.4 1.4M3 12h2M19 12h2M4.9 19.1l1.4-1.4M17.7 6.3l1.4-1.4" />
        </>
      )}
    </svg>
  );
}

const THEME_OPTIONS: readonly ChoiceCardOption<ThemeMode>[] = [
  { value: 'system', label: '跟随系统', swatch: 'system' },
  { value: 'light', label: '经典纸墨', swatch: 'light' },
  { value: 'parchment', label: '暖羊皮纸', swatch: 'parchment' },
  { value: 'dark', label: '夜间精读', swatch: 'dark' },
];

const LOCALE_OPTIONS: readonly ChoiceCardOption<LocaleSetting>[] = [
  { value: 'system', label: '跟随系统' },
  { value: 'zh', label: LOCALE_NAMES.zh },
  { value: 'en', label: LOCALE_NAMES.en },
  { value: 'ja', label: LOCALE_NAMES.ja },
];

const TRANSLATION_OPTIONS: readonly ChoiceCardOption<TranslationTarget>[] = [
  { value: 'interface', label: '与界面语言相同' },
  { value: 'zh', label: LOCALE_NAMES.zh },
  { value: 'en', label: LOCALE_NAMES.en },
  { value: 'ja', label: LOCALE_NAMES.ja },
];

const PDF_TONE_OPTIONS: readonly ChoiceCardOption<PdfPageTone>[] = [
  { value: 'original', label: '原色白纸', recommended: true },
  { value: 'warm', label: '暖色柔光' },
  { value: 'dim', label: '暗室压暗' },
];

const TEXT_LAYER_OPTIONS: readonly ChoiceCardOption<AppPreferences['textLayerMode']>[] = [
  { value: 'auto', label: '自动选择', recommended: true },
  { value: 'native', label: '仅原生文字' },
  { value: 'machine', label: '优先机器文字' },
];

const MATH_RENDER_OPTIONS: readonly ChoiceCardOption<'katex' | 'source'>[] = [
  { value: 'katex', label: '渲染数学公式', recommended: true },
  { value: 'source', label: '显示 LaTeX 源码' },
];

const ZOTERO_IMPORT_OPTIONS: readonly ChoiceCardOption<'directory' | 'server'>[] = [
  { value: 'directory', label: '本机目录上传' },
  { value: 'server', label: '服务器文献库直连' },
];

const ZOTERO_SIDEBAR_OPTIONS: readonly ChoiceCardOption<'hidden' | 'visible'>[] = [
  { value: 'hidden', label: '仅作为导入来源（保持主侧栏清爽）', recommended: true },
  { value: 'visible', label: '在文献库侧栏显示 Zotero 来源分类树' },
];

const SETTINGS_TAB_ITEMS = [
  { id: 'reading', label: '阅读偏好' },
  { id: 'models', label: '模型与助手' },
  { id: 'service', label: '解析服务' },
  { id: 'paths', label: '存储路径' },
  { id: 'migration', label: '数据迁移' },
  { id: 'import', label: '文献导入' },
  { id: 'about', label: '关于' },
] as const;

const RESOLVED_THEME_LABELS: Record<ResolvedTheme, string> = {
  light: '经典纸墨',
  parchment: '暖羊皮纸',
  dark: '夜间精读',
};

function AppDialog({
  title,
  wide = false,
  settingsDialog = false,
  onClose,
  children,
}: {
  title: string;
  wide?: boolean;
  settingsDialog?: boolean;
  onClose: () => void;
  children: ReactNode;
}) {
  const classes = ['app-dialog'];
  if (wide) classes.push('is-wide');
  if (settingsDialog) classes.push('is-settings-dialog');
  return (
    <ModalDialog
      title={title}
      size={wide ? 'lg' : 'md'}
      unwrappedBody
      className={classes.join(' ')}
      onClose={onClose}
      onKeyDown={(event) => event.stopPropagation()}
    >
      {children}
    </ModalDialog>
  );
}

function ToolbarPanel({
  panel,
  initialSection,
  preferences,
  onSave,
  onOpenZoteroImport,
  onOpenOnboarding,
  onClose,
}: {
  panel: Panel;
  initialSection?: SettingsSection;
  preferences: AppPreferences;
  onSave: (value: AppPreferences) => void;
  onOpenZoteroImport?: (mode: 'directory' | 'server') => void;
  onOpenOnboarding?: () => void;
  onClose: () => void;
}) {
  const [draft, setDraft] = useState(preferences);
  const [section, setSection] = useState<SettingsSection>(initialSection || 'reading');
  const [info, setInfo] = useState<AppInfo | null>(() => getCachedAppInfo());
  const [loadError, setLoadError] = useState('');
  const [saveError, setSaveError] = useState('');
  const [saved, setSaved] = useState(false);
  const [attempt, setAttempt] = useState(0);
  const [hasPendingLicenseKey, setHasPendingLicenseKey] = useState(false);
  const savedPreferencesRef = useRef(preferences);
  savedPreferencesRef.current = preferences;
  useEffect(() => {
    return () => {
      applyThemeToDocument(savedPreferencesRef.current);
    };
  }, []);
  useEffect(() => {
    if (initialSection) setSection(initialSection);
  }, [initialSection]);
  useEffect(() => {
    if (panel === 'account') return;
    const controller = new AbortController();
    fetchAppInfoCached(controller.signal)
      .then((value) => {
        if (!controller.signal.aborted) {
          setInfo(value);
          setLoadError('');
        }
      })
      .catch((error: Error) => {
        if (!controller.signal.aborted) setLoadError(error.message);
      });
    return () => controller.abort();
  }, [panel, attempt]);
  function update(value: Partial<AppPreferences>) {
    const nextDraft = { ...draft, ...value };
    setDraft(nextDraft);
    setSaveError('');
    setSaved(false);
    if (value.themeMode !== undefined || value.pdfPageTone !== undefined) {
      runViewTransition(() => applyThemeToDocument(nextDraft));
    } else if (value.theme !== undefined) {
      applyThemeToDocument(nextDraft);
    }
  }
  function save() {
    try {
      onSave(draft);
      setSaved(true);
      setSaveError('');
    } catch {
      setSaveError('无法保存到此浏览器，请检查是否允许网站存储。当前设置尚未保存。');
    }
  }
  const loadErrorBanner =
    !info && loadError ? (
      <p className="error" role="alert">
        无法读取服务信息：{loadError}{' '}
        <button
          type="button"
          className="button small"
          onClick={() => {
            setLoadError('');
            setAttempt(attempt + 1);
          }}
        >
          重试
        </button>
      </p>
    ) : null;
  const footer = (
    <footer className="app-dialog-footer">
      <div aria-live="polite">{saved && <span className="app-saved">已保存到此浏览器</span>}</div>
      <button className="button" type="button" onClick={onClose}>
        关闭
      </button>
      <button
        className={`button${panel === 'account' && hasPendingLicenseKey ? '' : ' primary'}`}
        type="submit"
      >
        保存设置
      </button>
    </footer>
  );
  const isServerSection =
    panel === 'settings' &&
    (section === 'models' ||
      section === 'service' ||
      section === 'paths' ||
      section === 'migration');

  const isAboutSection = panel === 'settings' && section === 'about';

  return (
    <AppDialog
      title={{ account: '账号与授权', settings: '设置' }[panel]}
      wide={panel === 'settings'}
      settingsDialog={panel === 'settings'}
      onClose={onClose}
    >
      <form
        className="ui-dialog-form"
        onSubmit={(event) => {
          event.preventDefault();
          if (isServerSection || isAboutSection) return;
          save();
        }}
      >
        {panel === 'account' && (
          <div className="app-dialog-body">
            <div className="app-profile">
              <span className="app-avatar" aria-hidden="true">
                {[...(draft.nickname.trim() || '读')][0]}
              </span>
              <div>
                <h3>{draft.nickname.trim() || '本地读者'}</h3>
                <p className="muted">本地工作台</p>
              </div>
              <Badge tone="accent" size="sm">
                单用户模式
              </Badge>
            </div>
            <label className="app-field">
              显示昵称
              <input
                value={draft.nickname}
                maxLength={32}
                placeholder="例如：小林（仅此浏览器显示）"
                onChange={(event) => update({ nickname: event.target.value })}
              />
            </label>
            <LicensePanel onPendingKeyChange={setHasPendingLicenseKey} />
          </div>
        )}
        {panel === 'settings' && (
          <>
            <SegmentedTabs
              items={SETTINGS_TAB_ITEMS}
              value={section}
              onChange={setSection}
              variant="pills"
              roleType="group"
              aria-label="设置分类"
              className="app-settings-tabs"
            />
            {section === 'migration' ? (
              <DataMigrationPanel onNavigateSection={setSection} onClose={onClose} />
            ) : section === 'models' || section === 'service' || section === 'paths' ? (
              <ServerSettings mode={section} onNavigateSection={setSection} onClose={onClose} />
            ) : (
              <div className="app-dialog-body">
                {section === 'reading' && (
                  <>
                    <SectionBlock title="界面语言 · Language">
                      <ChoiceCardGroup
                        ariaLabel="界面语言 · Language"
                        variant="compact"
                        columns={4}
                        options={LOCALE_OPTIONS}
                        value={draft.locale}
                        onChange={(locale) => update({ locale })}
                      />
                    </SectionBlock>

                    <SectionBlock title="划选翻译成">
                      <ChoiceCardGroup
                        ariaLabel="划选翻译成"
                        variant="compact"
                        columns={4}
                        options={TRANSLATION_OPTIONS}
                        value={draft.translateTo}
                        onChange={(translateTo) => update({ translateTo })}
                      />
                    </SectionBlock>

                    <SectionBlock title="界面外观主题">
                      <ChoiceCardGroup
                        ariaLabel="界面外观主题"
                        variant="swatch"
                        columns={4}
                        options={THEME_OPTIONS}
                        value={draft.themeMode}
                        onChange={(themeMode) => update({ themeMode })}
                      />
                    </SectionBlock>

                    <AppearanceSettings
                      theme={draft.theme}
                      onChange={(theme) => update({ theme })}
                    />

                    <SectionBlock title="PDF 原文纸面色调">
                      <ChoiceCardGroup
                        ariaLabel="PDF 原文纸面色调"
                        variant="compact"
                        columns={3}
                        options={PDF_TONE_OPTIONS}
                        value={draft.pdfPageTone}
                        onChange={(pdfPageTone) => update({ pdfPageTone })}
                      />
                    </SectionBlock>

                    <SectionBlock title="默认文字选择方式">
                      <ChoiceCardGroup
                        ariaLabel="默认文字选择方式"
                        variant="compact"
                        columns={3}
                        options={TEXT_LAYER_OPTIONS}
                        value={draft.textLayerMode}
                        onChange={(textLayerMode) => update({ textLayerMode })}
                      />
                    </SectionBlock>

                    <SectionBlock title="网页公式显示方式">
                      <ChoiceCardGroup
                        ariaLabel="网页公式显示方式"
                        variant="compact"
                        columns={2}
                        options={MATH_RENDER_OPTIONS}
                        value={draft.renderMath ? 'katex' : 'source'}
                        onChange={(value) => update({ renderMath: value === 'katex' })}
                      />
                    </SectionBlock>

                    <SectionBlock
                      title="解析能力"
                      action={
                        <button
                          type="button"
                          className="text-button"
                          onClick={() => setSection('service')}
                        >
                          VLM 解析设置 →
                        </button>
                      }
                    >
                      {loadErrorBanner}
                      <SurfaceCard tone="subtle" padding="sm" className="app-capabilities-card">
                        <div className="app-capability-row">
                          <strong>{info?.parsing.native_engine || 'PDF.js'}</strong>
                          <span>原生文字读取</span>
                          <Badge tone={info ? 'ok' : 'neutral'} size="xs">
                            {info ? '可用' : '检测中'}
                          </Badge>
                        </div>
                        <div className="app-capability-row">
                          <strong>{info?.parsing.retained_machine_engine || 'MinerU'}</strong>
                          <span>已有机器文字结果</span>
                          <Badge tone="neutral" size="xs">
                            {info ? '已支持' : '检测中'}
                          </Badge>
                        </div>
                      </SurfaceCard>
                    </SectionBlock>
                  </>
                )}
                {section === 'import' && (
                  <>
                    <SectionBlock
                      title="默认 Zotero 导入方式"
                      action={
                        onOpenZoteroImport ? (
                          <button
                            type="button"
                            className="button small"
                            onClick={() => onOpenZoteroImport(draft.importMode)}
                          >
                            从 Zotero 导入文献…
                          </button>
                        ) : undefined
                      }
                    >
                      <ChoiceCardGroup
                        ariaLabel="默认 Zotero 导入方式"
                        variant="compact"
                        columns={2}
                        options={ZOTERO_IMPORT_OPTIONS}
                        value={draft.importMode}
                        onChange={(importMode) => update({ importMode })}
                      />
                    </SectionBlock>

                    <SectionBlock title="Zotero 来源分类显示">
                      <ChoiceCardGroup
                        ariaLabel="在文献库侧栏显示 Zotero 来源分类树"
                        variant="compact"
                        columns={2}
                        options={ZOTERO_SIDEBAR_OPTIONS}
                        value={draft.showZoteroSidebar ? 'visible' : 'hidden'}
                        onChange={(value) => update({ showZoteroSidebar: value === 'visible' })}
                      />
                    </SectionBlock>
                  </>
                )}
                {section === 'about' && (
                  <>
                    <div className="app-about-brand">
                      <span className="app-logo">
                        <XuntuBrandMark size={44} />
                      </span>
                      <div>
                        <h3>寻途 Xuntu</h3>
                        <p>真理在寻找的路上</p>
                      </div>
                    </div>
                    {loadErrorBanner}
                    <SurfaceCard tone="subtle" padding="sm">
                      <dl className="app-info-list app-info-list--compact">
                        <div>
                          <dt>软件版本</dt>
                          <dd>
                            {info?.version || '—'}{' '}
                            <Badge tone="neutral" size="xs">
                              Beta
                            </Badge>
                          </dd>
                        </div>
                        <div>
                          <dt>开源许可证</dt>
                          <dd>{info?.license || '—'}</dd>
                        </div>
                        <div>
                          <dt>文献、标注与指南</dt>
                          <dd>本地 SQLite 与文献目录</dd>
                        </div>
                        <div>
                          <dt>外观与阅读偏好</dt>
                          <dd>当前浏览器存储</dd>
                        </div>
                      </dl>
                    </SurfaceCard>
                    <UpdatePanel />
                    <SurfaceCard tone="subtle" padding="sm">
                      <h4 className="app-color-guide-title">高亮颜色建议</h4>
                      <dl className="app-info-list app-info-list--compact app-color-guide">
                        {HIGHLIGHT_COLORS.map((item) => (
                          <div key={item.color}>
                            <dt>
                              <span
                                className="app-color-swatch"
                                style={{ background: item.color }}
                                aria-hidden="true"
                              />
                              {item.label}·{item.use}
                            </dt>
                            <dd>{item.hint}</dd>
                          </div>
                        ))}
                        <div>
                          <dt>
                            <span className="zhu-ink">✗ ？</span> 朱批·问题
                          </dt>
                          <dd>右键高亮标错 / 疑，朱线不占颜色</dd>
                        </div>
                      </dl>
                      <p className="app-color-guide-note">
                        只是建议：颜色不会被自动解读，按自己的习惯用即可。
                      </p>
                    </SurfaceCard>
                  </>
                )}
              </div>
            )}
          </>
        )}
        {saveError && (
          <p className="error app-save-error" role="alert">
            {saveError}
          </p>
        )}
        {isAboutSection ? (
          <footer className="app-dialog-footer">
            <div aria-live="polite" />
            {onOpenOnboarding && (
              <button
                className="button"
                type="button"
                onClick={() => {
                  onClose();
                  onOpenOnboarding();
                }}
              >
                查看新手教程
              </button>
            )}
            <button className="button" type="button" onClick={onClose}>
              关闭
            </button>
          </footer>
        ) : (
          (panel === 'account' || (panel === 'settings' && !isServerSection)) && footer
        )}
      </form>
    </AppDialog>
  );
}

export function AppToolbar({
  preferences,
  onSave,
  onHome,
  navigationBlocked,
  runningTaskCount = 0,
  totalTaskCount = 0,
  onOpenAnalytics,
  onOpenOnboarding,
  agentOpen = false,
  xunzhiShown = true,
  onToggleAgent,
}: {
  preferences: AppPreferences;
  onSave: (value: AppPreferences) => void;
  onHome: () => void;
  navigationBlocked: boolean;
  runningTaskCount?: number;
  totalTaskCount?: number;
  onOpenAnalytics?: () => void;
  onOpenOnboarding?: () => void;
  agentOpen?: boolean;
  /** 寻之 as the horse of its cart (the app preference), or the plain compass. */
  xunzhiShown?: boolean;
  onToggleAgent?: () => void;
}) {
  const [panel, setPanel] = useState<Panel | null>(null);
  const [settingsSectionHint, setSettingsSectionHint] = useState<SettingsSection | undefined>(
    undefined,
  );
  const [prefersDark, setPrefersDark] = useState(() =>
    typeof window !== 'undefined' && typeof window.matchMedia === 'function'
      ? window.matchMedia('(prefers-color-scheme: dark)').matches
      : false,
  );
  useEffect(() => {
    if (typeof window === 'undefined' || typeof window.matchMedia !== 'function') return;
    const media = window.matchMedia('(prefers-color-scheme: dark)');
    const onChange = () => setPrefersDark(media.matches);
    media.addEventListener('change', onChange);
    return () => media.removeEventListener('change', onChange);
  }, []);
  const resolvedTheme = resolveThemeMode(preferences.themeMode, prefersDark);
  const updateLabel = updateToolbarLabel(useDesktopUpdate());
  useEffect(() => {
    const onOpenSettings = (event: Event) => {
      const custom = event as CustomEvent<{ section?: SettingsSection }>;
      setSettingsSectionHint(custom.detail?.section || 'models');
      setPanel('settings');
    };
    window.addEventListener(OPEN_SETTINGS_EVENT, onOpenSettings);
    return () => window.removeEventListener(OPEN_SETTINGS_EVENT, onOpenSettings);
  }, []);
  return (
    <>
      <header className="app-toolbar" data-card-surface="panel">
        <button
          className="app-brand"
          onClick={onHome}
          disabled={navigationBlocked}
          aria-label="寻途 Xuntu 文献库"
        >
          <span className="app-logo">
            <XuntuBrandMark size={30} />
          </span>
          <span className="app-brand-word">
            <b className="app-brand-zh">寻途</b>
            <span className="app-brand-en">XUNTU</span>
          </span>
        </button>
        <span className="app-tagline">真理在寻找的路上</span>
        <nav className="app-toolbar-actions" aria-label="全局工具栏">
          {updateLabel && (
            <button
              type="button"
              className="is-active"
              onClick={() => {
                setSettingsSectionHint('about');
                setPanel('settings');
              }}
              aria-haspopup="dialog"
              aria-label={`软件更新：${updateLabel}`}
              title="软件更新"
            >
              <ToolbarIcon kind="update" />
              <span>{updateLabel}</span>
            </button>
          )}
          {onOpenAnalytics && (
            <button
              type="button"
              onClick={onOpenAnalytics}
              aria-haspopup="dialog"
              aria-label="馆藏中心"
              title="馆藏概览、多篇对比与后台任务"
            >
              <ToolbarIcon kind="analytics" />
              <span>馆藏中心</span>
              {runningTaskCount > 0 ? (
                <span className="app-toolbar-badge is-active">{runningTaskCount}</span>
              ) : totalTaskCount > 0 ? (
                <span className="app-toolbar-badge">{totalTaskCount}</span>
              ) : null}
            </button>
          )}
          {onToggleAgent && (
            <button
              type="button"
              className={agentOpen ? 'is-active' : undefined}
              onClick={onToggleAgent}
              aria-pressed={agentOpen}
              aria-label="寻之科研助手"
              title="寻之科研助手（Ctrl/⌘ + J）"
            >
              {xunzhiShown ? <XunzhiHead size={18} /> : <XunzhiMark size={18} />}
              <span>寻之</span>
            </button>
          )}
          <span className="app-toolbar-sep" aria-hidden="true" />
          <button
            type="button"
            onClick={() => {
              setSettingsSectionHint(undefined);
              setPanel('settings');
            }}
            aria-haspopup="dialog"
            aria-label="系统与阅读设置"
            title="系统与阅读设置"
          >
            <ToolbarIcon kind="settings" />
            <span>设置</span>
          </button>
          <button
            type="button"
            className="app-account-button"
            onClick={() => setPanel('account')}
            aria-haspopup="dialog"
            aria-label="账号与个人资料"
            title="账号与个人资料"
          >
            <ToolbarIcon kind="account" />
            <span>账号</span>
            {preferences.nickname && (
              <span className="app-account-name" title={preferences.nickname}>
                {preferences.nickname}
              </span>
            )}
          </button>
          {onOpenOnboarding && (
            <button
              type="button"
              className="app-theme-toggle"
              onClick={onOpenOnboarding}
              aria-haspopup="dialog"
              aria-label="新手教程"
              title="新手教程与快捷指引"
            >
              <ToolbarIcon kind="help" />
            </button>
          )}
          <button
            type="button"
            className="app-theme-toggle"
            onClick={() => {
              const nextMode = nextQuickThemeMode(resolvedTheme);
              const nextPrefs = { ...preferences, themeMode: nextMode };
              runViewTransition(() => {
                applyThemeToDocument(nextPrefs);
                onSave(nextPrefs);
              });
            }}
            aria-label={`切换主题（当前：${RESOLVED_THEME_LABELS[resolvedTheme]}）`}
            title={`当前主题：${RESOLVED_THEME_LABELS[resolvedTheme]}（点击切换）`}
          >
            <ThemeQuickIcon resolved={resolvedTheme} />
          </button>
        </nav>
      </header>
      {panel && (
        <ToolbarPanel
          panel={panel}
          initialSection={settingsSectionHint}
          preferences={preferences}
          onSave={onSave}
          onOpenZoteroImport={(mode) => {
            setPanel(null);
            setSettingsSectionHint(undefined);
            if (!document.querySelector('.library-home') && !navigationBlocked) {
              onHome();
            }
            window.requestAnimationFrame(() => {
              window.dispatchEvent(new CustomEvent(OPEN_ZOTERO_IMPORT_EVENT, { detail: { mode } }));
            });
          }}
          onOpenOnboarding={onOpenOnboarding}
          onClose={() => {
            setPanel(null);
            setSettingsSectionHint(undefined);
          }}
        />
      )}
    </>
  );
}
