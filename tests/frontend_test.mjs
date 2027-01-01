import test from "node:test";
import assert from "node:assert/strict";
import fs from "node:fs";
import vm from "node:vm";

// Extract the pure helper definitions from js/app.js so we test the actual production functions
const appSource = fs.readFileSync(new URL("../js/app.js", import.meta.url), "utf8");
const helperEnd = appSource.indexOf("let storeBanners = [];");
assert.ok(helperEnd > 0, "Could not locate helper section boundary in js/app.js");
const helperSnippet = appSource.slice(0, helperEnd);

const sandbox = {
  URL,
  encodeURIComponent,
  window: { location: { origin: "https://www.premiumtechs.linkpc.net" } },
};
vm.createContext(sandbox);
vm.runInContext(
  `${helperSnippet}
   globalThis.__helpers = {
     escapeHtml,
     isSafeTelegramFileId,
     buildTelegramPostUrl,
     isSafeExternalUrl,
     safeAssetOrHttpsUrl,
     buildWorkerImageUrl,
     getDownloadUrl,
   };`,
  sandbox
);
const h = sandbox.__helpers;

test("escapeHtml neutralizes HTML tags, attributes, quotes, and noscript breakout", () => {
  const payload = `</noscript><img src=x onerror="alert('xss')" data-x='a\\&b'>`;
  const escaped = h.escapeHtml(payload);
  assert.ok(!escaped.includes("<"));
  assert.ok(!escaped.includes(">"));
  assert.ok(!escaped.includes('"'));
  assert.ok(!escaped.includes("'"));
  assert.equal(
    escaped,
    "&lt;/noscript&gt;&lt;img src=x onerror=&quot;alert(&#39;xss&#39;)&quot; data-x=&#39;a\\&amp;b&#39;&gt;"
  );
});

test("URL helpers reject javascript:, http:, and path traversal", () => {
  assert.equal(h.isSafeExternalUrl("javascript:alert(1)"), false);
  assert.equal(h.isSafeExternalUrl("http://evil.example/"), false);
  assert.equal(h.isSafeExternalUrl("https://t.me/example"), true);

  assert.equal(h.safeAssetOrHttpsUrl("assets/banners/test.jpg"), "assets/banners/test.jpg");
  assert.equal(h.safeAssetOrHttpsUrl("assets/../../etc/passwd"), "");
  assert.equal(h.safeAssetOrHttpsUrl("javascript:alert(1)"), "");
  assert.equal(h.safeAssetOrHttpsUrl("http://insecure.example/a.png"), "");
});

test("buildTelegramPostUrl validates numeric channel and message IDs", () => {
  assert.equal(h.buildTelegramPostUrl("-1001423595432", "30844"), "https://t.me/c/1423595432/30844");
  assert.equal(h.buildTelegramPostUrl("-1001423595432", "30844/../../evil"), "https://t.me/+ij7-LS669ahhMDFk");
  assert.equal(h.buildTelegramPostUrl("javascript:alert(1)", "1"), "https://t.me/+ij7-LS669ahhMDFk");
});

test("getDownloadUrl fixes favorites small-file downloads without chat_id/msg_id", () => {
  const smallApp = {
    id: "30844",
    chat_id: "-1001423595432",
    name: 'Test<img src=x>',
    file_name: "Test.apk",
    file_id: "BQACAgIAAxkBAAIBZ2Z_validFileIdExample12345",
    size: 5 * 1024 * 1024,
  };
  const url = h.getDownloadUrl(smallApp);
  assert.ok(url.startsWith("https://appstore-proxy.iateam.workers.dev/?id="));
  assert.ok(url.includes("action=download"));
  assert.ok(!url.includes("chat_id="));
  assert.ok(!url.includes("msg_id="));

  const largeApp = { ...smallApp, size: 50 * 1024 * 1024 };
  assert.equal(h.getDownloadUrl(largeApp), "https://t.me/c/1423595432/30844");
});
