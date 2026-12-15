import { useEffect, useMemo, useRef, useState } from 'react';
import { FORMAT_PLUGINS_EVENT, type FormatPluginInfo } from '../library/library-state';
import {
  Badge,
  ChoiceCardGroup,
  EmptyState,
  NoticeBanner,
  SectionBlock,
  SurfaceCard,
  type ChoiceCardOption,
} from '../ui';
import { api } from './api';
import { LatexMacroLibrary } from './LatexMacroLibrary';
import {
  clearCachedDiscoveredModelsForProfile,
  fetchSettingsCached,
  getCachedDiscoveredModels,
  getCachedSettings,
  setCachedDiscoveredModelsForProfile,
  setCachedSettings,
  type DiscoveredModelOption,
} from './runtime-cache';

export type { DiscoveredModelOption };

export type SettingsSection =
  'reading' | 'models' | 'service' | 'paths' | 'migration' | 'import' | 'about';

export const AI_SETTINGS_EVENT = 'xuntu:ai-settings-changed';
export const OPEN_SETTINGS_EVENT = 'xuntu:open-settings';

export type ParserMode = 'local_vlm' | 'cloud_hybrid' | 'cloud_only';
export type VlmProvider = 'openai_compatible' | 'google' | 'deepseek' | 'xuntu_cloud';
export type AiRoleKey = 'vlm_profile_id' | 'agent_profile_id' | 'synthesis_profile_id';
export type AiRoleModelKey = 'vlm_model' | 'agent_model' | 'synthesis_model';

export type AiModelProfile = {
  id: string;
  name: string;
  provider: VlmProvider;
  base_url: string;
  model_name: string;
  timeout: number;
  max_output_tokens: number;
  use_proxy: boolean;
  supports_vision: boolean;
};

export type AiRoleBindings = {
  vlm_profile_id: string | null;
  agent_profile_id: string | null;
  synthesis_profile_id: string | null;
  vlm_model: string | null;
  agent_model: string | null;
  synthesis_model: string | null;
};

function roleModelKeyFor(role: AiRoleKey): AiRoleModelKey {
  if (role === 'vlm_profile_id') return 'vlm_model';
  if (role === 'agent_profile_id') return 'agent_model';
  return 'synthesis_model';
}

type RuntimeSettings = {
  library_path: string;
  zotero_database: string;
  parser_mode: ParserMode;
  cloud_parse_url?: string;
  cloud_upload_on_miss?: boolean;
  vlm_provider: VlmProvider;
  vlm_url: string;
  vlm_model: string;
  vlm_timeout: number;
  vlm_max_output_tokens: number;
  vlm_render_scale: number;
  vlm_response_format: 'json_schema' | 'json_object' | 'none';
  vlm_use_proxy: boolean;
  model_url: string;
  model_name: string;
  model_timeout: number;
  model_max_input_chars: number;
  model_max_output_tokens: number;
  model_response_format: 'json_schema' | 'json_object';
  model_enable_thinking?: boolean | null;
  ai_models: AiModelProfile[];
  ai_roles: AiRoleBindings;
  enabled_format_plugins?: string[];
};

type CredentialKeyName =
  'vlm_api_key' | 'google_api_key' | 'deepseek_api_key' | 'model_api_key' | 'xuntu_cloud_api_key';

type CredentialStatus = {
  vlm_api_key: boolean;
  google_api_key?: boolean;
  deepseek_api_key?: boolean;
  model_api_key: boolean;
  xuntu_cloud_api_key?: boolean;
};

type SettingsResponse = {
  version: number;
  values: RuntimeSettings;
  credentials?: CredentialStatus;
  credential_masks?: Partial<Record<CredentialKeyName, string>>;
  profile_credential_masks?: Record<string, string>;
  format_plugins?: FormatPluginInfo[];
  data_path: string;
  warning?: string;
};

const PARSER_MODE_OPTIONS: readonly ChoiceCardOption<ParserMode>[] = [
  { value: 'local_vlm', label: '仅本机 VLM' },
  { value: 'cloud_hybrid', label: '云端判重 + VLM', recommended: true },
  { value: 'cloud_only', label: '仅云端解析' },
];

const SHELL_DEFAULT_SETTINGS: RuntimeSettings = {
  library_path: '',
  zotero_database: '',
  parser_mode: 'cloud_hybrid',
  cloud_parse_url: '',
  cloud_upload_on_miss: false,
  vlm_provider: 'openai_compatible',
  vlm_url: '',
  vlm_model: '',
  vlm_timeout: 180,
  vlm_max_output_tokens: 8192,
  vlm_render_scale: 1.5,
  vlm_response_format: 'json_object',
  vlm_use_proxy: false,
  model_url: '',
  model_name: '',
  model_timeout: 120,
  model_max_input_chars: 120000,
  model_max_output_tokens: 8192,
  model_response_format: 'json_object',
  model_enable_thinking: null,
  ai_models: [],
  ai_roles: {
    vlm_profile_id: null,
    agent_profile_id: null,
    synthesis_profile_id: null,
    vlm_model: null,
    agent_model: null,
    synthesis_model: null,
  },
  enabled_format_plugins: ['markdown', 'latex', 'html', 'epub', 'docx'],
};

const SHELL_DEFAULT_FORMAT_PLUGINS: FormatPluginInfo[] = [
  {
    id: 'markdown',
    name: 'Markdown 文档',
    badge: 'MD',
    description: '支持 YAML Frontmatter、GFM 表格、代码块与 LaTeX 数学公式（$...$ / $$...$$）。',
    extensions: ['.md', '.markdown', '.txt'],
    enabled: true,
  },
  {
    id: 'latex',
    name: 'LaTeX 学术源码',
    badge: 'TEX',
    description: '解析 .tex 章节结构、摘要、公式环境（equation/align）、表格、图表题注与引用。',
    extensions: ['.tex'],
    enabled: true,
  },
  {
    id: 'html',
    name: '本地 HTML 网页',
    badge: 'HTML',
    description: '零信任净化本地保存的 .html/.htm 网页文章，提取正文、代码块、表格与配图。',
    extensions: ['.html', '.htm'],
    enabled: true,
  },
  {
    id: 'epub',
    name: 'EPUB 电子书',
    badge: 'EPUB',
    description:
      '按阅读目录（OPF Spine）解析 .epub 章节正文、表格与内嵌插图，离线归档并支持图谱梳理。',
    extensions: ['.epub'],
    enabled: true,
  },
  {
    id: 'docx',
    name: 'Word 文档 (.docx)',
    badge: 'DOCX',
    description: '解析 .docx 标题大纲、段落、列表、表格、Office 数学公式（OMML→LaTeX）与内嵌插图。',
    extensions: ['.docx'],
    enabled: true,
  },
];

const ROLE_META: Array<{
  key: AiRoleKey;
  title: string;
  shortLabel: string;
  description: string;
  emptyOptionLabel: string;
}> = [
  {
    key: 'vlm_profile_id',
    title: 'PDF 视觉解析（VLM）',
    shortLabel: 'PDF 解析',
    description: '用于 PDF 逐页视觉版面分析、公式与表格提取。建议选择支持图像的多模态模型。',
    emptyOptionLabel: '未指定（不使用 VLM 解析）',
  },
  {
    key: 'agent_profile_id',
    title: '寻之（科研助手）',
    shortLabel: '寻之',
    description: '负责本地文献库检索、arXiv/OpenAlex 发现与文献分类整理建议。',
    emptyOptionLabel: '自动跟随视觉模型 / 首个可用模型',
  },
  {
    key: 'synthesis_profile_id',
    title: '研读框架 AI 综合',
    shortLabel: '框架综合',
    description: '用于从文档或网页快照提炼「阅读指南」框架、核心论点与证据图谱。',
    emptyOptionLabel: '自动跟随视觉模型 / 首个可用模型',
  },
];

function providerShortLabel(provider: VlmProvider): string {
  switch (provider) {
    case 'google':
      return 'Google Gemini';
    case 'deepseek':
      return 'DeepSeek';
    case 'xuntu_cloud':
      return '寻途云网关（模型分包代理）';
    case 'openai_compatible':
      return 'OpenAI 兼容';
  }
}

function providerSharedKeyName(provider: VlmProvider): CredentialKeyName {
  if (provider === 'google') return 'google_api_key';
  if (provider === 'deepseek') return 'deepseek_api_key';
  if (provider === 'xuntu_cloud') return 'xuntu_cloud_api_key';
  return 'vlm_api_key';
}

function defaultBaseUrlPlaceholder(provider: VlmProvider): string {
  if (provider === 'google') return '留空默认 https://generativelanguage.googleapis.com';
  if (provider === 'deepseek') return '留空默认 https://api.deepseek.com';
  if (provider === 'xuntu_cloud') return '留空默认 https://api.xuntu.io/v1';
  return 'http://127.0.0.1:11434/v1 或 https://api.openai.com/v1';
}

function defaultModelPlaceholder(provider: VlmProvider): string {
  if (provider === 'google') return '例如 gemini-2.5-flash / gemini-2.5-pro';
  if (provider === 'deepseek') return '例如 deepseek-chat / deepseek-reasoner';
  if (provider === 'xuntu_cloud') return '留空自动按角色路由（auto）';
  return '例如 qwen2.5vl:7b / gpt-4o-mini / deepseek-chat';
}

function hydrateSettingsDraft(
  values: RuntimeSettings,
  mode: 'models' | 'service' | 'paths',
): RuntimeSettings {
  const existingModels = Array.isArray(values.ai_models) ? values.ai_models : [];
  const existingRoles: AiRoleBindings = {
    vlm_profile_id: values.ai_roles?.vlm_profile_id ?? null,
    agent_profile_id: values.ai_roles?.agent_profile_id ?? null,
    synthesis_profile_id: values.ai_roles?.synthesis_profile_id ?? null,
    vlm_model: values.ai_roles?.vlm_model ?? null,
    agent_model: values.ai_roles?.agent_model ?? null,
    synthesis_model: values.ai_roles?.synthesis_model ?? null,
  };
  const base: RuntimeSettings = {
    ...values,
    cloud_parse_url: values.cloud_parse_url ?? '',
    cloud_upload_on_miss: Boolean(values.cloud_upload_on_miss),
    model_enable_thinking: values.model_enable_thinking ?? null,
    ai_models: existingModels,
    ai_roles: existingRoles,
  };
  if (mode === 'paths' || existingModels.length > 0) {
    return base;
  }

  const seeded: AiModelProfile[] = [];
  const seededRoles: AiRoleBindings = { ...existingRoles };
  const hasLegacyVlm = Boolean(
    values.vlm_provider === 'xuntu_cloud' ||
    (values.vlm_model && (values.vlm_provider !== 'openai_compatible' || values.vlm_url)),
  );
  if (hasLegacyVlm) {
    const vlmProvider = values.vlm_provider || 'openai_compatible';
    seeded.push({
      id: 'legacy_vlm',
      name: `${providerShortLabel(vlmProvider)}（默认）`,
      provider: vlmProvider,
      base_url: values.vlm_url || '',
      model_name: values.vlm_model,
      timeout: values.vlm_timeout || 180,
      max_output_tokens: values.vlm_max_output_tokens || 8192,
      use_proxy: Boolean(values.vlm_use_proxy),
      supports_vision: true,
    });
    seededRoles.vlm_profile_id = 'legacy_vlm';
  }
  const hasLegacyText = Boolean(values.model_url && values.model_name);
  if (hasLegacyText) {
    seeded.push({
      id: 'legacy_text',
      name: 'OpenAI 兼容（文本）',
      provider: 'openai_compatible',
      base_url: values.model_url,
      model_name: values.model_name,
      timeout: values.model_timeout || 120,
      max_output_tokens: values.model_max_output_tokens || 8192,
      use_proxy: Boolean(values.vlm_use_proxy),
      supports_vision: false,
    });
    seededRoles.agent_profile_id = 'legacy_text';
    seededRoles.synthesis_profile_id = 'legacy_text';
  }
  return {
    ...base,
    ai_models: seeded,
    ai_roles: seededRoles,
  };
}

function describeProfileCredential(
  profile: AiModelProfile,
  credentials: CredentialStatus | undefined,
  credentialMasks: Partial<Record<CredentialKeyName, string>>,
  profileMasks: Record<string, string>,
): { ready: boolean; shared: boolean; summary: string; perProfileMask: string } {
  const perProfileMask = profileMasks[profile.id] || '';
  if (perProfileMask) {
    return {
      ready: true,
      shared: false,
      summary: `已存本机专属密钥（${perProfileMask}）`,
      perProfileMask,
    };
  }
  const sharedKey = providerSharedKeyName(profile.provider);
  const sharedMask =
    credentialMasks[sharedKey] ||
    (profile.provider === 'google' || profile.provider === 'deepseek'
      ? credentialMasks.vlm_api_key
      : '') ||
    '';
  if (sharedMask) {
    return {
      ready: true,
      shared: true,
      summary: `自动复用已存 ${providerShortLabel(profile.provider)} 密钥（${sharedMask}）`,
      perProfileMask: '',
    };
  }
  if (
    (profile.provider === 'google' && (credentials?.google_api_key || credentials?.vlm_api_key)) ||
    (profile.provider === 'deepseek' &&
      (credentials?.deepseek_api_key || credentials?.vlm_api_key)) ||
    (profile.provider === 'xuntu_cloud' && credentials?.xuntu_cloud_api_key) ||
    (profile.provider === 'openai_compatible' &&
      (credentials?.vlm_api_key || credentials?.model_api_key))
  ) {
    return {
      ready: true,
      shared: true,
      summary: '已通过环境变量或共享凭据加载',
      perProfileMask: '',
    };
  }
  return {
    ready: profile.provider === 'openai_compatible',
    shared: false,
    summary:
      profile.provider === 'openai_compatible'
        ? '未单独设密钥（本机 Ollama/vLLM 可留空；云端 API 请填写）'
        : profile.provider === 'xuntu_cloud'
          ? '未配置寻途云密钥（点击下方保存密钥或配置 XUNTU_CLOUD_API_KEY）'
          : '未配置密钥（点击下方保存密钥后即可复用）',
    perProfileMask: '',
  };
}

function canListProfileModels(profile: AiModelProfile): boolean {
  return profile.provider !== 'openai_compatible' || Boolean(profile.base_url.trim());
}

function isProfileComplete(profile: AiModelProfile, modelOverride?: string | null): boolean {
  if (profile.provider === 'xuntu_cloud') {
    return true;
  }
  const effectiveModel = (modelOverride || profile.model_name || '').trim();
  return Boolean(
    effectiveModel && (profile.provider !== 'openai_compatible' || profile.base_url.trim()),
  );
}

function resolveEffectiveProfileForRole(
  models: AiModelProfile[],
  roles: AiRoleBindings,
  role: AiRoleKey,
): { profile: AiModelProfile | null; effectiveModel: string; inherited: boolean } {
  const byId = new Map(models.map((item) => [item.id, item]));
  const explicitId = roles[role];
  const explicitModel = (roles[roleModelKeyFor(role)] || '').trim();
  const formatEffective = (prof: AiModelProfile | null, raw: string) =>
    prof?.provider === 'xuntu_cloud' && !raw ? 'auto' : raw;
  if (explicitId && byId.has(explicitId)) {
    const profile = byId.get(explicitId) || null;
    return {
      profile,
      effectiveModel: formatEffective(profile, explicitModel || profile?.model_name.trim() || ''),
      inherited: false,
    };
  }
  if (role === 'agent_profile_id' || role === 'synthesis_profile_id') {
    const vlmModel = (roles.vlm_model || '').trim();
    if (roles.vlm_profile_id && byId.has(roles.vlm_profile_id)) {
      const vlm = byId.get(roles.vlm_profile_id) || null;
      const inheritedModel = explicitModel || vlmModel || vlm?.model_name.trim() || '';
      if (vlm && isProfileComplete(vlm, inheritedModel)) {
        return {
          profile: vlm,
          effectiveModel: formatEffective(vlm, inheritedModel),
          inherited: true,
        };
      }
    }
    const first = models.find((item) => isProfileComplete(item, explicitModel)) || null;
    if (first) {
      return {
        profile: first,
        effectiveModel: formatEffective(first, explicitModel || first.model_name.trim()),
        inherited: true,
      };
    }
  }
  return { profile: null, effectiveModel: '', inherited: false };
}

function ModelCombobox({
  value,
  placeholder,
  emptyLabel,
  allowEmpty = true,
  discovered,
  listing,
  canList,
  busy,
  onChangeValue,
  onRefresh,
  onOpenLazyFetch,
  ariaLabel,
}: {
  value: string;
  placeholder: string;
  emptyLabel: string;
  allowEmpty?: boolean;
  discovered: DiscoveredModelOption[] | undefined;
  listing: boolean;
  canList: boolean;
  busy: boolean;
  onChangeValue: (next: string) => void;
  onRefresh?: () => void;
  onOpenLazyFetch?: () => void;
  ariaLabel?: string;
}) {
  const list = discovered || [];
  const hasList = list.length > 0;
  const [open, setOpen] = useState(false);
  const [query, setQuery] = useState('');
  const [filterActive, setFilterActive] = useState(false);
  const [highlightIdx, setHighlightIdx] = useState(0);
  const rootRef = useRef<HTMLDivElement>(null);

  useEffect(() => {
    if (!open) return;
    const onPointerDown = (event: PointerEvent) => {
      if (event.target instanceof Node && !rootRef.current?.contains(event.target)) {
        setOpen(false);
        setFilterActive(false);
        setQuery('');
      }
    };
    window.document.addEventListener('pointerdown', onPointerDown);
    return () => window.document.removeEventListener('pointerdown', onPointerDown);
  }, [open]);

  const normalizedFilter = filterActive ? query.trim().toLowerCase() : '';
  const filtered = normalizedFilter
    ? list.filter(
        (m) =>
          m.id.toLowerCase().includes(normalizedFilter) ||
          m.label.toLowerCase().includes(normalizedFilter),
      )
    : list;

  type ComboOption =
    | { kind: 'empty'; id: ''; primary: string; secondary?: string }
    | { kind: 'model'; id: string; primary: string; secondary?: string }
    | { kind: 'custom'; id: string; primary: string; secondary?: string };

  const options: ComboOption[] = [];
  if (allowEmpty && (!normalizedFilter || emptyLabel.toLowerCase().includes(normalizedFilter))) {
    options.push({ kind: 'empty', id: '', primary: emptyLabel });
  }
  for (const m of filtered) {
    options.push({
      kind: 'model',
      id: m.id,
      primary: m.id,
      secondary: m.label && m.label !== m.id ? m.label : undefined,
    });
  }
  const trimmedQuery = query.trim();
  if (filterActive && trimmedQuery && !list.some((m) => m.id === trimmedQuery)) {
    options.push({
      kind: 'custom',
      id: trimmedQuery,
      primary: `使用自定义模型 ID：“${trimmedQuery}”`,
    });
  }

  function commitValue(next: string) {
    onChangeValue(next);
    setOpen(false);
    setFilterActive(false);
    setQuery('');
  }

  const inputValue = hasList && open && filterActive ? query : value;

  return (
    <div ref={rootRef} className="ai-combobox">
      <div className="ai-combobox-row">
        <div className={`ai-combobox-shell ${open ? 'is-open' : ''}`}>
          <input
            type="text"
            role="combobox"
            aria-autocomplete={hasList ? 'list' : 'none'}
            aria-expanded={hasList ? open : undefined}
            aria-label={ariaLabel || '选择或输入模型'}
            value={inputValue}
            disabled={busy}
            placeholder={placeholder}
            onFocus={(event) => {
              if (!hasList) {
                if (!listing && canList) onOpenLazyFetch?.();
                return;
              }
              setOpen(true);
              setFilterActive(false);
              setQuery('');
              setHighlightIdx(0);
              event.currentTarget.select();
            }}
            onClick={() => {
              if (!hasList) {
                if (!listing && canList) onOpenLazyFetch?.();
                return;
              }
              if (open) return;
              setOpen(true);
              setFilterActive(false);
              setQuery('');
              setHighlightIdx(0);
            }}
            onChange={(event) => {
              const next = event.target.value;
              if (!hasList) {
                onChangeValue(next);
                return;
              }
              setOpen(true);
              setFilterActive(true);
              setQuery(next);
              setHighlightIdx(0);
            }}
            onKeyDown={(event) => {
              if (!hasList) return;
              if (event.key === 'Escape' && open) {
                event.preventDefault();
                event.stopPropagation();
                setOpen(false);
                setFilterActive(false);
                setQuery('');
                return;
              }
              if (event.key === 'ArrowDown') {
                event.preventDefault();
                if (!open) {
                  setOpen(true);
                  setFilterActive(false);
                  setHighlightIdx(0);
                } else if (options.length > 0) {
                  setHighlightIdx((idx) => (idx + 1) % options.length);
                }
                return;
              }
              if (event.key === 'ArrowUp' && open && options.length > 0) {
                event.preventDefault();
                setHighlightIdx((idx) => (idx - 1 + options.length) % options.length);
                return;
              }
              if (event.key === 'Enter' && open) {
                event.preventDefault();
                event.stopPropagation();
                const picked = options[highlightIdx];
                if (picked) {
                  commitValue(picked.id);
                } else if (filterActive && trimmedQuery) {
                  commitValue(trimmedQuery);
                }
              }
            }}
          />
          {allowEmpty && value && (
            <button
              type="button"
              className="ai-combobox-icon"
              disabled={busy}
              title="恢复跟随默认"
              aria-label="清除自选模型"
              onMouseDown={(event) => event.preventDefault()}
              onClick={() => commitValue('')}
            >
              ×
            </button>
          )}
          {hasList && (
            <button
              type="button"
              className="ai-combobox-icon"
              disabled={busy}
              title={open ? '收起列表' : '展开模型列表'}
              aria-label={open ? '收起模型列表' : '展开模型列表'}
              onMouseDown={(event) => event.preventDefault()}
              onClick={() => {
                if (open) {
                  setOpen(false);
                  setFilterActive(false);
                  setQuery('');
                } else {
                  setOpen(true);
                  setFilterActive(false);
                  setQuery('');
                  setHighlightIdx(0);
                }
              }}
            >
              ▾
            </button>
          )}
        </div>
        {onRefresh && (
          <button
            type="button"
            className={`ai-combobox-refresh ${listing ? 'is-spinning' : ''}`}
            disabled={busy || !canList || listing}
            title={hasList ? `刷新模型列表（已拉取 ${list.length} 个）` : '凭 Key 拉取可用模型'}
            aria-label={hasList ? '刷新模型列表' : '拉取可用模型'}
            onClick={onRefresh}
          >
            ↻
          </button>
        )}
      </div>

      {hasList && open && (
        <div className="ai-combobox-menu" role="listbox" aria-label={ariaLabel || '可用模型列表'}>
          {options.length === 0 ? (
            <div className="ai-combobox-empty">未找到匹配的模型</div>
          ) : (
            options.map((opt, idx) => {
              const selected = value === opt.id;
              return (
                <button
                  key={`${opt.kind}:${opt.id || '__empty__'}`}
                  type="button"
                  role="option"
                  aria-selected={selected}
                  className={`ai-combobox-option ${selected ? 'is-selected' : ''} ${
                    idx === highlightIdx ? 'is-highlighted' : ''
                  }`}
                  onMouseDown={(event) => event.preventDefault()}
                  onMouseEnter={() => setHighlightIdx(idx)}
                  onClick={() => commitValue(opt.id)}
                >
                  <span className="ai-combobox-option-main">
                    {opt.kind === 'empty' ? <em>{opt.primary}</em> : <code>{opt.primary}</code>}
                    {opt.secondary && (
                      <small className="ai-combobox-option-sub">{opt.secondary}</small>
                    )}
                  </span>
                  {selected && <span className="ai-combobox-check">✓</span>}
                </button>
              );
            })
          )}
        </div>
      )}
    </div>
  );
}

function nextProfileId(existing: AiModelProfile[]): string {
  const used = new Set(existing.map((m) => m.id));
  for (let i = existing.length + 1; i < 1000; i += 1) {
    const candidate = `model_${i}`;
    if (!used.has(candidate)) return candidate;
  }
  return `model_${Date.now()}`;
}

export function ServerSettings({
  mode,
  onNavigateSection,
  onClose,
}: {
  mode: 'models' | 'service' | 'paths';
  onNavigateSection?: (section: SettingsSection) => void;
  onClose?: () => void;
}) {
  const initialCached = getCachedSettings<SettingsResponse>();
  const [loaded, setLoaded] = useState<SettingsResponse | null>(() => initialCached);
  const [draft, setDraft] = useState<RuntimeSettings | null>(() =>
    initialCached ? hydrateSettingsDraft(initialCached.values, mode) : null,
  );
  const [keyDrafts, setKeyDrafts] = useState<Partial<Record<CredentialKeyName, string>>>({});
  const [profileKeyDrafts, setProfileKeyDrafts] = useState<Record<string, string>>({});
  const [discoveredModels, setDiscoveredModels] = useState<Record<string, DiscoveredModelOption[]>>(
    () => getCachedDiscoveredModels(),
  );
  const [listingProfileIds, setListingProfileIds] = useState<Set<string>>(() => new Set());
  const lazyAttemptedRef = useRef<Set<string>>(new Set());
  const dirtyRef = useRef(false);
  const modeRef = useRef(mode);
  modeRef.current = mode;
  const draftRef = useRef(draft);
  draftRef.current = draft;
  const [editingProfileId, setEditingProfileId] = useState<string | null>(null);
  const [draggingId, setDraggingId] = useState<string | null>(null);
  const [dragOverRole, setDragOverRole] = useState<AiRoleKey | null>(null);
  const [error, setError] = useState('');
  const [notice, setNotice] = useState('');
  const [busy, setBusy] = useState(false);
  const [checkingProfileId, setCheckingProfileId] = useState<string | null>(null);
  const [generation, setGeneration] = useState(0);

  useEffect(() => {
    const controller = new AbortController();
    fetchSettingsCached<SettingsResponse>(controller.signal, generation > 0)
      .then((value) => {
        if (controller.signal.aborted) return;
        setCachedSettings(value);
        setLoaded(value);
        if (!dirtyRef.current || !draftRef.current) {
          setDraft(hydrateSettingsDraft(value.values, modeRef.current));
        }
      })
      .catch((failure: Error) => {
        if (!controller.signal.aborted) setError(failure.message);
      });
    return () => controller.abort();
  }, [generation]);

  useEffect(() => {
    if (!loaded || mode === 'paths') return;
    setDraft((current) => {
      if (!current || current.ai_models.length > 0) return current;
      const hydrated = hydrateSettingsDraft(loaded.values, mode);
      return hydrated.ai_models.length > 0 ? hydrated : current;
    });
  }, [mode, loaded]);

  function change(value: Partial<RuntimeSettings>) {
    dirtyRef.current = true;
    setDraft((current) => current && { ...current, ...value });
    setNotice('');
    setError('');
  }

  function updateRoleBinding(role: AiRoleKey, profileId: string | null) {
    dirtyRef.current = true;
    setDraft((current) => {
      if (!current) return current;
      const modelField = roleModelKeyFor(role);
      const changedProfile = current.ai_roles[role] !== profileId;
      const nextRoles: AiRoleBindings = {
        ...current.ai_roles,
        [role]: profileId,
        ...(changedProfile ? { [modelField]: null } : {}),
      };
      let vlmPatch: Partial<RuntimeSettings> = {};
      if (role === 'vlm_profile_id') {
        const chosen = profileId
          ? current.ai_models.find((item) => item.id === profileId)
          : undefined;
        if (chosen) {
          vlmPatch = {
            vlm_provider: chosen.provider,
            vlm_url: chosen.base_url,
            vlm_model: (nextRoles.vlm_model || chosen.model_name || '').trim(),
            vlm_timeout: Math.max(15, chosen.timeout),
            vlm_max_output_tokens: chosen.max_output_tokens,
            vlm_use_proxy: chosen.use_proxy,
          };
        }
      }
      return { ...current, ...vlmPatch, ai_roles: nextRoles };
    });
    setNotice('');
    setError('');
  }

  function updateRoleModel(role: AiRoleKey, modelValue: string) {
    dirtyRef.current = true;
    const field = roleModelKeyFor(role);
    setDraft((current) => {
      if (!current) return current;
      const nextRoles: AiRoleBindings = {
        ...current.ai_roles,
        [field]: modelValue ? modelValue : null,
      };
      let vlmPatch: Partial<RuntimeSettings> = {};
      if (role === 'vlm_profile_id' && current.ai_roles.vlm_profile_id) {
        const chosen = current.ai_models.find(
          (item) => item.id === current.ai_roles.vlm_profile_id,
        );
        if (chosen) {
          vlmPatch = {
            vlm_model: modelValue.trim() || chosen.model_name,
          };
        }
      }
      return { ...current, ...vlmPatch, ai_roles: nextRoles };
    });
    setNotice('');
    setError('');
  }

  function updateProfile(profileId: string, patch: Partial<AiModelProfile>) {
    dirtyRef.current = true;
    if ('provider' in patch || 'base_url' in patch) {
      clearCachedDiscoveredModelsForProfile(profileId);
      setDiscoveredModels((prev) => {
        if (!(profileId in prev)) return prev;
        const next = { ...prev };
        delete next[profileId];
        return next;
      });
    }
    setDraft((current) => {
      if (!current) return current;
      const nextModels = current.ai_models.map((item) =>
        item.id === profileId ? { ...item, ...patch } : item,
      );
      let vlmPatch: Partial<RuntimeSettings> = {};
      if (current.ai_roles.vlm_profile_id === profileId) {
        const updated = nextModels.find((item) => item.id === profileId);
        if (updated) {
          vlmPatch = {
            vlm_provider: updated.provider,
            vlm_url: updated.base_url,
            vlm_model: (current.ai_roles.vlm_model || updated.model_name || '').trim(),
            vlm_timeout: Math.max(15, updated.timeout),
            vlm_max_output_tokens: updated.max_output_tokens,
            vlm_use_proxy: updated.use_proxy,
          };
        }
      }
      return { ...current, ...vlmPatch, ai_models: nextModels };
    });
    setNotice('');
    setError('');
  }

  function addProfile() {
    if (!draft) return;
    const id = nextProfileId(draft.ai_models);
    const created: AiModelProfile = {
      id,
      name: `模型 ${draft.ai_models.length + 1}`,
      provider: 'openai_compatible',
      base_url: '',
      model_name: '',
      timeout: 180,
      max_output_tokens: 8192,
      use_proxy: false,
      supports_vision: true,
    };
    change({ ai_models: [...draft.ai_models, created] });
    setEditingProfileId(id);
  }

  function removeProfile(profileId: string) {
    if (!draft) return;
    const nextModels = draft.ai_models.filter((item) => item.id !== profileId);
    const clearedVlm = draft.ai_roles.vlm_profile_id === profileId;
    const clearedAgent = draft.ai_roles.agent_profile_id === profileId;
    const clearedSynth = draft.ai_roles.synthesis_profile_id === profileId;
    const nextRoles: AiRoleBindings = {
      vlm_profile_id: clearedVlm ? null : draft.ai_roles.vlm_profile_id,
      agent_profile_id: clearedAgent ? null : draft.ai_roles.agent_profile_id,
      synthesis_profile_id: clearedSynth ? null : draft.ai_roles.synthesis_profile_id,
      vlm_model: clearedVlm ? null : draft.ai_roles.vlm_model,
      agent_model: clearedAgent ? null : draft.ai_roles.agent_model,
      synthesis_model: clearedSynth ? null : draft.ai_roles.synthesis_model,
    };
    const clearLegacyVlm =
      profileId === 'legacy_vlm' || clearedVlm ? { vlm_model: '', vlm_url: '' } : {};
    const clearLegacyText = profileId === 'legacy_text' ? { model_name: '', model_url: '' } : {};
    change({
      ...clearLegacyVlm,
      ...clearLegacyText,
      ai_models: nextModels,
      ai_roles: nextRoles,
    });
    if (editingProfileId === profileId) setEditingProfileId(null);
    setProfileKeyDrafts((prev) => {
      const next = { ...prev };
      delete next[profileId];
      return next;
    });
  }

  async function flushPendingKeys(specific?: {
    top?: Partial<Record<CredentialKeyName, string>>;
    profileKeys?: Record<string, string>;
  }) {
    const topPayload: Partial<Record<CredentialKeyName, string>> = {};
    const profilePayload: Record<string, string> = {};

    if (specific) {
      if (specific.top) Object.assign(topPayload, specific.top);
      if (specific.profileKeys) Object.assign(profilePayload, specific.profileKeys);
    } else {
      for (const [k, v] of Object.entries(keyDrafts) as [CredentialKeyName, string | undefined][]) {
        if (v && v.trim()) topPayload[k] = v.trim();
      }
      for (const [pid, rawVal] of Object.entries(profileKeyDrafts)) {
        const cleaned = rawVal.trim();
        if (!cleaned) continue;
        const prof = draft?.ai_models.find((m) => m.id === pid);
        const sharedName = prof ? providerSharedKeyName(prof.provider) : null;
        if (
          prof &&
          sharedName &&
          (prof.provider === 'google' || prof.provider === 'deepseek') &&
          !loaded?.credential_masks?.[sharedName] &&
          !loaded?.profile_credential_masks?.[pid] &&
          !topPayload[sharedName]
        ) {
          topPayload[sharedName] = cleaned;
        } else {
          profilePayload[pid] = cleaned;
          if (
            prof?.provider === 'xuntu_cloud' &&
            !loaded?.credential_masks?.xuntu_cloud_api_key &&
            !topPayload.xuntu_cloud_api_key
          ) {
            topPayload.xuntu_cloud_api_key = cleaned;
          }
        }
      }
    }

    if (Object.keys(topPayload).length === 0 && Object.keys(profilePayload).length === 0) {
      return false;
    }

    const updated = await api<{
      credentials: CredentialStatus;
      credential_masks: Partial<Record<CredentialKeyName, string>>;
      profile_credential_masks?: Record<string, string>;
    }>('/settings/credentials', {
      method: 'PUT',
      body: JSON.stringify({
        ...topPayload,
        ...(Object.keys(profilePayload).length > 0 ? { profile_keys: profilePayload } : {}),
      }),
    });
    setLoaded((prev) =>
      prev
        ? {
            ...prev,
            credentials: updated.credentials,
            credential_masks: updated.credential_masks,
            profile_credential_masks: updated.profile_credential_masks || {},
          }
        : prev,
    );
    setKeyDrafts((prev) => {
      const next = { ...prev };
      for (const k of Object.keys(topPayload) as CredentialKeyName[]) delete next[k];
      return next;
    });
    const clearedProfileIds = specific
      ? Object.keys(specific.profileKeys || {})
      : Object.keys(profileKeyDrafts);
    if (clearedProfileIds.length > 0) {
      setProfileKeyDrafts((prev) => {
        const next = { ...prev };
        for (const pid of clearedProfileIds) {
          delete next[pid];
        }
        return next;
      });
    }
    window.dispatchEvent(new CustomEvent(AI_SETTINGS_EVENT));
    return true;
  }

  async function saveSingleKey(name: CredentialKeyName, value: string) {
    if (busy) return;
    setBusy(true);
    setError('');
    setNotice('');
    try {
      await flushPendingKeys({ top: { [name]: value } });
      lazyAttemptedRef.current.clear();
      setNotice(
        value.trim()
          ? 'API 密钥已安全保存到本机（权限隔离，不回显明文）。'
          : '已清除本机保存的 API 密钥。',
      );
    } catch (failure) {
      setError((failure as Error).message);
    } finally {
      setBusy(false);
    }
  }

  async function saveProfileKey(profile: AiModelProfile, rawValue: string) {
    if (busy) return;
    const cleaned = rawValue.trim();
    const sharedKey = providerSharedKeyName(profile.provider);
    setBusy(true);
    setError('');
    setNotice('');
    try {
      lazyAttemptedRef.current.clear();
      if (!cleaned) {
        await flushPendingKeys({ profileKeys: { [profile.id]: '' } });
        setNotice(`已清除「${profile.name}」的专属密钥。`);
      } else if (profile.provider === 'xuntu_cloud') {
        await flushPendingKeys({
          top: !loaded?.credential_masks?.xuntu_cloud_api_key
            ? { xuntu_cloud_api_key: cleaned }
            : undefined,
          profileKeys: { [profile.id]: cleaned },
        });
        setProfileKeyDrafts((prev) => {
          const next = { ...prev };
          delete next[profile.id];
          return next;
        });
        setNotice(`「${profile.name}」的寻途云密钥已安全保存到本机（权限隔离，不回显明文）。`);
      } else if (
        (profile.provider === 'google' || profile.provider === 'deepseek') &&
        !loaded?.credential_masks?.[sharedKey] &&
        !loaded?.profile_credential_masks?.[profile.id]
      ) {
        await flushPendingKeys({ top: { [sharedKey]: cleaned } });
        setProfileKeyDrafts((prev) => {
          const next = { ...prev };
          delete next[profile.id];
          return next;
        });
        setNotice(
          `已将「${profile.name}」的密钥保存为 ${providerShortLabel(profile.provider)} 共享密钥，后续同提供商模型将自动复用。`,
        );
      } else {
        await flushPendingKeys({ profileKeys: { [profile.id]: cleaned } });
        setNotice(`「${profile.name}」的 API 密钥已安全保存到本机（权限隔离，不回显明文）。`);
      }
    } catch (failure) {
      setError((failure as Error).message);
    } finally {
      setBusy(false);
    }
  }

  function sanitizedPayload(current: RuntimeSettings): RuntimeSettings {
    const cleanedModels = current.ai_models.map((item) => ({
      ...item,
      name:
        item.name.trim() ||
        item.model_name.trim() ||
        (item.provider === 'xuntu_cloud' ? '寻途云网关' : item.id),
      model_name: item.model_name.trim(),
      base_url: item.base_url.trim().replace(/\/+$/, ''),
      timeout: Math.min(600, Math.max(10, Number(item.timeout) || 180)),
      max_output_tokens: Math.min(32768, Math.max(256, Number(item.max_output_tokens) || 8192)),
    }));
    return {
      ...current,
      cloud_parse_url: (current.cloud_parse_url || '').trim().replace(/\/+$/, ''),
      cloud_upload_on_miss: Boolean(current.cloud_upload_on_miss),
      model_enable_thinking: current.model_enable_thinking ?? null,
      ai_models: cleanedModels,
      ai_roles: {
        ...current.ai_roles,
        vlm_model: current.ai_roles.vlm_model?.trim() || null,
        agent_model: current.ai_roles.agent_model?.trim() || null,
        synthesis_model: current.ai_roles.synthesis_model?.trim() || null,
      },
    };
  }

  async function save() {
    if (!draft || !loaded || busy) return;
    setBusy(true);
    setError('');
    setNotice('');
    try {
      const savedKey = await flushPendingKeys();
      const payload = sanitizedPayload(draft);
      const value = await api<SettingsResponse>('/settings', {
        method: 'PUT',
        body: JSON.stringify({ version: loaded.version, values: payload }),
      });
      setCachedSettings(value);
      dirtyRef.current = false;
      setLoaded(value);
      setDraft(hydrateSettingsDraft(value.values, mode));
      window.dispatchEvent(new CustomEvent(FORMAT_PLUGINS_EVENT));
      window.dispatchEvent(new CustomEvent(AI_SETTINGS_EVENT));
      setNotice(
        value.warning ||
          (savedKey
            ? '设置与 API 密钥均已保存到本机。后续新任务与寻之立即生效。'
            : '已保存到服务器。后续新任务与寻之立即生效。'),
      );
    } catch (failure) {
      setError((failure as Error).message);
    } finally {
      setBusy(false);
    }
  }

  async function checkParser() {
    if (!draft || busy) return;
    setBusy(true);
    setError('');
    setNotice('');
    try {
      await flushPendingKeys();
      const payload = sanitizedPayload(draft);
      const value = await api<{ service: string; version: string; message: string }>(
        '/settings/parser-check',
        { method: 'POST', body: JSON.stringify(payload) },
      );
      setNotice(`${value.service} ${value.version}：${value.message}`);
    } catch (failure) {
      setError((failure as Error).message);
    } finally {
      setBusy(false);
    }
  }

  async function fetchModelsForProfile(profile: AiModelProfile, options?: { silent?: boolean }) {
    if (!canListProfileModels(profile)) return;
    const silent = Boolean(options?.silent);
    if (!silent) {
      setBusy(true);
      setError('');
      setNotice('');
    }
    setListingProfileIds((prev) => new Set(prev).add(profile.id));
    try {
      if (!silent) {
        await flushPendingKeys();
      }
      const value = await api<{
        provider: VlmProvider;
        service: string;
        models: DiscoveredModelOption[];
        count: number;
      }>('/settings/list-models', {
        method: 'POST',
        body: JSON.stringify({
          provider: profile.provider,
          base_url: profile.base_url.trim().replace(/\/+$/, ''),
          timeout: 20,
          use_proxy: profile.use_proxy,
          profile_id: profile.id,
        }),
      });
      setCachedDiscoveredModelsForProfile(profile.id, value.models || []);
      setDiscoveredModels((prev) => ({ ...prev, [profile.id]: value.models || [] }));
      if (!silent) {
        if (value.count > 0) {
          setNotice(
            `已从「${profile.name}」(${value.service}) 拉取 ${value.count} 个可用模型，可在上方各角色独立选用。`,
          );
        } else {
          setNotice(`已连接「${profile.name}」，但接口未返回模型列表，可手动输入模型 ID。`);
        }
      }
    } catch (failure) {
      if (!silent) {
        setError((failure as Error).message);
      }
    } finally {
      setListingProfileIds((prev) => {
        const next = new Set(prev);
        next.delete(profile.id);
        return next;
      });
      if (!silent) {
        setBusy(false);
      }
    }
  }

  async function checkModelProfile(profile: AiModelProfile) {
    if (busy || !canListProfileModels(profile)) return;
    const assignedRoleModel = ROLE_META.map((meta) =>
      roles[meta.key] === profile.id ? roles[roleModelKeyFor(meta.key)] : null,
    ).find((val) => Boolean(val && val.trim()));
    const fallbackDiscovered = discoveredModels[profile.id]?.[0]?.id;
    const modelToTest = (
      profile.model_name.trim() ||
      assignedRoleModel ||
      fallbackDiscovered ||
      (profile.provider === 'xuntu_cloud' ? 'auto' : '')
    ).trim();

    if (!modelToTest) {
      await fetchModelsForProfile(profile);
      return;
    }

    setBusy(true);
    setCheckingProfileId(profile.id);
    setError('');
    setNotice('');
    try {
      await flushPendingKeys();
      const cleanProfile: AiModelProfile = {
        ...profile,
        name: profile.name.trim() || modelToTest || profile.id,
        model_name: modelToTest,
        base_url: profile.base_url.trim().replace(/\/+$/, ''),
        timeout: Math.min(600, Math.max(10, Number(profile.timeout) || 180)),
        max_output_tokens: Math.min(
          32768,
          Math.max(256, Number(profile.max_output_tokens) || 8192),
        ),
      };
      const value = await api<{
        service: string;
        version: string;
        message: string;
        models?: DiscoveredModelOption[];
      }>('/settings/model-check', { method: 'POST', body: JSON.stringify(cleanProfile) });
      if (value.models && value.models.length > 0) {
        setCachedDiscoveredModelsForProfile(profile.id, value.models || []);
        setDiscoveredModels((prev) => ({ ...prev, [profile.id]: value.models || [] }));
      }
      setNotice(`「${cleanProfile.name}」(${value.service})：${value.message}`);
    } catch (failure) {
      setError((failure as Error).message);
    } finally {
      setBusy(false);
      setCheckingProfileId(null);
    }
  }

  const credentials = loaded?.credentials;
  const credentialMasks = loaded?.credential_masks || {};
  const profileMasks = loaded?.profile_credential_masks || {};

  const view = draft ?? SHELL_DEFAULT_SETTINGS;
  const hydrating = !draft;
  const controlsBusy = busy || hydrating;

  const models = useMemo(() => view.ai_models, [view.ai_models]);
  const roles = useMemo(() => view.ai_roles, [view.ai_roles]);

  const boundVlmInfo = useMemo(
    () => resolveEffectiveProfileForRole(models, roles, 'vlm_profile_id'),
    [models, roles],
  );

  function triggerLazyModelsFetch(profile: AiModelProfile) {
    if (hydrating || !canListProfileModels(profile) || listingProfileIds.has(profile.id)) return;
    if (discoveredModels[profile.id] !== undefined) return;
    const credInfo = describeProfileCredential(profile, credentials, credentialMasks, profileMasks);
    const isLocalOpenAi =
      profile.provider === 'openai_compatible' &&
      /^https?:\/\/(127\.0\.0\.1|localhost|\[::1\])(?::\d+)?(\/|$)/i.test(profile.base_url);
    const hasAuth =
      profile.provider === 'openai_compatible'
        ? Boolean(credInfo.perProfileMask || credInfo.shared || isLocalOpenAi)
        : credInfo.ready;
    if (!hasAuth) return;
    const key = `${profile.id}|${profile.provider}|${profile.base_url}`;
    if (lazyAttemptedRef.current.has(key)) return;
    lazyAttemptedRef.current.add(key);
    void fetchModelsForProfile(profile, { silent: true });
  }

  const canCheckParser = Boolean(
    !hydrating &&
    (view.parser_mode === 'cloud_only' ||
      view.parser_mode === 'cloud_hybrid' ||
      (boundVlmInfo.profile
        ? isProfileComplete(boundVlmInfo.profile, roles.vlm_model)
        : view.vlm_provider === 'xuntu_cloud' ||
          (view.vlm_model && (view.vlm_provider !== 'openai_compatible' || view.vlm_url)))),
  );

  return (
    <>
      <div className="app-dialog-body">
        {mode === 'models' && (
          <>
            <SectionBlock
              title="能力角色分配"
              badge={hydrating ? <Badge tone="neutral">加载中…</Badge> : undefined}
            >
              <div className="ai-roles-list" role="region" aria-label="能力角色模型绑定">
                {ROLE_META.map((meta) => {
                  const { profile, inherited } = resolveEffectiveProfileForRole(
                    models,
                    roles,
                    meta.key,
                  );
                  const credInfo = profile
                    ? describeProfileCredential(profile, credentials, credentialMasks, profileMasks)
                    : null;
                  const visionMismatch =
                    meta.key === 'vlm_profile_id' && profile && !profile.supports_vision;
                  const modelField = roleModelKeyFor(meta.key);
                  const explicitProfileId = roles[meta.key];
                  const explicitRoleModel = roles[modelField] || '';
                  const vlmDefaultModel = (roles.vlm_model || '').trim();
                  const vlmProfile = roles.vlm_profile_id
                    ? models.find((item) => item.id === roles.vlm_profile_id) || null
                    : null;
                  const fallbackDisplayModel =
                    inherited && meta.key !== 'vlm_profile_id'
                      ? vlmDefaultModel || profile?.model_name.trim() || ''
                      : profile?.model_name.trim() || '';
                  const roleBadge = !profile
                    ? { label: '未配置', tone: 'neutral' as const }
                    : explicitRoleModel
                      ? { label: '已自选', tone: 'accent' as const }
                      : explicitProfileId
                        ? { label: '已绑定', tone: 'accent' as const }
                        : { label: '跟随默认', tone: 'neutral' as const };

                  return (
                    <div
                      key={meta.key}
                      className={`ai-role-row ${dragOverRole === meta.key ? 'is-drag-over' : ''} ${
                        profile ? 'is-bound' : ''
                      }`}
                      onDragOver={(event) => {
                        event.preventDefault();
                        event.dataTransfer.dropEffect = 'link';
                        if (dragOverRole !== meta.key) setDragOverRole(meta.key);
                      }}
                      onDragLeave={(event) => {
                        if (!event.currentTarget.contains(event.relatedTarget as Node)) {
                          setDragOverRole((prev) => (prev === meta.key ? null : prev));
                        }
                      }}
                      onDrop={(event) => {
                        event.preventDefault();
                        const droppedId =
                          event.dataTransfer.getData('text/xuntu-model-id') ||
                          event.dataTransfer.getData('text/plain') ||
                          draggingId;
                        setDragOverRole(null);
                        setDraggingId(null);
                        if (droppedId && models.some((m) => m.id === droppedId)) {
                          updateRoleBinding(meta.key, droppedId);
                        }
                      }}
                    >
                      <div className="ai-role-row-info">
                        <div className="ai-role-slot-head">
                          <strong>{meta.title}</strong>
                          <Badge tone={roleBadge.tone}>{roleBadge.label}</Badge>
                        </div>
                        {profile && credInfo && (
                          <div className="ai-role-row-meta">
                            <span>{profile.name}</span>
                            <span className={credInfo.ready ? 'is-ready' : 'is-warn'}>
                              · {credInfo.ready ? '密钥就绪' : '缺少密钥'}
                            </span>
                          </div>
                        )}
                        {visionMismatch && (
                          <p className="ai-role-slot-warn">未勾选「支持视觉图像输入」</p>
                        )}
                      </div>

                      <div className="ai-role-row-controls">
                        {hydrating ? (
                          <span className="ai-role-empty-hint">正在读取配置…</span>
                        ) : models.length === 0 ? (
                          <span className="ai-role-empty-hint">请先在下方新增配置</span>
                        ) : models.length === 1 && profile ? (
                          <div className="ai-role-control-col">
                            <span className="ai-role-sublabel">选用模型</span>
                            <ModelCombobox
                              ariaLabel={`${meta.title}选用模型`}
                              value={explicitRoleModel}
                              placeholder={
                                fallbackDisplayModel
                                  ? `跟随默认（${fallbackDisplayModel}）`
                                  : '选择或输入模型 ID'
                              }
                              emptyLabel={
                                fallbackDisplayModel
                                  ? `跟随默认（${fallbackDisplayModel}）`
                                  : '请选择可用模型'
                              }
                              discovered={discoveredModels[profile.id]}
                              listing={listingProfileIds.has(profile.id)}
                              canList={canListProfileModels(profile)}
                              busy={controlsBusy}
                              onChangeValue={(next) => updateRoleModel(meta.key, next)}
                              onRefresh={() => void fetchModelsForProfile(profile)}
                              onOpenLazyFetch={() => triggerLazyModelsFetch(profile)}
                            />
                          </div>
                        ) : (
                          <div className="ai-role-dual-controls">
                            <label className="ai-role-control-col">
                              <span className="ai-role-sublabel">接口 Key</span>
                              <select
                                className="extraction-format"
                                aria-label={`${meta.title}接口配置`}
                                value={roles[meta.key] || ''}
                                disabled={controlsBusy}
                                onChange={(event) =>
                                  updateRoleBinding(meta.key, event.target.value || null)
                                }
                              >
                                <option value="">
                                  {meta.key === 'vlm_profile_id'
                                    ? '请选择接口配置'
                                    : vlmProfile
                                      ? `复用 PDF 解析 Key（${vlmProfile.name}）`
                                      : '自动使用首个可用 Key'}
                                </option>
                                {models.map((item) => (
                                  <option key={item.id} value={item.id}>
                                    {item.name}（{providerShortLabel(item.provider)}）
                                  </option>
                                ))}
                              </select>
                            </label>
                            {profile && (
                              <div className="ai-role-control-col">
                                <span className="ai-role-sublabel">选用模型</span>
                                <ModelCombobox
                                  ariaLabel={`${meta.title}选用模型`}
                                  value={explicitRoleModel}
                                  placeholder={
                                    fallbackDisplayModel
                                      ? `跟随默认（${fallbackDisplayModel}）`
                                      : '选择或输入模型 ID'
                                  }
                                  emptyLabel={
                                    fallbackDisplayModel
                                      ? `跟随默认（${fallbackDisplayModel}）`
                                      : '请选择可用模型'
                                  }
                                  discovered={discoveredModels[profile.id]}
                                  listing={listingProfileIds.has(profile.id)}
                                  canList={canListProfileModels(profile)}
                                  busy={controlsBusy}
                                  onChangeValue={(next) => updateRoleModel(meta.key, next)}
                                  onRefresh={() => void fetchModelsForProfile(profile)}
                                  onOpenLazyFetch={() => triggerLazyModelsFetch(profile)}
                                />
                              </div>
                            )}
                          </div>
                        )}
                      </div>
                    </div>
                  );
                })}
              </div>
            </SectionBlock>

            <SectionBlock
              title="已配置 Key / 接口池"
              badge={<Badge tone="neutral">{models.length}</Badge>}
              action={
                <button
                  type="button"
                  className="button primary small"
                  disabled={controlsBusy || models.length >= 16}
                  onClick={addProfile}
                >
                  + 新增配置
                </button>
              }
            >
              {hydrating ? (
                <EmptyState compact title="正在读取接口配置…" />
              ) : models.length === 0 ? (
                <EmptyState
                  compact
                  title="尚未添加 AI 接口配置"
                  action={
                    <button type="button" className="button small primary" onClick={addProfile}>
                      + 新增配置
                    </button>
                  }
                />
              ) : (
                <div className="ai-model-pool">
                  {models.map((profile) => {
                    const isEditing = editingProfileId === profile.id;
                    const credInfo = describeProfileCredential(
                      profile,
                      credentials,
                      credentialMasks,
                      profileMasks,
                    );
                    const assignedLabels = ROLE_META.filter(
                      (r) =>
                        resolveEffectiveProfileForRole(models, roles, r.key).profile?.id ===
                        profile.id,
                    ).map((r) => r.shortLabel);
                    const sharedKeyName = providerSharedKeyName(profile.provider);
                    const keyDraftValue = profileKeyDrafts[profile.id] || '';
                    const canClear = Boolean(credInfo.perProfileMask);
                    const isChecking = checkingProfileId === profile.id;
                    const isListing = listingProfileIds.has(profile.id);
                    const listForProfile = discoveredModels[profile.id];

                    return (
                      <article
                        key={profile.id}
                        className={`ai-model-card ${draggingId === profile.id ? 'is-dragging' : ''} ${
                          isEditing ? 'is-editing' : ''
                        }`}
                        draggable={!isEditing && !busy}
                        onDragStart={(event) => {
                          setDraggingId(profile.id);
                          event.dataTransfer.setData('text/xuntu-model-id', profile.id);
                          event.dataTransfer.setData('text/plain', profile.id);
                          event.dataTransfer.effectAllowed = 'copyLink';
                        }}
                        onDragEnd={() => {
                          setDraggingId(null);
                          setDragOverRole(null);
                        }}
                      >
                        <div className="ai-model-card-row">
                          <span
                            className="ai-model-grip"
                            title={isEditing ? '收起编辑后可拖拽绑定' : '按住拖动到上方角色行'}
                            aria-hidden="true"
                          >
                            ⋮⋮
                          </span>
                          <div className="ai-model-card-info">
                            <div className="ai-model-card-title">
                              <strong>{profile.name}</strong>
                              <Badge tone="neutral">{providerShortLabel(profile.provider)}</Badge>
                              <Badge tone="neutral">
                                {profile.supports_vision ? '视觉 + 文本' : '纯文本'}
                              </Badge>
                              {listForProfile && listForProfile.length > 0 && (
                                <Badge tone="neutral">{listForProfile.length} 个模型</Badge>
                              )}
                              {assignedLabels.map((lbl) => (
                                <Badge key={lbl} tone="accent">
                                  {lbl}
                                </Badge>
                              ))}
                            </div>
                            <div className="ai-model-card-meta">
                              <code>
                                {profile.model_name
                                  ? `默认：${profile.model_name}`
                                  : '按角色独立自选'}
                              </code>
                              {profile.base_url && <span>· {profile.base_url}</span>}
                              <span className={credInfo.ready ? 'is-ready' : 'is-warn'}>
                                ·{' '}
                                {credInfo.perProfileMask
                                  ? `密钥 ${credInfo.perProfileMask}`
                                  : credInfo.shared
                                    ? '复用共享密钥'
                                    : '未配密钥'}
                              </span>
                            </div>
                          </div>
                          <div className="ai-model-card-actions">
                            <button
                              type="button"
                              className="button small"
                              disabled={busy || !canListProfileModels(profile) || isListing}
                              onClick={() => void fetchModelsForProfile(profile)}
                            >
                              {isListing
                                ? '拉取中…'
                                : listForProfile && listForProfile.length > 0
                                  ? '刷新模型'
                                  : '拉取模型'}
                            </button>
                            <button
                              type="button"
                              className="button small"
                              disabled={busy}
                              onClick={() =>
                                setEditingProfileId((prev) =>
                                  prev === profile.id ? null : profile.id,
                                )
                              }
                            >
                              {isEditing ? '收起' : '编辑'}
                            </button>
                            <button
                              type="button"
                              className="button small danger"
                              disabled={busy}
                              onClick={() => removeProfile(profile.id)}
                            >
                              删除
                            </button>
                          </div>
                        </div>

                        {isEditing && (
                          <div className="ai-model-editor">
                            <div className="server-settings-grid">
                              <label className="app-field">
                                显示名称
                                <input
                                  value={profile.name}
                                  maxLength={80}
                                  disabled={busy}
                                  placeholder="例如：Gemini 主密钥 / DeepSeek"
                                  onChange={(event) =>
                                    updateProfile(profile.id, { name: event.target.value })
                                  }
                                />
                              </label>
                              <label className="app-field">
                                模型提供商
                                <select
                                  className="extraction-format"
                                  value={profile.provider}
                                  disabled={busy}
                                  onChange={(event) => {
                                    const next = event.target.value as VlmProvider;
                                    updateProfile(profile.id, {
                                      provider: next,
                                      use_proxy: next === 'google' ? true : profile.use_proxy,
                                    });
                                  }}
                                >
                                  <option value="openai_compatible">
                                    OpenAI 兼容（Ollama / vLLM / OpenRouter）
                                  </option>
                                  <option value="google">Google Gemini 原生</option>
                                  <option value="deepseek">DeepSeek 原生</option>
                                  <option value="xuntu_cloud">寻途云网关（模型分包代理）</option>
                                </select>
                              </label>
                            </div>

                            <div className="server-settings-grid">
                              <label className="app-field">
                                {profile.provider === 'openai_compatible'
                                  ? '接口地址（以 /v1 结尾）'
                                  : '自定义接口地址（可选）'}
                                <input
                                  type="url"
                                  value={profile.base_url}
                                  disabled={busy}
                                  placeholder={defaultBaseUrlPlaceholder(profile.provider)}
                                  onChange={(event) =>
                                    updateProfile(profile.id, { base_url: event.target.value })
                                  }
                                />
                              </label>
                              <div className="app-field">
                                <span>默认模型 ID（可选）</span>
                                <ModelCombobox
                                  ariaLabel="默认模型 ID"
                                  value={profile.model_name}
                                  placeholder={defaultModelPlaceholder(profile.provider)}
                                  emptyLabel={
                                    profile.provider === 'xuntu_cloud'
                                      ? '自动按角色路由（auto）'
                                      : '按角色独立自选'
                                  }
                                  discovered={listForProfile}
                                  listing={isListing}
                                  canList={canListProfileModels(profile)}
                                  busy={controlsBusy}
                                  onChangeValue={(next) =>
                                    updateProfile(profile.id, { model_name: next })
                                  }
                                  onRefresh={() => void fetchModelsForProfile(profile)}
                                  onOpenLazyFetch={() => triggerLazyModelsFetch(profile)}
                                />
                              </div>
                            </div>

                            <div className="app-field">
                              <label htmlFor={`xuntu-profile-key-${profile.id}`}>API 密钥</label>
                              <div style={{ display: 'flex', gap: '8px', alignItems: 'center' }}>
                                <input
                                  id={`xuntu-profile-key-${profile.id}`}
                                  type="password"
                                  autoComplete="off"
                                  style={{ flex: 1 }}
                                  placeholder={
                                    credInfo.perProfileMask
                                      ? `已保存 ${credInfo.perProfileMask}（输入新密钥可覆盖）`
                                      : credInfo.shared
                                        ? `${credInfo.summary}（可输入专属密钥覆盖）`
                                        : profile.provider === 'google'
                                          ? 'AIza...'
                                          : 'sk-...（本机服务可留空）'
                                  }
                                  value={keyDraftValue}
                                  disabled={busy}
                                  onChange={(event) =>
                                    setProfileKeyDrafts((prev) => ({
                                      ...prev,
                                      [profile.id]: event.target.value,
                                    }))
                                  }
                                />
                                <button
                                  type="button"
                                  className="button small"
                                  disabled={busy || !keyDraftValue.trim()}
                                  onClick={() => void saveProfileKey(profile, keyDraftValue)}
                                >
                                  保存密钥
                                </button>
                                {canClear && (
                                  <button
                                    type="button"
                                    className="button small"
                                    disabled={busy}
                                    onClick={() => void saveProfileKey(profile, '')}
                                  >
                                    清除专属密钥
                                  </button>
                                )}
                                {!credInfo.perProfileMask && credentialMasks[sharedKeyName] && (
                                  <button
                                    type="button"
                                    className="button small"
                                    disabled={busy}
                                    onClick={() => void saveSingleKey(sharedKeyName, '')}
                                  >
                                    清除共享密钥
                                  </button>
                                )}
                              </div>
                              <span>{credInfo.summary}</span>
                            </div>

                            <div className="ai-model-checks">
                              <label className="server-setting-check">
                                <input
                                  type="checkbox"
                                  checked={profile.supports_vision}
                                  disabled={busy}
                                  onChange={(event) =>
                                    updateProfile(profile.id, {
                                      supports_vision: event.target.checked,
                                    })
                                  }
                                />
                                支持视觉图像输入
                              </label>
                              <label className="server-setting-check">
                                <input
                                  type="checkbox"
                                  checked={profile.use_proxy}
                                  disabled={busy}
                                  onChange={(event) =>
                                    updateProfile(profile.id, { use_proxy: event.target.checked })
                                  }
                                />
                                允许通过系统代理访问接口
                              </label>
                            </div>

                            <details className="app-details">
                              <summary>高级请求参数</summary>
                              <div className="server-settings-grid">
                                <label className="app-field">
                                  单次请求超时（秒）
                                  <input
                                    type="number"
                                    min={10}
                                    max={600}
                                    value={profile.timeout}
                                    disabled={busy}
                                    onChange={(event) =>
                                      updateProfile(profile.id, {
                                        timeout: Number(event.target.value),
                                      })
                                    }
                                  />
                                </label>
                                <label className="app-field">
                                  输出 token 上限
                                  <input
                                    type="number"
                                    min={256}
                                    max={32768}
                                    value={profile.max_output_tokens}
                                    disabled={busy}
                                    onChange={(event) =>
                                      updateProfile(profile.id, {
                                        max_output_tokens: Number(event.target.value),
                                      })
                                    }
                                  />
                                </label>
                              </div>
                            </details>

                            <div className="ai-model-editor-foot">
                              <button
                                type="button"
                                className="button small"
                                disabled={busy || !canListProfileModels(profile)}
                                onClick={() => void checkModelProfile(profile)}
                              >
                                {isChecking ? '测试中…' : '测试连接'}
                              </button>
                            </div>
                          </div>
                        )}
                      </article>
                    );
                  })}
                </div>
              )}
            </SectionBlock>
          </>
        )}

        {mode === 'service' && (
          <>
            <SectionBlock
              title="PDF 视觉解析模式"
              badge={hydrating ? <Badge tone="neutral">加载中…</Badge> : undefined}
            >
              <ChoiceCardGroup
                ariaLabel="解析工作模式"
                variant="compact"
                columns={3}
                options={PARSER_MODE_OPTIONS}
                value={view.parser_mode}
                disabled={controlsBusy}
                onChange={(parser_mode) => change({ parser_mode })}
              />

              {(view.parser_mode === 'cloud_hybrid' || view.parser_mode === 'cloud_only') && (
                <SurfaceCard tone="subtle" padding="md" className="service-cloud-card">
                  <NoticeBanner tone="info">
                    已标注「仅限本地」的文献会自动拦截云端哈希校验与上传。
                  </NoticeBanner>
                  <label className="app-field" style={{ margin: '10px 0 8px' }}>
                    云端解析服务地址（可选）
                    <input
                      type="url"
                      aria-label="云端解析服务地址"
                      value={view.cloud_parse_url || ''}
                      disabled={controlsBusy}
                      placeholder="留空默认 https://api.xuntu.io"
                      onChange={(event) => change({ cloud_parse_url: event.target.value })}
                    />
                  </label>
                  <label className="server-setting-check">
                    <input
                      type="checkbox"
                      checked={Boolean(view.cloud_upload_on_miss)}
                      disabled={controlsBusy || view.parser_mode === 'cloud_only'}
                      onChange={(event) => change({ cloud_upload_on_miss: event.target.checked })}
                    />
                    未命中云端缓存时上传 PDF 原文解析
                  </label>
                </SurfaceCard>
              )}
            </SectionBlock>

            <SectionBlock
              title="视觉解析模型"
              action={
                onNavigateSection ? (
                  <button
                    type="button"
                    className="text-button"
                    onClick={() => onNavigateSection('models')}
                  >
                    管理模型池 →
                  </button>
                ) : undefined
              }
            >
              <SurfaceCard tone="subtle" padding="md">
                <label className="app-field" style={{ margin: '0 0 10px' }}>
                  接口配置
                  <select
                    className="extraction-format"
                    value={roles.vlm_profile_id || ''}
                    disabled={controlsBusy}
                    onChange={(event) =>
                      updateRoleBinding('vlm_profile_id', event.target.value || null)
                    }
                  >
                    <option value="">{hydrating ? '正在读取接口…' : '未指定'}</option>
                    {models.map((item) => (
                      <option key={item.id} value={item.id}>
                        {item.name}（{providerShortLabel(item.provider)}
                        {item.supports_vision ? '' : ' · 未标视觉'}）
                      </option>
                    ))}
                  </select>
                </label>

                {boundVlmInfo.profile ? (
                  <>
                    <div className="service-vlm-model-picker">
                      <span className="ai-role-sublabel">选用模型</span>
                      <ModelCombobox
                        ariaLabel="视觉解析选用模型"
                        value={roles.vlm_model || ''}
                        placeholder={
                          boundVlmInfo.profile.model_name
                            ? `跟随默认（${boundVlmInfo.profile.model_name}）`
                            : '选择或输入模型 ID'
                        }
                        emptyLabel={
                          boundVlmInfo.profile.model_name
                            ? `跟随默认（${boundVlmInfo.profile.model_name}）`
                            : '请选择视觉模型'
                        }
                        discovered={discoveredModels[boundVlmInfo.profile.id]}
                        listing={listingProfileIds.has(boundVlmInfo.profile.id)}
                        canList={canListProfileModels(boundVlmInfo.profile)}
                        busy={controlsBusy}
                        onChangeValue={(next) => updateRoleModel('vlm_profile_id', next)}
                        onRefresh={() =>
                          boundVlmInfo.profile && void fetchModelsForProfile(boundVlmInfo.profile)
                        }
                        onOpenLazyFetch={() =>
                          boundVlmInfo.profile && triggerLazyModelsFetch(boundVlmInfo.profile)
                        }
                      />
                    </div>
                    <div className="service-vlm-binding-summary">
                      <span>
                        提供商：<strong>{providerShortLabel(boundVlmInfo.profile.provider)}</strong>
                      </span>
                      <span>
                        模型：<code>{boundVlmInfo.effectiveModel || '未选'}</code>
                      </span>
                      <span>
                        {
                          describeProfileCredential(
                            boundVlmInfo.profile,
                            credentials,
                            credentialMasks,
                            profileMasks,
                          ).summary
                        }
                      </span>
                    </div>
                  </>
                ) : (
                  <p className="muted" style={{ margin: '0 0 8px' }}>
                    {hydrating ? '正在加载视觉解析模型绑定…' : '尚未绑定视觉解析模型。'}
                  </p>
                )}

                <div style={{ marginTop: '10px' }}>
                  <button
                    className="button small"
                    type="button"
                    disabled={controlsBusy || !canCheckParser}
                    onClick={() => void checkParser()}
                  >
                    {view.parser_mode === 'local_vlm' ? '检查 VLM 连接' : '检查解析接口'}
                  </button>
                </div>
              </SurfaceCard>
            </SectionBlock>

            <details className="app-details">
              <summary>视觉解析参数</summary>
              <div className="server-settings-grid">
                <label className="app-field">
                  页面渲染倍率
                  <input
                    type="number"
                    step="0.5"
                    min={1}
                    max={3}
                    value={view.vlm_render_scale}
                    disabled={controlsBusy}
                    onChange={(event) => change({ vlm_render_scale: Number(event.target.value) })}
                  />
                </label>
                <label className="app-field">
                  结构化输出模式
                  <select
                    className="extraction-format"
                    value={view.vlm_response_format}
                    disabled={controlsBusy}
                    onChange={(event) =>
                      change({
                        vlm_response_format: event.target
                          .value as RuntimeSettings['vlm_response_format'],
                      })
                    }
                  >
                    <option value="json_object">Prompted JSON（推荐）</option>
                    <option value="json_schema">Native JSON Schema</option>
                    <option value="none">纯文本 JSON</option>
                  </select>
                </label>
                <label className="app-field">
                  单页超时（秒）
                  <input
                    type="number"
                    min={15}
                    max={600}
                    value={view.vlm_timeout}
                    disabled={controlsBusy}
                    onChange={(event) => {
                      const nextTimeout = Number(event.target.value);
                      change({ vlm_timeout: nextTimeout });
                      if (roles.vlm_profile_id) {
                        updateProfile(roles.vlm_profile_id, { timeout: nextTimeout });
                      }
                    }}
                  />
                </label>
                <label className="app-field">
                  单页输出 token 上限
                  <input
                    type="number"
                    min={256}
                    max={32768}
                    value={view.vlm_max_output_tokens}
                    disabled={controlsBusy}
                    onChange={(event) => {
                      const nextMax = Number(event.target.value);
                      change({ vlm_max_output_tokens: nextMax });
                      if (roles.vlm_profile_id) {
                        updateProfile(roles.vlm_profile_id, { max_output_tokens: nextMax });
                      }
                    }}
                  />
                </label>
              </div>
            </details>

            <SectionBlock title="文档格式插件" badge={<Badge tone="neutral">PDF 内置</Badge>}>
              <div className="format-plugins-list" role="group" aria-label="文档格式插件列表">
                {(loaded?.format_plugins || SHELL_DEFAULT_FORMAT_PLUGINS).map((plugin) => {
                  const activeList = view.enabled_format_plugins ?? [];
                  const enabled = activeList.includes(plugin.id);
                  return (
                    <label
                      key={plugin.id}
                      title={plugin.description}
                      className={`format-plugin-card ${enabled ? 'is-enabled' : ''}`}
                    >
                      <input
                        type="checkbox"
                        checked={enabled}
                        disabled={controlsBusy}
                        onChange={(event) => {
                          const next = event.target.checked
                            ? Array.from(new Set([...activeList, plugin.id]))
                            : activeList.filter((id) => id !== plugin.id);
                          change({ enabled_format_plugins: next });
                        }}
                      />
                      <span className="format-plugin-body">
                        <span className="format-plugin-head">
                          <strong>{plugin.name}</strong>
                          <Badge tone="neutral">{plugin.extensions.join(' / ')}</Badge>
                        </span>
                      </span>
                    </label>
                  );
                })}
              </div>
            </SectionBlock>
            <LatexMacroLibrary />
          </>
        )}

        {mode === 'paths' && (
          <SectionBlock
            title="服务器存储路径"
            badge={hydrating ? <Badge tone="neutral">加载中…</Badge> : undefined}
          >
            <label className="app-field">
              服务器文献库（只读扫描）
              <input
                value={view.library_path}
                disabled={controlsBusy}
                placeholder="服务器文献库绝对路径（留空停用）"
                onChange={(event) => change({ library_path: event.target.value })}
              />
            </label>
            <label className="app-field">
              Zotero 数据库
              <input
                value={view.zotero_database}
                disabled={controlsBusy}
                placeholder="留空自动读取文献库中的 zotero.sqlite"
                onChange={(event) => change({ zotero_database: event.target.value })}
              />
            </label>
            <label className="app-field">
              数据目录（XUNTU_DATA）
              <input readOnly value={loaded?.data_path || ''} placeholder="加载中…" />
            </label>
            <NoticeBanner
              tone="info"
              action={
                <button
                  type="button"
                  className="button small"
                  onClick={() => onNavigateSection?.('migration')}
                >
                  打开数据迁移 →
                </button>
              }
            >
              跨设备同步或备份元数据与 PDF 原文
            </NoticeBanner>
          </SectionBlock>
        )}

        {error && (
          <p className="error" role="alert">
            {error}
          </p>
        )}
        {notice && (
          <p className="server-settings-notice" role="status">
            {notice}
          </p>
        )}
      </div>
      <footer className="app-dialog-footer">
        <div>{hydrating ? '正在同步配置…' : '服务器共享设置'}</div>
        <button
          type="button"
          className="button"
          disabled={busy}
          onClick={() => {
            dirtyRef.current = false;
            setError('');
            setNotice('');
            lazyAttemptedRef.current.clear();
            setGeneration((g) => g + 1);
          }}
        >
          重新载入
        </button>
        {onClose && (
          <button type="button" className="button" disabled={busy} onClick={onClose}>
            关闭
          </button>
        )}
        <button
          type="button"
          className="button primary"
          disabled={controlsBusy}
          onClick={() => void save()}
        >
          {busy ? '保存中…' : '保存设置'}
        </button>
      </footer>
    </>
  );
}
