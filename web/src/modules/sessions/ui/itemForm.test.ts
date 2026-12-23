import { expect, test } from 'vitest';

import { item } from '../test/museum.ts';
import { changedFields } from './itemForm.ts';

/**
 * What a browser's form gives back for untouched fields: their stored values as each control
 * normalises them (Chromium, checked by hand): a textarea turns "\r\n" and "\r" into "\n", a
 * single-line input drops line breaks. jsdom does not normalise, so the test builds it.
 */
function untouched(stored: Record<string, string>, controls: Record<string, 'textarea' | 'input'>) {
  const form = new FormData();
  for (const [k, v] of Object.entries(stored)) {
    form.set(k, controls[k] === 'textarea' ? v.replace(/\r\n?/g, '\n') : v.replace(/[\r\n]/g, ''));
  }
  return form;
}

test('an untouched field or list entry holding CRLF or CR is not edited, and is not sent', () => {
  const stored = item('hours', 'Hours\r\ncopy', {
    scope: 'Entrance\r\nand room 3\rnot the shop',
    acceptance: ['Signs\r\nat both doors', 'Map'],
    labels: ['a\r\nb'],
  });
  const form = untouched(
    {
      title: stored.title,
      scope: stored.scope,
      acceptance: stored.acceptance.join('\n'),
      labels: stored.labels.join(', '),
      key: stored.key,
      kind: stored.kind,
      owner: stored.owner,
      repository: stored.repository,
      milestone: stored.milestone,
      status: stored.status,
      size: stored.size,
      tokens: '',
      minutes: '',
      file_count: '',
      changes: stored.changes.join('\n'),
      proof: stored.proof.join('\n'),
      files: stored.files.join('\n'),
      blockers: stored.blockers.join(', '),
    },
    {
      scope: 'textarea',
      acceptance: 'textarea',
      changes: 'textarea',
      proof: 'textarea',
      files: 'textarea',
    },
  );
  expect(changedFields(form, stored, stored.body)).toEqual({});
});

test('an edited CRLF field is sent as the control gives it', () => {
  const stored = item('hours', 'Hours', { scope: 'a\r\nb' });
  const form = new FormData();
  form.set('scope', 'a\nb\nc');
  expect(changedFields(form, stored, stored.body)).toMatchObject({ scope: 'a\nb\nc' });
});
