import { Component, type ErrorInfo, type ReactNode } from "react";
import { AlertTriangle, RotateCcw } from "lucide-react";
import { Button } from "@/components/ui/button";

interface Props {
  children: ReactNode;
  /** Short name of the section, e.g. "this page" or "the map". */
  label?: string;
  /** Compact inline fallback (e.g. for a player bar or dashboard card). */
  compact?: boolean;
  /** Changing this key resets a caught error (e.g. current pathname). */
  resetKey?: string;
}

interface State {
  error: Error | null;
}

/**
 * Scoped React error boundary styled purely with design tokens so a single
 * broken page or widget never blanks the whole app shell.
 */
export class ErrorBoundary extends Component<Props, State> {
  state: State = { error: null };

  static getDerivedStateFromError(error: Error): State {
    return { error };
  }

  componentDidCatch(error: Error, info: ErrorInfo): void {
    console.error(`[ErrorBoundary:${this.props.label ?? "section"}]`, error, info.componentStack);
  }

  componentDidUpdate(prevProps: Props): void {
    if (this.state.error && prevProps.resetKey !== this.props.resetKey) {
      this.setState({ error: null });
    }
  }

  private retry = () => this.setState({ error: null });

  render() {
    if (!this.state.error) return this.props.children;
    const label = this.props.label ?? "this section";
    if (this.props.compact) {
      return (
        <div
          role="alert"
          className="glass glass-reading flex items-center justify-between gap-3 rounded-card border border-line bg-surface px-3.5 py-2.5 text-[12.5px] text-foreground"
        >
          <span className="flex items-center gap-2 text-muted-foreground">
            <AlertTriangle className="size-4 shrink-0 text-bad" aria-hidden="true" />
            Couldn&rsquo;t display {label}.
          </span>
          <Button type="button" size="sm" variant="outline" onClick={this.retry}>
            <RotateCcw className="size-3.5" aria-hidden="true" /> Retry
          </Button>
        </div>
      );
    }
    return (
      <div className="mx-auto my-8 max-w-md px-4">
        <div
          role="alert"
          className="glass glass-reading grid gap-3 rounded-card border border-line bg-surface p-6 text-center text-foreground shadow-sm"
        >
          <span className="mx-auto grid size-10 place-items-center rounded-xl bg-bad-soft text-bad">
            <AlertTriangle className="size-5" aria-hidden="true" />
          </span>
          <div className="grid gap-1">
            <h2 className="text-[15px] font-extrabold tracking-[-0.01em]">
              Something went wrong in {label}
            </h2>
            <p className="text-[12.5px] text-muted-foreground">
              The rest of the app is still working. Try reloading this view or navigating elsewhere.
            </p>
          </div>
          <div className="flex justify-center pt-1">
            <Button type="button" size="sm" onClick={this.retry}>
              <RotateCcw className="size-3.5" aria-hidden="true" /> Try again
            </Button>
          </div>
        </div>
      </div>
    );
  }
}
