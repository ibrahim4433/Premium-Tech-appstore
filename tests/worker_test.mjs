import test from "node:test";
import assert from "node:assert/strict";
import crypto from "node:crypto";
import worker from "../worker/index.js";

const VALID_FILE_ID = "BQACAgIAAxkBAAIBZ2Z_validFileIdExample12345";
const SITE_ORIGIN = "https://www.premiumtechs.linkpc.net";

function makeCtx() {
  const promises = [];
  return {
    promises,
    waitUntil(p) {
      promises.push(p);
    },
  };
}

function hmacHex(secret, payload) {
  return crypto.createHmac("sha256", secret).update(payload).digest("hex");
}

test("GET /health hides internal config and omits wildcard CORS", async () => {
  const req = new Request("https://appstore-proxy.iateam.workers.dev/health");
  const res = await worker.fetch(req, { TELEGRAM_BOT_TOKEN: "123:ABC", STREAMER_URL: "https://private.hf.space" }, makeCtx());
  assert.equal(res.status, 200);
  assert.equal(res.headers.get("Access-Control-Allow-Origin"), null);
  assert.equal(res.headers.get("X-Content-Type-Options"), "nosniff");
  const body = await res.json();
  assert.deepEqual(body, { status: "ok" });
});

test("POST method is rejected with 405", async () => {
  const req = new Request("https://appstore-proxy.iateam.workers.dev/", { method: "POST" });
  const res = await worker.fetch(req, { TELEGRAM_BOT_TOKEN: "123:ABC" }, makeCtx());
  assert.equal(res.status, 405);
});

test("action=image enforces origin/referer or internal key and blocks SVG", async () => {
  const origFetch = globalThis.fetch;
  try {
    // 1. Missing Origin/Referer/Internal Key -> 403
    const noRef = new Request(`https://appstore-proxy.iateam.workers.dev/?id=${VALID_FILE_ID}&action=image`);
    const res1 = await worker.fetch(noRef, { TELEGRAM_BOT_TOKEN: "123:ABC" }, makeCtx());
    assert.equal(res1.status, 403);

    // 2. Foreign Referer -> 403
    const evilRef = new Request(`https://appstore-proxy.iateam.workers.dev/?id=${VALID_FILE_ID}&action=image`, {
      headers: { Referer: "https://evil.example/page" },
    });
    const res2 = await worker.fetch(evilRef, { TELEGRAM_BOT_TOKEN: "123:ABC" }, makeCtx());
    assert.equal(res2.status, 403);

    // 3. Allowlisted Referer with SVG file from Telegram -> 415
    globalThis.fetch = async (url) => {
      if (String(url).includes("/getFile?")) {
        return new Response(JSON.stringify({ ok: true, result: { file_path: "documents/icon.svg" } }));
      }
      throw new Error("Should not fetch SVG bytes");
    };
    const svgReq = new Request(`https://appstore-proxy.iateam.workers.dev/?id=${VALID_FILE_ID}&action=image`, {
      headers: { Referer: `${SITE_ORIGIN}/` },
    });
    const res3 = await worker.fetch(svgReq, { TELEGRAM_BOT_TOKEN: "123:ABC" }, makeCtx());
    assert.equal(res3.status, 415);

    // 4. Valid X-Internal-Key with PNG -> 200 raster MIME, no wildcard CORS
    globalThis.fetch = async (url) => {
      if (String(url).includes("/getFile?")) {
        return new Response(JSON.stringify({ ok: true, result: { file_path: "photos/icon.png" } }));
      }
      return new Response(new Uint8Array([137, 80, 78, 71]), { status: 200 });
    };
    const ciReq = new Request(`https://appstore-proxy.iateam.workers.dev/?id=${VALID_FILE_ID}&action=image`, {
      headers: { "X-Internal-Key": "super-secret-ci-key" },
    });
    const res4 = await worker.fetch(
      ciReq,
      { TELEGRAM_BOT_TOKEN: "123:ABC", WORKER_INTERNAL_KEY: "super-secret-ci-key" },
      makeCtx()
    );
    assert.equal(res4.status, 200);
    assert.equal(res4.headers.get("Content-Type"), "image/png");
    assert.equal(res4.headers.get("X-Content-Type-Options"), "nosniff");
    assert.equal(res4.headers.get("Access-Control-Allow-Origin"), null);
  } finally {
    globalThis.fetch = origFetch;
  }
});

test("action=download does not leak STREAMER_URL via 302 and forwards Range (206)", async () => {
  const origFetch = globalThis.fetch;
  let capturedRange = null;
  let capturedGetFileUrl = null;
  try {
    globalThis.fetch = async (url, opts) => {
      if (String(url).includes("/getFile?")) {
        capturedGetFileUrl = String(url);
        return new Response(JSON.stringify({ ok: true, result: { file_path: "documents/app.apk" } }));
      }
      capturedRange = opts?.headers?.get("Range") || null;
      return new Response(new Uint8Array([80, 75, 3, 4]), {
        status: 206,
        headers: {
          "Content-Range": "bytes 0-3/100",
          "Content-Length": "4",
          "Accept-Ranges": "bytes",
        },
      });
    };

    const req = new Request(
      `https://appstore-proxy.iateam.workers.dev/?id=${VALID_FILE_ID}&chat_id=-1001423595432&msg_id=30844&action=download&filename=test.apk`,
      { headers: { Range: "bytes=0-3" } }
    );
    const res = await worker.fetch(
      req,
      { TELEGRAM_BOT_TOKEN: "123:ABC", STREAMER_URL: "https://private.hf.space" },
      makeCtx()
    );
    assert.equal(res.status, 206);
    assert.equal(capturedRange, "bytes=0-3");
    assert.ok(capturedGetFileUrl.includes(`file_id=${VALID_FILE_ID}`));
    assert.equal(res.headers.get("Location"), null);
    assert.equal(res.headers.get("Content-Range"), "bytes 0-3/100");
    assert.equal(res.headers.get("Content-Security-Policy"), "sandbox");
    assert.equal(res.headers.get("X-Content-Type-Options"), "nosniff");
    assert.equal(res.headers.get("Access-Control-Allow-Origin"), null);
  } finally {
    globalThis.fetch = origFetch;
  }
});

test("action=download enforces optional HMAC signing and rate limiting", async () => {
  const origFetch = globalThis.fetch;
  try {
    // Rate limiter rejection -> 429
    const rlReq = new Request(`https://appstore-proxy.iateam.workers.dev/?id=${VALID_FILE_ID}&action=download`);
    const rlRes = await worker.fetch(
      rlReq,
      {
        TELEGRAM_BOT_TOKEN: "123:ABC",
        RATE_LIMITER: { limit: async () => ({ success: false }) },
      },
      makeCtx()
    );
    assert.equal(rlRes.status, 429);

    // Optional HMAC signing rejection -> 401
    const signingKey = "test-signing-key-2027";
    const unsignedReq = new Request(`https://appstore-proxy.iateam.workers.dev/?id=${VALID_FILE_ID}&action=download`);
    const res401 = await worker.fetch(
      unsignedReq,
      { TELEGRAM_BOT_TOKEN: "123:ABC", WORKER_SIGNING_KEY: signingKey },
      makeCtx()
    );
    assert.equal(res401.status, 401);

    // Valid HMAC signature -> 200
    globalThis.fetch = async (url) => {
      if (String(url).includes("/getFile?")) {
        return new Response(JSON.stringify({ ok: true, result: { file_path: "documents/app.apk" } }));
      }
      return new Response(new Uint8Array([80, 75, 3, 4]), { status: 200 });
    };
    const sig = hmacHex(signingKey, `download:${VALID_FILE_ID}`);
    const signedReq = new Request(
      `https://appstore-proxy.iateam.workers.dev/?id=${VALID_FILE_ID}&action=download&sig=${sig}`
    );
    const res200 = await worker.fetch(
      signedReq,
      { TELEGRAM_BOT_TOKEN: "123:ABC", WORKER_SIGNING_KEY: signingKey },
      makeCtx()
    );
    assert.equal(res200.status, 200);
  } finally {
    globalThis.fetch = origFetch;
  }
});

test("invalid fileId is rejected with 400", async () => {
  const req = new Request(
    "https://appstore-proxy.iateam.workers.dev/?id=bad&extra=1&action=download"
  );
  const res = await worker.fetch(req, { TELEGRAM_BOT_TOKEN: "123:ABC" }, makeCtx());
  assert.equal(res.status, 400);
});
