type IconName =
  | 'previous'
  | 'next'
  | 'search'
  | 'notes'
  | 'region'
  | 'more'
  | 'check'
  | 'alert'
  | 'clock'
  | 'expand'
  | 'collapse'
  | 'plus'
  | 'minus'
  | 'hand'
  | 'connect'
  | 'undo'
  | 'redo'
  | 'fit'
  | 'close'
  | 'trash'
  | 'unlink';

export function ReaderIcon({ name }: { name: IconName }) {
  const shape = {
    expand: <path d="M8 3H3v5m13-5h5v5M3 16v5h5m13-5v5h-5" />,
    collapse: <path d="M3 8h5V3m8 0v5h5M8 21v-5H3m13 5v-5h5" />,
    plus: <path d="M5 12h14M12 5v14" />,
    minus: <path d="M5 12h14" />,
    hand: (
      <path d="M8 12V6a1.5 1.5 0 0 1 3 0v5-7a1.5 1.5 0 0 1 3 0v7-5a1.5 1.5 0 0 1 3 0v6-3a1.5 1.5 0 0 1 3 0v6c0 4-2 7-6 7h-1c-2 0-3.5-1-5-3L4 13c-1.3-2 .8-3 2-2l2 2" />
    ),
    connect: (
      <>
        <rect x="3" y="3" width="6" height="6" rx="1" />
        <rect x="15" y="15" width="6" height="6" rx="1" />
        <path d="M9 6h7v9m-3-3 3 3 3-3" />
      </>
    ),
    undo: <path d="m8 4-5 5 5 5M3 9h11a6 6 0 0 1 0 12" />,
    redo: <path d="m16 4 5 5-5 5m5-5H10a6 6 0 0 0 0 12" />,
    fit: (
      <>
        <rect x="7" y="7" width="10" height="10" rx="1" />
        <path d="M7 3H3v4m14-4h4v4M3 17v4h4m14-4v4h-4" />
      </>
    ),
    close: <path d="m6 6 12 12M6 18 18 6" />,
    trash: <path d="M3 6h18M9 6V3h6v3M5 6l1 15h12l1-15M10 10v7m4-7v7" />,
    unlink: (
      <>
        <path d="m9 15 6-6M8 3H4v4m12 14h4v-4M4 4l5 5m6 6 5 5" />
      </>
    ),
    previous: <path d="m14.5 18-6-6 6-6" />,
    next: <path d="m9.5 18 6-6-6-6" />,
    search: (
      <>
        <circle cx="10.8" cy="10.8" r="6.6" />
        <path d="m16 16 4.5 4.5" />
      </>
    ),
    notes: (
      <>
        <rect x="3.5" y="3.5" width="17" height="17" rx="2" />
        <path d="M15 3.5v17M6.5 7h5M6.5 11h5" />
      </>
    ),
    region: (
      <>
        <path d="M8 3.5H5a1.5 1.5 0 0 0-1.5 1.5v3M16 3.5h3a1.5 1.5 0 0 1 1.5 1.5v3M3.5 16v3A1.5 1.5 0 0 0 5 20.5h3M20.5 16v3a1.5 1.5 0 0 1-1.5 1.5h-3" />
        <path d="M8 12h8M12 8v8" />
      </>
    ),
    more: (
      <>
        <circle cx="5" cy="12" r="1" />
        <circle cx="12" cy="12" r="1" />
        <circle cx="19" cy="12" r="1" />
      </>
    ),
    check: (
      <>
        <circle cx="12" cy="12" r="9" />
        <path d="m8 12 2.6 2.6L16 9" />
      </>
    ),
    alert: (
      <>
        <circle cx="12" cy="12" r="9" />
        <path d="M12 7.5v5.5M12 16.5h.01" />
      </>
    ),
    clock: (
      <>
        <circle cx="12" cy="12" r="9" />
        <path d="M12 7v5l3.5 2" />
      </>
    ),
  }[name];
  return (
    <svg
      aria-hidden="true"
      focusable="false"
      width="18"
      height="18"
      viewBox="0 0 24 24"
      fill="none"
      stroke="currentColor"
      strokeWidth="1.8"
      strokeLinecap="round"
      strokeLinejoin="round"
    >
      {shape}
    </svg>
  );
}
