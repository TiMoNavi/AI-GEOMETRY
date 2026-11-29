import { spawn } from "node:child_process";
import { createInterface } from "node:readline";
import { fileURLToPath } from "node:url";
import { defineConfig } from "vite";

const projectRoot = fileURLToPath(new URL("../", import.meta.url));

function connectApiProxy(server, options, target) {
  server.middlewares.use("/api", (request, response, next) => {
    const address = request.socket.remoteAddress;
    if (address === "127.0.0.1" || address === "::1" || address === "::ffff:127.0.0.1") {
      next();
      return;
    }
    response.writeHead(403, { "Content-Type": "application/json" });
    response.end(JSON.stringify({ status: "failed", error: "a loopback client is required" }));
  });
  options.proxy = { ...options.proxy, "/api": { target, changeOrigin: false } };
}

async function connectTools(server, options) {
  const configuredTarget = process.env.ANGRID_API_URL;
  if (configuredTarget) {
    const target = new URL(configuredTarget);
    if (!new Set(["http:", "https:"]).has(target.protocol) || target.pathname !== "/" || target.search || target.hash) {
      throw new Error("ANGRID_API_URL must be a base HTTP(S) URL without a path");
    }
    connectApiProxy(server, options, target.origin);
    return;
  }

  const python = process.env.PYTHON || (process.platform === "win32" ? "python" : "python3");
  const child = spawn(python, ["-m", "angrid", "serve", "--port", "0", "--watch-stdin"], {
    cwd: projectRoot,
    stdio: ["pipe", "pipe", "inherit"],
    windowsHide: true,
  });
  const close = () => child.stdin.end();
  server.httpServer.once("close", close);
  const lines = createInterface({ input: child.stdout });
  let target;
  try {
    target = await new Promise((resolve, reject) => {
      child.once("error", reject);
      lines.once("line", line => {
        if (/^http:\/\/127\.0\.0\.1:\d+$/.test(line)) resolve(line);
        else reject(new Error(`Unexpected AnGrid service address: ${line}`));
      });
      lines.once("close", () => reject(new Error("AnGrid service closed during startup")));
    });
  } catch (error) {
    close();
    throw error;
  } finally {
    lines.close();
  }
  connectApiProxy(server, options, target);
}

export default defineConfig({
  resolve: { alias: { "@": fileURLToPath(new URL("./src", import.meta.url)) } },
  plugins: [{
    name: "angrid-local-tools",
    configureServer(server) { return connectTools(server, server.config.server); },
    configurePreviewServer(server) { return connectTools(server, server.config.preview); },
  }],
});
