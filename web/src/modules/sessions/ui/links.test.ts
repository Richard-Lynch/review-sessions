import { expect, test } from 'vitest';

import { packageIdentity } from './links.ts';

test('a package identity drops whitespace between tokens only', () => {
  expect(packageIdentity('{ "a" : [ 1 ,\n\t2 ] }\r\n')).toBe('{"a":[1,2]}');
  expect(packageIdentity('{"a":"x  y"}')).toBe('{"a":"x  y"}');
});

test('a package identity keeps escaped quotes inside strings and number lexemes as pasted', () => {
  expect(packageIdentity('{"a": "say \\"hi \\" there\\\\", "b": 1.0 }')).toBe(
    '{"a":"say \\"hi \\" there\\\\","b":1.0}',
  );
  expect(packageIdentity('[9007199254740993]')).not.toBe(packageIdentity('[9007199254740992]'));
});
