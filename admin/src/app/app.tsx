import { lazy, Suspense, useEffect, useState } from 'react';
import { BrowserRouter, useLocation } from 'react-router-dom';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { commandRecovery } from '@/hooks/command-recovery';
import { CommandRecovery } from '@/components/patterns/command-recovery';
import { Skeleton } from '@/components/ui/skeleton';
import { Toaster } from '@/components/ui/toast';
import { TooltipProvider } from '@/components/ui/tooltip';
import { LoginPage } from '@/features/auth/login-page';
import { SetPasswordPage } from '@/features/auth/set-password-page';
import { ThemeProvider } from '@/hooks/use-theme';
import type { AdminConfig } from './config';
import { ConfigProvider } from './config-context';
import { useSession } from './session';

const AppShell = lazy(() => import('./shell').then((m) => ({ default: m.AppShell })));
const AppRoutes = lazy(() => import('./routes').then((m) => ({ default: m.AppRoutes })));

function ShellFallback() {
  return (
    <div
      aria-busy="true"
      aria-label="Loading console"
      className="flex min-h-dvh flex-col gap-4 p-6"
    >
      <Skeleton className="h-12 w-full" />
      <Skeleton className="h-64 w-full" />
    </div>
  );
}

/**
 * Everything server-derived lives under one QueryClient per session epoch:
 * login, logout, revocation and authority changes discard every cached record
 * and cancel in-flight requests (late responses are rejected by ApiClient).
 */
function SessionScope({ signedIn }: { signedIn: boolean }) {
  const [queryClient] = useState(
    () =>
      new QueryClient({
        defaultOptions: {
          queries: { retry: false, refetchOnWindowFocus: false, staleTime: 5_000 },
          mutations: { retry: false },
        },
      }),
  );
  useEffect(() => {
    commandRecovery(queryClient).activate();
    return () => {
      commandRecovery(queryClient).dispose();
      void queryClient.cancelQueries();
      queryClient.clear();
    };
  }, [queryClient]);
  if (!signedIn) return <SignedOut />;
  return (
    <QueryClientProvider client={queryClient}>
      <Suspense fallback={<ShellFallback />}>
        <AppShell>
          <CommandRecovery />
          <AppRoutes />
        </AppShell>
      </Suspense>
    </QueryClientProvider>
  );
}

/** The sign-in page, or the set-password page a `sandloom admin create --invite` link opens. */
function SignedOut() {
  const location = useLocation();
  if (location.pathname === '/set-password') return <SetPasswordPage fragment={location.hash} />;
  return <LoginPage />;
}

function SessionRoot() {
  const { epoch, session } = useSession();
  return <SessionScope key={epoch} signedIn={session !== undefined} />;
}

export function App({ config }: { config: AdminConfig }) {
  return (
    <ConfigProvider config={config}>
      <ThemeProvider>
        <TooltipProvider delayDuration={300}>
          <BrowserRouter basename={import.meta.env.BASE_URL}>
            <SessionRoot />
          </BrowserRouter>
          <Toaster />
        </TooltipProvider>
      </ThemeProvider>
    </ConfigProvider>
  );
}
