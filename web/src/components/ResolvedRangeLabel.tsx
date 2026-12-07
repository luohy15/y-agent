import {
  formatResolvedDateRange,
  formatResolvedInstantRange,
  type FormatResolvedRangeOptions,
  type ResolvedDateRange,
  type ResolvedInstantRange,
} from "../utils/resolvedRange";
import { dateLocale, useI18n } from "../i18n";

export type ResolvedRangeLabelProps = FormatResolvedRangeOptions & {
  range?: ResolvedDateRange | null;
  instantRange?: ResolvedInstantRange | null;
  className?: string;
};

export default function ResolvedRangeLabel({
  range,
  instantRange,
  className,
  zone,
  zoneTitle,
  locale,
}: ResolvedRangeLabelProps) {
  const { language } = useI18n();
  // The account language is the default range locale (contract v37); an
  // explicit `locale` prop still wins for callers that need a fixed one.
  const resolvedLocale = locale ?? dateLocale(language);
  const formatted = instantRange
    ? formatResolvedInstantRange(instantRange, { zone, zoneTitle, locale: resolvedLocale })
    : formatResolvedDateRange(range, { zone, zoneTitle, locale: resolvedLocale });
  if (!formatted) return null;
  return (
    <span
      className={className ?? "text-[10px] text-sol-base01"}
      title={formatted.title}
    >
      {formatted.text}
    </span>
  );
}
