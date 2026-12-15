type UUIDCrypto = Partial<Pick<Crypto, 'getRandomValues' | 'randomUUID'>>;

/** HTTP LAN origins lack randomUUID, but still expose secure getRandomValues. */
export function installRandomUUID(source: UUIDCrypto | undefined): boolean {
  if (
    !source ||
    typeof source.randomUUID === 'function' ||
    typeof source.getRandomValues !== 'function'
  )
    return false;
  const randomValues = source.getRandomValues.bind(source);
  Object.defineProperty(source, 'randomUUID', {
    configurable: true,
    writable: true,
    value: () => {
      const bytes = randomValues(new Uint8Array(16));
      bytes[6] = (bytes[6] & 0x0f) | 0x40;
      bytes[8] = (bytes[8] & 0x3f) | 0x80;
      const hex = Array.from(bytes, (byte) => byte.toString(16).padStart(2, '0')).join('');
      return `${hex.slice(0, 8)}-${hex.slice(8, 12)}-${hex.slice(12, 16)}-${hex.slice(16, 20)}-${hex.slice(20)}`;
    },
  });
  return true;
}

installRandomUUID(globalThis.crypto);
