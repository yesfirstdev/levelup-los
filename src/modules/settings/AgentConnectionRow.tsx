import { useEffect, useState } from "react";
import { toast } from "sonner";
import { ChevronRight, TriangleAlert } from "lucide-react";
import { Sensitive, ToneChip } from "@/components/brand";
import { Button } from "@/components/ui/button";
import { cn } from "@/lib/utils";
import {
  fetchActivity,
  setAgentConnectionAccess,
  setAgentConnectionDownlineGrant,
  type AgentConnection,
} from "@/data/agents/api";
import {
  ACCESS_LABEL,
  dateTime,
  downlineGrantRemaining,
  DOWNLINE_GRANT_PRESETS,
  entryPersonName,
  isDownlineGrantActive,
  isRefusal,
  relativeTime,
  shortDate,
  toolLabel,
  type AuditEntry,
} from "@/data/agents/rules";
import type { AgentAccess } from "@/data/agents/text";

/**
 * One connected agent: its label (the agent chose it, so it is untrusted and only ever rendered as
 * text), live access selector, time-boxed 4h downline grant, when it connected and was last used,
 * Disconnect; and, expanded, its recent activity.
 */
export function AgentConnectionRow({
  connection: c,
  onUpdated,
  onDisconnect,
}: {
  connection: AgentConnection;
  onUpdated: (connection: AgentConnection) => void;
  onDisconnect: (button: HTMLElement) => void;
}) {
  const [open, setOpen] = useState(false);
  const [savingAccess, setSavingAccess] = useState(false);
  const [savingDownline, setSavingDownline] = useState(false);
  const [now, setNow] = useState(() => Date.now());
  const panel = `agent-activity-${c.id}`;
  const accessSelectId = `agent-access-${c.id}`;

  useEffect(() => {
    if (!c.downlineWriteUntil) return;
    setNow(Date.now());
    const id = setInterval(() => setNow(Date.now()), 30_000);
    return () => clearInterval(id);
  }, [c.downlineWriteUntil]);

  const downlineActive = isDownlineGrantActive(c.downlineWriteUntil, now);
  const downlineRemaining = downlineGrantRemaining(c.downlineWriteUntil, now);

  async function changeAccess(next: AgentAccess) {
    if (next === c.access || savingAccess) return;
    setSavingAccess(true);
    try {
      onUpdated(await setAgentConnectionAccess(c.id, next));
    } catch (e) {
      toast.error(e instanceof Error ? e.message : String(e));
    } finally {
      setSavingAccess(false);
    }
  }

  async function changeDownlineGrant(minutes: number | null) {
    if (savingDownline) return;
    setSavingDownline(true);
    try {
      const updated = await setAgentConnectionDownlineGrant(c.id, minutes);
      setNow(Date.now());
      onUpdated(updated);
    } catch (e) {
      toast.error(e instanceof Error ? e.message : String(e));
    } finally {
      setSavingDownline(false);
    }
  }

  const accessTone = c.access === "delete" ? "bad" : c.access === "write" ? "info" : "neutral";

  return (
    <li className="border-t border-line py-2.5 first:border-t-0 first:pt-0.5">
      <div className="flex items-start gap-2">
        <button
          type="button"
          aria-expanded={open}
          aria-controls={open ? panel : undefined}
          onClick={() => setOpen((o) => !o)}
          className="flex min-w-0 flex-1 cursor-pointer items-start gap-1.5 rounded-md text-left focus-visible:outline-2 focus-visible:outline-ring"
        >
          <ChevronRight
            className={cn(
              "mt-0.5 size-4 shrink-0 text-muted-foreground transition-transform",
              open && "rotate-90",
            )}
            aria-hidden="true"
          />
          <span className="grid min-w-0 flex-1 gap-0.5">
            <span className="flex min-w-0 flex-wrap items-center gap-1.5">
              <span className="min-w-0 truncate text-[13px] font-semibold" title={c.label}>
                {c.label}
              </span>
              <ToneChip tone={accessTone}>{ACCESS_LABEL[c.access]}</ToneChip>
            </span>
            <span className="text-xs text-muted-foreground">
              Connected {shortDate(c.createdAt)} ·{" "}
              {c.lastUsedAt ? `Last used ${relativeTime(c.lastUsedAt)}` : "Never used"}
            </span>
          </span>
        </button>
        <Button
          size="sm"
          variant="outline"
          className="shrink-0"
          onClick={(e) => onDisconnect(e.currentTarget)}
        >
          Disconnect
        </Button>
      </div>

      <div className="mt-2 ml-[22px] grid min-w-0 gap-2">
        <div className="flex min-w-0 flex-wrap items-center gap-2">
          <label htmlFor={accessSelectId} className="text-xs font-medium text-muted-foreground">
            Access level
          </label>
          <select
            id={accessSelectId}
            aria-label={`Access level for ${c.label}`}
            value={c.access}
            disabled={savingAccess}
            onChange={(e) => void changeAccess(e.target.value as AgentAccess)}
            className="h-7 max-w-full rounded-md border border-line bg-surface px-2 text-xs font-medium text-foreground focus-visible:outline-2 focus-visible:outline-ring disabled:opacity-50"
          >
            <option value="read">Read only</option>
            <option value="write">Read &amp; change</option>
            <option value="delete">Read, change &amp; delete</option>
          </select>
        </div>

        <div
          role="group"
          aria-label={`Downline writes for ${c.label}`}
          className="flex min-w-0 flex-wrap items-center gap-1.5 rounded-md border border-line bg-surface-2 px-2.5 py-1.5"
        >
          <span className="text-xs font-medium text-foreground">Downline writes:</span>
          {downlineActive && downlineRemaining ? (
            <ToneChip tone="warn">{`Active · ${downlineRemaining}`}</ToneChip>
          ) : (
            <span className="text-xs text-muted-foreground">Off</span>
          )}
          <div className="flex flex-wrap items-center gap-1">
            {DOWNLINE_GRANT_PRESETS.filter((p) => p.minutes !== null).map((p) => (
              <button
                key={p.minutes}
                type="button"
                disabled={savingDownline}
                onClick={() => void changeDownlineGrant(p.minutes)}
                className="cursor-pointer rounded border border-line bg-surface px-2 py-0.5 text-[11.5px] font-medium text-foreground transition-colors hover:bg-surface-2 focus-visible:outline-2 focus-visible:outline-ring disabled:cursor-not-allowed disabled:opacity-50"
              >
                {p.label}
              </button>
            ))}
            {downlineActive && (
              <button
                type="button"
                disabled={savingDownline}
                onClick={() => void changeDownlineGrant(null)}
                className="cursor-pointer rounded border border-line bg-surface px-2 py-0.5 text-[11.5px] font-medium text-bad transition-colors hover:bg-bad-soft focus-visible:outline-2 focus-visible:outline-ring disabled:cursor-not-allowed disabled:opacity-50"
              >
                Turn off
              </button>
            )}
          </div>
        </div>
      </div>

      {open && <AgentActivity id={panel} connectionId={c.id} />}
    </li>
  );
}

/** The 20 newest calls of one agent, loaded when the row is expanded. */
function AgentActivity({ id, connectionId }: { id: string; connectionId: string }) {
  const [entries, setEntries] = useState<AuditEntry[] | null>(null);
  useEffect(() => {
    let live = true;
    fetchActivity(connectionId).then(
      (rows) => live && setEntries(rows),
      (e) => {
        if (!live) return;
        toast.error(e instanceof Error ? e.message : String(e));
        setEntries([]);
      },
    );
    return () => {
      live = false;
    };
  }, [connectionId]);
  if (!entries?.length) return <div id={id} aria-busy={!entries} />;
  return (
    <ul id={id} aria-label="Activity" className="mt-2 ml-[22px] grid gap-2">
      {entries.map((e) => {
        const name = entryPersonName(e);
        const refused = isRefusal(e.result);
        return (
          <li key={e.id} className="grid min-w-0 gap-0.5 rounded-lg bg-surface-2 px-2.5 py-2">
            <div className="flex min-w-0 items-baseline justify-between gap-2">
              <p className="min-w-0 truncate text-[12.5px] font-semibold">
                {toolLabel(e.tool)}
                {name && (
                  <>
                    {" · "}
                    <Sensitive kind="name" className="font-normal">
                      {name}
                    </Sensitive>
                  </>
                )}
              </p>
              <time dateTime={e.at} className="shrink-0 text-[11.5px] text-muted-foreground">
                {dateTime(e.at)}
              </time>
            </div>
            <p
              className={cn(
                "flex items-start gap-1 break-words text-xs",
                refused ? "font-semibold text-bad" : "text-muted-foreground",
              )}
              title={e.result}
            >
              {refused && <TriangleAlert className="mt-px size-3.5 shrink-0" aria-hidden="true" />}
              <span className="min-w-0 line-clamp-2">{e.result}</span>
            </p>
          </li>
        );
      })}
    </ul>
  );
}
