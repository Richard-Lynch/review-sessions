// Typed text whose form can no longer send it (the session moved on elsewhere): it stays in view,
// read-only and copyable, with the reason, until the reader dismisses it. Nothing is sent. A
// rejected token keeps every form as it is and asks for a token in place (Reconnect.tsx).

/** Takes a form's unsent text when the form goes because its card left the session. */
export type Keep = (label: string, text: string) => void;

/** The line every kept text ends its reason with. */
export const NOT_SENT = 'It was not sent; copy it if you need it.';

export const NO_LONGER_DRAFT = `The session is no longer a draft, so this can no longer be saved. ${NOT_SENT}`;
export const NO_LONGER_OPEN = `This revision is no longer open for answers, so this can no longer be posted. ${NOT_SENT}`;

export function KeptText({
  label,
  text,
  reason,
  dismiss,
  dismissLabel = 'Dismiss',
}: {
  label: string;
  text: string;
  reason: string;
  dismiss: () => void;
  dismissLabel?: string;
}) {
  return (
    <section className="notice stack" aria-label={`Not sent: ${label}`}>
      <p>{reason}</p>
      <label>
        {label} (not sent)
        <textarea readOnly value={text} />
      </label>
      <div className="actions">
        <button type="button" onClick={dismiss}>
          {dismissLabel}
        </button>
      </div>
    </section>
  );
}
