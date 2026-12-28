// @vitest-environment node
import { describe, expect, it } from 'vitest';
import { MAX_CURSOR_CHAINS, touchCursorChain } from './data';

describe('touchCursorChain', () => {
  it('caps the map at the configured LRU limit and refreshes recency on access', () => {
    const chains = new Map<string, Map<number, string>>();
    for (let i = 0; i < MAX_CURSOR_CHAINS; i++) {
      touchCursorChain(chains, `k${i}`).set(2, `c${i}`);
    }
    expect(chains.size).toBe(MAX_CURSOR_CHAINS);

    // Touch k0 so k1 becomes the least recently used entry.
    const k0 = touchCursorChain(chains, 'k0');
    expect(k0.get(2)).toBe('c0');

    touchCursorChain(chains, 'new');
    expect(chains.size).toBe(MAX_CURSOR_CHAINS);
    expect(chains.has('k0')).toBe(true);
    expect(chains.has('k1')).toBe(false);
    expect(chains.has('new')).toBe(true);
  });
});
