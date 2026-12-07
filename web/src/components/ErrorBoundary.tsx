import { Component, type ErrorInfo, type ReactNode } from "react";
import { useI18n, type TFunction } from "../i18n";

interface ErrorBoundaryProps {
  children: ReactNode;
  // Shown in the fallback message, e.g. "Notes panel". Falls back to a generic message.
  label?: string;
  className?: string;
}

interface ErrorBoundaryState {
  error: Error | null;
}

// Top-level and per-panel crash containment: a throw in `children` renders an
// inline fallback here instead of unmounting the whole React tree (the failure
// mode that white-screened the app before this existed). The fallback copy is
// read from the hook by a small wrapper so the class itself can still catch.
class Boundary extends Component<ErrorBoundaryProps & { t: TFunction }, ErrorBoundaryState> {
  state: ErrorBoundaryState = { error: null };

  static getDerivedStateFromError(error: Error): ErrorBoundaryState {
    return { error };
  }

  componentDidCatch(error: Error, info: ErrorInfo) {
    console.error(`ErrorBoundary caught an error${this.props.label ? ` in ${this.props.label}` : ""}`, error, info);
  }

  render() {
    const t = this.props.t;
    if (this.state.error) {
      return (
        <div className={`flex flex-col items-center justify-center gap-2 p-4 text-center ${this.props.className ?? "h-full"}`}>
          <p className="text-sm text-sol-red">
            {this.props.label ? t("error.crashed", { label: this.props.label }) : t("error.somethingWrong")}
          </p>
          <p className="text-xs text-sol-base01 max-w-md break-words">{this.state.error.message}</p>
          <button
            onClick={() => window.location.reload()}
            className="px-3 py-1 rounded bg-sol-blue/80 text-sol-base03 text-xs hover:bg-sol-blue cursor-pointer"
          >
            {t("error.reload")}
          </button>
        </div>
      );
    }
    return this.props.children;
  }
}

export default function ErrorBoundary(props: ErrorBoundaryProps) {
  const { t } = useI18n();
  return <Boundary {...props} t={t} />;
}
