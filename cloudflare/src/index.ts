import { Container, getContainer } from "@cloudflare/containers";

/**
 * serbia-address-mcp over HTTP (the repository's Dockerfile, database baked in). Stateless with JSON responses:
 * callers send one POST per call, no MCP session, so any instance can answer and a restart loses nothing.
 * Background tasks (address_lookup_batch) need a session and are not offered through this deployment.
 */
export class AddressContainer extends Container {
  defaultPort = 8080;
  sleepAfter = "30m";
  envVars = { FASTMCP_STATELESS_HTTP: "true", FASTMCP_JSON_RESPONSE: "true" };
}

interface Env {
  ADDRESS: DurableObjectNamespace<AddressContainer>;
}

const PATHS = new Set(["/mcp", "/health"]);

export default {
  // Reached only through service bindings (workers_dev and preview URLs are off), so no rate limit here.
  async fetch(request: Request, env: Env): Promise<Response> {
    const url = new URL(request.url);
    if (!PATHS.has(url.pathname)) return Response.json({ error: "Not found" }, { status: 404 });
    return getContainer(env.ADDRESS, "primary").fetch(request);
  },
};
