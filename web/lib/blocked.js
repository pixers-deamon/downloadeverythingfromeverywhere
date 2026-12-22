export const BLOCKED = [];

export function isBlocked(kind, id) {
  return BLOCKED.includes(`${kind}/${id}`);
}
