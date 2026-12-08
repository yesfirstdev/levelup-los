/**
 * Tiny in-memory handoff between move mutations (`movePipelineCard` /
 * `moveCustomerCard`) and the remote sync binding's `writeInsert` RPC calls.
 *
 * When two same-column revisit updates are queued back-to-back before the first
 * RPC flushes, reading the latest card from the store would read move #2's
 * revisit fields for move #1 and cause move #2 to fail with "Already there".
 * Stashing the exact `{ revisitAt, revisitNote }` per `moveId` guarantees each
 * queued RPC sends the exact values from its own move.
 */

export interface MoveRevisitSnapshot {
  revisitAt: string | null;
  revisitNote: string | null;
}

const stash = new Map<string, MoveRevisitSnapshot>();

export function rememberMoveRevisit(moveId: string, revisit: MoveRevisitSnapshot): void {
  stash.set(moveId, revisit);
  if (stash.size > 200) {
    const oldest = stash.keys().next().value;
    if (oldest !== undefined) stash.delete(oldest);
  }
}

export function takeMoveRevisit(moveId: string): MoveRevisitSnapshot | undefined {
  const v = stash.get(moveId);
  if (v !== undefined) stash.delete(moveId);
  return v;
}
