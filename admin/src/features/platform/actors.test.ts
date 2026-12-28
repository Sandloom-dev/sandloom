// @vitest-environment node
import { describe, expect, it, vi } from 'vitest';
import { ApiClient, HttpError } from '@/api/client';
import { auditParties, fetchUsersByIds, MAX_BATCH_USER_IDS } from './actors';

const OWNER = '01a1b2c3-0000-7000-8000-0000000054fa';
const OTHER = '01a1b2c3-0000-7000-8000-0000000099ff';
const emails = new Map([
  [OWNER, 'owner@example.com'],
  [OTHER, 'ops@example.com'],
]);
const nameOf = (id: string) => emails.get(id);

describe('auditParties', () => {
  it('names the actor and a user subject by email', () => {
    const row = {
      actor_id: OTHER,
      actor_type: 'user',
      resource_type: 'user',
      resource_id: OWNER,
    };
    expect(auditParties(row, nameOf, 'someone-else')).toEqual({
      actor: 'ops@example.com',
      subject: 'owner@example.com',
    });
  });

  it('says You for the signed-in operator and keeps ids for unknown users', () => {
    const unknown = '01a1b2c3-0000-7000-8000-00000000dead';
    const row = {
      actor_id: OWNER,
      actor_type: 'user',
      resource_type: 'user',
      resource_id: unknown,
    };
    const parties = auditParties(row, nameOf, OWNER);
    expect(parties.actor).toBe('You');
    expect(parties.subject).toBe('01a1…dead');
  });

  it('keeps the id of a subject that is not a user, and the actor type without an actor', () => {
    const row = {
      actor_id: null,
      actor_type: 'operator',
      resource_type: 'role',
      resource_id: OWNER,
    };
    expect(auditParties(row, nameOf, OWNER)).toEqual({ actor: 'operator', subject: '01a1…54fa' });
  });
});

function fakeUser(id: string, email = `${id}@example.com`) {
  return {
    id,
    email,
    full_name: id,
    first_name: null,
    last_name: null,
    username: null,
    is_active: true,
    is_superuser: false,
    is_verified: true,
    created_at: '2026-01-01T00:00:00Z',
    updated_at: '2026-01-01T00:00:00Z',
    last_login_at: null,
    email_verified_at: null,
  };
}

function makeClient(handler: (path: string) => { status?: number; body: unknown }): {
  client: ApiClient;
  calls: string[];
} {
  const calls: string[] = [];
  const client = new ApiClient();
  vi.spyOn(client, 'request').mockImplementation((path: string) => {
    calls.push(path);
    const result = handler(path);
    const status = result.status ?? 200;
    if (status >= 400) {
      return Promise.reject(new HttpError(`HTTP ${status}`, status, result.body));
    }
    return Promise.resolve(result.body);
  });
  return { client, calls };
}

describe('fetchUsersByIds', () => {
  it('makes no requests for empty input and uses single-ID GET for one user', async () => {
    const empty = makeClient(() => ({ body: [] }));
    expect((await fetchUsersByIds(empty.client, [])).size).toBe(0);
    expect(empty.calls).toEqual([]);

    const single = makeClient(() => ({ body: fakeUser('u1', 'one@example.com') }));
    const found = await fetchUsersByIds(single.client, ['u1', 'u1']);
    expect(found.get('u1')?.email).toBe('one@example.com');
    expect(single.calls).toEqual(['/api/v1/users/u1']);

    const missing = makeClient(() => ({ status: 404, body: { detail: 'User not found' } }));
    expect((await fetchUsersByIds(missing.client, ['ghost'])).size).toBe(0);
  });

  it('batches multiple unique IDs into one request and caps at MAX_BATCH_USER_IDS', async () => {
    const { client, calls } = makeClient((path) => {
      const url = new URL(path, 'https://console.invalid');
      const ids = url.searchParams.getAll('ids');
      expect(url.searchParams.get('include_total')).toBe('false');
      return { body: ids.slice(0, 2).map((id) => fakeUser(id)) };
    });
    const many = Array.from({ length: MAX_BATCH_USER_IDS + 20 }, (_, i) => `u${i}`);
    const result = await fetchUsersByIds(client, many);
    expect(calls).toHaveLength(1);
    const parsed = new URL(calls[0]!, 'https://console.invalid');
    expect(parsed.pathname).toBe('/api/v1/users');
    expect(parsed.searchParams.getAll('ids')).toHaveLength(MAX_BATCH_USER_IDS);
    expect(result.get('u0')?.email).toBe('u0@example.com');
    expect(result.get('u1')?.email).toBe('u1@example.com');
  });

  it('falls back to single-ID GETs when backend returns 404/405/422', async () => {
    for (const status of [404, 405, 422]) {
      const { client, calls } = makeClient((path) => {
        if (path.startsWith('/api/v1/users?')) return { status, body: { detail: 'unsupported' } };
        if (path === '/api/v1/users/u1') return { body: fakeUser('u1') };
        return { status: 404, body: { detail: 'User not found' } };
      });
      const result = await fetchUsersByIds(client, ['u1', 'u2']);
      expect([...result.keys()]).toEqual(['u1']);
      expect(calls).toHaveLength(3);
    }
  });

  it('falls back to single-ID GETs when a legacy backend ignores ids and returns unrequested rows', async () => {
    const { client, calls } = makeClient((path) => {
      if (path.startsWith('/api/v1/users?')) {
        return { body: [fakeUser('u1'), fakeUser('stranger')] };
      }
      if (path === '/api/v1/users/u1') return { body: fakeUser('u1') };
      if (path === '/api/v1/users/u2') return { body: fakeUser('u2') };
      return { status: 404, body: { detail: 'User not found' } };
    });
    const result = await fetchUsersByIds(client, ['u1', 'u2']);
    expect([...result.keys()].sort()).toEqual(['u1', 'u2']);
    expect(calls).toHaveLength(3);
  });

  it('propagates 403 and 500 without falling back', async () => {
    for (const status of [403, 500]) {
      const { client, calls } = makeClient(() => ({ status, body: { detail: 'denied' } }));
      await expect(fetchUsersByIds(client, ['u1', 'u2'])).rejects.toMatchObject({ status });
      expect(calls).toHaveLength(1);
    }
  });
});
