/**
 * Brand-neutral components (the brand itself lives in src/brand). Styled only with design tokens (see the
 * reference at the top of src/styles.css). Live examples: /styleguide.
 */
export { Logo, LogoMark } from "./Logo";
export { StageChip, PersonTypeChip, ReferralSourceMark, ToneChip, PersonAvatar } from "./chips";
export {
  PageHeader,
  SectionCard,
  StatStrip,
  StatTile,
  EmptyState,
  type LinkTarget,
} from "./layout";
export { SegmentedBar, ProgressRing, DateBadge } from "./progress";
export { ActionRow } from "./ActionRow";
export { Breadcrumbs, type Crumb } from "./Breadcrumbs";
export { PhoneInput } from "./PhoneInput";
export { Sensitive } from "./Sensitive";
export { ErrorBoundary } from "./ErrorBoundary";
export { RatingPicker, RatingChip } from "./rating";
export { TierBadge, TierPicker, LIST_TIERS, LIST_TIER_LABEL, LIST_TIER_HINT } from "./tier";
export {
  STAGE_LABEL,
  STAGE_CHIP_CLASS,
  STAGE_SOLID_CLASS,
  PERSON_TYPE_CHIP_CLASS,
  PERSON_TYPE_SOLID_CLASS,
  TONE_CLASS,
  initials,
  type Tone,
  type IconTone,
} from "./stage";
export { useMediaQuery, useIsDesktop } from "@/hooks/use-media-query";
