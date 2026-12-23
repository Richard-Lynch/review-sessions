// The writer slot of each backlog command: the one thing its input sets (useWriter's invariants).
// Two commands that set the same thing must share a slot, or a kept stamp for one survives the
// other and is replayed later as though nothing had happened in between.

/** The slot of a backlog command, from its action and data. */
export function backlogSlot(action: string, data: Record<string, unknown>): string {
  const id = typeof data['id'] === 'string' ? data['id'] : 'new';
  switch (action) {
    // Archive and restore set the item's archived state.
    case 'archive_item':
    case 'restore_item':
      return `backlog:archived:${id}`;
    // A patch may set any field, the body among them, and a task tick sets the body.
    case 'patch_item':
    case 'toggle_task':
      return `backlog:content:${id}`;
    case 'link': {
      // A children link sets the parent of its target (the child), not anything of `id`, the
      // destination: two moves of one child to different parents set the same thing.
      const target = typeof data['target'] === 'string' ? data['target'] : '';
      return data['relation'] === 'children'
        ? `backlog:parent:${target}`
        : `backlog:link:${String(data['relation'])}:${id}:${target}`;
    }
    // A new item (add_item) or a new discussion entry (discuss) on its item.
    default:
      return `backlog:${action}:${id}`;
  }
}
