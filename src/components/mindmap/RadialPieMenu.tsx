import { useEffect, useRef, useState, type KeyboardEvent } from "react";
import { ShoppingBag, User, UserPlus, X } from "lucide-react";
import { Sensitive } from "@/components/brand";
import { cn } from "@/lib/utils";
import {
  PIE_HALF,
  PIE_LABEL_RADIUS,
  PIE_R_INNER,
  PIE_R_OUTER,
  PIE_SIZE,
  annularSectorPath,
  clampPieCenter,
  polarPoint,
} from "./pieGeometry";
import "./RadialPieMenu.css";

export type PieMenuAction = "profile" | "customer" | "recruiting";

export interface RadialPieMenuProps {
  /** Person id associated with the selected map node. */
  personId: string;
  /** Display name of the selected person (masked under <Sensitive>). */
  personName: string;
  /** Screen-space anchor center relative to the canvas wrapper container. */
  anchorX: number;
  anchorY: number;
  /** Available canvas container dimensions for viewport clamping. */
  containerWidth: number;
  containerHeight: number;
  /** Whether Customer/Recruiting pipeline links are available for this person. */
  canOpenPipelines: boolean;
  onAction: (action: PieMenuAction) => void;
  onClose: () => void;
}

interface SectorDef {
  id: PieMenuAction;
  label: string;
  shortTop: string;
  shortBottom?: string;
  startDeg: number;
  endDeg: number;
  midDeg: number;
  icon: typeof User;
}

const SECTORS: SectorDef[] = [
  {
    id: "profile",
    label: "Profile",
    shortTop: "Profile",
    startDeg: -147,
    endDeg: -33,
    midDeg: -90,
    icon: User,
  },
  {
    id: "customer",
    label: "Customer pipeline",
    shortTop: "Customer",
    shortBottom: "pipeline",
    startDeg: -27,
    endDeg: 87,
    midDeg: 30,
    icon: ShoppingBag,
  },
  {
    id: "recruiting",
    label: "Recruiting pipeline",
    shortTop: "Recruiting",
    shortBottom: "pipeline",
    startDeg: 93,
    endDeg: 207,
    midDeg: 150,
    icon: UserPlus,
  },
];

/**
 * Screen-space 3-option radial pie menu for Mindmap nodes (F14).
 * Stays scale-invariant across zoom levels and clamps cleanly inside the viewport.
 */
export function RadialPieMenu({
  personId,
  personName,
  anchorX,
  anchorY,
  containerWidth,
  containerHeight,
  canOpenPipelines,
  onAction,
  onClose,
}: RadialPieMenuProps) {
  const menuRef = useRef<HTMLDivElement>(null);
  const [activeSector, setActiveSector] = useState<PieMenuAction | null>(null);

  const { cx, cy } = clampPieCenter(
    anchorX,
    anchorY,
    containerWidth,
    containerHeight,
    typeof window !== "undefined" ? window.innerWidth : undefined,
    typeof window !== "undefined" ? window.innerHeight : undefined,
  );

  // Dismiss on Escape anywhere
  useEffect(() => {
    const onKey = (e: globalThis.KeyboardEvent) => {
      if (e.key === "Escape") {
        e.preventDefault();
        e.stopPropagation();
        onClose();
      }
    };
    window.addEventListener("keydown", onKey, true);
    return () => window.removeEventListener("keydown", onKey, true);
  }, [onClose]);

  const handleMenuKeyDown = (e: KeyboardEvent<HTMLDivElement>) => {
    const items = Array.from(
      menuRef.current?.querySelectorAll<HTMLButtonElement>('[role="menuitem"]:not(:disabled)') ??
        [],
    );
    if (items.length === 0) return;
    const idx = items.indexOf(document.activeElement as HTMLButtonElement);
    if (e.key === "ArrowRight" || e.key === "ArrowDown") {
      e.preventDefault();
      items[(idx + 1) % items.length]?.focus();
    } else if (e.key === "ArrowLeft" || e.key === "ArrowUp") {
      e.preventDefault();
      items[(idx - 1 + items.length) % items.length]?.focus();
    }
  };

  return (
    <div
      ref={menuRef}
      role="menu"
      aria-label={`Actions for ${personName}`}
      data-person-id={personId}
      data-testid="mindmap-pie-menu"
      onPointerDown={(e) => e.stopPropagation()}
      onWheel={(e) => e.stopPropagation()}
      onKeyDown={handleMenuKeyDown}
      className="radial-pie-root pointer-events-auto absolute z-30 select-none"
      style={{
        width: PIE_SIZE,
        height: PIE_SIZE,
        left: cx - PIE_HALF,
        top: cy - PIE_HALF,
      }}
    >
      {/* Circular frosted backdrop lens behind the 3-sector ring so node text underneath blurs out */}
      <div
        aria-hidden="true"
        className="radial-pie-backdrop pointer-events-none absolute rounded-full"
        style={{
          left: PIE_HALF - PIE_R_OUTER,
          top: PIE_HALF - PIE_R_OUTER,
          width: PIE_R_OUTER * 2,
          height: PIE_R_OUTER * 2,
        }}
      />

      {/* Decorative SVG 3-sector ring */}
      <svg
        width={PIE_SIZE}
        height={PIE_SIZE}
        viewBox={`0 0 ${PIE_SIZE} ${PIE_SIZE}`}
        aria-hidden="true"
        className="pointer-events-none relative block drop-shadow-md"
      >
        {SECTORS.map((s) => {
          const disabled = s.id !== "profile" && !canOpenPipelines;
          return (
            <path
              key={s.id}
              d={annularSectorPath(
                PIE_HALF,
                PIE_HALF,
                PIE_R_INNER,
                PIE_R_OUTER,
                s.startDeg,
                s.endDeg,
              )}
              className="radial-pie-sector"
              data-active={!disabled && activeSector === s.id ? "true" : "false"}
              data-disabled={disabled ? "true" : "false"}
            />
          );
        })}
      </svg>

      {/* Center hub close button */}
      <button
        type="button"
        onClick={onClose}
        aria-label={`Close menu for ${personName}`}
        title={canOpenPipelines ? personName : `${personName} (team pipelines unavailable)`}
        className="radial-pie-hub absolute left-1/2 top-1/2 flex h-11 w-11 -translate-x-1/2 -translate-y-1/2 items-center justify-center rounded-full border text-xs font-medium transition-colors hover:bg-surface-2 focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring"
      >
        <X className="h-4 w-4" aria-hidden="true" />
      </button>

      {/* Interactive radial menuitem buttons */}
      {SECTORS.map((s) => {
        const disabled = s.id !== "profile" && !canOpenPipelines;
        const pos = polarPoint(PIE_HALF, PIE_HALF, PIE_LABEL_RADIUS, s.midDeg);
        const Icon = s.icon;
        return (
          <button
            key={s.id}
            type="button"
            role="menuitem"
            aria-label={s.label}
            aria-disabled={disabled ? "true" : undefined}
            disabled={disabled}
            title={disabled ? `${s.label} is only available for team members` : s.label}
            onMouseEnter={() => setActiveSector(s.id)}
            onMouseLeave={() => setActiveSector(null)}
            onFocus={() => setActiveSector(s.id)}
            onBlur={() => setActiveSector(null)}
            onClick={() => {
              if (disabled) return;
              onAction(s.id);
            }}
            style={{
              left: pos.x,
              top: pos.y,
            }}
            className={cn(
              "absolute flex w-[76px] -translate-x-1/2 -translate-y-1/2 flex-col items-center justify-center gap-0.5 rounded-lg px-1 py-1 text-center leading-tight focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring",
              disabled
                ? "cursor-not-allowed text-muted-foreground opacity-60"
                : "cursor-pointer text-foreground hover:text-primary",
            )}
          >
            <Icon className="h-4 w-4 shrink-0" aria-hidden="true" />
            <span className="text-[11px] font-medium">
              {s.shortTop}
              {s.shortBottom ? (
                <span className="block text-[9px] font-normal text-muted-foreground">
                  {s.shortBottom}
                </span>
              ) : null}
            </span>
          </button>
        );
      })}

      {/* Hidden accessible label span keeping full PII masking semantics if inspected */}
      <span className="sr-only">
        <Sensitive kind="name">{personName}</Sensitive>
      </span>
    </div>
  );
}
