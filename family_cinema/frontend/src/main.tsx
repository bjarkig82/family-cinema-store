import { createRoot } from "react-dom/client";
import App from "./App";
import { ErrorBoundary } from "./components/ui";
import { restoreTitleRoute } from "./titleLinks";
import "./styles.css";

restoreTitleRoute();
createRoot(document.getElementById("root")!).render(
  <ErrorBoundary fallback={
    <main id="main-content" className="empty">
      <h3>Family Cinema couldn't start</h3>
      <p>
        Something went wrong while opening the app.{" "}
        <button type="button" className="primary" onClick={() => window.location.reload()}>Reload</button>
      </p>
    </main>
  }>
    <App />
  </ErrorBoundary>,
);
