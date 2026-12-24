import { useCallback, useEffect, useRef, useState, useSyncExternalStore } from 'react';
import { ChoiceCardGroup, SectionBlock, type ChoiceCardOption } from '../ui';
import { useLatestGate } from '../ui/async-latest';
import { XuntuBrandMark } from './BrandMarks';
import { missingImagesVersion, shownBackground, subscribeMissingImages } from './app-preferences';
import {
  addWallpaper,
  listBackgrounds,
  reconcileWallpapers,
  removeWallpaper,
  type BackgroundLibrary,
  type LiveTheme,
} from './appearance-backgrounds';
import {
  ACCENT_PRESETS,
  BACKGROUND_PRESETS,
  DEFAULT_ACCENT_HEX,
  DEFAULT_THEME_SPEC,
  isValidHexColor,
  normalizeHexColor,
  readableOpacityFloor,
  resolveThemeAccentHex,
  type AccentPresetOption,
  type BackgroundMode,
  type BackgroundScope,
  type CardEffect,
  type ThemeSpec,
} from './theme-palette';

export type AppearanceSettingsProps = {
  theme: ThemeSpec;
  onChange: (next: ThemeSpec) => void;
};

const ACCENT_NAMES: Record<AccentPresetOption['id'], string> = {
  default: '寻途墨绿',
  indigo: '青黛靛蓝',
  'slate-blue': '松烟石青',
  ochre: '赭石暖棕',
  plum: '绛梅紫',
  'amber-bronze': '琥珀铜',
  burgundy: '海棠绛',
  'ink-gray': '墨灰',
};

const BACKGROUND_NAMES: Record<(typeof BACKGROUND_PRESETS)[number]['id'], string> = {
  dots: '点阵稿纸',
  grid: '方格稿纸',
  glow: '晨光柔晕',
  mist: '远山薄雾',
};

const BACKGROUND_MODE_OPTIONS: readonly ChoiceCardOption<BackgroundMode>[] = [
  { value: 'default', label: '默认纯色' },
  { value: 'preset', label: '质感预设' },
  { value: 'color', label: '自定义纯色' },
  { value: 'image', label: '本地壁纸' },
];

const BACKGROUND_SCOPE_OPTIONS: readonly ChoiceCardOption<BackgroundScope>[] = [
  { value: 'workbench', label: '仅工作台', recommended: true },
  { value: 'global', label: '含阅读器外围' },
];

const CARD_EFFECT_OPTIONS: readonly ChoiceCardOption<CardEffect>[] = [
  { value: 'solid', label: '实底' },
  { value: 'tinted', label: '轻通透' },
  { value: 'frosted', label: '轻磨砂' },
];

export function AppearanceSettings({ theme, onChange }: AppearanceSettingsProps) {
  // A wallpaper found missing while the dialog is open changes what both sections show.
  useSyncExternalStore(subscribeMissingImages, missingImagesVersion);
  return (
    <>
      <AccentSection theme={theme} onChange={onChange} />
      <BackgroundSection theme={theme} onChange={onChange} />
      <CardEffectSection theme={theme} onChange={onChange} />
    </>
  );
}

function RangeField({
  label,
  value,
  min,
  max,
  unit,
  onChange,
}: {
  label: string;
  value: number;
  min: number;
  max: number;
  unit: string;
  onChange: (value: number) => void;
}) {
  return (
    <label className="appearance-range">
      <span>{label}</span>
      <input
        type="range"
        min={min}
        max={max}
        step={1}
        value={value}
        onChange={(event) => onChange(Number(event.target.value))}
      />
      <output>
        {value}
        {unit}
      </output>
    </label>
  );
}

function BackgroundSection({ theme, onChange }: AppearanceSettingsProps) {
  const [library, setLibrary] = useState<BackgroundLibrary | null>(null);
  const [loadError, setLoadError] = useState('');
  const [actionError, setActionError] = useState('');
  const [busy, setBusy] = useState(false);
  const [pendingRemove, setPendingRemove] = useState<string | null>(null);
  const mode = theme.backgroundMode;
  // Uploads and deletions finish later: they act on the settings as they are then, or not at all.
  const liveRef = useRef<ReturnType<LiveTheme>>(null);
  useEffect(() => {
    liveRef.current = { theme, onChange };
    return () => {
      liveRef.current = null;
    };
  });
  const live: LiveTheme = () => liveRef.current;
  // An older list would mark a just-uploaded wallpaper missing; a closed dialog takes none.
  const gate = useLatestGate();

  const reload = useCallback(async () => {
    const current = gate.take();
    try {
      const next = await listBackgrounds();
      if (!current()) return null;
      setLibrary(next);
      setLoadError('');
      reconcileWallpapers(next, () => liveRef.current);
      return next;
    } catch (error) {
      if (current()) setLoadError(error instanceof Error ? error.message : String(error));
      return null;
    }
  }, [gate]);
  useEffect(() => {
    void reload();
  }, [reload]);

  function selectMode(next: BackgroundMode) {
    const patch: Partial<ThemeSpec> = { backgroundMode: next };
    if (next === 'preset' && theme.backgroundPreset === 'none') {
      patch.backgroundPreset = BACKGROUND_PRESETS[0].id;
    }
    if (next === 'color' && !theme.backgroundColor) {
      patch.backgroundColor = resolveThemeAccentHex(theme);
    }
    if (next === 'image' && !theme.backgroundImageId && library?.items.length) {
      patch.backgroundImageId = library.items[0].id;
    }
    onChange({ ...theme, ...patch });
  }

  // Uploads and removals finish later too: after the dialog closes they set and re-read nothing.
  async function mutate(action: () => Promise<unknown>, done?: () => void) {
    const open = gate.take('mutation'); // one at a time: the buttons are disabled while busy
    setBusy(true);
    setActionError('');
    try {
      await action();
      if (!open()) return;
      done?.();
      await reload();
    } catch (error) {
      if (open()) setActionError(error instanceof Error ? error.message : String(error));
    } finally {
      if (open()) setBusy(false);
    }
  }
  const upload = (file: File) => mutate(() => addWallpaper(file, live));
  const remove = (id: string) =>
    mutate(
      () => removeWallpaper(id, live),
      () => setPendingRemove(null),
    );

  const items = library?.items ?? [];
  const full = library ? items.length >= library.max_count : true;
  // Known gone on this page, or not in a library list that is settled (no upload pending).
  const missing =
    mode === 'image' &&
    theme.backgroundImageId !== null &&
    (shownBackground(theme) === null ||
      (!busy &&
        !loadError &&
        library !== null &&
        !items.some((item) => item.id === theme.backgroundImageId)));

  return (
    <SectionBlock title="工作台背景">
      <ChoiceCardGroup
        ariaLabel="工作台背景"
        variant="compact"
        columns={4}
        options={BACKGROUND_MODE_OPTIONS}
        value={mode}
        onChange={selectMode}
      />

      {mode === 'preset' && (
        <div className="appearance-preset-grid" role="radiogroup" aria-label="质感预设">
          {BACKGROUND_PRESETS.map((preset) => {
            const selected = theme.backgroundPreset === preset.id;
            return (
              <button
                key={preset.id}
                type="button"
                role="radio"
                aria-checked={selected}
                className={`appearance-accent-swatch${selected ? ' is-selected' : ''}`}
                onClick={() => onChange({ ...theme, backgroundPreset: preset.id })}
              >
                <span className={`appearance-preset-tile is-${preset.id}`} aria-hidden="true" />
                <span className="appearance-accent-label">{BACKGROUND_NAMES[preset.id]}</span>
              </button>
            );
          })}
        </div>
      )}

      {mode === 'color' && (
        <div className="appearance-custom-row">
          <ColorField
            value={theme.backgroundColor || resolveThemeAccentHex(theme)}
            pickerLabel="选择背景颜色"
            onChange={(backgroundColor) => onChange({ ...theme, backgroundColor })}
          />
        </div>
      )}

      {mode === 'image' && (
        <div className="appearance-wallpapers">
          {loadError ? (
            <p className="error" role="alert">
              无法读取壁纸库：{loadError}{' '}
              <button type="button" className="button small" onClick={() => void reload()}>
                重试
              </button>
            </p>
          ) : null}
          <div className="appearance-wallpaper-grid" role="radiogroup" aria-label="壁纸库">
            {items.map((item) => {
              const selected = theme.backgroundImageId === item.id;
              return (
                <div key={item.id} className="appearance-wallpaper">
                  <button
                    type="button"
                    role="radio"
                    aria-checked={selected}
                    aria-label={item.filename}
                    title={`${item.filename} · ${item.width}×${item.height}`}
                    className={`appearance-wallpaper-thumb${selected ? ' is-selected' : ''}`}
                    style={{ backgroundImage: `url("${item.url}")` }}
                    onClick={() =>
                      onChange({ ...theme, backgroundMode: 'image', backgroundImageId: item.id })
                    }
                  />
                  {pendingRemove === item.id ? (
                    <button
                      type="button"
                      className="appearance-wallpaper-remove is-confirm"
                      autoFocus
                      disabled={busy}
                      onClick={() => void remove(item.id)}
                      onBlur={() => setPendingRemove(null)}
                    >
                      确认移除
                    </button>
                  ) : (
                    <button
                      type="button"
                      className="appearance-wallpaper-remove"
                      aria-label={`移除壁纸 ${item.filename}`}
                      title="移除"
                      disabled={busy}
                      onClick={() => setPendingRemove(item.id)}
                    >
                      ×
                    </button>
                  )}
                </div>
              );
            })}
            <label
              className={`appearance-wallpaper-add${full || busy ? ' is-disabled' : ''}`}
              title={full ? '壁纸库已满，请先移除旧壁纸' : '上传 PNG、JPEG 或 WebP'}
            >
              <input
                type="file"
                accept="image/png,image/jpeg,image/webp"
                disabled={full || busy}
                onChange={(event) => {
                  const file = event.target.files?.[0];
                  event.target.value = '';
                  if (file) void upload(file);
                }}
              />
              <span aria-hidden="true">+</span>
              <span>{busy ? '处理中…' : '上传壁纸'}</span>
            </label>
          </div>
          {library ? (
            <p className="appearance-accent-note">
              已用 {items.length} / {library.max_count} 张 ·{' '}
              {(Math.ceil(library.used_bytes / 104857.6) / 10).toFixed(1)} /{' '}
              {Math.round(library.max_bytes / 1024 / 1024)} MB。超过 2560
              像素的图片会先压缩；壁纸由本机共享，换个浏览器打开也能选用。
            </p>
          ) : null}
          {missing ? (
            <p className="appearance-hex-error" role="alert">
              所选壁纸已被移除，当前显示默认底色。
            </p>
          ) : null}
          {actionError ? (
            <p className="appearance-hex-error" role="alert">
              {actionError}
            </p>
          ) : null}
        </div>
      )}

      {mode !== 'default' && (
        <>
          <ChoiceCardGroup
            ariaLabel="背景作用范围"
            variant="compact"
            columns={2}
            options={BACKGROUND_SCOPE_OPTIONS}
            value={theme.backgroundScope}
            onChange={(backgroundScope) => onChange({ ...theme, backgroundScope })}
            className="appearance-scope"
          />
          <div className="appearance-ranges">
            <RangeField
              label="遮罩浓度"
              value={theme.backgroundOverlay}
              min={20}
              max={95}
              unit="%"
              onChange={(backgroundOverlay) => onChange({ ...theme, backgroundOverlay })}
            />
            <RangeField
              label="背景模糊"
              value={theme.backgroundBlur}
              min={0}
              max={20}
              unit="px"
              onChange={(backgroundBlur) => onChange({ ...theme, backgroundBlur })}
            />
          </div>
          <p className="appearance-accent-note">
            {theme.backgroundScope === 'workbench'
              ? '背景只透出在文献库与订阅信箱；阅读器与白板保持纯净底色。'
              : '背景同时透出在阅读器外围画布；原文页面与白板仍为实底。'}
          </p>
        </>
      )}
    </SectionBlock>
  );
}

function CardEffectSection({ theme, onChange }: AppearanceSettingsProps) {
  // The note stays only until something is changed again.
  const [resetTo, setResetTo] = useState<ThemeSpec | null>(null);
  const floor = readableOpacityFloor(theme.backgroundOverlay);
  const hasBackground = shownBackground(theme) !== null;
  return (
    <SectionBlock
      title="卡片质感"
      action={
        <button
          type="button"
          className="text-button"
          onClick={() => {
            const next = { ...DEFAULT_THEME_SPEC };
            onChange(next);
            setResetTo(next);
          }}
        >
          恢复默认外观
        </button>
      }
    >
      <ChoiceCardGroup
        ariaLabel="卡片质感"
        variant="compact"
        columns={3}
        options={CARD_EFFECT_OPTIONS}
        value={theme.cardEffect}
        onChange={(cardEffect) => onChange({ ...theme, cardEffect })}
      />
      {theme.cardEffect !== 'solid' && (
        <div className="appearance-ranges">
          <RangeField
            label="卡片不透明度"
            value={theme.cardOpacity}
            min={76}
            max={100}
            unit="%"
            onChange={(cardOpacity) => onChange({ ...theme, cardOpacity })}
          />
        </div>
      )}
      <p className="appearance-accent-note">
        {!hasBackground
          ? '未设置工作台背景时，卡片保持实底。'
          : theme.cardEffect === 'solid'
            ? '实底对比度最高，没有额外的合成开销。'
            : theme.cardEffect === 'frosted'
              ? '磨砂只用于顶栏、侧栏与弹窗；长列表自动用轻通透，滚动不掉帧。'
              : '轻通透只叠加透明度，长列表滚动同样流畅。'}
      </p>
      {hasBackground && theme.cardEffect !== 'solid' && theme.cardOpacity < floor ? (
        <p className="appearance-accent-note">
          遮罩较淡，卡片实际不透明度提高到 {floor}%，保证文字清晰。
        </p>
      ) : null}
      <p className="appearance-accent-note" aria-live="polite">
        {resetTo === theme ? '已恢复默认主题色、背景与卡片质感；壁纸库保留，可在上方移除。' : null}
      </p>
    </SectionBlock>
  );
}

function ColorField({
  value,
  pickerLabel,
  onChange,
}: {
  value: string;
  pickerLabel: string;
  onChange: (hex: string) => void;
}) {
  const [text, setText] = useState(value);
  const [invalid, setInvalid] = useState(false);
  useEffect(() => {
    setText(value);
    setInvalid(false);
  }, [value]);
  return (
    <div className="appearance-custom-controls">
      <label className="appearance-color-picker is-active">
        <input
          type="color"
          value={value}
          aria-label={pickerLabel}
          onChange={(event) => onChange(normalizeHexColor(event.target.value, value))}
        />
        <span>取色</span>
      </label>
      <input
        type="text"
        className="appearance-hex-input"
        value={text}
        maxLength={7}
        spellCheck={false}
        autoComplete="off"
        aria-label="十六进制颜色值"
        aria-invalid={invalid || undefined}
        onChange={(event) => {
          const raw = event.target.value;
          setText(raw);
          const trimmed = raw.trim();
          if (isValidHexColor(trimmed)) {
            setInvalid(false);
            onChange(trimmed.toLowerCase());
          } else {
            setInvalid(trimmed.length > 0);
          }
        }}
        onBlur={() => {
          if (!isValidHexColor(text.trim())) {
            setText(value);
            setInvalid(false);
          }
        }}
      />
    </div>
  );
}

function AccentSection({ theme, onChange }: AppearanceSettingsProps) {
  const activeHex = resolveThemeAccentHex(theme);
  const [hexInput, setHexInput] = useState(activeHex);
  const [hexInvalid, setHexInvalid] = useState(false);

  useEffect(() => {
    setHexInput(activeHex);
    setHexInvalid(false);
  }, [activeHex]);

  function selectPreset(preset: AccentPresetOption) {
    onChange({
      ...theme,
      accentPreset: preset.id,
      customAccentHex: preset.id === 'default' ? DEFAULT_ACCENT_HEX : preset.hex,
    });
  }

  function selectCustomHex(raw: string) {
    const normalized = normalizeHexColor(raw, activeHex);
    setHexInput(normalized);
    setHexInvalid(false);
    onChange({
      ...theme,
      accentPreset: 'custom',
      customAccentHex: normalized,
    });
  }

  function handleHexTextChange(raw: string) {
    setHexInput(raw);
    const trimmed = raw.trim();
    if (isValidHexColor(trimmed)) {
      setHexInvalid(false);
      onChange({
        ...theme,
        accentPreset: 'custom',
        customAccentHex: trimmed.toLowerCase(),
      });
    } else {
      setHexInvalid(trimmed.length > 0);
    }
  }

  function handleHexTextBlur() {
    const trimmed = hexInput.trim();
    if (!isValidHexColor(trimmed)) {
      setHexInput(activeHex);
      setHexInvalid(false);
    }
  }

  function handleReset() {
    onChange({
      ...theme,
      accentPreset: 'default',
      customAccentHex: DEFAULT_ACCENT_HEX,
    });
  }

  return (
    <SectionBlock
      title="主题强调色"
      action={
        <button
          type="button"
          className="text-button"
          disabled={theme.accentPreset === 'default'}
          onClick={handleReset}
        >
          恢复默认
        </button>
      }
    >
      <div className="appearance-accent-grid" role="radiogroup" aria-label="主题强调色预设">
        {ACCENT_PRESETS.map((preset) => {
          const selected = theme.accentPreset === preset.id;
          return (
            <button
              key={preset.id}
              type="button"
              role="radio"
              aria-checked={selected}
              className={`appearance-accent-swatch${selected ? ' is-selected' : ''}`}
              onClick={() => selectPreset(preset)}
            >
              <span
                className="appearance-accent-dot"
                style={{ background: preset.hex }}
                aria-hidden="true"
              >
                {selected ? '✓' : null}
              </span>
              <span className="appearance-accent-label">{ACCENT_NAMES[preset.id]}</span>
            </button>
          );
        })}
      </div>

      <div className="appearance-custom-row">
        <div className="appearance-custom-controls">
          <label
            className={`appearance-color-picker${theme.accentPreset === 'custom' ? ' is-active' : ''}`}
          >
            <input
              type="color"
              value={activeHex}
              aria-label="选择自定义主题色"
              onChange={(event) => selectCustomHex(event.target.value)}
            />
            <span>自定义取色</span>
          </label>
          <input
            type="text"
            className="appearance-hex-input"
            value={hexInput}
            maxLength={7}
            spellCheck={false}
            autoComplete="off"
            aria-label="十六进制颜色值"
            aria-invalid={hexInvalid || undefined}
            placeholder="#176d59"
            onChange={(event) => handleHexTextChange(event.target.value)}
            onBlur={handleHexTextBlur}
          />
        </div>
        <div className="appearance-seal-preview" aria-label="当前强调色与印章预览">
          <XuntuBrandMark size={26} />
          <span className="appearance-preview-chip">强调色</span>
          <span className="appearance-preview-soft">选中态</span>
        </div>
      </div>

      {hexInvalid && (
        <p className="appearance-hex-error" role="alert">
          请输入 6 位十六进制颜色，例如 #176d59
        </p>
      )}
      <p className="appearance-accent-note">
        自动校准文本与品牌印章对比度，不影响状态提示、五色高亮与朱批语义色。
      </p>
    </SectionBlock>
  );
}
