import { render, screen, within } from '@testing-library/react';
import { expect, test, vi } from 'vitest';

import type { Readiness, Session } from '../domain/schemas.ts';
import { fakeSessionsApi } from '../test/fakeSessionsApi.ts';
import { event, museum, museumRound2 } from '../test/museum.ts';
import { Handover } from './Handover.tsx';
import { Harness } from './Harness.tsx';
import { user } from '../test/user.ts';

function show(session: Session) {
  const api = fakeSessionsApi(session);
  render(<Harness api={api} initial={session} View={Handover} />);
  return api;
}

/** Revision 1 with both questions accepted: nothing blocks signing it. */
function answered(extra: Partial<Session> = {}): Session {
  return museum({
    members: { editor: 'reviewer', cleo: 'reviewer' },
    feedback: {
      events: [event(1, { choice: 'accept' }), event(2, { item_id: 'Q2', choice: 'accept' })],
      impacts: [],
      signatures: [],
      blockers: [],
    },
    ...extra,
  });
}

test('blockers stop signing; readiness counts are shown', async () => {
  show(museumRound2());
  expect(await screen.findByText(/Open 1 · deferred 0/)).toBeInTheDocument();
  expect(screen.getByRole('list', { name: 'Blockers' })).toHaveTextContent('Q1 needs a decision.');
  expect(screen.getByRole('button', { name: 'Sign revision 2' })).toBeDisabled();
});

test('each reviewer signs once: another reviewer’s signature does not stop you', async () => {
  const theirs = {
    revision: 1,
    actor: { id: 'cleo', kind: 'human' },
    at: 'then',
    digest: 'sha256:c',
  };
  const session = answered();
  session.feedback.signatures = [theirs];
  const api = show(session);
  expect(await screen.findByText('Nothing blocks signing this revision.')).toBeInTheDocument();
  expect(screen.getByText(/Signed by cleo/)).toBeInTheDocument();
  await user().click(screen.getByRole('button', { name: 'Sign revision 1' }));
  expect(await screen.findByText('Signed revision 1')).toBeInTheDocument();
  expect(screen.getByText(/Signed by editor/)).toHaveTextContent('sha256:r1');
  expect(screen.getByRole('button', { name: 'You signed revision 1' })).toBeDisabled();
  expect(api.calls.filter((c) => c.method === 'sign').map((c) => c.args[2])).toEqual([1]);
});

test('a blocker can be signed past with an owned exception', async () => {
  const session = museumRound2();
  session.members = { editor: 'reviewer', cleo: 'owner' };
  const api = show(session);
  const sign = await screen.findByRole('button', { name: 'Sign revision 2' });
  await user().click(screen.getByLabelText('Sign with an owned exception for Q1'));
  expect(sign).toBeDisabled();
  const form = screen.getByRole('group', { name: 'Exception for Q1' });
  await user().selectOptions(within(form).getByLabelText('Owner of the open work'), 'cleo');
  await user().type(within(form).getByLabelText('Why it is acceptable now'), 'Signage first');
  await user().type(within(form).getByLabelText('Due by'), '2026-02-01');
  await user().type(within(form).getByLabelText('Scope'), 'Route text');
  expect(sign).toBeEnabled();
  await user().click(sign);
  expect(await screen.findByText('Signed revision 2')).toBeInTheDocument();
  expect(api.calls.find((c) => c.method === 'sign')?.args[3]).toEqual([
    {
      item_id: 'Q1',
      owner: 'cleo',
      reason: 'Signage first',
      date: '2026-02-01',
      scope: 'Route text',
    },
  ]);
});

test('unticking an exception drops it again', async () => {
  show(museumRound2());
  const box = await screen.findByLabelText('Sign with an owned exception for Q1');
  await user().click(box);
  expect(screen.getByRole('group', { name: 'Exception for Q1' })).toBeInTheDocument();
  await user().click(box);
  expect(screen.queryByRole('group', { name: 'Exception for Q1' })).not.toBeInTheDocument();
});

test('a draft that was never published has nothing to check, sign or export yet', async () => {
  const api = show(museum({ state: 'draft', revision: 0, role: 'owner' }));
  expect(screen.getByRole('heading', { name: 'Not published yet' })).toBeInTheDocument();
  expect(screen.queryByRole('button', { name: /Download handover/ })).not.toBeInTheDocument();
  await user().click(screen.getByRole('button', { name: 'Publish for review' }));
  expect(await screen.findByRole('heading', { name: 'Revision 1' })).toBeInTheDocument();
  expect(api.calls.map((c) => c.method)).toEqual(['change', 'readiness']);
});

test('publish, revise and reopen are lifecycle changes', async () => {
  const api = show(museum({ state: 'draft', role: 'owner' }));
  await user().click(screen.getByRole('button', { name: 'Publish revision 2 for review' }));
  await screen.findByText('Published for review');
  expect(screen.getByRole('heading', { name: 'Revision 2' })).toBeInTheDocument();
  await user().click(screen.getByRole('button', { name: 'Start a new revision' }));
  await screen.findByText('New draft revision started');
  expect(screen.getByRole('heading', { name: 'Revision 2' })).toBeInTheDocument();
  expect(api.calls.filter((c) => c.method === 'change').map((c) => c.args[2])).toEqual([
    { action: 'publish', data: {} },
    { action: 'revise', data: {} },
  ]);
});

test('an archived session can be reopened as a draft', async () => {
  show(museum({ state: 'archived', role: 'owner' }));
  await user().click(screen.getByRole('button', { name: 'Reopen as a draft' }));
  expect(await screen.findByText('Reopened')).toBeInTheDocument();
  expect(screen.getByRole('button', { name: 'Publish revision 2 for review' })).toBeInTheDocument();
});

test('exports save files typed by the server, and the package as JSON', async () => {
  const created: Blob[] = [];
  vi.spyOn(URL, 'createObjectURL').mockImplementation((blob) => {
    if (blob instanceof Blob) created.push(blob);
    return 'blob:fake';
  });
  vi.spyOn(URL, 'revokeObjectURL').mockImplementation(() => undefined);
  const clicked: string[] = [];
  vi.spyOn(HTMLAnchorElement.prototype, 'click').mockImplementation(function (
    this: HTMLAnchorElement,
  ) {
    clicked.push(this.download);
  });
  const api = show(museum({ role: 'owner' }));
  await user().click(screen.getByRole('button', { name: 'Download handover (HTML)' }));
  await user().click(screen.getByRole('button', { name: 'Download handover (JSON)' }));
  await user().click(screen.getByRole('button', { name: 'Export portable package' }));
  await vi.waitFor(() => {
    expect(clicked).toEqual(['G1-r1.html', 'G1-r1.json', 'G1-package.json']);
  });
  expect(created.map((b) => b.type)).toEqual(['text/html', 'application/json', 'application/json']);
  expect(
    api.calls.filter((c) => c.method === 'exportRevision').map((c) => c.args.slice(1)),
  ).toEqual([
    ['html', 1],
    ['json', 1],
  ]);
});

test('without readiness the session’s own blockers are shown', async () => {
  const session = museumRound2();
  const api = fakeSessionsApi(session);
  api.failNext(new Error('down'), 'readiness');
  render(<Harness api={api} initial={session} View={Handover} />);
  expect(await screen.findByText(/Readiness could not be loaded/)).toBeInTheDocument();
  expect(screen.getByRole('list', { name: 'Blockers' })).toHaveTextContent('Q1 needs review');
});

test('leaving before readiness answers is harmless', async () => {
  const session = museum();
  const ok = fakeSessionsApi(session);
  render(<Harness api={ok} initial={session} View={Handover} />).unmount();
  const failing = fakeSessionsApi(session);
  failing.failNext(new Error('down'), 'readiness');
  render(<Harness api={failing} initial={session} View={Handover} />).unmount();
  await Promise.resolve();
  expect(ok.calls.map((c) => c.method)).toEqual(['readiness']);
});

test.each([
  // role, actor kind, state: what the server accepts from each (service.py, decisions.py).
  ['owner', 'human', 'published', { revise: true, sign: false, pack: true }],
  ['editor', 'human', 'published', { revise: true, sign: false, pack: false }],
  ['reviewer', 'human', 'published', { revise: false, sign: true, pack: false }],
  ['reviewer', 'agent', 'published', { revise: false, sign: false, pack: false }],
  ['reader', 'human', 'published', { revise: false, sign: false, pack: false }],
] as const)('a %s (%s) is offered only what the server accepts', (role, kind, state, offered) => {
  const session = museum({ role, state, actor: { id: 'someone', kind } });
  render(<Harness api={fakeSessionsApi(session)} initial={session} View={Handover} />);
  const has = (name: string | RegExp) => screen.queryByRole('button', { name }) !== null;
  expect({
    revise: has('Start a new revision'),
    sign: has(/Sign revision/),
    pack: has('Export portable package'),
  }).toEqual(offered);
});

test.each([
  ['owner', true],
  ['editor', false],
  ['reviewer', false],
] as const)('reopening an archived session is offered to the owner only (%s)', (role, offered) => {
  const session = museum({ role, state: 'archived' });
  render(<Harness api={fakeSessionsApi(session)} initial={session} View={Handover} />);
  expect(screen.queryByRole('button', { name: 'Reopen as a draft' }) !== null).toBe(offered);
});

test('a second signer sees earlier exceptions unapproved, and signs only what they approve', async () => {
  const session: Session = {
    ...museumRound2(),
    members: { editor: 'reviewer', cleo: 'reviewer', ada: 'owner' },
  };
  const api = fakeSessionsApi(session);
  const q1 = { item_id: 'Q1', owner: 'ada', reason: 'Later', date: '2026-02-01', scope: 'Q1' };
  const first = await api.sign('G1', { version: 7, retry_key: 'one' }, 2, [q1]);
  const second = { ...first, actor: { id: 'cleo', kind: 'human' } };
  api.sessions.set('G1', second);
  render(<Harness api={api} initial={second} View={Handover} />);
  const earlier = await screen.findByRole('list', { name: 'Earlier exceptions' });
  expect(earlier).toHaveTextContent('Q1, owned by ada, due 2026-02-01');
  expect(earlier).toHaveTextContent('Approved by editor: Later');
  // Changing nothing does not let them sign, and the page says why.
  const approve = within(earlier).getByRole('checkbox', { name: /I approve this exception/ });
  expect(approve).not.toBeChecked();
  const sign = screen.getByRole('button', { name: 'Sign revision 2' });
  expect(sign).toBeDisabled();
  // The status says what is left for this signer, never "nothing blocks" beside a disabled Sign.
  expect(screen.queryByText('Nothing blocks signing this revision.')).not.toBeInTheDocument();
  expect(screen.getByText(/approve each one above to sign \(1 left\)/)).toBeInTheDocument();
  expect(sign).toHaveAccessibleDescription(
    /until each blocker is resolved or covered by an exception you approve/,
  );
  // Approving it enables Sign, and the request carries only what this signer approved.
  await user().click(approve);
  expect(sign).toBeEnabled();
  expect(
    screen.getByText('Every blocker is covered by an exception you approved.'),
  ).toBeInTheDocument();
  await user().click(sign);
  await screen.findByText('Signed revision 2');
  expect(api.calls.filter((c) => c.method === 'sign').at(-1)?.args[3]).toEqual([q1]);
});

test('an item with several blockers gets one exception form, sent once', async () => {
  const session = museumRound2();
  session.members = { editor: 'reviewer', cleo: 'owner' };
  const api = fakeSessionsApi(session);
  const base = api.readiness.bind(api);
  api.readiness = async (id, number) => {
    const r = await base(id, number);
    const [first] = r.blockers;
    if (!first) throw new Error('expected a blocker');
    const extra = { ...first, kind: 'quality', reason: 'Q1 is missing quality evidence: proof.' };
    return { ...r, blockers: [...r.blockers, extra] };
  };
  render(<Harness api={api} initial={session} View={Handover} />);
  const list = await screen.findByRole('list', { name: 'Blockers' });
  expect(list).toHaveTextContent('Q1 needs a decision.');
  expect(list).toHaveTextContent('Q1 is missing quality evidence: proof.');
  expect(screen.getAllByLabelText('Sign with an owned exception for Q1')).toHaveLength(1);
  const sign = screen.getByRole('button', { name: 'Sign revision 2' });
  expect(sign).toHaveAccessibleDescription(/\(1 left\)/);
  await user().click(screen.getByLabelText('Sign with an owned exception for Q1'));
  const forms = screen.getAllByRole('group', { name: 'Exception for Q1' });
  expect(forms).toHaveLength(1);
  const [form] = forms;
  if (!form) throw new Error('no form');
  await user().type(within(form).getByLabelText('Why it is acceptable now'), 'Later');
  await user().type(within(form).getByLabelText('Due by'), '2026-02-01');
  await user().type(within(form).getByLabelText('Scope'), 'Q1');
  expect(sign).toBeEnabled();
  await user().click(sign);
  await screen.findByText('Signed revision 2');
  const sent = api.calls.find((c) => c.method === 'sign')?.args[3];
  expect(sent).toEqual([
    { item_id: 'Q1', owner: 'editor', reason: 'Later', date: '2026-02-01', scope: 'Q1' },
  ]);
});

test('a failed readiness refetch never shows the last answer as current; a reload retries it', async () => {
  const api = show(answered());
  expect(await screen.findByText('Nothing blocks signing this revision.')).toBeInTheDocument();
  api.failNext(new Error('down'), 'readiness');
  await user().click(screen.getByRole('button', { name: 'Reload session' }));
  expect(await screen.findByText(/Readiness could not be loaded/)).toBeInTheDocument();
  expect(screen.queryByText(/^Open 0/)).toBeNull();
  await user().click(screen.getByRole('button', { name: 'Reload session' }));
  expect(await screen.findByText(/^Open 0/)).toBeInTheDocument();
  expect(screen.queryByText(/Readiness could not be loaded/)).toBeNull();
});

test('a draft for an item that no longer blocks signing is not sent', async () => {
  const session = museumRound2();
  session.members = { editor: 'reviewer', cleo: 'owner' };
  const api = fakeSessionsApi(session);
  const base = api.readiness.bind(api);
  let calls = 0;
  api.readiness = async (id, number) => {
    const r = await base(id, number);
    calls += 1;
    // From the second check on, Q1 is resolved by someone else.
    return calls === 1 ? r : { ...r, ready: true, blockers: [] };
  };
  render(<Harness api={api} initial={session} View={Handover} />);
  await user().click(await screen.findByLabelText('Sign with an owned exception for Q1'));
  const form = screen.getByRole('group', { name: 'Exception for Q1' });
  await user().type(within(form).getByLabelText('Why it is acceptable now'), 'Later');
  await user().type(within(form).getByLabelText('Due by'), '2026-02-01');
  await user().type(within(form).getByLabelText('Scope'), 'Q1');
  await user().click(screen.getByRole('button', { name: 'Reload session' }));
  await screen.findByText('Nothing blocks signing this revision.');
  // The typed text stays in view, and says why it is not sent.
  expect(screen.getByRole('region', { name: 'Not sent: Exception for Q1' })).toHaveTextContent(
    'Q1 no longer blocks signing, so this exception is not sent.',
  );
  await user().click(screen.getByRole('button', { name: 'Sign revision 2' }));
  // The request carries no exception for Q1 (the fake's own rules still see it, so it refuses).
  await vi.waitFor(() => {
    expect(api.calls.find((c) => c.method === 'sign')?.args[3]).toEqual([]);
  });
});

test('an archived session that was never published can be reopened too', async () => {
  show(museum({ state: 'archived', role: 'owner', revision: 0 }));
  expect(screen.getByRole('heading', { name: 'Not published yet' })).toBeInTheDocument();
  await user().click(screen.getByRole('button', { name: 'Reopen as a draft' }));
  expect(await screen.findByText('Reopened')).toBeInTheDocument();
  expect(screen.getByRole('button', { name: 'Publish for review' })).toBeInTheDocument();
});

test('publishing again after a lost publish, a reload and a revise is a new publish', async () => {
  const api = show(museum({ role: 'owner' }));
  await user().click(screen.getByRole('button', { name: 'Start a new revision' }));
  const publish2 = await screen.findByRole('button', { name: 'Publish revision 2 for review' });
  api.loseNext('change');
  await user().click(publish2);
  expect(await screen.findByRole('alert')).toHaveTextContent('a retry is applied once');
  await user().click(screen.getByRole('button', { name: 'Reload session' }));
  await user().click(await screen.findByRole('button', { name: 'Start a new revision' }));
  await user().click(await screen.findByRole('button', { name: 'Publish revision 3 for review' }));
  await screen.findByText('Published for review');
  const stored = api.sessions.get('G1');
  expect([stored?.state, stored?.revision]).toEqual(['published', 3]);
  // The revise replaces the kept publish, so the second publish is a new action under a new key.
  const keyOf = (w: unknown) =>
    typeof w === 'object' && w !== null && 'retry_key' in w ? String(w.retry_key) : '';
  const publishes = api.calls
    .filter((c) => c.method === 'change' && JSON.stringify(c.args[2]).includes('"publish"'))
    .map((c) => keyOf(c.args[1]));
  expect(publishes).toHaveLength(2);
  expect(publishes[0]).not.toBe('');
  expect(publishes[1]).not.toBe(publishes[0]);
});

test('a draft whose item another signer has since excepted leaves that exception to approve', async () => {
  const session = museumRound2();
  session.members = { editor: 'reviewer', cleo: 'owner' };
  const api = fakeSessionsApi(session);
  const base = api.readiness.bind(api);
  let calls = 0;
  const theirs = {
    item_id: 'Q1',
    owner: 'cleo',
    reason: 'Theirs',
    date: '2026-03-01',
    scope: 'Q1',
    approved_by: { id: 'dev', kind: 'human' },
  };
  api.readiness = async (id, number) => {
    const r = await base(id, number);
    calls += 1;
    // From the second check on, another reviewer has signed with an exception for Q1.
    return calls === 1 ? r : { ...r, ready: true, blockers: [], exceptions: [theirs] };
  };
  render(<Harness api={api} initial={session} View={Handover} />);
  await user().click(await screen.findByLabelText('Sign with an owned exception for Q1'));
  const form = screen.getByRole('group', { name: 'Exception for Q1' });
  await user().type(within(form).getByLabelText('Why it is acceptable now'), 'Mine');
  await user().click(screen.getByRole('button', { name: 'Reload session' }));
  // The draft will not be sent (Q1 no longer blocks), so their exception stays, to approve.
  const earlier = await screen.findByRole('list', { name: 'Earlier exceptions' });
  const sign = screen.getByRole('button', { name: 'Sign revision 2' });
  expect(sign).toBeDisabled();
  await user().click(within(earlier).getByRole('checkbox', { name: /I approve this exception/ }));
  expect(sign).toBeEnabled();
  await user().click(sign);
  await vi.waitFor(() => {
    const { item_id, owner, reason, date, scope } = theirs;
    expect(api.calls.find((c) => c.method === 'sign')?.args[3]).toEqual([
      { item_id, owner, reason, date, scope },
    ]);
  });
});

test('items named like prototype properties are blockers like any other', async () => {
  const session = museumRound2();
  session.members = { editor: 'reviewer', cleo: 'owner' };
  const api = fakeSessionsApi(session);
  const base = api.readiness.bind(api);
  api.readiness = async (id, number) => {
    const r = await base(id, number);
    const blockers = ['toString', 'constructor'].map((item_id) => ({
      item_id,
      kind: 'open',
      reason: `${item_id} is open`,
    }));
    return { ...r, ready: false, blockers, exceptions: [] };
  };
  render(<Harness api={api} initial={session} View={Handover} />);
  const sign = await screen.findByRole('button', { name: 'Sign revision 2' });
  for (const id of ['toString', 'constructor']) {
    const box = await screen.findByLabelText(`Sign with an owned exception for ${id}`);
    expect(box).not.toBeChecked();
    expect(screen.queryByRole('group', { name: `Exception for ${id}` })).toBeNull();
  }
  expect(sign).toBeDisabled();
  expect(screen.getByText(/\(2 left\)/)).toBeInTheDocument();
  for (const id of ['toString', 'constructor']) {
    await user().click(screen.getByLabelText(`Sign with an owned exception for ${id}`));
    const form = screen.getByRole('group', { name: `Exception for ${id}` });
    await user().type(within(form).getByLabelText('Why it is acceptable now'), 'Later');
    await user().type(within(form).getByLabelText('Due by'), '2026-02-01');
    await user().type(within(form).getByLabelText('Scope'), id);
  }
  expect(sign).toBeEnabled();
  await user().click(sign);
  await vi.waitFor(() => {
    const sent = api.calls.find((c) => c.method === 'sign')?.args[3];
    expect(Array.isArray(sent) && sent.map((e: { item_id: string }) => e.item_id)).toEqual([
      'toString',
      'constructor',
    ]);
  });
});

test('an incomplete exception says why Sign is disabled, and its fields are required', async () => {
  const session = museumRound2();
  session.members = { editor: 'reviewer', cleo: 'owner' };
  show(session);
  const sign = await screen.findByRole('button', { name: 'Sign revision 2' });
  await user().click(screen.getByLabelText('Sign with an owned exception for Q1'));
  const form = screen.getByRole('group', { name: 'Exception for Q1' });
  for (const name of ['Why it is acceptable now', 'Due by', 'Scope']) {
    expect(within(form).getByLabelText(name)).toBeRequired();
  }
  await user().type(within(form).getByLabelText('Why it is acceptable now'), 'Later');
  expect(sign).toBeDisabled();
  expect(sign).toHaveAccessibleDescription(/has an owner, a reason, a due date and a scope/);
});

test('without readiness nothing claims the revision is clear, and Sign waits for it', async () => {
  const session = answered();
  const api = fakeSessionsApi(session);
  api.failNext(new Error('down'), 'readiness');
  render(<Harness api={api} initial={session} View={Handover} />);
  expect(await screen.findByText('Readiness could not be loaded.')).toBeInTheDocument();
  expect(screen.queryByText('Nothing blocks signing this revision.')).toBeNull();
  const sign = screen.getByRole('button', { name: /^Sign revision / });
  expect(sign).toBeDisabled();
  expect(sign).toHaveAccessibleDescription(
    'Sign stays disabled until readiness loads: use Reload to try again.',
  );
  await user().click(screen.getByRole('button', { name: 'Reload session' }));
  expect(await screen.findByText('Nothing blocks signing this revision.')).toBeInTheDocument();
  expect(screen.getByRole('button', { name: /^Sign revision / })).toBeEnabled();
});

test('the exception fields take no typing while the signature is being sent', async () => {
  const session = museumRound2();
  session.members = { editor: 'reviewer', cleo: 'owner' };
  const api = fakeSessionsApi(session);
  let release: () => void = () => undefined;
  const gate = new Promise<void>((resolve) => {
    release = resolve;
  });
  const real = api.sign.bind(api);
  api.sign = async (...args) => {
    await gate;
    return real(...args);
  };
  render(<Harness api={api} initial={session} View={Handover} />);
  await user().click(await screen.findByLabelText('Sign with an owned exception for Q1'));
  const form = screen.getByRole('group', { name: 'Exception for Q1' });
  const why = within(form).getByLabelText('Why it is acceptable now');
  await user().type(why, 'Later');
  await user().type(within(form).getByLabelText('Due by'), '2026-02-01');
  await user().type(within(form).getByLabelText('Scope'), 'Q1');
  await user().click(screen.getByRole('button', { name: 'Sign revision 2' }));
  await user().type(why, ' and more');
  expect(why).toHaveValue('Later');
  release();
  await screen.findByText('Signed revision 2');
  expect(api.calls.find((c) => c.method === 'sign')?.args[3]).toEqual([
    { item_id: 'Q1', owner: 'editor', reason: 'Later', date: '2026-02-01', scope: 'Q1' },
  ]);
});

test('a second Sign press while the signature is in flight leaves the exception fields locked', async () => {
  const session = museumRound2();
  session.members = { editor: 'reviewer', cleo: 'owner' };
  const api = fakeSessionsApi(session);
  let release: () => void = () => undefined;
  const gate = new Promise<void>((resolve) => {
    release = resolve;
  });
  const real = api.sign.bind(api);
  api.sign = async (...args) => {
    await gate;
    return real(...args);
  };
  render(<Harness api={api} initial={session} View={Handover} />);
  await user().click(await screen.findByLabelText('Sign with an owned exception for Q1'));
  const form = screen.getByRole('group', { name: 'Exception for Q1' });
  const why = within(form).getByLabelText('Why it is acceptable now');
  await user().type(why, 'Later');
  await user().type(within(form).getByLabelText('Due by'), '2026-02-01');
  await user().type(within(form).getByLabelText('Scope'), 'Q1');
  const sign = screen.getByRole('button', { name: 'Sign revision 2' });
  await user().dblClick(sign);
  sign.focus();
  await user().keyboard('{Enter}');
  await user().type(why, ' and more');
  expect(why).toHaveValue('Later');
  expect(screen.getByText(/^Sending the signature:/)).toBeInTheDocument();
  release();
  await screen.findByText('Signed revision 2');
  expect(api.calls.filter((c) => c.method === 'sign')).toHaveLength(1);
});

test('an earlier exception whose owner has left can be replaced by one this signer writes', async () => {
  const session = museumRound2();
  session.members = { editor: 'reviewer', cleo: 'owner' };
  const api = fakeSessionsApi(session);
  const base = api.readiness.bind(api);
  // Approved by an earlier signer for an owner who has since been removed from the session.
  const gone = {
    item_id: 'Q1',
    owner: 'ada',
    reason: 'Theirs',
    date: '2026-03-01',
    scope: 'Q1',
    approved_by: { id: 'dev', kind: 'human' },
  };
  api.readiness = async (id, number) => ({
    ...(await base(id, number)),
    ready: true,
    blockers: [],
    exceptions: [gone],
  });
  render(<Harness api={api} initial={session} View={Handover} />);
  const earlier = await screen.findByRole('list', { name: 'Earlier exceptions' });
  const approve = within(earlier).getByRole('checkbox', { name: /I approve this exception/ });
  // It can't be approved, and says why.
  expect(approve).toHaveAttribute('aria-disabled', 'true');
  expect(within(earlier).getByText(/ada is no longer a member/)).toBeInTheDocument();
  await user().click(approve);
  expect(approve).not.toBeChecked();
  const sign = screen.getByRole('button', { name: 'Sign revision 2' });
  expect(sign).toBeDisabled();
  await user().click(
    screen.getByRole('checkbox', { name: 'Write a replacement exception for Q1' }),
  );
  const form = screen.getByRole('group', { name: 'Exception for Q1' });
  await user().selectOptions(within(form).getByLabelText('Owner of the open work'), 'cleo');
  await user().type(within(form).getByLabelText('Why it is acceptable now'), 'Replacement');
  await user().type(within(form).getByLabelText('Due by'), '2026-04-01');
  await user().type(within(form).getByLabelText('Scope'), 'Q1');
  expect(sign).toBeEnabled();
  await user().click(sign);
  await screen.findByText('Signed revision 2');
  expect(api.calls.find((c) => c.method === 'sign')?.args[3]).toEqual([
    { item_id: 'Q1', owner: 'cleo', reason: 'Replacement', date: '2026-04-01', scope: 'Q1' },
  ]);
});

/** A Handover whose readiness carries `exceptions` from earlier signers, and nothing else blocking. */
function earlierExceptions(exceptions: Readiness['exceptions']) {
  const session = museumRound2();
  session.members = { editor: 'reviewer', cleo: 'owner' };
  const api = fakeSessionsApi(session);
  const base = api.readiness.bind(api);
  api.readiness = async (id, number) => ({
    ...(await base(id, number)),
    ready: true,
    blockers: [],
    exceptions,
  });
  render(<Harness api={api} initial={session} View={Handover} />);
  return api;
}

const owningSigner = () => {
  const session = museumRound2();
  session.members = { editor: 'reviewer', cleo: 'owner' };
  return session;
};

const exception = (owner: string, approver: string, reason: string) => ({
  item_id: 'Q1',
  owner,
  reason,
  date: '2026-03-01',
  scope: 'Q1',
  approved_by: { id: approver, kind: 'human' },
});

test('an item with an exception whose owner left is covered once its member-owned exception is approved', async () => {
  // An earlier signer excepted Q1 for ada, who has left; a later one replaced it with cleo's.
  const api = earlierExceptions([
    exception('ada', 'dev', 'Theirs'),
    exception('cleo', 'bea', 'Replacement'),
  ]);
  const earlier = await screen.findByRole('list', { name: 'Earlier exceptions' });
  const sign = screen.getByRole('button', { name: 'Sign revision 2' });
  expect(sign).toBeDisabled();
  await user().click(within(earlier).getByRole('checkbox', { name: /owned by cleo/ }));
  expect(sign).toBeEnabled();
  expect(screen.queryByText(/left\)/)).toBeNull();
  await user().click(sign);
  await screen.findByText('Signed revision 2');
  expect(api.calls.find((c) => c.method === 'sign')?.args[3]).toEqual([
    { item_id: 'Q1', owner: 'cleo', reason: 'Replacement', date: '2026-03-01', scope: 'Q1' },
  ]);
});

test('the reason an exception cannot be approved is its checkbox’s description, whatever its text', async () => {
  earlierExceptions([exception('ada', 'dev', 'A reason of several words')]);
  const earlier = await screen.findByRole('list', { name: 'Earlier exceptions' });
  const approve = within(earlier).getByRole('checkbox', { name: /I approve this exception/ });
  expect(approve).toHaveAccessibleDescription(
    "ada is no longer a member, so this exception can't be approved. Write your own for Q1 instead.",
  );
});

test('writing a replacement keeps its toggle where it was, beside the exception it replaces', async () => {
  earlierExceptions([exception('ada', 'dev', 'Theirs')]);
  const earlier = await screen.findByRole('list', { name: 'Earlier exceptions' });
  const toggle = within(earlier).getByRole('checkbox', {
    name: 'Write a replacement exception for Q1',
  });
  await user().click(toggle);
  // The same control, still focused, and the exception being replaced is still shown with it.
  expect(toggle).toBeChecked();
  expect(toggle).toHaveFocus();
  expect(within(earlier).getByText(/owned by ada/)).toBeInTheDocument();
  expect(within(earlier).getByRole('group', { name: 'Exception for Q1' })).toBeInTheDocument();
  expect(screen.queryByText('Nothing blocks signing this revision.')).toBeNull();
  expect(
    screen.getByText(/covered by the exceptions you approved or are writing/),
  ).toBeInTheDocument();
});

test('a replacement whose form goes when the owner returns stays in view, and signing does not clear it', async () => {
  const api = earlierExceptions([exception('ada', 'dev', 'Theirs')]);
  const earlier = await screen.findByRole('list', { name: 'Earlier exceptions' });
  await user().click(
    within(earlier).getByRole('checkbox', { name: 'Write a replacement exception for Q1' }),
  );
  const form = screen.getByRole('group', { name: 'Exception for Q1' });
  await user().type(within(form).getByLabelText('Why it is acceptable now'), 'Typed replacement');
  // Elsewhere, ada is added back: the earlier exception can be approved again, so the
  // replacement's form goes on the next reload.
  const stored = await api.read('G1');
  stored.members = { editor: 'reviewer', cleo: 'owner', ada: 'reviewer' };
  await user().click(screen.getByRole('button', { name: 'Reload session' }));
  const kept = await screen.findByRole('region', { name: 'Not sent: Exception for Q1' });
  expect(within(kept).getByRole('textbox')).toHaveValue(
    'Why it is acceptable now: Typed replacement\nOwner: editor',
  );
  // Why it is not sent: the item still blocks, and the earlier exception can be approved again.
  expect(kept).toHaveTextContent(
    "An earlier signer's exception for Q1 can be approved below, under Exceptions earlier signers approved, so this exception is not sent.",
  );
  expect(kept).not.toHaveTextContent('no longer blocks signing');
  expect(screen.queryByRole('group', { name: 'Exception for Q1' })).toBeNull();
  await user().click(screen.getByRole('checkbox', { name: /owned by ada/ }));
  await user().click(screen.getByRole('button', { name: 'Sign revision 2' }));
  await screen.findByText('Signed revision 2');
  // Only what was sent is cleared: the hidden draft is still in view.
  expect(api.calls.find((c) => c.method === 'sign')?.args[3]).toEqual([
    { item_id: 'Q1', owner: 'ada', reason: 'Theirs', date: '2026-03-01', scope: 'Q1' },
  ]);
  expect(screen.getByRole('region', { name: 'Not sent: Exception for Q1' })).toBeInTheDocument();
});

test('an exception typed before readiness fails to reload stays in view, not sent', async () => {
  const session = owningSigner();
  const api = fakeSessionsApi(session);
  render(<Harness api={api} initial={session} View={Handover} />);
  await user().click(await screen.findByLabelText('Sign with an owned exception for Q1'));
  const form = screen.getByRole('group', { name: 'Exception for Q1' });
  await user().type(within(form).getByLabelText('Why it is acceptable now'), 'Typed reason');
  api.failNext(new Error('offline'), 'readiness');
  await user().click(screen.getByRole('button', { name: 'Reload session' }));
  const kept = await screen.findByRole('region', { name: 'Not sent: Exception for Q1' });
  expect(kept).toHaveTextContent(
    "Readiness could not be loaded, so this exception's form is hidden and it is not sent.",
  );
  expect(within(kept).getByRole('textbox')).toHaveValue(
    'Why it is acceptable now: Typed reason\nOwner: editor',
  );
});

test('with only exceptions that cannot be approved left, the summary says to write replacements', async () => {
  earlierExceptions([exception('ada', 'dev', 'Theirs')]);
  await screen.findByRole('list', { name: 'Earlier exceptions' });
  expect(
    screen.getByText(
      "The earlier exceptions left can't be approved, as their owners are no longer members: write a replacement for each one above to sign (1 left).",
    ),
  ).toBeInTheDocument();
  expect(screen.queryByText(/approve each one above/)).toBeNull();
});

test('with an exception that can be approved and one that cannot, for two items, the summary says both', async () => {
  earlierExceptions([
    exception('ada', 'dev', 'Theirs'),
    { ...exception('cleo', 'bea', 'Ours'), item_id: 'Q2', scope: 'Q2' },
  ]);
  await screen.findByRole('list', { name: 'Earlier exceptions' });
  expect(
    screen.getByText(
      "Only earlier signers' exceptions cover this revision: approve each one above, or write a replacement where it can't be approved, to sign (2 left).",
    ),
  ).toBeInTheDocument();
});

test('an exception typed for a blocker that another signer has since excepted says why it is not sent', async () => {
  const session = owningSigner();
  const api = fakeSessionsApi(session);
  const base = api.readiness.bind(api);
  let calls = 0;
  api.readiness = async (id, number) => {
    const r = await base(id, number);
    calls += 1;
    // From the second check on, another signer has signed with their own exception for Q1.
    return calls === 1
      ? r
      : { ...r, ready: true, blockers: [], exceptions: [exception('cleo', 'bea', 'Theirs')] };
  };
  render(<Harness api={api} initial={session} View={Handover} />);
  await user().click(await screen.findByLabelText('Sign with an owned exception for Q1'));
  const form = screen.getByRole('group', { name: 'Exception for Q1' });
  await user().type(within(form).getByLabelText('Why it is acceptable now'), 'Mine');
  await user().click(screen.getByRole('button', { name: 'Reload session' }));
  const kept = await screen.findByRole('region', { name: 'Not sent: Exception for Q1' });
  // Nobody left: the reason names what is true, an earlier exception that can be approved.
  expect(kept).toHaveTextContent(
    "An earlier signer's exception for Q1 can be approved below, under Exceptions earlier signers approved, so this exception is not sent.",
  );
  expect(kept).not.toHaveTextContent(/member again|no longer blocks/);
  expect(screen.getByRole('checkbox', { name: /owned by cleo/ })).toBeInTheDocument();
});
