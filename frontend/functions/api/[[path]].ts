/**
 * Cloudflare Pages Function: same-origin reverse proxy for /api/* -> env.BACKEND_ORIGIN.
 *
 * Zero dependency on @cloudflare/workers-types so `frontend` TypeScript checks remain self-contained.
 */

interface PagesEnv {
  BACKEND_ORIGIN?: string;
  ORIGIN_PROXY_SECRET?: string;
}

interface PagesFunctionContext {
  request: Request;
  env: PagesEnv;
}

interface HeadersWithSetCookie {
  getSetCookie?: () => string[];
  get(name: string): string | null;
}

const HOP_BY_HOP_HEADERS = new Set([
  "host",
  "connection",
  "keep-alive",
  "proxy-authenticate",
  "proxy-authorization",
  "te",
  "trailers",
  "transfer-encoding",
  "upgrade",
  "content-length",
]);

const RESPONSE_HOP_BY_HOP_HEADERS = new Set([
  "connection",
  "keep-alive",
  "proxy-authenticate",
  "proxy-authorization",
  "te",
  "trailers",
  "transfer-encoding",
  "upgrade",
]);

function jsonError(status: number, code: string, detail: string): Response {
  return new Response(JSON.stringify({ code, detail }), {
    status,
    headers: {
      "Content-Type": "application/json; charset=utf-8",
      "Cache-Control": "no-store",
    },
  });
}

function parseBackendOrigin(raw: unknown): URL | null {
  if (typeof raw !== "string") return null;
  const trimmed = raw.trim();
  if (!trimmed || /[\s\u0000-\u001f\u007f]/.test(trimmed)) return null;

  let parsed: URL;
  try {
    parsed = new URL(trimmed);
  } catch {
    return null;
  }

  if (parsed.protocol !== "http:" && parsed.protocol !== "https:") return null;
  if (parsed.username || parsed.password) return null;
  if (parsed.search || parsed.hash) return null;
  if (parsed.pathname !== "/" && parsed.pathname !== "") return null;

  return parsed;
}

function hasUnsafePathSequence(value: string): boolean {
  if (/[\u0000-\u001f\u007f\\]/.test(value)) return true;

  let current = value;
  for (let i = 0; i < 3; i += 1) {
    if (/(^|\/)\.\.(\/|$)/.test(current)) return true;
    if (current.includes("\\")) return true;
    if (/%(?:2e){2}/i.test(current) || /%5c/i.test(current) || /%00/i.test(current)) {
      return true;
    }
    let decoded: string;
    try {
      decoded = decodeURIComponent(current);
    } catch {
      return true;
    }
    if (decoded === current) break;
    current = decoded;
  }

  return /(^|\/)\.\.(\/|$)/.test(current) || current.includes("\\") || /[\u0000-\u001f\u007f]/.test(current);
}

function extractRawPathname(rawUrl: string): string | null {
  const match = rawUrl.match(/^https?:\/\/[^/?#]+(\/[^?#]*)?/i);
  if (!match) return null;
  return match[1] ?? "/";
}

function resolveTargetUrl(requestUrl: string, allowedOrigin: URL): URL | null {
  const rawPathname = extractRawPathname(requestUrl);
  if (!rawPathname || hasUnsafePathSequence(rawPathname)) return null;

  if (rawPathname !== "/api" && !rawPathname.startsWith("/api/")) return null;

  const strippedPath = rawPathname === "/api" ? "/" : rawPathname.slice(4);
  if (!strippedPath.startsWith("/") || strippedPath.startsWith("//")) return null;

  let incomingUrl: URL;
  try {
    incomingUrl = new URL(requestUrl);
  } catch {
    return null;
  }

  let targetUrl: URL;
  try {
    targetUrl = new URL(`${strippedPath}${incomingUrl.search}`, allowedOrigin.origin);
  } catch {
    return null;
  }

  if (targetUrl.origin !== allowedOrigin.origin) return null;
  if (targetUrl.protocol !== allowedOrigin.protocol) return null;
  if (targetUrl.username || targetUrl.password) return null;

  return targetUrl;
}

function collectConnectionTokens(headers: Headers): Set<string> {
  const tokens = new Set<string>();
  const raw = headers.get("connection");
  if (!raw) return tokens;
  for (const part of raw.split(",")) {
    const token = part.trim().toLowerCase();
    if (token) tokens.add(token);
  }
  return tokens;
}

function buildUpstreamHeaders(request: Request, incomingUrl: URL, originProxySecret?: string): Headers {
  const headers = new Headers();
  const dynamicHopByHop = collectConnectionTokens(request.headers);

  request.headers.forEach((value, key) => {
    const lower = key.toLowerCase();
    if (lower === "x-origin-proxy-secret" || lower === "cf-connecting-ip") return;
    if (HOP_BY_HOP_HEADERS.has(lower) || dynamicHopByHop.has(lower)) return;
    headers.append(key, value);
  });

  headers.set("X-Forwarded-Proto", incomingUrl.protocol.replace(":", ""));
  headers.set("X-Forwarded-Host", incomingUrl.host);

  headers.delete("X-Forwarded-For");
  headers.delete("X-Real-IP");
  const clientIp = request.headers.get("cf-connecting-ip")?.trim();
  if (clientIp) {
    headers.set("X-Real-IP", clientIp);
    headers.set("X-Forwarded-For", clientIp);
  }

  headers.delete("X-Origin-Proxy-Secret");
  const trimmedSecret = originProxySecret?.trim();
  if (trimmedSecret) {
    headers.set("X-Origin-Proxy-Secret", trimmedSecret);
  }

  return headers;
}

const NULL_BODY_STATUSES = new Set([204, 205, 304]);

function rewriteLocationHeader(location: string, allowedOrigin: URL, incomingUrl: URL): string {
  try {
    const parsed = new URL(location, allowedOrigin.origin);
    if (parsed.origin === allowedOrigin.origin) {
      const prefix = parsed.pathname === "/" ? "/api" : `/api${parsed.pathname}`;
      return `${incomingUrl.origin}${prefix}${parsed.search}${parsed.hash}`;
    }
  } catch {
    // Keep non-URL values untouched.
  }
  return location;
}

function buildResponseHeaders(upstreamHeaders: Headers, status: number, allowedOrigin: URL, incomingUrl: URL): Headers {
  const headers = new Headers();
  const dynamicHopByHop = collectConnectionTokens(upstreamHeaders);

  upstreamHeaders.forEach((value, key) => {
    const lower = key.toLowerCase();
    if (lower === "set-cookie") return;
    if (RESPONSE_HOP_BY_HOP_HEADERS.has(lower) || dynamicHopByHop.has(lower)) return;
    if (lower === "location" && status >= 300 && status < 400) {
      headers.set("location", rewriteLocationHeader(value, allowedOrigin, incomingUrl));
      return;
    }
    headers.append(key, value);
  });

  const typedHeaders = upstreamHeaders as HeadersWithSetCookie;
  if (typeof typedHeaders.getSetCookie === "function") {
    for (const cookie of typedHeaders.getSetCookie()) {
      headers.append("set-cookie", cookie);
    }
  } else {
    const fallbackCookie = upstreamHeaders.get("set-cookie");
    if (fallbackCookie) {
      headers.append("set-cookie", fallbackCookie);
    }
  }

  return headers;
}

export async function onRequest(context: PagesFunctionContext): Promise<Response> {
  const { request, env } = context;

  const allowedOrigin = parseBackendOrigin(env.BACKEND_ORIGIN);
  if (!allowedOrigin) {
    return jsonError(500, "PROXY_MISCONFIGURED", "Backend origin is not properly configured.");
  }

  const targetUrl = resolveTargetUrl(request.url, allowedOrigin);
  if (!targetUrl) {
    return jsonError(400, "INVALID_PROXY_PATH", "Invalid API request path.");
  }

  const incomingUrl = new URL(request.url);
  const method = request.method.toUpperCase();
  const hasBody = method !== "GET" && method !== "HEAD";
  const upstreamHeaders = buildUpstreamHeaders(request, incomingUrl, env.ORIGIN_PROXY_SECRET);

  const init: RequestInit & { duplex?: "half" } = {
    method,
    headers: upstreamHeaders,
    redirect: "manual",
  };

  if (hasBody && request.body !== null) {
    init.body = request.body;
    init.duplex = "half";
  }

  let upstreamResponse: Response;
  try {
    upstreamResponse = await fetch(targetUrl.toString(), init);
  } catch {
    return jsonError(502, "BAD_GATEWAY", "Upstream backend is unavailable.");
  }

  const responseHeaders = buildResponseHeaders(upstreamResponse.headers, upstreamResponse.status, allowedOrigin, incomingUrl);
  const responseBody = NULL_BODY_STATUSES.has(upstreamResponse.status) ? null : upstreamResponse.body;
  return new Response(responseBody, {
    status: upstreamResponse.status,
    statusText: upstreamResponse.statusText,
    headers: responseHeaders,
  });
}
