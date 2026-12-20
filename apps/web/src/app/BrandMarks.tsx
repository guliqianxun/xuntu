export function XuntuBrandMark({
  size = 28,
  animated = false,
}: {
  size?: number;
  animated?: boolean;
}) {
  return (
    <svg
      width={size}
      height={size}
      viewBox="0 0 32 32"
      fill="none"
      aria-hidden="true"
      focusable="false"
      className={animated ? 'xuntu-brand-mark is-animated' : 'xuntu-brand-mark'}
    >
      <rect x="2" y="2" width="28" height="28" rx="7.5" fill="var(--brand-seal-bg, #176d59)" />
      <path
        d="M8.5 23.5C9.5 18.2 15.8 19.8 16.5 15.2C17.1 11.6 20.2 10.6 22 9.8"
        stroke="var(--brand-seal-ink, var(--ink-on-accent, #ffffff))"
        strokeWidth="2.35"
        strokeLinecap="round"
      />
      <circle
        cx="8.5"
        cy="23.5"
        r="1.9"
        fill="var(--brand-seal-ink, var(--ink-on-accent, #ffffff))"
        fillOpacity="0.82"
      />
      <path
        d="M22.5 6.2L23.7 9L26.5 10.2L23.7 11.4L22.5 14.2L21.3 11.4L18.5 10.2L21.3 9L22.5 6.2Z"
        fill="var(--brand-seal-node, #ffd97d)"
        className={animated ? 'xuntu-mark-breathe' : undefined}
      />
    </svg>
  );
}

export function XunzhiMark({ size = 18 }: { size?: number }) {
  return (
    <svg
      width={size}
      height={size}
      viewBox="0 0 24 24"
      fill="none"
      aria-hidden="true"
      focusable="false"
      className="xunzhi-brand-mark"
    >
      <rect
        x="3.5"
        y="3.5"
        width="17"
        height="17"
        rx="4.5"
        stroke="currentColor"
        strokeWidth="1.75"
      />
      <path
        d="M8 16L10.8 10.8L16 8L13.2 13.2L8 16Z"
        fill="currentColor"
        stroke="currentColor"
        strokeWidth="1.1"
        strokeLinejoin="round"
      />
      <circle cx="16.8" cy="7.2" r="1.6" fill="var(--brand-spark, #f0b44c)" />
    </svg>
  );
}

export function BrandLoadingBlock({ label }: { label: string }) {
  return (
    <div className="brand-loading-block" role="status">
      <XuntuBrandMark size={26} animated />
      <span>{label}</span>
    </div>
  );
}
