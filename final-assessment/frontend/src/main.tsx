import CssBaseline from "@mui/material/CssBaseline";
import { ThemeProvider, createTheme } from "@mui/material/styles";
import { StrictMode } from "react";
import { createRoot } from "react-dom/client";
import App from "./App";

// Светлая и темная схемы: выбирается та, что задана в системе пользователя.
const theme = createTheme({
  colorSchemes: { light: true, dark: true },
  typography: { h4: { fontWeight: 500 }, h6: { fontWeight: 500 } },
});

createRoot(document.getElementById("root")!).render(
  <StrictMode>
    <ThemeProvider theme={theme}>
      <CssBaseline />
      <App />
    </ThemeProvider>
  </StrictMode>,
);
