// Display-only detection for the machine markers the harness writes into a chat
// message (`storage.service.chat.maybe_append_handoff_reminder`,
// `storage.service.chat.build_handoff_dispatch`). Detection reads the stored
// string and never rewrites it: the bytes the model received stay exactly as
// stored, only the presentation splits them into a tip plus the user's own text.
//
// Three stored shapes are recognised:
//   - leading reminder: `marker line`, one blank line, then the body;
//   - handoff turn: the whole multi-line dispatch, which carries no user text;
//   - legacy trailing reminder: body, blank line, then one reminder line running
//     to the end of the message (the pre-Dec append shape that
//     `storage.service.english_correction._strip_handoff_reminder` strips).
// Anything else returns no markers and the content unchanged, so wording drift
// degrades to rendering the raw text instead of hiding it.

export const HANDOFF_MARKER_TOKENS = {
  reminder: "[context-handoff-reminder]",
  turn: "[context-handoff-turn]",
} as const;

export type HandoffMarkerKind = keyof typeof HANDOFF_MARKER_TOKENS;

export interface HandoffMarker {
  kind: HandoffMarkerKind;
  /** Everything after the marker token in its stored block, kept verbatim. */
  detail: string;
}

export interface HandoffSplit {
  markers: HandoffMarker[];
  cleanContent: string;
}

function markerKindAtStart(content: string): HandoffMarkerKind | null {
  if (content.startsWith(HANDOFF_MARKER_TOKENS.reminder)) return "reminder";
  if (content.startsWith(HANDOFF_MARKER_TOKENS.turn)) return "turn";
  return null;
}

export function splitHandoffMarkers(content: string): HandoffSplit {
  const markers: HandoffMarker[] = [];
  let rest = content;
  for (;;) {
    const kind = markerKindAtStart(rest);
    if (!kind) break;
    const token = HANDOFF_MARKER_TOKENS[kind];
    if (kind === "turn") {
      // The handoff turn is one whole machine dispatch (state, the record
      // reminder, the per-role commands) and nothing user-written follows it,
      // so it owns the rest of the message and its full text stays reachable
      // in the tip's expanded detail.
      markers.push({ kind, detail: rest.slice(token.length) });
      rest = "";
      break;
    }
    const newline = rest.indexOf("\n");
    const lineEnd = newline < 0 ? rest.length : newline;
    const next = newline < 0 ? "" : rest.slice(newline + 1);
    if (!next.startsWith("\n")) {
      // A reminder without its blank line is not the stored shape: leave the
      // whole remaining block alone rather than guess where the body starts.
      break;
    }
    markers.push({ kind, detail: rest.slice(token.length, lineEnd) });
    rest = next.slice(1);
  }
  const trailingAnchor = "\n\n" + HANDOFF_MARKER_TOKENS.reminder;
  const trailingAt = rest.lastIndexOf(trailingAnchor);
  if (trailingAt >= 0) {
    markers.push({ kind: "reminder", detail: rest.slice(trailingAt + trailingAnchor.length) });
    rest = rest.slice(0, trailingAt);
  }
  return { markers, cleanContent: rest };
}
