import { useEffect, useState, type FormEvent } from "react";
import { Link } from "@tanstack/react-router";
import { useQuery } from "@tanstack/react-query";
import {
  Check,
  CloudOff,
  FlaskConical,
  KeyRound,
  Link2Off,
  Loader2,
  LogOut,
  Mail,
  RefreshCw,
  ShieldAlert,
  ShieldCheck,
} from "lucide-react";
import { brand } from "@/brand/brand";
import { PersonAvatar, Sensitive } from "@/components/brand";
import { Button, buttonVariants } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import { useSession } from "@/data";
import {
  approveOAuthRequest,
  CONNECTOR_URL,
  fetchAgentAccess,
  fetchOAuthClient,
  MCP_URL,
} from "@/data/agents/api";
import {
  buildAuthorizeRedirect,
  defaultAccessFromScope,
  displayRedirectHost,
  isRegisteredRedirectUri,
  parseOAuthAuthorizeSearch,
  resourceMatchesMcp,
  type OAuthAuthorizeParams,
} from "@/data/agents/oauth";
import type { AgentAccess } from "@/data/agents/text";
import { IS_SUPABASE } from "@/lib/config";
import { sensitive } from "@/lib/sensitive";
import { cn } from "@/lib/utils";
import { looksLikeEmail } from "@/modules/invites/rules";
import { AccountErrorScreen, NoTeamScreen } from "@/modules/login/AccountScreens";
import {
  clearPendingOAuth,
  rememberPendingOAuth,
  sendSignInLink,
  signInWithPassword,
  signOut,
  useAccount,
  useAuthStatus,
} from "@/modules/login/auth";
import {
  AuthHeading,
  AuthLayout,
  AuthLoading,
  FormError,
  StatusIcon,
} from "@/modules/login/AuthLayout";
import { ROLE_STAGE } from "@/modules/login/demoRoles";
import { SentPanel } from "@/modules/login/SentPanel";

/**
 * `/oauth/authorize`: browser consent screen for OAuth 2.1 AI clients (Claude, ChatGPT, CLI/desktop
 * MCP clients). Validates client + redirect_uri before ever redirecting, lets the signed-in person
 * pick Read, change & delete, Read & change, or Read only, creates a 10-minute single-use code via
 * `create_agent_oauth_code()`, and redirects back with `code`, `state` and `iss`.
 */
export function OAuthAuthorizePage({ search }: { search: Record<string, unknown> }) {
  if (!IS_SUPABASE) return <LocalModeAuthorize />;
  const parsed = parseOAuthAuthorizeSearch(search);
  if (!parsed.ok) return <InvalidRequest message={parsed.error} />;
  if (!resourceMatchesMcp(MCP_URL, parsed.params.resource)) {
    return (
      <InvalidRequest message="This app asked for a different server address than this CRM." />
    );
  }
  return <RemoteOAuthAuthorize params={parsed.params} />;
}

function RemoteOAuthAuthorize({ params }: { params: OAuthAuthorizeParams }) {
  const status = useAuthStatus();

  if (status === "loading") return <AuthLoading label="Checking your sign-in…" />;
  if (status === "signedOut") {
    return (
      <AuthLayout
        headline="Sign in to connect an AI agent."
        blurb={`Sign in to your ${brand.name} account first, then choose what access to allow.`}
      >
        <OAuthSignInForm />
      </AuthLayout>
    );
  }
  if (status === "noTeam") return <NoTeamScreen />;
  if (status === "error") return <AccountErrorScreen />;

  return <ConsentScreen params={params} />;
}

function ConsentScreen({ params }: { params: OAuthAuthorizeParams }) {
  const user = useSession();
  const account = useAccount();
  const [access, setAccess] = useState<AgentAccess>(() => defaultAccessFromScope(params.scope));
  const [submitting, setSubmitting] = useState(false);
  const [submitError, setSubmitError] = useState<string | null>(null);

  useEffect(() => {
    clearPendingOAuth();
  }, []);

  const query = useQuery({
    queryKey: ["agent-oauth-authorize", params.clientId, user?.personId],
    queryFn: async () => {
      const [client, agentAccess] = await Promise.all([
        fetchOAuthClient(params.clientId),
        fetchAgentAccess(),
      ]);
      return { client, agentAccess };
    },
    retry: 1,
    staleTime: 15_000,
  });

  if (query.isPending) return <AuthLoading label="Loading connection request…" />;

  if (query.isError) {
    const msg = query.error instanceof Error ? query.error.message : "Could not load this request.";
    if (msg === "No such client") {
      return (
        <InvalidRequest message="This app is no longer registered. Start the connection again from your AI app." />
      );
    }
    return (
      <AuthLayout>
        <StatusIcon icon={CloudOff} tone="warn" />
        <AuthHeading title="We couldn't open this request">
          <p>{msg}</p>
        </AuthHeading>
        <div>
          <Button variant="outline" onClick={() => void query.refetch()}>
            <RefreshCw aria-hidden="true" /> Try again
          </Button>
        </div>
      </AuthLayout>
    );
  }

  const { client, agentAccess } = query.data;
  // Never redirect to an unverified redirect_uri.
  if (!isRegisteredRedirectUri(client.redirectUris, params.redirectUri)) {
    return (
      <InvalidRequest message="This app's callback address does not match its registration." />
    );
  }

  const host = displayRedirectHost(params.redirectUri);

  function deny(reason = "The user denied the request.") {
    clearPendingOAuth();
    window.location.assign(
      buildAuthorizeRedirect(params.redirectUri, {
        error: "access_denied",
        error_description: reason,
        state: params.state,
        iss: CONNECTOR_URL,
      }),
    );
  }

  async function allow() {
    if (submitting) return;
    setSubmitting(true);
    setSubmitError(null);
    try {
      const issued = await approveOAuthRequest({
        clientId: params.clientId,
        redirectUri: params.redirectUri,
        codeChallenge: params.codeChallenge,
        codeChallengeMethod: params.codeChallengeMethod,
        access,
        resource: params.resource,
      });
      clearPendingOAuth();
      window.location.assign(
        buildAuthorizeRedirect(params.redirectUri, {
          code: issued.code,
          state: params.state,
          iss: CONNECTOR_URL,
        }),
      );
    } catch (e) {
      setSubmitError(e instanceof Error ? e.message : "Could not approve access.");
      setSubmitting(false);
    }
  }

  if (!agentAccess.allowed) {
    const reasonText =
      agentAccess.reason === "no_person"
        ? "This login is not attached to a person record in a team."
        : agentAccess.reason === "not_registered"
          ? "Only registered team members (apprentices and IBOs) and the team's leader can use an agent."
          : agentAccess.reason === "switched_off"
            ? "AI agents are switched off for this team."
            : "AI agents are not available for this login.";
    return (
      <AuthLayout>
        <StatusIcon icon={ShieldAlert} tone="warn" />
        <AuthHeading title="AI agents aren't available for this account">
          <p>{reasonText}</p>
        </AuthHeading>
        <div className="flex flex-wrap gap-2.5">
          <Button
            variant="outline"
            onClick={() => deny("AI agents are not available for this login.")}
          >
            Cancel
          </Button>
          <Link to="/" className={buttonVariants({ variant: "ghost" })}>
            Go to {brand.name}
          </Link>
        </div>
      </AuthLayout>
    );
  }

  return (
    <AuthLayout
      headline={`Connect ${client.clientName} to ${brand.name}.`}
      blurb="You control what this agent can do and can disconnect it at any time in Settings."
    >
      <StatusIcon icon={ShieldCheck} tone="primary" />
      <AuthHeading title={`Allow ${client.clientName} to connect?`}>
        <p>
          You'll be sent back to <span className="font-semibold text-foreground">{host}</span>.
          Downline writes stay off unless turned on in Settings for up to 4 hours.
        </p>
      </AuthHeading>

      {user && (
        <div className="flex items-center justify-between gap-3 rounded-card border border-line bg-surface px-4 py-3">
          <div className="flex min-w-0 items-center gap-3">
            <PersonAvatar name={user.name} stage={ROLE_STAGE[user.role]} size="md" />
            <div className="min-w-0 text-[13px]">
              <div className="truncate font-bold text-foreground">
                <Sensitive kind="name">{user.name}</Sensitive>
              </div>
              {account?.workspaceName && (
                <div className="truncate text-muted-foreground">{account.workspaceName}</div>
              )}
            </div>
          </div>
          <Button
            type="button"
            variant="ghost"
            size="sm"
            disabled={submitting}
            onClick={() => void signOut()}
          >
            <LogOut className="size-3.5" aria-hidden="true" /> Switch
          </Button>
        </div>
      )}

      <fieldset className="grid gap-2.5" disabled={submitting}>
        <legend className="mb-1 text-[13px] font-semibold text-foreground">Access level</legend>
        <AccessOption
          selected={access === "write"}
          title="Read & change"
          description="Read your visible CRM data and add or update prospects, customers, sales, events, tasks, notes and check-ins."
          onSelect={() => setAccess("write")}
        />
        <AccessOption
          selected={access === "delete"}
          title="Read, change & delete"
          description="Everything in Read & change, plus archiving contacts, deleting tasks, notes, sales, events and learning, and undoing recent moves."
          onSelect={() => setAccess("delete")}
        />
        <AccessOption
          selected={access === "read"}
          title="Read only"
          description="Read your visible CRM data and team info only; cannot add, change or delete anything."
          onSelect={() => setAccess("read")}
        />
      </fieldset>

      <FormError>{submitError}</FormError>

      <div className="flex flex-wrap items-center gap-2.5">
        <Button
          type="button"
          size="lg"
          className="flex-1"
          disabled={submitting}
          onClick={() => void allow()}
        >
          {submitting ? (
            <Loader2 className="animate-spin" aria-hidden="true" />
          ) : (
            <Check aria-hidden="true" />
          )}
          Allow
        </Button>
        <Button
          type="button"
          size="lg"
          variant="outline"
          disabled={submitting}
          onClick={() => deny()}
        >
          Deny
        </Button>
      </div>
    </AuthLayout>
  );
}

function AccessOption({
  selected,
  title,
  description,
  onSelect,
}: {
  selected: boolean;
  title: string;
  description: string;
  onSelect: () => void;
}) {
  return (
    <button
      type="button"
      role="radio"
      aria-checked={selected}
      onClick={onSelect}
      className={cn(
        "grid gap-1 rounded-card border px-4 py-3 text-left transition-colors focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-ring",
        selected
          ? "border-primary bg-primary-soft/40"
          : "border-line bg-surface hover:border-primary/50 hover:bg-surface-2",
      )}
    >
      <span className="flex items-center justify-between gap-2 text-sm font-bold text-foreground">
        {title}
        {selected && <Check className="size-4 shrink-0 text-primary-ink" aria-hidden="true" />}
      </span>
      <span className="text-[12.5px] leading-snug text-muted-foreground">{description}</span>
    </button>
  );
}

function OAuthSignInForm() {
  const [mode, setMode] = useState<"link" | "password">("password");
  const [email, setEmail] = useState("");
  const [password, setPassword] = useState("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [sent, setSent] = useState(false);

  async function submit(e: FormEvent) {
    e.preventDefault();
    if (!looksLikeEmail(email)) {
      setError("Enter your email address.");
      return;
    }
    if (mode === "password" && !password) {
      setError("Enter your password.");
      return;
    }
    setBusy(true);
    setError(null);
    try {
      if (mode === "link") {
        rememberPendingOAuth(window.location.search);
        const err = await sendSignInLink(email, { next: "oauth" });
        if (err) {
          clearPendingOAuth();
          setError(err);
        } else {
          setSent(true);
        }
      } else {
        const err = await signInWithPassword(email, password);
        if (err) setError(err);
      }
    } finally {
      setBusy(false);
    }
  }

  if (sent) {
    return (
      <SentPanel
        email={email.trim()}
        kind="signin"
        onBack={() => {
          setSent(false);
          setMode("link");
        }}
      />
    );
  }

  return (
    <>
      <AuthHeading title="Sign in to continue">
        <p>
          {mode === "password"
            ? "Sign in with your email and password to approve this connection."
            : "We'll email you a sign-in link and bring you right back to approve this connection."}
        </p>
      </AuthHeading>

      <form className="grid gap-4" onSubmit={submit} noValidate>
        <div className="grid gap-1.5">
          <Label htmlFor="oauth-signin-email">Email</Label>
          <Input
            id="oauth-signin-email"
            type="email"
            inputMode="email"
            autoComplete="email"
            autoFocus
            required
            {...sensitive("email")}
            value={email}
            onChange={(e) => setEmail(e.target.value)}
            placeholder="you@example.com"
          />
        </div>

        {mode === "password" && (
          <div className="grid gap-1.5">
            <Label htmlFor="oauth-signin-password">Password</Label>
            <Input
              id="oauth-signin-password"
              type="password"
              autoComplete="current-password"
              required
              value={password}
              onChange={(e) => setPassword(e.target.value)}
            />
          </div>
        )}

        <FormError>{error}</FormError>

        <Button type="submit" size="lg" disabled={busy} className="w-full">
          {busy ? (
            <Loader2 className="animate-spin" aria-hidden="true" />
          ) : mode === "password" ? (
            <KeyRound aria-hidden="true" />
          ) : (
            <Mail aria-hidden="true" />
          )}
          {mode === "password" ? "Sign in" : "Email me a sign-in link"}
        </Button>

        <div className="flex justify-center text-[13px]">
          <button
            type="button"
            onClick={() => {
              setMode(mode === "password" ? "link" : "password");
              setError(null);
            }}
            className="rounded-sm font-semibold text-primary-ink underline-offset-2 hover:underline focus-visible:outline-2 focus-visible:outline-ring"
          >
            {mode === "password" ? "Email me a sign-in link instead" : "Use a password instead"}
          </button>
        </div>
      </form>
    </>
  );
}

function InvalidRequest({ message }: { message: string }) {
  return (
    <AuthLayout>
      <StatusIcon icon={Link2Off} tone="bad" />
      <AuthHeading title="This connection request isn't valid">
        <p>{message}</p>
      </AuthHeading>
      <div>
        <Link to="/" className={buttonVariants({ variant: "outline" })}>
          Go to {brand.name}
        </Link>
      </div>
    </AuthLayout>
  );
}

function LocalModeAuthorize() {
  return (
    <AuthLayout>
      <StatusIcon icon={FlaskConical} tone="info" />
      <AuthHeading title="AI agent connections need a hosted team">
        <p>
          This sandbox demo runs only in your browser and has no server for external AI agents to
          connect to.
        </p>
      </AuthHeading>
      <div>
        <Link to="/" className={buttonVariants({ variant: "outline" })}>
          Go to {brand.name}
        </Link>
      </div>
    </AuthLayout>
  );
}
