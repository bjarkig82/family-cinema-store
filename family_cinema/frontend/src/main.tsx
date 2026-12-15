import { createRoot } from "react-dom/client";
import App from "./App";
import { restoreTitleRoute } from "./titleLinks";
import "./styles.css";

restoreTitleRoute();
createRoot(document.getElementById("root")!).render(<App />);
