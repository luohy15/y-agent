import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import CodeMirror from "@uiw/react-codemirror";
import type { Extension } from "@codemirror/state";
import { EditorState } from "@codemirror/state";
import { EditorView, lineNumbers, highlightActiveLine, highlightActiveLineGutter, keymap } from "@codemirror/view";
import { history, defaultKeymap, historyKeymap } from "@codemirror/commands";
import { search, searchKeymap } from "@codemirror/search";
import { getCodeEditorThemeExtensions, isDark } from "./codeEditorTheme";
import { loadLanguage, getCachedLanguage, resolveLangKey } from "./codeEditorLangs";

// Survives a remount (e.g. the detail view swapping the editor for a preview)
// so a request object the consumer still holds is never applied a second time.
const appliedInsertRequests = new WeakSet<object>();

interface CodeEditorProps {
  value: string;
  onChange: (value: string) => void;
  filePath: string;
  onSave?: (filePath: string) => void;
  readOnly?: boolean;
  className?: string;
  initialLine?: number;
  onInitialLineApplied?: () => void;
  insertRequest?: { id: number; text: string };
}

export default function CodeEditor({
  value,
  onChange,
  filePath,
  onSave,
  readOnly = false,
  className,
  initialLine,
  onInitialLineApplied,
  insertRequest,
}: CodeEditorProps) {
  const langKey = useMemo(() => resolveLangKey(filePath), [filePath]);
  const [langExtension, setLangExtension] = useState<Extension | null>(
    () => getCachedLanguage(langKey) ?? null,
  );
  // Track data-theme so editor chrome/syntax switch without reload;
  // the MutationObserver below covers applyTheme's dataset writes.
  const [dark, setDark] = useState(() => isDark());

  const onSaveRef = useRef(onSave);
  const editorViewRef = useRef<EditorView | null>(null);
  const insertRequestRef = useRef(insertRequest);
  const lastInsertIdRef = useRef<number | null>(null);

  const applyInsertRequest = useCallback((request: { id: number; text: string } | undefined) => {
    const view = editorViewRef.current;
    if (!view || !request) return;
    if (lastInsertIdRef.current === request.id || appliedInsertRequests.has(request)) return;
    lastInsertIdRef.current = request.id;
    appliedInsertRequests.add(request);
    const { from, to } = view.state.selection.main;
    view.dispatch({
      changes: { from, to, insert: request.text },
      selection: { anchor: from + request.text.length },
      scrollIntoView: true,
    });
    view.focus();
  }, []);

  const jumpToLine = useCallback((line: number | undefined) => {
    const view = editorViewRef.current;
    if (!view || !line) return;
    const targetLine = Math.min(line, view.state.doc.lines);
    const lineInfo = view.state.doc.line(targetLine);
    view.dispatch({
      selection: { anchor: lineInfo.from },
      effects: EditorView.scrollIntoView(lineInfo.from, { y: "center" }),
    });
    view.focus();
    onInitialLineApplied?.();
  }, [onInitialLineApplied]);
  useEffect(() => {
    onSaveRef.current = onSave;
  }, [onSave]);

  useEffect(() => {
    jumpToLine(initialLine);
  }, [initialLine, value, jumpToLine]);

  useEffect(() => {
    insertRequestRef.current = insertRequest;
    applyInsertRequest(insertRequest);
  }, [insertRequest, applyInsertRequest]);

  useEffect(() => {
    const root = document.documentElement;
    const sync = () => setDark(isDark(root.dataset.theme));
    sync();
    const obs = new MutationObserver(sync);
    obs.observe(root, { attributes: true, attributeFilter: ["data-theme"] });
    return () => obs.disconnect();
  }, []);

  useEffect(() => {
    let cancelled = false;
    const cached = getCachedLanguage(langKey);
    if (cached) {
      setLangExtension(cached);
      return;
    }
    setLangExtension(null);
    loadLanguage(langKey)
      .then((ext) => {
        if (!cancelled) setLangExtension(ext);
      })
      .catch(() => {
        if (!cancelled) setLangExtension(null);
      });
    return () => {
      cancelled = true;
    };
  }, [langKey]);

  const extensions = useMemo<Extension[]>(() => {
    const exts: Extension[] = [
      lineNumbers(),
      highlightActiveLine(),
      highlightActiveLineGutter(),
      history(),
      search({ top: true }),
      EditorView.lineWrapping,
      keymap.of([
        {
          key: "Mod-s",
          preventDefault: true,
          run: () => {
            onSaveRef.current?.(filePath);
            return true;
          },
        },
        {
          key: "Ctrl-s",
          preventDefault: true,
          run: () => {
            onSaveRef.current?.(filePath);
            return true;
          },
        },
        ...searchKeymap,
        ...defaultKeymap,
        ...historyKeymap,
      ]),
      EditorState.readOnly.of(readOnly),
      ...getCodeEditorThemeExtensions(dark),
    ];
    if (langExtension) exts.push(langExtension);
    return exts;
  }, [filePath, readOnly, langExtension, dark]);

  return (
    <CodeMirror
      value={value}
      onChange={onChange}
      extensions={extensions}
      basicSetup={false}
      theme="none"
      className={className}
      height="100%"
      style={{ height: "100%", overflow: "hidden" }}
      indentWithTab={false}
      onCreateEditor={(view) => {
        editorViewRef.current = view;
        jumpToLine(initialLine);
        applyInsertRequest(insertRequestRef.current);
      }}
    />
  );
}
