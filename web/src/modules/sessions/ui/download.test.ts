import { afterEach, expect, test, vi } from 'vitest';

import { save } from './download.ts';

afterEach(() => {
  vi.restoreAllMocks();
});

test('the object URL outlives the click and is revoked later', () => {
  vi.spyOn(URL, 'createObjectURL').mockReturnValue('blob:one');
  const revoked = vi.spyOn(URL, 'revokeObjectURL').mockImplementation(() => undefined);
  const clicks = vi.spyOn(HTMLAnchorElement.prototype, 'click').mockImplementation(() => undefined);
  let pending: (() => void) | undefined;
  save({ blob: new Blob(['x']), filename: 'a.json', mediaType: 'application/json' }, (done) => {
    pending = done;
  });
  expect(clicks).toHaveBeenCalledTimes(1);
  expect(revoked).not.toHaveBeenCalled();
  pending?.();
  expect(revoked).toHaveBeenCalledWith('blob:one');
});
