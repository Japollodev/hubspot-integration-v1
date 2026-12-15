import { useEffect } from 'react';

/** A short confirmation in the corner of the page. Closes itself after `durationMs`. */
export function Toast({
  message,
  onClose,
  durationMs = 6000,
}: {
  message: string;
  onClose: () => void;
  durationMs?: number;
}) {
  useEffect(() => {
    const timer = setTimeout(onClose, durationMs);
    return () => clearTimeout(timer);
  }, [message, onClose, durationMs]);

  return (
    <div
      role="status"
      aria-live="polite"
      aria-label="Notification"
      className="fixed right-6 bottom-6 z-50 flex max-w-sm items-start gap-3 rounded-md bg-slate-900 px-4 py-3 text-sm text-white shadow-lg"
    >
      <span>{message}</span>
      <button
        type="button"
        onClick={onClose}
        aria-label="Dismiss"
        className="text-slate-300 hover:text-white"
      >
        ×
      </button>
    </div>
  );
}
