import { ModalDialog } from '../ui/ModalDialog';

/** Asked before what is on screen is left inside the app, when it cannot finish saving (#80 S4). */
export function LeavingDialog({
  why,
  onStay,
  onLeave,
}: {
  why: string;
  onStay: () => void;
  onLeave: () => void;
}) {
  return (
    <ModalDialog
      title="还有改动没存下"
      size="sm"
      onClose={onStay}
      footer={
        <>
          <button type="button" className="button small" onClick={onLeave}>
            离开
          </button>
          <button type="button" className="button small primary" autoFocus onClick={onStay}>
            留下
          </button>
        </>
      }
    >
      <p>{why}</p>
      <p className="muted">离开的话，这些改动留在这个页面里；关掉或刷新这个页面之前还会再问。</p>
    </ModalDialog>
  );
}
