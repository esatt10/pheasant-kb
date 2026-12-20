import { Component, type ErrorInfo, type ReactNode } from "react";

interface Props {
  children: ReactNode;
  /** What the boundary guards, said in the message ("this page", "this Admin tab"). */
  label?: string;
}

/**
 * Catches a render error below it so one broken view cannot unmount the whole
 * app. "Reload this view" clears the error and mounts the children again.
 */
export class ErrorBoundary extends Component<Props, { error: Error | null; attempt: number }> {
  state = { error: null as Error | null, attempt: 0 };

  static getDerivedStateFromError(error: Error) {
    return { error };
  }

  componentDidCatch(error: Error, info: ErrorInfo) {
    console.error("view failed to render", error, info.componentStack);
  }

  render() {
    const { error, attempt } = this.state;
    if (error) {
      return (
        <div className="banner banner--error" role="alert">
          <p className="small">
            Something went wrong showing {this.props.label ?? "this view"}: {error.message}
          </p>
          <button
            type="button"
            className="btn btn--small"
            onClick={() => this.setState((state) => ({ error: null, attempt: state.attempt + 1 }))}
          >
            Reload this view
          </button>
        </div>
      );
    }
    return <div key={attempt} style={{ display: "contents" }}>{this.props.children}</div>;
  }
}
