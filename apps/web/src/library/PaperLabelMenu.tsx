import { useRef, useState, type CSSProperties } from 'react';
import { syncInboxPopoverPosition } from './popover-position';
import { DEFAULT_PAPER_LABELS, PAPER_LABELS } from './recommend';
import '../ui/popover.css';

const STORAGE_KEY = 'xuntu:paper-labels';

function storedLabels(): string[] {
  try {
    const saved: unknown = JSON.parse(localStorage.getItem(STORAGE_KEY) ?? 'null');
    if (Array.isArray(saved)) return saved.filter((id) => typeof id === 'string');
  } catch {
    // Unreadable storage falls back to the defaults.
  }
  return DEFAULT_PAPER_LABELS;
}

/** Which labels stand above a recommended paper's title, remembered on this device. */
export function usePaperLabels() {
  const [labels, setLabels] = useState(storedLabels);
  function toggle(id: string) {
    const next = labels.includes(id) ? labels.filter((item) => item !== id) : [...labels, id];
    setLabels(next);
    try {
      localStorage.setItem(STORAGE_KEY, JSON.stringify(next));
    } catch {
      // Kept for this visit only.
    }
  }
  return { labels, toggle };
}

export function PaperLabelMenu({
  labels,
  onToggle,
}: {
  labels: string[];
  onToggle: (id: string) => void;
}) {
  const menuRef = useRef<HTMLDivElement | null>(null);
  return (
    <>
      <button
        type="button"
        className="button small"
        style={{ anchorName: '--paper-label-trigger' } as CSSProperties}
        popoverTarget="paper-label-menu"
        onClick={(event) =>
          syncInboxPopoverPosition(menuRef.current, event.currentTarget, 220, 320)
        }
      >
        标签 ▾
      </button>
      <div
        id="paper-label-menu"
        ref={menuRef}
        popover="auto"
        className="anchored-popover paper-label-popover"
        aria-label="论文标签"
      >
        {PAPER_LABELS.map((item) => (
          <label key={item.id}>
            <input
              type="checkbox"
              checked={labels.includes(item.id)}
              onChange={() => onToggle(item.id)}
            />
            <span>{item.label}</span>
          </label>
        ))}
      </div>
    </>
  );
}
