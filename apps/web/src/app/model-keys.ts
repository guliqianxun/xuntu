/**
 * Saved model keys as the settings page shows and saves them. A key goes only to the address it
 * was saved for (the server checks this); here the reader sees which one that is, and that a
 * changed address needs the key again.
 */
import type { AiModelProfile, VlmProvider } from './ServerSettings';

export type CredentialKeyName =
  'vlm_api_key' | 'google_api_key' | 'deepseek_api_key' | 'model_api_key' | 'xuntu_cloud_api_key';

/** What the server says about the saved keys: masks and addresses, never a key. */
export type SavedKeys = {
  credential_masks?: Partial<Record<CredentialKeyName, string>>;
  profile_credential_masks?: Record<string, string>;
  credential_origins?: Partial<Record<CredentialKeyName, string[]>>;
  profile_credential_origins?: Record<string, string[]>;
  /** Where a configuration that leaves its address blank goes. */
  default_origins?: Partial<Record<VlmProvider, string>>;
  /** Where the server's environment keys go, for the services that have one. */
  environment_origins?: Partial<Record<VlmProvider, { vlm?: string[]; model?: string[] }>>;
};

type KeyService = { provider: VlmProvider; base_url: string };

export type KeysToSave = Partial<Record<CredentialKeyName, string>> & {
  profile_keys?: Record<string, string>;
  key_services?: Partial<Record<CredentialKeyName, KeyService>>;
  profile_key_services?: Record<string, KeyService>;
};

export type ProfileCredential = {
  ready: boolean;
  shared: boolean;
  /** There is a key, but it is for another address: it is not sent, and has to be entered again. */
  moved: boolean;
  /** The gateway has no address of its own: until one is given, nothing is sent. */
  noAddress?: boolean;
  /** One line for the configuration's card. */
  label: string;
  summary: string;
  perProfileMask: string;
};

export function providerShortLabel(provider: VlmProvider): string {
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

export function providerSharedKeyName(provider: VlmProvider): CredentialKeyName {
  if (provider === 'google') return 'google_api_key';
  if (provider === 'deepseek') return 'deepseek_api_key';
  if (provider === 'xuntu_cloud') return 'xuntu_cloud_api_key';
  return 'vlm_api_key';
}

/** The shared keys a configuration may use, first choice first (`_shared_key_names` on the server). */
function sharedKeyNames(profile: AiModelProfile): CredentialKeyName[] {
  const own = providerSharedKeyName(profile.provider);
  if (profile.provider === 'xuntu_cloud') return [own];
  if (profile.provider === 'openai_compatible' && !profile.supports_vision)
    return ['model_api_key', 'vlm_api_key'];
  return [...new Set<CredentialKeyName>([own, 'vlm_api_key', 'model_api_key'])];
}

function originOf(url: string): string {
  try {
    return new URL(url).origin;
  } catch {
    return '';
  }
}

function hasNoAddress(
  profile: Pick<AiModelProfile, 'provider' | 'base_url'>,
  saved: SavedKeys,
): boolean {
  return (
    profile.provider === 'xuntu_cloud' &&
    !profile.base_url.trim() &&
    !saved.default_origins?.xuntu_cloud
  );
}

export function canListModels(profile: AiModelProfile, saved: SavedKeys): boolean {
  if (profile.provider === 'openai_compatible') return Boolean(profile.base_url.trim());
  return !hasNoAddress(profile, saved);
}

/** Whether a role may be given this configuration unasked (`_is_profile_complete` on the server). */
export function isProfileComplete(
  profile: Pick<AiModelProfile, 'provider' | 'base_url' | 'model_name'>,
  saved: SavedKeys,
  modelOverride?: string | null,
): boolean {
  if (profile.provider === 'xuntu_cloud') return !hasNoAddress(profile, saved);
  const effectiveModel = (modelOverride || profile.model_name || '').trim();
  return Boolean(
    effectiveModel && (profile.provider !== 'openai_compatible' || profile.base_url.trim()),
  );
}

export function describeProfileCredential(
  profile: AiModelProfile,
  saved: SavedKeys,
): ProfileCredential {
  if (hasNoAddress(profile, saved)) {
    return {
      ready: false,
      shared: false,
      moved: false,
      noAddress: true,
      label: '没有填写服务地址',
      summary: '没有填写服务地址，不会发送请求。请先填写接口地址',
      perProfileMask: saved.profile_credential_masks?.[profile.id] ?? '',
    };
  }
  const address = originOf(
    profile.base_url.trim() || saved.default_origins?.[profile.provider] || '',
  );
  // An address still being typed is not a changed one.
  const isFor = (origins: string[]) =>
    origins.length > 0 && (!address || origins.some((origin) => originOf(origin) === address));

  const describe = (mask: string, origins: string[], shared: boolean): ProfileCredential => {
    const perProfileMask = shared ? '' : mask;
    const where = origins.join(', ');
    if (!isFor(origins)) {
      return {
        ready: false,
        shared,
        moved: true,
        label: `密钥 ${mask} 不发往现在的地址，需重新填写`,
        summary: where
          ? `已存的密钥（${mask}）只发往 ${where}，不会发到现在的地址，请重新填写密钥`
          : `已存的密钥（${mask}）没有对应的服务地址，不会发送，请重新填写密钥`,
        perProfileMask,
      };
    }
    return {
      ready: true,
      shared,
      moved: false,
      label: shared ? `复用共享密钥 ${mask}，只发往 ${where}` : `密钥 ${mask}，只发往 ${where}`,
      summary: shared
        ? `自动复用已存的共享密钥（${mask}），只发往 ${where}`
        : `已存本机专属密钥（${mask}），只发往 ${where}`,
      perProfileMask,
    };
  };

  const ownMask = saved.profile_credential_masks?.[profile.id];
  if (ownMask) {
    return describe(ownMask, saved.profile_credential_origins?.[profile.id] ?? [], false);
  }
  const environment =
    saved.environment_origins?.[profile.provider]?.[profile.supports_vision ? 'vlm' : 'model'];
  if (environment) {
    const where = environment.join(', ');
    const ready = isFor(environment);
    return {
      ready,
      shared: true,
      moved: !ready,
      label: ready
        ? `环境变量里的密钥，只发往 ${where}`
        : '环境变量里的密钥不发往现在的地址，需另填密钥',
      summary: ready
        ? `使用环境变量里的密钥，只发往 ${where}`
        : where
          ? `环境变量里的密钥只发往 ${where}，不会发到现在的地址，请为现在的地址填写密钥`
          : '环境变量里的密钥没有写明服务地址，或密钥文件读不出来，不会发送，请在服务端改好后重启，或在这里填写密钥',
      perProfileMask: '',
    };
  }
  const candidates = sharedKeyNames(profile).filter((name) => saved.credential_masks?.[name]);
  const originsOf = (name: CredentialKeyName) => saved.credential_origins?.[name] ?? [];
  const chosen = candidates.find((name) => isFor(originsOf(name))) ?? candidates[0];
  if (chosen) return describe(saved.credential_masks?.[chosen] ?? '', originsOf(chosen), true);

  return {
    ready: profile.provider === 'openai_compatible',
    shared: false,
    moved: false,
    label: '未配密钥',
    summary:
      profile.provider === 'openai_compatible'
        ? '未单独设密钥（本机 Ollama/vLLM 可留空；云端 API 请填写）'
        : profile.provider === 'xuntu_cloud'
          ? '未配置寻途云密钥（点击下方保存密钥或配置 XUNTU_CLOUD_API_KEY）'
          : '未配置密钥（点击下方保存密钥后即可复用）',
    perProfileMask: '',
  };
}

/**
 * The request that saves the keys typed for these configurations, each with the address on screen:
 * the settings may not be saved yet. The first Google or DeepSeek key becomes the shared one of its
 * provider; the first cloud key is kept as both, for the parsing service. `null` when none is typed.
 */
export function keysToSave(
  profiles: AiModelProfile[],
  typed: Record<string, string>,
  saved: SavedKeys,
): KeysToSave | null {
  const top: Partial<Record<CredentialKeyName, string>> = {};
  const keyServices: Partial<Record<CredentialKeyName, KeyService>> = {};
  const own: Record<string, string> = {};
  const ownServices: Record<string, KeyService> = {};
  for (const profile of profiles) {
    const key = (typed[profile.id] || '').trim();
    if (!key) continue;
    const service: KeyService = {
      provider: profile.provider,
      base_url: profile.base_url.trim().replace(/\/+$/, ''),
    };
    const name = providerSharedKeyName(profile.provider);
    const noneShared = !saved.credential_masks?.[name] && !top[name];
    const becomesShared =
      noneShared &&
      (profile.provider === 'google' || profile.provider === 'deepseek') &&
      !saved.profile_credential_masks?.[profile.id];
    if (becomesShared || (noneShared && profile.provider === 'xuntu_cloud')) {
      top[name] = key;
      keyServices[name] = service;
    }
    if (!becomesShared) {
      own[profile.id] = key;
      ownServices[profile.id] = service;
    }
  }
  if (Object.keys(top).length === 0 && Object.keys(own).length === 0) return null;
  return {
    ...top,
    profile_keys: own,
    key_services: keyServices,
    profile_key_services: ownServices,
  };
}
