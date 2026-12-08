export {
  DEFAULT_UPLINE_PRIVACY,
  type ContactsAccess,
  type RecruitingAccess,
  type SalesAccess,
  type UplinePrivacy,
  type UplinePrivacyData,
  type UplinePrivacyPatch,
} from "./types";
export {
  canArchiveContactFor,
  canEditContactFor,
  canEditRecruitingFor,
  canSeeContactFor,
  canSeeRecruitingFor,
  canViewDetailedSalesFor,
  privacyFor,
  toPrivacyMap,
} from "./rules";
export { getUplinePrivacyMap, useMyUplinePrivacy, useUplinePrivacyMap } from "./hooks";
export { setMyUplinePrivacy } from "./mutations";
