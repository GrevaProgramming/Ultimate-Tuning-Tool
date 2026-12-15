export function toggleChannelInHiddenSet(
  hidden: Set<string>,
  channelId: string,
  _allIds?: string[]
): Set<string> {
  const next = new Set(hidden);
  if (next.has(channelId)) {
    next.delete(channelId);
  } else {
    next.add(channelId);
  }
  return next;
}

export function soloChannelInHiddenSet(channelId: string, allIds: string[]): Set<string> {
  return new Set(allIds.filter((id) => id !== channelId));
}
