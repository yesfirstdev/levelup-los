import { storageKey } from "@/lib/brand";
import { IS_LOCAL_DEMO, IS_SUPABASE } from "@/lib/config";
import {
  Fragment,
  Suspense,
  lazy,
  useEffect,
  useState,
  useSyncExternalStore,
  type ReactNode,
} from "react";
import { Link, useNavigate, useRouterState } from "@tanstack/react-router";
import {
  Bell,
  ChevronsUpDown,
  FileBarChart,
  Info,
  Lock,
  LockOpen,
  LogOut,
  Megaphone,
  MessageCircle,
  MessageSquarePlus,
  Monitor,
  Moon,
  Plus,
  RotateCcw,
  Settings,
  ShieldCheck,
  Sun,
  UserCircle,
  WifiOff,
  X,
  type LucideIcon,
} from "lucide-react";
import {
  DropdownMenu,
  DropdownMenuContent,
  DropdownMenuItem,
  DropdownMenuLabel,
  DropdownMenuRadioGroup,
  DropdownMenuRadioItem,
  DropdownMenuSeparator,
  DropdownMenuTrigger,
} from "@/components/ui/dropdown-menu";
import {
  Sheet,
  SheetContent,
  SheetDescription,
  SheetHeader,
  SheetTitle,
} from "@/components/ui/sheet";
import { ErrorBoundary, Logo, PersonAvatar, Sensitive } from "@/components/brand";
import { LogButton } from "@/components/log/LogButton";
import { startFeedback, useFeedbackFlow } from "@/components/feedback/feedbackFlow";
import { useInviteDialogStore } from "@/modules/invites/inviteDialogStore";
import { usePlayerStore } from "@/modules/library/player/store";
import { cn } from "@/lib/utils";
import { THEME_OPTIONS, useTheme, type ThemePreference } from "@/lib/theme";
import {
  logout,
  openLog,
  roleLabel,
  useActingFor,
  useCurrentUser,
  useEventsAttentionCount,
  useMe,
  useUiStore,
  useUnreadChatsCount,
  useRecordMilestoneHistory,
  useUnreadInboxCount,
} from "@/data";
import { badgeText, useNavAccess } from "./access";
import {
  CATEGORY_TAB,
  NAV_SECTIONS,
  activeCategory,
  appPath,
  itemActive,
  type NavBadge,
  type NavCategory,
  type NavItem,
  type NavLocation,
} from "./nav";
import { ResetDemoDialog } from "./ResetDemoDialog";
import { RouteGuard } from "./RouteGuard";

const LogSheet = lazy(() =>
  import("@/components/log/LogSheet").then((m) => ({ default: m.LogSheet })),
);
const InviteHost = lazy(() =>
  import("@/modules/invites/InviteHost").then((m) => ({ default: m.InviteHost })),
);
const FeedbackDialog = lazy(() =>
  import("@/components/feedback/FeedbackDialog").then((m) => ({ default: m.FeedbackDialog })),
);
const LibraryPlayer = lazy(() =>
  import("@/modules/library/player/LibraryPlayer").then((m) => ({ default: m.LibraryPlayer })),
);

const THEME_ICON: Record<ThemePreference, typeof Sun> = { light: Sun, dark: Moon, auto: Monitor };

/**
 * Logged-in app frame.
 * - lg+ : fixed 212px navy sidebar (logo, grouped nav, user menu), a slim top
 *   bar with the one Log button at the far right (DesktopBar), then the
 *   scrolling main. Pages don't add their own Log button.
 * - <lg : a top bar (logo for Home, Chats, the Inbox, your avatar for More),
 *   main, and the bottom tabs: Personal · Customers · Log FAB · My team · Events.
 *   Tapping a bottom tab with multiple sub-pages opens a compact picker right
 *   above the tab bar instead of stacking sub-nav pills at the top of the page.
 * Renders the global LogSheet and the reset-demo confirmation once, and keeps
 * the growth path's milestone history recorded (MilestoneHistoryRecorder).
 *
 * Pages render inside <main>, which is the scroll container (full height
 * minus the tab bar on phones) and a flex column: the apprentice notice (if
 * shown) sits on top and the page below it. Normal pages just flow and scroll;
 * a full-screen page (the mindmap) uses `flex min-h-0 flex-1 flex-col` to take
 * exactly the space that's left. Pages never set their own h-screen.
 */
export function AppShell({ children }: { children: ReactNode }) {
  const [resetOpen, setResetOpen] = useState(false);
  const [moreOpen, setMoreOpen] = useState(false);
  const pathname = useRouterState({ select: (s) => s.location.pathname });

  return (
    <div className="flex h-dvh flex-col bg-app lg:pl-[212px]">
      <Sidebar onReset={() => setResetOpen(true)} />
      <TopBar onMore={() => setMoreOpen(true)} />
      <DesktopBar />
      <main
        className="relative flex min-h-0 flex-1 flex-col overflow-x-hidden overflow-y-auto lg:pt-0"
        data-scroll-restoration-id="app-main"
        id="main"
      >
        {IS_SUPABASE && <OfflineBanner />}
        <ApprenticeNotice />
        <ErrorBoundary label="this page" resetKey={pathname}>
          <RouteGuard>{children}</RouteGuard>
        </ErrorBoundary>
      </main>
      {/* Library player: one media element for the app, keeps playing across pages. */}
      <LazyLibraryPlayer />
      <TabBar />
      <MoreSheet
        open={moreOpen}
        onOpenChange={setMoreOpen}
        onReset={() => {
          setMoreOpen(false);
          setResetOpen(true);
        }}
      />
      <LazyLogSheet />
      <LazyInviteHost />
      <LazyFeedbackDialog />
      <ResetDemoDialog open={resetOpen} onOpenChange={setResetOpen} />
      <MilestoneHistoryRecorder />
    </div>
  );
}

const subscribeOnline = (cb: () => void) => {
  if (typeof window === "undefined") return () => {};
  window.addEventListener("online", cb);
  window.addEventListener("offline", cb);
  return () => {
    window.removeEventListener("online", cb);
    window.removeEventListener("offline", cb);
  };
};
const getOnline = () => (typeof navigator === "undefined" ? true : navigator.onLine);

function OfflineBanner() {
  const online = useSyncExternalStore(subscribeOnline, getOnline, () => true);
  if (online) return null;
  return (
    <div
      role="status"
      className="flex items-center justify-center gap-2 border-b border-line bg-warn-soft px-4 py-2 text-[12.5px] font-semibold text-amber-strong"
    >
      <WifiOff className="size-3.5 shrink-0" aria-hidden="true" />
      <span>
        You&rsquo;re offline — changes can&rsquo;t be saved until your connection returns.
      </span>
    </div>
  );
}

function LazyLibraryPlayer() {
  const active = usePlayerStore((s) => s.itemId !== null);
  if (!active) return null;
  return (
    <ErrorBoundary label="the media player" compact>
      <Suspense fallback={null}>
        <LibraryPlayer />
      </Suspense>
    </ErrorBoundary>
  );
}

function LazyLogSheet() {
  const open = useUiStore((s) => s.logSheet.open);
  const [mounted, setMounted] = useState(open);
  if (open && !mounted) setMounted(true);
  if (!mounted) return null;
  return (
    <Suspense fallback={null}>
      <LogSheet />
    </Suspense>
  );
}

function LazyInviteHost() {
  const open = useInviteDialogStore((s) => s.request !== null);
  const [mounted, setMounted] = useState(open);
  if (open && !mounted) setMounted(true);
  if (!mounted) return null;
  return (
    <Suspense fallback={null}>
      <InviteHost />
    </Suspense>
  );
}

function LazyFeedbackDialog() {
  const open = useFeedbackFlow().phase === "open";
  const [mounted, setMounted] = useState(open);
  if (open && !mounted) setMounted(true);
  if (!mounted) return null;
  return (
    <Suspense fallback={null}>
      <FeedbackDialog />
    </Suspense>
  );
}

/**
 * Records growth milestone history (First sponsor and the headcount
 * milestones) for you and the team you coach while the data shows it, so a
 * later drop keeps the first-reached date and its unlocks (src/data/growth).
 * Its own component so data changes don't re-render the shell.
 */
function MilestoneHistoryRecorder() {
  useRecordMilestoneHistory();
  return null;
}

/** Live counts for the amber nav badges. */
function useBadgeCounts(): Record<NavBadge, number> {
  const { unlocks } = useNavAccess();
  const chats = useUnreadChatsCount();
  const inbox = useUnreadInboxCount();
  const events = useEventsAttentionCount();
  return {
    chats: unlocks.can.chats ? chats : 0,
    inbox,
    // Ticket and attendance follow-ups are event planning (3/10 and up).
    events: unlocks.can.eventPlanning ? events : 0,
  };
}

const BADGE_LABEL: Record<NavBadge, (n: number) => string> = {
  chats: (n) => `${n} ${n === 1 ? "chat" : "chats"} with unread messages`,
  inbox: (n) => `${n} unread ${n === 1 ? "notification" : "notifications"}`,
  events: (n) => `${n} ${n === 1 ? "person needs" : "people need"} attention for upcoming events`,
};

/** Where the app is, for the nav's active states (see itemActive in ./nav). */
function useNavLocation(): NavLocation {
  const { unlocks } = useNavAccess();
  const pathname = useRouterState({ select: (s) => s.location.pathname });
  const board = useRouterState({
    select: (s) => {
      const b = (s.location.search as { board?: unknown }).board;
      return typeof b === "string" ? b : undefined;
    },
  });
  const cust = useRouterState({
    select: (s) => {
      const c = (s.location.search as { cust?: unknown }).cust;
      return typeof c === "string" ? c : undefined;
    },
  });
  const tab = useRouterState({
    select: (s) => {
      const t = (s.location.search as { tab?: unknown }).tab;
      return typeof t === "string" ? t : undefined;
    },
  });
  const me = useCurrentUser().personId;
  const defaultBoard: "customer" | "recruiting" = unlocks.can.team ? "recruiting" : "customer";
  return { pathname: appPath(pathname), board, cust, tab, defaultBoard, me };
}

/**
 * A nav item's link. The active state comes from itemActive (your profile is
 * My path, not People), so the router's own matching is narrowed to the exact page.
 */
function NavItemLink({
  item,
  me,
  active,
  className,
  title,
  onClick,
  children,
}: {
  item: NavItem;
  me: string;
  active: boolean;
  className?: string;
  title?: string;
  onClick?: () => void;
  children: ReactNode;
}) {
  const common = {
    className,
    title,
    onClick,
    activeOptions: { exact: true },
    "aria-current": active ? ("page" as const) : undefined,
  };
  if (item.profile)
    return (
      <Link to="/people/$id" params={{ id: me }} {...common}>
        {children}
      </Link>
    );
  if (item.pipelineBoard)
    return (
      <Link to="/pipeline" search={{ board: item.pipelineBoard }} {...common}>
        {children}
      </Link>
    );
  if (item.peoplePreset === "customers")
    return (
      <Link to="/people" search={{ cust: "customers", sort: "monthlyAvg" }} {...common}>
        {children}
      </Link>
    );
  return (
    <Link to={item.to} {...common}>
      {children}
    </Link>
  );
}

// ---------------------------------------------------------------------------
// Desktop sidebar
// ---------------------------------------------------------------------------

/** "IBO", "IBO · Maria's deputy · Admin": the line under the person's name. */
function useRoleLine(): ReactNode {
  const user = useCurrentUser();
  const actingFor = useActingFor();
  const parts: ReactNode[] = [roleLabel[user.role]];
  if (actingFor.length)
    parts.push(
      <Fragment key="deputy">
        <Sensitive kind="name">{actingFor.map((p) => p.name.split(" ")[0]).join(" & ")}</Sensitive>
        's deputy
      </Fragment>,
    );
  if (user.admin) parts.push("Admin");
  return parts.flatMap((p, i) => (i ? [" · ", p] : [p]));
}

function Sidebar({ onReset }: { onReset: () => void }) {
  const counts = useBadgeCounts();
  const { unlocks, isCandidate } = useNavAccess();
  const loc = useNavLocation();
  const feedbackBusy = useFeedbackFlow().phase !== "idle";
  const shown = (i: NavItem) => unlocks.can[i.area] || (!isCandidate && !!i.showWhenLocked);
  const base =
    "flex items-center gap-2.5 rounded-lg px-2.5 py-2 text-[13px] font-medium text-sidebar-fg transition-colors hover:bg-sidebar-active hover:text-white focus-visible:outline-2 focus-visible:outline-ring";
  const label =
    "block px-2.5 pb-1 pt-3 text-[10px] font-bold uppercase tracking-[.09em] text-sidebar-fg/80";
  return (
    <nav
      aria-label="Main"
      className="glass glass-dark glass-bar fixed inset-y-0 left-0 z-30 hidden w-[212px] flex-col bg-sidebar px-3 py-[18px] text-sidebar-fg lg:flex"
    >
      <Link to="/" className="mb-3.5 rounded-lg px-2 py-0.5 text-white">
        <Logo wordmark tagline />
      </Link>
      <div className="-mx-1 flex min-h-0 flex-1 flex-col gap-1 overflow-y-auto px-1">
        {NAV_SECTIONS.map((section, si) => {
          const items = section.items.filter(shown);
          if (!items.length) return null;
          const sectionLocked = items.every((i) => !unlocks.can[i.area]);
          return (
            <div key={si} className="grid gap-1" role="group" aria-label={section.label}>
              {section.label && (
                <span className={cn(label, sectionLocked && "opacity-50")}>{section.label}</span>
              )}
              {items.map((item) => {
                const n = item.badge ? counts[item.badge] : 0;
                const active = itemActive(item, loc);
                const locked = !unlocks.can[item.area];
                return (
                  <NavItemLink
                    key={item.label}
                    item={item}
                    me={loc.me}
                    active={active}
                    title={locked ? "Unlocks when you sponsor your first person" : undefined}
                    className={cn(
                      base,
                      active && "bg-sidebar-active font-semibold !text-white",
                      locked && "opacity-50 hover:opacity-75",
                    )}
                  >
                    <item.icon className="size-4 shrink-0" aria-hidden="true" />
                    {item.label}
                    {locked && (
                      <Lock className="ml-auto size-3.5 shrink-0 opacity-80" aria-label="Locked" />
                    )}
                    {!locked && item.badge && n > 0 && (
                      <span
                        className="ml-auto rounded-full bg-amber px-[7px] text-[11px] font-bold leading-[18px] text-on-amber"
                        aria-label={BADGE_LABEL[item.badge](n)}
                      >
                        {badgeText(n)}
                      </span>
                    )}
                  </NavItemLink>
                );
              })}
            </div>
          );
        })}
      </div>
      {unlocks.next && (
        <p className="mx-0.5 my-1.5 flex items-start gap-2 rounded-[10px] bg-sidebar-active px-2.5 py-2 text-[11.5px] leading-snug text-sidebar-fg">
          <LockOpen className="mt-px size-[15px] shrink-0 text-sky" aria-hidden="true" />
          <span>{unlocks.next.text}</span>
        </p>
      )}
      <button
        type="button"
        className={cn(base, "mt-1 w-full disabled:cursor-wait disabled:opacity-60")}
        disabled={feedbackBusy}
        aria-busy={feedbackBusy}
        onClick={() => void startFeedback()}
      >
        <MessageSquarePlus className="size-4 shrink-0" aria-hidden="true" />
        Feedback
      </button>
      <UserMenu onReset={onReset} />
    </nav>
  );
}

function UserMenu({ onReset }: { onReset: () => void }) {
  const user = useCurrentUser();
  const me = useMe();
  const navigate = useNavigate();
  const roleLine = useRoleLine();
  const { preference, setPreference } = useTheme();
  return (
    <DropdownMenu>
      <DropdownMenuTrigger asChild>
        <button
          type="button"
          className="mt-2 flex w-full items-center gap-2.5 rounded-lg border-t border-sidebar-line px-2 pb-1 pt-3 text-left text-[12.5px] text-white hover:bg-sidebar-active focus-visible:outline-2 focus-visible:outline-ring"
          aria-label="Account menu"
        >
          <PersonAvatar
            name={user.name}
            stage={me?.bizClass ?? "ibo"}
            className="ring-1 ring-white/25"
          />
          <span className="min-w-0 flex-1 leading-tight">
            <span className="block truncate font-semibold">
              <Sensitive kind="name">{user.name}</Sensitive>
            </span>
            <span className="block truncate text-[11px] text-sidebar-fg">{roleLine}</span>
          </span>
          <ChevronsUpDown className="size-3.5 text-sidebar-fg" aria-hidden="true" />
        </button>
      </DropdownMenuTrigger>
      <DropdownMenuContent side="top" align="start" className="w-56">
        <DropdownMenuLabel className="text-xs font-normal text-muted-foreground">
          Signed in as <Sensitive kind="name">{user.name}</Sensitive>
        </DropdownMenuLabel>
        <DropdownMenuItem
          onSelect={() => navigate({ to: "/people/$id", params: { id: user.personId } })}
        >
          <UserCircle /> My profile
        </DropdownMenuItem>
        <DropdownMenuItem onSelect={() => navigate({ to: "/settings" })}>
          <Settings /> Settings
        </DropdownMenuItem>
        <DropdownMenuSeparator />
        <DropdownMenuLabel className="text-xs font-normal text-muted-foreground">
          Theme
        </DropdownMenuLabel>
        <DropdownMenuRadioGroup
          value={preference}
          onValueChange={(v) => setPreference(v as ThemePreference)}
        >
          {THEME_OPTIONS.map((o) => {
            const Icon = THEME_ICON[o.value];
            return (
              <DropdownMenuRadioItem key={o.value} value={o.value}>
                <Icon className="mr-2 size-4" /> {o.label}
              </DropdownMenuRadioItem>
            );
          })}
        </DropdownMenuRadioGroup>
        <DropdownMenuSeparator />
        {IS_LOCAL_DEMO && (
          <DropdownMenuItem onSelect={onReset}>
            <RotateCcw /> Reset demo data
          </DropdownMenuItem>
        )}
        <DropdownMenuItem onSelect={() => logout()}>
          <LogOut /> Log out
        </DropdownMenuItem>
      </DropdownMenuContent>
    </DropdownMenu>
  );
}

// ---------------------------------------------------------------------------
// Phone tab bar + More sheet
// ---------------------------------------------------------------------------

/** Tab icon with an optional amber count bubble or subtle lock badge on its top-right corner. */
function TabIcon({
  icon: Icon,
  count = 0,
  locked = false,
}: {
  icon: LucideIcon;
  count?: number;
  locked?: boolean;
}) {
  return (
    <span className="relative inline-block">
      <Icon className="size-5" aria-hidden="true" />
      {count > 0 && (
        <span
          className="absolute -top-1 -right-[9px] grid h-4 min-w-4 place-items-center rounded-full bg-amber px-1 text-[10px] font-extrabold leading-none text-on-amber"
          aria-hidden="true"
        >
          {badgeText(count)}
        </span>
      )}
      {locked && count === 0 && (
        <span
          className="absolute -top-1 -right-[7px] grid size-3.5 place-items-center rounded-full bg-surface-2 text-muted-foreground ring-1 ring-line"
          aria-hidden="true"
        >
          <Lock className="size-2.5" />
        </span>
      )}
    </span>
  );
}

const TAB =
  "grid justify-items-center gap-[3px] whitespace-nowrap rounded-lg py-1 text-[10.5px] font-semibold text-faint focus-visible:outline-2 focus-visible:outline-ring";

/** The round Log button in the middle of the tab bar. */
function LogFab({ onOpen }: { onOpen?: () => void }) {
  return (
    <div className="grid justify-items-center">
      <button
        type="button"
        onClick={() => {
          onOpen?.();
          openLog();
        }}
        aria-label="Log learning, a check-in, a contact or a sale"
        className="-mt-7 grid size-[50px] place-items-center rounded-full bg-primary text-primary-foreground shadow-[0_6px_16px_var(--shadow-tint-primary)] transition-transform active:scale-95 focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-ring"
      >
        <Plus className="size-6" aria-hidden="true" />
      </button>
    </div>
  );
}

const TAB_BAR =
  "glass glass-bar relative z-40 grid shrink-0 items-center border-t border-line bg-surface px-1.5 pt-2 pb-[calc(0.5rem+env(safe-area-inset-bottom))] lg:hidden";

/**
 * Phone tabs: the four sides of the business with the Log button in the
 * middle. Tapping a tab with multiple sub-pages opens a compact picker right
 * above the tab bar so you can choose which sub-page to visit; single-page
 * (or locked) tabs navigate straight through.
 */
function TabBar() {
  const counts = useBadgeCounts();
  const { unlocks, isCandidate } = useNavAccess();
  const loc = useNavLocation();
  const current = activeCategory(loc);
  const routeKey = `${loc.pathname}|${loc.board ?? ""}|${loc.cust ?? ""}|${loc.tab ?? ""}`;
  const [menuState, setMenuState] = useState<{ routeKey: string; category: NavCategory | null }>({
    routeKey,
    category: null,
  });
  const openCategory = menuState.routeKey === routeKey ? menuState.category : null;
  const setOpenCategory = (
    next: NavCategory | null | ((prev: NavCategory | null) => NavCategory | null),
  ) => {
    setMenuState((s) => {
      const prev = s.routeKey === routeKey ? s.category : null;
      return { routeKey, category: typeof next === "function" ? next(prev) : next };
    });
  };

  useEffect(() => {
    if (!openCategory) return;
    const onKey = (e: KeyboardEvent) => {
      if (e.key === "Escape") setMenuState((s) => ({ ...s, category: null }));
    };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, [openCategory]);

  const tabs = NAV_SECTIONS.flatMap((s) => {
    if (!s.category) return [];
    const unlockedItems = s.items.filter((i) => unlocks.can[i.area]);
    if (unlockedItems.length > 0) {
      return [
        {
          category: s.category,
          sectionLabel: s.label ?? CATEGORY_TAB[s.category].label,
          items: unlockedItems,
          locked: false,
        },
      ];
    }
    const lockedFirst = !isCandidate ? s.items.find((i) => i.showWhenLocked) : undefined;
    return lockedFirst
      ? [
          {
            category: s.category,
            sectionLabel: s.label ?? CATEGORY_TAB[s.category].label,
            items: [lockedFirst],
            locked: true,
          },
        ]
      : [];
  });

  const activeMenu = openCategory
    ? (tabs.find((t) => t.category === openCategory && t.items.length > 1) ?? null)
    : null;

  type TabEntry = (typeof tabs)[number];
  const leftTabs: (TabEntry | null)[] = tabs.slice(0, 2);
  const rightTabs: (TabEntry | null)[] = tabs.slice(2, 4);
  while (leftTabs.length < 2) leftTabs.unshift(null);
  while (rightTabs.length < 2) rightTabs.push(null);

  const renderTabCell = (entry: TabEntry | null, key: string) => {
    if (!entry) return <span key={key} aria-hidden="true" />;
    const { category, items, locked } = entry;
    const { label, icon } = CATEGORY_TAB[category];
    const isMenuOpen = activeMenu?.category === category;
    const on = current === category || isMenuOpen;
    const count = category === "events" ? counts.events : 0;

    if (items.length > 1) {
      return (
        <button
          key={category}
          type="button"
          aria-expanded={isMenuOpen}
          aria-haspopup="menu"
          onClick={() => setOpenCategory((prev) => (prev === category ? null : category))}
          className={cn(TAB, on && "!text-primary")}
        >
          <TabIcon icon={icon} count={count} locked={locked} />
          {label}
          {count > 0 && <span className="sr-only">, {BADGE_LABEL.events(count)}</span>}
        </button>
      );
    }

    return (
      <NavItemLink
        key={category}
        item={items[0]}
        me={loc.me}
        active={on}
        onClick={() => setOpenCategory(null)}
        className={cn(TAB, on && "!text-primary", locked && "opacity-50")}
        title={locked ? "Unlocks when you sponsor your first person" : undefined}
      >
        <TabIcon icon={icon} count={count} locked={locked} />
        {label}
        {locked && <span className="sr-only"> (locked)</span>}
        {count > 0 && <span className="sr-only">, {BADGE_LABEL.events(count)}</span>}
      </NavItemLink>
    );
  };

  // Match the 5-column grid slot (0, 1, 3, 4) of the open tab so its popout
  // centers right over the icon while staying inside screen edges on outer slots.
  const activeSlot = activeMenu
    ? (() => {
        const lIdx = leftTabs.findIndex((t) => t?.category === activeMenu.category);
        if (lIdx !== -1) return lIdx;
        const rIdx = rightTabs.findIndex((t) => t?.category === activeMenu.category);
        if (rIdx !== -1) return rIdx + 3;
        return 1;
      })()
    : null;

  const slotPlacement: Record<number, string> = {
    0: "col-start-1 justify-self-start",
    1: "col-start-2 justify-self-center",
    3: "col-start-4 justify-self-center",
    4: "col-start-5 justify-self-end",
  };

  return (
    <div className="relative z-40 shrink-0 lg:hidden">
      {activeMenu && activeSlot !== null && (
        <>
          <div
            aria-hidden="true"
            onClick={() => setOpenCategory(null)}
            style={{
              backdropFilter: "var(--glass-filter)",
              WebkitBackdropFilter: "var(--glass-filter)",
            }}
            className="animate-in fade-in-0 fixed inset-0 z-30 bg-app/55 duration-150"
          />
          <div className="pointer-events-none absolute inset-x-1.5 bottom-full z-50 mb-3 grid grid-cols-5">
            <div
              role="menu"
              aria-label={`${activeMenu.sectionLabel} pages`}
              className={cn(
                "animate-in fade-in-0 slide-in-from-bottom-2 pointer-events-auto flex w-max min-w-[108px] flex-col-reverse gap-1.5 duration-150",
                slotPlacement[activeSlot],
              )}
            >
              {activeMenu.items.map((item) => {
                const active = itemActive(item, loc);
                const n = item.badge ? counts[item.badge] : 0;
                return (
                  <NavItemLink
                    key={item.label}
                    item={item}
                    me={loc.me}
                    active={active}
                    onClick={() => setOpenCategory(null)}
                    className={cn(
                      "glass glass-reading flex items-center justify-center gap-1.5 whitespace-nowrap rounded-xl border px-3 py-2 text-[13px] font-semibold shadow-md transition-colors focus-visible:outline-2 focus-visible:outline-ring",
                      active
                        ? "border-primary/45 bg-primary-soft text-primary-ink"
                        : "border-line bg-surface text-foreground hover:bg-surface-2",
                    )}
                  >
                    <item.icon
                      className={cn(
                        "size-4 shrink-0",
                        active ? "text-primary" : "text-muted-foreground",
                      )}
                      aria-hidden="true"
                    />
                    <span>{item.short ?? item.label}</span>
                    {item.badge && n > 0 && (
                      <span
                        className="rounded-full bg-amber px-1.5 text-[10.5px] font-bold leading-[17px] text-on-amber"
                        aria-label={BADGE_LABEL[item.badge](n)}
                      >
                        {badgeText(n)}
                      </span>
                    )}
                  </NavItemLink>
                );
              })}
            </div>
          </div>
        </>
      )}
      <nav aria-label="Main" className={cn(TAB_BAR, "grid-cols-5")}>
        {leftTabs.map((t, i) => renderTabCell(t, `gap-l${i}`))}
        <LogFab onOpen={() => setOpenCategory(null)} />
        {rightTabs.map((t, i) => renderTabCell(t, `gap-r${i}`))}
      </nav>
    </div>
  );
}

/**
 * Desktop top bar (lg+): the Log button at the far top right, outside every
 * page, so it's in the same place on every page. Phones use the round Log
 * button in the middle of the tab bar instead.
 */
function DesktopBar() {
  return (
    <header className="glass glass-bar relative z-20 hidden h-[52px] shrink-0 items-center justify-end gap-2 border-b border-line bg-surface px-[26px] lg:flex">
      <LogButton />
    </header>
  );
}

/** Phone top bar: the logo (Home), Chats, the Inbox and your avatar (the More sheet). */
function TopBar({ onMore }: { onMore: () => void }) {
  const user = useCurrentUser();
  const me = useMe();
  const counts = useBadgeCounts();
  const { unlocks, canChat } = useNavAccess();
  const icon =
    "grid size-10 place-items-center rounded-full text-muted-foreground hover:bg-surface-2 focus-visible:outline-2 focus-visible:outline-ring";
  const iconOn = { className: "!text-primary bg-primary-soft", "aria-current": "page" as const };
  return (
    <header className="glass glass-bar relative z-20 flex shrink-0 items-center gap-1 border-b border-line bg-surface px-3 pt-safe lg:hidden">
      <Link to="/" aria-label="Home" className="mr-auto rounded-lg py-2 pr-2 text-foreground">
        <Logo wordmark />
      </Link>
      {canChat && (
        <Link to="/chats" className={icon} activeProps={iconOn} aria-label="Chats">
          <TabIcon icon={MessageCircle} count={counts.chats} />
          {counts.chats > 0 && <span className="sr-only">, {BADGE_LABEL.chats(counts.chats)}</span>}
        </Link>
      )}
      {unlocks.can.inbox && (
        <Link to="/inbox" className={icon} activeProps={iconOn} aria-label="Inbox">
          <TabIcon icon={Bell} count={counts.inbox} />
          {counts.inbox > 0 && <span className="sr-only">, {BADGE_LABEL.inbox(counts.inbox)}</span>}
        </Link>
      )}
      <button
        type="button"
        onClick={onMore}
        aria-haspopup="dialog"
        aria-label="More: your profile, reports and settings"
        className="ml-1 rounded-full focus-visible:outline-2 focus-visible:outline-ring"
      >
        <PersonAvatar name={user.name} stage={me?.bizClass ?? "ibo"} />
      </button>
    </header>
  );
}

function MoreSheet({
  open,
  onOpenChange,
  onReset,
}: {
  open: boolean;
  onOpenChange: (o: boolean) => void;
  onReset: () => void;
}) {
  const user = useCurrentUser();
  const me = useMe();
  const roleLine = useRoleLine();
  const { unlocks, canManageTeam } = useNavAccess();
  const feedbackBusy = useFeedbackFlow().phase !== "idle";
  const close = () => onOpenChange(false);
  const row =
    "flex w-full items-center gap-3 rounded-lg px-3 py-2.5 text-left text-sm font-semibold hover:bg-surface-2";
  const rowOn = { className: "bg-primary-soft text-primary-ink" };
  const icon = "size-[18px] text-muted-foreground";
  return (
    <Sheet open={open} onOpenChange={onOpenChange}>
      <SheetContent
        side="bottom"
        className="max-h-[90dvh] overflow-y-auto rounded-t-card px-4 pt-5 pb-[calc(1rem+env(safe-area-inset-bottom))]"
      >
        <SheetHeader className="mb-2 flex-row items-center gap-3 space-y-0 px-1 text-left">
          <PersonAvatar name={user.name} stage={me?.bizClass ?? "ibo"} size="lg" />
          <div>
            <SheetTitle className="text-base font-extrabold">
              <Sensitive kind="name">{user.name}</Sensitive>
            </SheetTitle>
            <SheetDescription className="text-xs">{roleLine}</SheetDescription>
          </div>
        </SheetHeader>
        <div className="grid gap-0.5">
          {unlocks.can.reports && (
            <Link to="/reports" onClick={close} className={row} activeProps={rowOn}>
              <FileBarChart className={icon} aria-hidden="true" />
              Reports
            </Link>
          )}
          {unlocks.can.campaigns && (
            <Link to="/campaigns" onClick={close} className={row} activeProps={rowOn}>
              <Megaphone className={icon} aria-hidden="true" />
              Campaigns
            </Link>
          )}
          <Link
            to="/settings"
            activeOptions={{ exact: true }}
            onClick={close}
            className={row}
            activeProps={rowOn}
          >
            <Settings className={icon} aria-hidden="true" />
            Settings
          </Link>
          {canManageTeam && (
            <Link to="/settings/team" onClick={close} className={row} activeProps={rowOn}>
              <ShieldCheck className={icon} aria-hidden="true" />
              Team settings
            </Link>
          )}
          <Link to="/people/$id" params={{ id: user.personId }} onClick={close} className={row}>
            <UserCircle className={icon} aria-hidden="true" />
            My profile
          </Link>
          <button
            type="button"
            className={cn(row, "disabled:cursor-wait disabled:opacity-60")}
            disabled={feedbackBusy}
            onClick={() => void startFeedback(close)}
          >
            <MessageSquarePlus className={icon} aria-hidden="true" />
            Feedback
          </button>
        </div>
        {unlocks.next && (
          <p className="mx-1 mt-3 flex items-start gap-2 rounded-[10px] bg-primary-soft px-3 py-2.5 text-[12.5px] text-primary-ink">
            <LockOpen className="mt-px size-4 shrink-0" aria-hidden="true" />
            <span>{unlocks.next.text}</span>
          </p>
        )}
        <div className="my-3 border-t border-line" />
        <div className="grid gap-2 px-1">
          <span className="text-xs font-semibold text-muted-foreground">Theme</span>
          <ThemeSwitcher />
        </div>
        <div className="my-3 border-t border-line" />
        <div className="grid gap-0.5 pb-2">
          {IS_LOCAL_DEMO && (
            <button type="button" className={row} onClick={onReset}>
              <RotateCcw className={icon} aria-hidden="true" />
              Reset demo data
            </button>
          )}
          <button
            type="button"
            className={row}
            onClick={() => {
              close();
              logout();
            }}
          >
            <LogOut className={icon} aria-hidden="true" />
            Log out
          </button>
        </div>
      </SheetContent>
    </Sheet>
  );
}

/** Light / Dark / Auto segmented control bound to the saved theme preference. */
export function ThemeSwitcher({ className }: { className?: string }) {
  const { preference, setPreference } = useTheme();
  return (
    <div
      role="group"
      aria-label="Theme"
      className={cn(
        "inline-flex w-fit gap-0.5 rounded-[10px] border border-line bg-surface-2 p-[3px]",
        className,
      )}
    >
      {THEME_OPTIONS.map((o) => {
        const Icon = THEME_ICON[o.value];
        const on = preference === o.value;
        return (
          <button
            key={o.value}
            type="button"
            aria-pressed={on}
            onClick={() => setPreference(o.value)}
            className={cn(
              "inline-flex items-center gap-1.5 rounded-[7px] px-3 py-1.5 text-[12.5px] font-semibold text-muted-foreground",
              on && "bg-surface text-foreground shadow-sm",
            )}
          >
            <Icon className="size-3.5" aria-hidden="true" />
            {o.label}
          </button>
        );
      })}
    </div>
  );
}

// ---------------------------------------------------------------------------
// Apprentice notice
// ---------------------------------------------------------------------------

const NOTICE_KEY = storageKey("apprenticeNoticeDismissed");

function readDismissed(): boolean {
  try {
    return localStorage.getItem(NOTICE_KEY) === "1";
  } catch {
    return false;
  }
}

/** Subtle, dismissible note for apprentices about first-year limits. */
function ApprenticeNotice() {
  const user = useCurrentUser();
  const [dismissed, setDismissed] = useState(readDismissed);
  if (user.role !== "apprentice" || dismissed) return null;
  return (
    <div className="flex shrink-0 items-start gap-2 border-b border-line bg-info-soft px-4 py-2 text-[12px] text-info-ink lg:px-[26px]">
      <Info className="mt-0.5 size-3.5 shrink-0" aria-hidden="true" />
      <p className="flex-1">
        Apprentice account (first contract year): you can't create shared costs or send invoices,
        and team rollups are read-only.
      </p>
      <button
        type="button"
        aria-label="Dismiss"
        className="rounded p-0.5 hover:bg-info-ink/10"
        onClick={() => {
          setDismissed(true);
          try {
            localStorage.setItem(NOTICE_KEY, "1");
          } catch {
            // ignore
          }
        }}
      >
        <X className="size-3.5" aria-hidden="true" />
      </button>
    </div>
  );
}
