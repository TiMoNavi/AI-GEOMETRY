import { createContext } from "react";

// Standalone views keep their camera controls beside their own canvas.
export const ViewportControlsHost = createContext<HTMLDivElement | null>(null);
