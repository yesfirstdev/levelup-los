/**
 * Your list and the customer pipeline (re-exported from "@/data"). The board
 * reuses the recruiting pipeline's rules and UI with CUSTOMER_BOARD; tables
 * live in ./store (browser storage in the demo; in memory with real accounts).
 */
export * from "./types";
export {
  canEditListOf,
  canOwnList,
  cardBand,
  contactCustomerCards,
  customerBandIndex,
  entryError,
  isCustomerMilestone,
  isSaleBand,
  personToListEntry,
  visibleCustomerContacts,
} from "./rules";
export {
  useCustomerPipelineAccess,
  useCustomerColumns,
  useListOwners,
  useYourList,
  useNotContactedCount,
  useListEntry,
  useListUpline,
  useCustomerBoard,
  useCustomerSummary,
  useCustomerActivity,
  useCustomerFunnel,
  useCustomerConversions,
  useCustomerStepsEditor,
  useDoNotContactIds,
  usePersonKinds,
  type ListOwner,
  type ListRow,
  type YourList,
  type CustomerActivity,
  type CustomerHotspotRow,
  type CustomerRate,
  type CustomerFunnel,
  type CustomerStepsEditorBand,
} from "./hooks";
export {
  addListEntry,
  updateListEntry,
  removeListEntry,
  moveCustomerCard,
  startListEntry,
  addCustomerContact,
  addContactToRecruiting,
  addEntryToRecruiting,
  getListEntry,
  type ListEntryInput,
  type EntryResult,
  type CustomerMoveFailure,
  type CustomerMoveResult,
} from "./mutations";
