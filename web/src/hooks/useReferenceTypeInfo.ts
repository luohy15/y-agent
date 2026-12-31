import { useEffect, useSyncExternalStore } from "react";
import {
  fetchReferenceTypes,
  getReferenceTypesSnapshot,
  subscribeReferenceTypes,
  type ReferenceTypeInfo,
} from "../utils/referenceSearch";

/** Resolve one registered reference type from the shared `/api/reference/types`
 * cache (todo 5250). `load` triggers the first fetch only when asked, so inert
 * public/read-only chips send no request. */
export function useReferenceTypeInfo(
  entityType: string | null | undefined,
  load = true,
): ReferenceTypeInfo | null {
  const types = useSyncExternalStore(
    subscribeReferenceTypes,
    getReferenceTypesSnapshot,
    () => null,
  );
  useEffect(() => {
    if (load && !types) fetchReferenceTypes().catch(() => {});
  }, [load, types]);
  if (!entityType) return null;
  return types?.find((info) => info.entity_type === entityType) ?? null;
}
