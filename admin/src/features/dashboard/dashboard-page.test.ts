// @vitest-environment node
import { describe, expect, it, vi } from 'vitest';
import { ApiClient, HttpError } from '@/api/client';
import type { AdminResource } from '@/schema/types';
import { fetchBillingAttention, type BillingAttentionCheck } from './dashboard-page';
import { Webhook, Zap } from 'lucide-react';

function resource(name: string, path: string): AdminResource {
  return {
    name,
    label: name,
    group: 'Billing',
    icon: 'webhook',
    module: 'billing',
    access: { authenticated: true, roles: ['admin'] },
    list: { path, method: 'GET' },
    detail: null,
    create: null,
    edit: null,
    delete: null,
    items_field: null,
    actions: [],
    columns: [],
    show: [],
    show_widgets: [],
    edit_widgets: [],
    filters: [
      {
        name: 'status',
        label: 'Status',
        type: 'string',
        required: false,
        nullable: true,
      },
    ],
    pagination: {
      mode: 'offset',
      offset: 'skip',
      limit: 'limit',
      cursor: 'cursor',
      next_header: 'X-Next-Cursor',
      max_page_size: 101,
    },
    sort_parameter: null,
    sort_fields: [],
    scope: null,
    audit: null,
  };
}

const CHECKS: BillingAttentionCheck[] = [
  {
    check: {
      resource: 'billing_webhooks',
      filters: { status: 'failed' },
      label: (n) => `${n} failed`,
      icon: Webhook,
    },
    resource: resource('billing_webhooks', '/api/v1/platform/billing/webhooks'),
  },
  {
    check: {
      resource: 'billing_intents',
      filters: { status: 'revoked' },
      label: (n) => `${n} intents`,
      icon: Zap,
    },
    resource: resource('billing_intents', '/api/v1/platform/billing/intents'),
  },
];

function makeClient(handler: (path: string) => { status?: number; body: unknown }): {
  client: ApiClient;
  calls: string[];
} {
  const calls: string[] = [];
  const client = new ApiClient();
  vi.spyOn(client, 'response').mockImplementation((path: string) => {
    calls.push(path);
    const result = handler(path);
    const status = result.status ?? 200;
    if (status >= 400) {
      return Promise.reject(new HttpError(`HTTP ${status}`, status, result.body));
    }
    return Promise.resolve({ data: result.body, headers: new Headers() });
  });
  return { client, calls };
}

describe('fetchBillingAttention', () => {
  it('uses the summary endpoint and omits zero counts', async () => {
    const { client, calls } = makeClient(() => ({
      body: {
        failed_webhooks: 100,
        failed_webhooks_has_more: true,
        followup_intents: 0,
        followup_intents_has_more: false,
      },
    }));
    const counts = await fetchBillingAttention(client, CHECKS);
    expect(calls).toEqual(['/api/v1/platform/billing/attention-summary']);
    expect([...counts.entries()]).toEqual([['billing_webhooks', '100+']]);
  });

  it('falls back to legacy filtered row counts on 404/405', async () => {
    for (const status of [404, 405]) {
      const { client, calls } = makeClient((path) => {
        if (path === '/api/v1/platform/billing/attention-summary') {
          return { status, body: { detail: 'Not found' } };
        }
        if (path.includes('/webhooks')) {
          return { body: [{ id: 1 }, { id: 2 }] };
        }
        return { body: [] };
      });
      const counts = await fetchBillingAttention(client, CHECKS);
      expect([...counts.entries()]).toEqual([['billing_webhooks', '2']]);
      expect(calls).toHaveLength(3);
    }
  });

  it('propagates 403 and 500 without falling back', async () => {
    for (const status of [403, 500]) {
      const { client, calls } = makeClient(() => ({ status, body: { detail: 'error' } }));
      await expect(fetchBillingAttention(client, CHECKS)).rejects.toMatchObject({ status });
      expect(calls).toEqual(['/api/v1/platform/billing/attention-summary']);
    }
  });
});
