const DEFAULT_ALLOWED_ORIGINS = [
  "https://www.premiumtechs.linkpc.net",
  "https://premiumtechs.linkpc.net",
];

const FILE_ID_RE = /^[A-Za-z0-9_-]{10,200}$/;
const NUMERIC_ID_RE = /^\d+$/;
const RANGE_HEADER_RE = /^bytes=\d*-\d*$/;

const ALLOWED_IMAGE_MIMES = new Map([
  [".jpg", "image/jpeg"],
  [".jpeg", "image/jpeg"],
  [".png", "image/png"],
  [".webp", "image/webp"],
  [".gif", "image/gif"],
]);

function getAllowedOrigins(env) {
  const set = new Set(DEFAULT_ALLOWED_ORIGINS);
  if (env && typeof env.EXTRA_ALLOWED_ORIGINS === "string") {
    for (const item of env.EXTRA_ALLOWED_ORIGINS.split(",")) {
      const trimmed = item.trim();
      if (trimmed) set.add(trimmed);
    }
  }
  return set;
}

function getAllowedChannelId(env) {
  return (env && env.ALLOWED_CHANNEL_ID ? String(env.ALLOWED_CHANNEL_ID).trim() : "-1001423595432");
}

function extractRequestOrigin(request) {
  const origin = request.headers.get("Origin");
  if (origin) return origin;
  const referer = request.headers.get("Referer");
  if (referer) {
    try {
      return new URL(referer).origin;
    } catch {
      return null;
    }
  }
  return null;
}

async function timingSafeEqualStrings(a, b) {
  if (typeof a !== "string" || typeof b !== "string") return false;
  const encoder = new TextEncoder();
  const [hashA, hashB] = await Promise.all([
    crypto.subtle.digest("SHA-256", encoder.encode(a)),
    crypto.subtle.digest("SHA-256", encoder.encode(b)),
  ]);
  if (typeof crypto.subtle.timingSafeEqual === "function") {
    return crypto.subtle.timingSafeEqual(hashA, hashB);
  }
  const viewA = new Uint8Array(hashA);
  const viewB = new Uint8Array(hashB);
  let diff = 0;
  for (let i = 0; i < viewA.length; i++) {
    diff |= viewA[i] ^ viewB[i];
  }
  return diff === 0;
}

async function verifyHmacSignature(secret, payload, providedHex) {
  if (!secret || !providedHex || !/^[0-9a-f]{64}$/i.test(providedHex)) {
    return false;
  }
  const encoder = new TextEncoder();
  const key = await crypto.subtle.importKey(
    "raw",
    encoder.encode(secret),
    { name: "HMAC", hash: "SHA-256" },
    false,
    ["sign"]
  );
  const sigBuf = await crypto.subtle.sign("HMAC", key, encoder.encode(payload));
  const expectedHex = Array.from(new Uint8Array(sigBuf))
    .map((b) => b.toString(16).padStart(2, "0"))
    .join("");
  return timingSafeEqualStrings(providedHex.toLowerCase(), expectedHex);
}

async function hasValidInternalKey(request, env) {
  const expected = env && env.WORKER_INTERNAL_KEY;
  const provided = request.headers.get("X-Internal-Key");
  if (!expected || !provided) return false;
  return timingSafeEqualStrings(provided, expected);
}

function sanitizeFilename(raw) {
  const cleaned = String(raw || "download.apk")
    .replace(/[\r\n\x00/\\]/g, "_")
    .trim()
    .slice(0, 180);
  return cleaned || "download.apk";
}

function resolveRasterImageMime(filePath) {
  const lower = String(filePath || "").toLowerCase();
  for (const [ext, mime] of ALLOWED_IMAGE_MIMES.entries()) {
    if (lower.endsWith(ext)) return mime;
  }
  // Explicitly disallow SVG and non-raster extensions (F-06)
  if (lower.endsWith(".svg") || lower.endsWith(".svgz") || lower.endsWith(".html") || lower.endsWith(".htm")) {
    return null;
  }
  // Telegram photo thumbnails occasionally omit extension; default only when path is under photos/
  if (lower.startsWith("photos/") || lower.startsWith("thumbnails/")) {
    return "image/jpeg";
  }
  return null;
}

function baseSecurityHeaders(extra = {}) {
  return {
    "X-Content-Type-Options": "nosniff",
    "Referrer-Policy": "no-referrer",
    ...extra,
  };
}

function applyCorsIfAllowed(headers, request, allowedOrigins) {
  const origin = request.headers.get("Origin");
  if (origin && allowedOrigins.has(origin)) {
    headers.set("Access-Control-Allow-Origin", origin);
    headers.set("Vary", "Origin");
  }
}

export default {
  async fetch(request, env, ctx) {
    const url = new URL(request.url);
    const method = request.method.toUpperCase();
    const allowedOrigins = getAllowedOrigins(env);

    // 1. Method restriction
    if (method === "OPTIONS") {
      const origin = request.headers.get("Origin");
      const headers = new Headers(baseSecurityHeaders());
      if (origin && allowedOrigins.has(origin)) {
        headers.set("Access-Control-Allow-Origin", origin);
        headers.set("Access-Control-Allow-Methods", "GET, HEAD, OPTIONS");
        headers.set("Access-Control-Allow-Headers", "Range, X-Internal-Key");
        headers.set("Access-Control-Max-Age", "86400");
        headers.set("Vary", "Origin");
      }
      return new Response(null, { status: 204, headers });
    }

    if (method !== "GET" && method !== "HEAD") {
      return new Response("Method Not Allowed", {
        status: 405,
        headers: baseSecurityHeaders({ Allow: "GET, HEAD, OPTIONS" }),
      });
    }

    // 2. Minimal health endpoint (no config/secret state disclosure, no CORS: *; F-06)
    if (url.pathname === "/health" || url.pathname === "/status") {
      return new Response(JSON.stringify({ status: "ok" }), {
        status: 200,
        headers: baseSecurityHeaders({
          "Content-Type": "application/json",
          "Cache-Control": "no-store",
        }),
      });
    }

    const action = url.searchParams.get("action") || "download";
    if (action !== "download" && action !== "image") {
      return new Response("Invalid action parameter", {
        status: 400,
        headers: baseSecurityHeaders(),
      });
    }

    // 3. Per-IP Rate Limiting via Cloudflare Workers Rate Limiting binding
    if (env && env.RATE_LIMITER && typeof env.RATE_LIMITER.limit === "function") {
      const clientIp = request.headers.get("cf-connecting-ip") || "unknown";
      try {
        const { success } = await env.RATE_LIMITER.limit({ key: `${action}:${clientIp}` });
        if (!success) {
          return new Response("Too Many Requests", {
            status: 429,
            headers: baseSecurityHeaders({ "Retry-After": "60" }),
          });
        }
      } catch (rlErr) {
        console.error(JSON.stringify({ message: "rate_limiter_error", error: String(rlErr) }));
      }
    }

    const fileId = url.searchParams.get("id") || "";
    const msgId = url.searchParams.get("msg_id") || "";
    const chatId = url.searchParams.get("chat_id") || "";
    const sig = url.searchParams.get("sig") || "";
    const filename = sanitizeFilename(url.searchParams.get("filename"));
    const allowedChannel = getAllowedChannelId(env);

    // 4. Origin / Referer / Internal Key / Optional HMAC access control (F-06)
    const isInternal = await hasValidInternalKey(request, env);
    const reqOrigin = extractRequestOrigin(request);
    const isAllowedOrigin = Boolean(reqOrigin && allowedOrigins.has(reqOrigin));

    if (action === "image") {
      if (!isInternal && !isAllowedOrigin) {
        return new Response("Forbidden", {
          status: 403,
          headers: baseSecurityHeaders({ "Cache-Control": "no-store" }),
        });
      }
    } else if (action === "download") {
      // Block cross-site hotlinking whenever Origin or Referer is present from a foreign origin
      if (!isInternal && reqOrigin && !isAllowedOrigin) {
        return new Response("Forbidden", {
          status: 403,
          headers: baseSecurityHeaders({ "Cache-Control": "no-store" }),
        });
      }
      // Optional cryptographic URL signing when WORKER_SIGNING_KEY is configured
      if (!isInternal && env && env.WORKER_SIGNING_KEY) {
        const validSig = await verifyHmacSignature(env.WORKER_SIGNING_KEY, `download:${fileId}`, sig);
        if (!validSig) {
          return new Response("Unauthorized", {
            status: 401,
            headers: baseSecurityHeaders({ "Cache-Control": "no-store" }),
          });
        }
      }
    }

    if (!fileId || !FILE_ID_RE.test(fileId)) {
      return new Response("Invalid or missing id parameter", {
        status: 400,
        headers: baseSecurityHeaders(),
      });
    }

    const BOT_TOKEN = env && env.TELEGRAM_BOT_TOKEN;
    if (!BOT_TOKEN) {
      console.error(JSON.stringify({ message: "missing_bot_token", path: url.pathname }));
      return new Response("Service temporarily unavailable", {
        status: 503,
        headers: baseSecurityHeaders(),
      });
    }

    try {
      // Check Cloudflare Cache for images (using normalized cache key)
      const cache = typeof caches !== "undefined" ? caches.default : null;
      const cacheKeyUrl = new URL(url.origin);
      cacheKeyUrl.searchParams.set("id", fileId);
      cacheKeyUrl.searchParams.set("action", "image");
      const cacheKey = new Request(cacheKeyUrl.toString(), { method: "GET" });

      if (action === "image" && cache) {
        const cachedResponse = await cache.match(cacheKey);
        if (cachedResponse) {
          const cachedHeaders = new Headers(cachedResponse.headers);
          applyCorsIfAllowed(cachedHeaders, request, allowedOrigins);
          return new Response(method === "HEAD" ? null : cachedResponse.body, {
            status: cachedResponse.status,
            headers: cachedHeaders,
          });
        }
      }

      // Ask Telegram Bot API for the file path (with properly URL-encoded fileId; F-06)
      const getFileRes = await fetch(
        `https://api.telegram.org/bot${BOT_TOKEN}/getFile?file_id=${encodeURIComponent(fileId)}`
      );
      const fileData = await getFileRes.json();

      if (!fileData.ok || !fileData.result || !fileData.result.file_path) {
        const isTooBig = Boolean(
          fileData.description && String(fileData.description).toLowerCase().includes("too big")
        );

        // Large-file handling: NEVER leak a private STREAMER_URL via 302 (F-06).
        // If both STREAMER_URL and STREAMER_SECRET are configured, proxy server-to-server;
        // otherwise gracefully redirect to the official Telegram post if msg_id is numeric.
        const streamerUrl = env.STREAMER_URL ? String(env.STREAMER_URL).replace(/\/+$/, "") : "";
        const streamerSecret = env.STREAMER_SECRET ? String(env.STREAMER_SECRET).trim() : "";
        const validMsgId = NUMERIC_ID_RE.test(msgId);
        const validChat = !chatId || chatId === allowedChannel;

        if (isTooBig && action === "download" && validMsgId && validChat) {
          if (streamerUrl && streamerSecret) {
            const upstreamHeaders = new Headers({ "X-Streamer-Secret": streamerSecret });
            const clientRange = request.headers.get("Range");
            if (clientRange && RANGE_HEADER_RE.test(clientRange.trim())) {
              upstreamHeaders.set("Range", clientRange.trim());
            }
            const streamTarget = `${streamerUrl}/download/${encodeURIComponent(allowedChannel)}/${encodeURIComponent(msgId)}?filename=${encodeURIComponent(filename)}`;
            const streamRes = await fetch(streamTarget, { headers: upstreamHeaders });
            if (streamRes.ok || streamRes.status === 206) {
              const proxyHeaders = new Headers(baseSecurityHeaders({
                "Content-Security-Policy": "sandbox",
                "Content-Disposition": `attachment; filename*=UTF-8''${encodeURIComponent(filename)}`,
                "Accept-Ranges": "bytes",
              }));
              for (const h of ["Content-Type", "Content-Length", "Content-Range"]) {
                const v = streamRes.headers.get(h);
                if (v) proxyHeaders.set(h, v);
              }
              return new Response(method === "HEAD" ? null : streamRes.body, {
                status: streamRes.status,
                headers: proxyHeaders,
              });
            }
          }

          const cleanChat = allowedChannel.replace(/^-100/, "");
          return Response.redirect(`https://t.me/c/${cleanChat}/${msgId}`, 302);
        }

        if (isTooBig) {
          return new Response("File exceeds direct download size limit. Please download via the Telegram channel.", {
            status: 413,
            headers: baseSecurityHeaders(),
          });
        }

        console.error(JSON.stringify({
          message: "telegram_getfile_failed",
          action,
          description: fileData.description || "unknown",
        }));
        return new Response("Requested file is unavailable", {
          status: 404,
          headers: baseSecurityHeaders(),
        });
      }

      const filePath = fileData.result.file_path;

      // Enforce raster-only MIME types on action=image (blocks SVG XSS on worker origin; F-06)
      let imageMime = null;
      if (action === "image") {
        imageMime = resolveRasterImageMime(filePath);
        if (!imageMime) {
          return new Response("Unsupported image type", {
            status: 415,
            headers: baseSecurityHeaders(),
          });
        }
      }

      const downloadUrl = `https://api.telegram.org/file/bot${BOT_TOKEN}/${filePath}`;
      const upstreamFetchHeaders = new Headers();

      // Forward validated HTTP Range header for resumable downloads (F-09)
      if (action === "download") {
        const clientRange = request.headers.get("Range");
        if (clientRange && RANGE_HEADER_RE.test(clientRange.trim())) {
          upstreamFetchHeaders.set("Range", clientRange.trim());
        }
      }

      const fileRes = await fetch(downloadUrl, { headers: upstreamFetchHeaders });
      const newHeaders = new Headers(baseSecurityHeaders());

      for (const h of ["Content-Length", "Content-Range", "Accept-Ranges", "ETag", "Last-Modified"]) {
        const v = fileRes.headers.get(h);
        if (v) newHeaders.set(h, v);
      }

      if (action === "download") {
        newHeaders.set("Content-Type", fileRes.headers.get("Content-Type") || "application/octet-stream");
        newHeaders.set("Content-Disposition", `attachment; filename*=UTF-8''${encodeURIComponent(filename)}`);
        newHeaders.set("Content-Security-Policy", "sandbox");
        if (!newHeaders.has("Accept-Ranges")) {
          newHeaders.set("Accept-Ranges", "bytes");
        }
      } else {
        newHeaders.set("Content-Type", imageMime);
        newHeaders.set("Cache-Control", "public, s-maxage=86400, max-age=86400");
        applyCorsIfAllowed(newHeaders, request, allowedOrigins);
      }

      const response = new Response(method === "HEAD" ? null : fileRes.body, {
        status: fileRes.status,
        headers: newHeaders,
      });

      // Cache successful raster image responses asynchronously via ctx.waitUntil
      if (action === "image" && method === "GET" && fileRes.status === 200 && cache) {
        const cacheableHeaders = new Headers(newHeaders);
        cacheableHeaders.delete("Access-Control-Allow-Origin");
        cacheableHeaders.delete("Vary");
        const cacheResponse = new Response(response.clone().body, {
          status: 200,
          headers: cacheableHeaders,
        });
        if (ctx && typeof ctx.waitUntil === "function") {
          ctx.waitUntil(cache.put(cacheKey, cacheResponse));
        } else {
          await cache.put(cacheKey, cacheResponse);
        }
      }

      return response;
    } catch (e) {
      console.error(JSON.stringify({
        message: "worker_unhandled_error",
        action,
        error: e instanceof Error ? e.message : String(e),
      }));
      return new Response("Internal server error", {
        status: 500,
        headers: baseSecurityHeaders(),
      });
    }
  },
};
