// The dedicated editor for one backlog item: typed fields, Markdown source with a safe preview,
// and list fields. Only the fields edited here are sent, measured against the item as it was when
// editing began. When someone else saved the same field meanwhile (a conflict, then a reload), the
// form names it and keeps both values in view, and only a second save replaces theirs. Their changes
// to fields not edited here are kept. On a failed save the form keeps everything typed, a
// rejected token included: a token is asked for in place and the form stays
// (https://github.com/Richard-Lynch/review-sessions/issues/21). While a save is in flight the
// fields and Cancel are locked, so nothing typed meanwhile is lost when it closes, and a save's
// answer only ever closes the editor that sent it.
import { useEffect, useRef, useState } from 'react';

import { itemName } from '../domain/review.ts';
import type { Item } from '../domain/schemas.ts';
import { Blocks } from './Blocks.tsx';
import { CHOICES, changedFields, FIELDS, LINES, LISTS, NUMBERS, shown, TEXTS } from './itemForm.ts';
import { useDraft } from './drafts.ts';
import type { Sent } from './useWriter.ts';

export function ItemEditor({
  item,
  frozen,
  save,
  close,
}: {
  item: Item | undefined;
  /** Why it can no longer be saved (the session left draft elsewhere): read-only, kept in view. */
  frozen?: string | undefined;
  save: (data: Record<string, unknown>) => Promise<Sent>;
  close: () => void;
}) {
  // Every field starts from, and is measured against, the item as it was when editing began.
  const [baseline] = useState(item);
  const [source, setSource] = useState(item?.body ?? '');
  const [preview, setPreview] = useState(false);
  const [clashes, setClashes] = useState<string[]>([]);
  // Every value this editor sent whose answer never came, per field, until it closes: such a save
  // may have landed, so a reload showing one is the reader's own, not someone else's change. A
  // press never sent (busy) or refused by the server did not land, so it is never remembered.
  const [unanswered, setUnanswered] = useState<Record<string, unknown[]>>({});
  const same = (a: unknown, b: unknown) => JSON.stringify(a) === JSON.stringify(b);
  /** A field someone else changed: moved since editing began, to neither `sending` nor a value
   * this editor sent that went unanswered. */
  const theirs = (k: string, ...sending: unknown[]) =>
    !same(item?.[k], baseline?.[k]) &&
    !sending.some((v) => same(item?.[k], v)) &&
    !(unanswered[k] ?? []).some((v) => same(item?.[k], v));
  // A clash already shown is reconciled with the item as it is now (a reload may show it was ours).
  const standing = clashes.filter((k) => theirs(k));
  const [pending, setPending] = useState(false);
  // Typed input: any field that differs from where editing began (checked on every change).
  const [changed, setChanged] = useState(false);
  useDraft(changed || source !== (baseline?.body ?? ''), item ? 'Item editor' : 'New item');
  // False once this editor is gone: a late answer then neither updates nor closes anything (the
  // editor open by then is another one).
  const alive = useRef(true);
  useEffect(() => {
    alive.current = true;
    return () => {
      alive.current = false;
    };
  }, []);
  // Opening the editor moves keyboard focus into it, to its first field; closing hands focus back
  // to the control that opened it (the backlog does that).
  const form = useRef<HTMLFormElement>(null);
  useEffect(() => {
    form.current?.querySelector<HTMLElement>('input, select, textarea')?.focus();
  }, []);
  const heading = item ? `Edit ${itemName(item)}` : 'New item';
  return (
    <form
      ref={form}
      className="panel stack"
      aria-label={heading}
      onChange={(e) => {
        // The body is compared as `source` itself, below: here it would still be the last value.
        const fields = changedFields(new FormData(e.currentTarget), baseline, baseline?.body ?? '');
        setChanged(Object.keys(fields).length > 0);
      }}
      onSubmit={(e) => {
        e.preventDefault();
        if (frozen) return;
        const data = changedFields(new FormData(e.currentTarget), baseline, source);
        if (!Object.keys(data).length) {
          close();
          return;
        }
        const moved = Object.keys(data).filter((k) => theirs(k, data[k]));
        if (moved.some((k) => !standing.includes(k))) {
          setClashes(moved);
          return;
        }
        setPending(true);
        void save(data).then((sent) => {
          if (!alive.current) return;
          setPending(false);
          if (sent === 'saved') close();
          else if (sent === 'unknown') {
            setUnanswered((now) => {
              const next = { ...now };
              for (const [k, v] of Object.entries(data)) next[k] = [...(now[k] ?? []), v];
              return next;
            });
          }
        });
      }}
    >
      <h3>{heading}</h3>
      {frozen && (
        <p className="notice" role="status">
          {frozen}
        </p>
      )}
      {standing.length > 0 && (
        <div className="notice" role="alert">
          <p>
            Someone else changed {standing.join(', ')} since you started editing. Save again to
            replace their values with yours, or cancel to keep theirs.
          </p>
          <ul>
            {standing.map((k) => (
              <li key={k}>
                {k} is now: {JSON.stringify(item?.[k])}
              </li>
            ))}
          </ul>
        </div>
      )}
      <fieldset className="bare" disabled={pending} aria-busy={pending}>
        <div className="tiles">
          {FIELDS.map(([k, label]) => {
            if (k === 'kind' || k === 'size') {
              const now = baseline?.[k] ?? (k === 'kind' ? 'issue' : '');
              // A stored value outside the set (from an import) stays selectable, never lost.
              const set: readonly string[] = CHOICES[k];
              const options = set.includes(now) ? set : [...set, now];
              return (
                <label key={k}>
                  {label}
                  <select name={k} defaultValue={now} disabled={Boolean(frozen)}>
                    {options.map((o) => (
                      <option key={o} value={o}>
                        {o || '—'}
                      </option>
                    ))}
                  </select>
                </label>
              );
            }
            return (
              <label key={k}>
                {label}
                <input
                  name={k}
                  required={k === 'title'}
                  defaultValue={baseline?.[k] ?? ''}
                  readOnly={Boolean(frozen)}
                />
              </label>
            );
          })}
          {NUMBERS.map(([k, label]) => (
            <label key={k}>
              {label}
              <input
                name={k}
                type="number"
                min="0"
                defaultValue={baseline?.[k] ?? ''}
                readOnly={Boolean(frozen)}
              />
            </label>
          ))}
        </div>
        <fieldset>
          <legend>Description</legend>
          <button
            type="button"
            aria-pressed={preview}
            onClick={() => {
              setPreview(!preview);
            }}
          >
            {preview ? 'Edit source' : 'Preview'}
          </button>
          {preview ? (
            <div className="preview" aria-label="Preview">
              <Blocks source={source} />
            </div>
          ) : (
            <label>
              Markdown source
              <textarea
                className="source"
                readOnly={Boolean(frozen)}
                value={source}
                onChange={(e) => {
                  setSource(e.target.value);
                }}
              />
            </label>
          )}
        </fieldset>
        <div className="tiles">
          {TEXTS.map(([k, label]) => (
            <label key={k}>
              {label}
              <textarea name={k} defaultValue={baseline?.[k] ?? ''} readOnly={Boolean(frozen)} />
            </label>
          ))}
          {LINES.map(([k, label]) => (
            <label key={k}>
              {label} (one per line)
              <textarea name={k} defaultValue={shown(baseline, k)} readOnly={Boolean(frozen)} />
            </label>
          ))}
          {LISTS.map(([k, label]) => (
            <label key={k}>
              {label} (comma separated)
              <input name={k} defaultValue={shown(baseline, k)} readOnly={Boolean(frozen)} />
            </label>
          ))}
        </div>
      </fieldset>
      <div className="actions">
        {!frozen && (
          <button className="primary" disabled={pending}>
            {pending ? 'Saving…' : 'Save item'}
          </button>
        )}
        <button type="button" onClick={close} disabled={pending}>
          {frozen ? 'Dismiss' : 'Cancel'}
        </button>
      </div>
    </form>
  );
}
