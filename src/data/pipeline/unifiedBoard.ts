/**
 * Unified pipeline board dispatcher (acyclic leaf module).
 *
 * Supports BOTH:
 *  - New unified contract: `usePipelineBoard(board, scope, month?)`
 *  - Legacy recruiting callsite: `usePipelineBoard(scope, month)`
 *
 * Calls `useRecruitingBoard` and `useCustomerBoard` unconditionally with an
 * `enabled` flag so React Rules of Hooks are always satisfied and there are
 * zero circular imports between `pipeline/hooks` and `customerPipeline/hooks`.
 */
import { localDate } from "@/lib/dates";
import type { CustomerBand } from "../customerPipeline/types";
import { useCustomerBoard } from "../customerPipeline/hooks";
import { useRecruitingBoard, type PipelineBoard } from "./hooks";
import { monthOf } from "./rules";
import type { BoardKind, PipelineScope, RecruitingBand } from "./types";

export function usePipelineBoard(
  board: "customer",
  scope: PipelineScope,
  month?: string,
): PipelineBoard<CustomerBand> | null;
export function usePipelineBoard(
  board: "recruiting",
  scope: PipelineScope,
  month?: string,
): PipelineBoard<RecruitingBand> | null;
export function usePipelineBoard(
  board: BoardKind,
  scope: PipelineScope,
  month?: string,
): PipelineBoard<RecruitingBand | CustomerBand> | null;
export function usePipelineBoard(
  scope: PipelineScope,
  month: string,
): PipelineBoard<RecruitingBand> | null;
export function usePipelineBoard(
  first: BoardKind | PipelineScope,
  second: PipelineScope | string,
  third?: string,
): PipelineBoard<RecruitingBand | CustomerBand> | null {
  const isTypedBoard = first === "customer" || first === "recruiting";
  const board: BoardKind = isTypedBoard ? first : "recruiting";
  const scope: PipelineScope = isTypedBoard ? (second as PipelineScope) : (first as PipelineScope);
  const month: string = isTypedBoard ? (third ?? monthOf(localDate())) : (second as string);

  const recruiting = useRecruitingBoard(scope, month, board === "recruiting");
  const customer = useCustomerBoard(scope, month, board === "customer");
  return board === "customer" ? customer : recruiting;
}
