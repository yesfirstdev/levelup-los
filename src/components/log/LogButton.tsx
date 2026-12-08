import { Plus } from "lucide-react";
import { Button } from "@/components/ui/button";
import { openLog } from "@/data";

/**
 * Teal "Log" button (desktop). Opens the Log sheet. The app shell shows the
 * one instance, at the far top right (AppShell's DesktopBar); pages don't add their own.
 */
export function LogButton({ className }: { className?: string }) {
  return (
    <Button
      className={className}
      onClick={() => openLog()}
      aria-label="Log learning, a check-in, a contact or a sale"
    >
      <Plus aria-hidden="true" /> Log
    </Button>
  );
}
