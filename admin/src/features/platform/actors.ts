import { useQuery, useQueryClient } from '@tanstack/react-query';
import { api, HttpError, type ApiClient, type User } from '@/api/client';
import { typedApi } from '@/api/typed';
import { useConfig } from '@/app/config-context';
import { useSession } from '@/app/session';
import { allowed } from '@/schema/types';
import { shortId } from '@/lib/format';

/** Matches the backend hard cap on ``GET /api/v1/users?ids=...``. */
export const MAX_BATCH_USER_IDS = 100;

function isLegacyBatchUnsupported(error: unknown): boolean {
  return (
    error instanceof HttpError &&
    (error.status === 400 || error.status === 404 || error.status === 405 || error.status === 422)
  );
}

async function fetchUsersIndividually(
  apiClient: ApiClient,
  ids: readonly string[],
  signal?: AbortSignal,
): Promise<Map<string, User>> {
  const typed = typedApi(apiClient);
  const settled = await Promise.all(
    ids.map(async (id) => {
      try {
        const user = await typed.get('/api/v1/users/{user_id}', {
          path: { user_id: id },
          ...(signal ? { signal } : {}),
        });
        return user;
      } catch (error) {
        if (error instanceof HttpError && error.status === 404) return undefined;
        throw error;
      }
    }),
  );
  const users = new Map<string, User>();
  for (const user of settled) {
    if (user) users.set(user.id, user);
  }
  return users;
}

/**
 * Fetch up to `MAX_BATCH_USER_IDS` users in one `GET /api/v1/users?ids=...`
 * request, falling back to single-ID GETs during a rolling deploy where the
 * backend either rejects `ids` (400/404/405/422) or silently ignores the
 * unknown query parameter and returns unrelated rows.
 *
 * Auth/server errors (401/403/5xx) propagate without fallback.
 */
export async function fetchUsersByIds(
  apiClient: ApiClient,
  ids: readonly string[],
  signal?: AbortSignal,
): Promise<Map<string, User>> {
  const unique = [...new Set(ids.filter((id) => Boolean(id)))].slice(0, MAX_BATCH_USER_IDS);
  if (unique.length === 0) return new Map();
  if (unique.length === 1) return fetchUsersIndividually(apiClient, unique, signal);

  const requested = new Set(unique);
  const typed = typedApi(apiClient);
  try {
    const rows = await typed.get('/api/v1/users', {
      query: { ids: unique, include_total: false },
      ...(signal ? { signal } : {}),
    });
    // Legacy FastAPI backends ignore unknown query parameters and return page 1
    // of all users; any unrequested row proves `ids` was not applied.
    if (rows.some((user) => !requested.has(user.id))) {
      return await fetchUsersIndividually(apiClient, unique, signal);
    }
    const users = new Map<string, User>();
    for (const user of rows) {
      users.set(user.id, user);
    }
    return users;
  } catch (error) {
    if (isLegacyBatchUnsupported(error)) {
      return await fetchUsersIndividually(apiClient, unique, signal);
    }
    throw error;
  }
}

/** The parts of an audit row that name who did what to whom. */
export interface AuditParties {
  actor_id: string | null;
  actor_type: string;
  resource_type?: string | null;
  resource_id: string | null;
}

/**
 * Who acted and on whom, for a timeline line: users by email when identity
 * told us (`nameOf`), the signed-in operator as "You", anyone else by a short
 * id. A subject that is not a user keeps its short id.
 */
export function auditParties(
  row: AuditParties,
  nameOf: (id: string) => string | undefined,
  self: string | undefined,
): { actor: string; subject: string | null } {
  const actor = row.actor_id
    ? row.actor_id === self
      ? 'You'
      : (nameOf(row.actor_id) ?? `Operator ${shortId(row.actor_id)}`)
    : row.actor_type;
  const id = row.resource_id;
  const subject = id
    ? ((row.resource_type === 'user' ? nameOf(id) : undefined) ?? shortId(id))
    : null;
  return { actor, subject };
}

/**
 * The emails of users the audit names (actors, and subjects of type `user`),
 * read through identity's own user API: uncached IDs are resolved in one
 * batched `GET /api/v1/users?ids=...` call (with single-ID fallback for older
 * backends) and cached per user ID for the session. Nothing is fetched when
 * users are not admitted. Unknown IDs stay unknown.
 */
export function useUserEmails(
  ids: readonly (string | null | undefined)[],
): (id: string) => string | undefined {
  const { manifest } = useConfig();
  const { session } = useSession();
  const queryClient = useQueryClient();
  const subject = session?.subject;
  const canRead =
    session !== undefined &&
    manifest.resources.some((r) => r.name === 'users' && allowed(r.access, session.roles));
  const unique = [...new Set(ids.filter((id): id is string => Boolean(id)))]
    .slice(0, MAX_BATCH_USER_IDS)
    .sort();
  const missing =
    canRead && subject
      ? unique.filter(
          (id) => queryClient.getQueryData<User | null>(['actor', subject, id]) === undefined,
        )
      : [];
  const batch = useQuery({
    queryKey: ['actors', subject, missing],
    enabled: canRead && Boolean(subject) && missing.length > 0,
    staleTime: Number.POSITIVE_INFINITY,
    retry: false,
    queryFn: async ({ signal }) => {
      const resolved = await fetchUsersByIds(api, missing, signal);
      if (subject) {
        for (const id of missing) {
          queryClient.setQueryData<User | null>(['actor', subject, id], resolved.get(id) ?? null);
        }
      }
      const emails: Record<string, string> = {};
      for (const [id, user] of resolved) emails[id] = user.email;
      return emails;
    },
  });
  const emails = new Map<string, string>();
  if (subject) {
    for (const id of unique) {
      const cached = queryClient.getQueryData<User | null>(['actor', subject, id]);
      if (cached) emails.set(id, cached.email);
      else {
        const fetched = batch.data?.[id];
        if (fetched) emails.set(id, fetched);
      }
    }
  }
  return (id) => emails.get(id);
}

/** Format one audit actor ID using an already-resolved email lookup. */
export function actorLabel(
  id: string | null,
  emailOf: (id: string) => string | undefined,
  self: string | undefined,
): string {
  if (!id) return 'System';
  return auditParties({ actor_id: id, actor_type: '', resource_id: null }, emailOf, self).actor;
}

/** Display names for audit actors: email, "You", "System", else a short id. */
export function useActorNames(
  ids: readonly (string | null | undefined)[],
): (id: string | null) => string {
  const { session } = useSession();
  const emailOf = useUserEmails(ids);
  return (id) => actorLabel(id, emailOf, session?.subject);
}
