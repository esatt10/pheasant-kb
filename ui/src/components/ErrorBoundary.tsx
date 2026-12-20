import { Button } from "./form";
import { Component, type ErrorInfo, type ReactNode } from "react";

interface Props {
  children: ReactNode;
  label?: string;
}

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
          <Button size="small"
            type="button"
            onClick={() => this.setState((state) => ({ error: null, attempt: state.attempt + 1 }))}
          >
            Reload this view
          </Button>
        </div>
      );
    }
    return <div key={attempt} style={{ display: "contents" }}>{this.props.children}</div>;
  }
}
