// Online lessons + the "still being built" agent notice, rendered in jsdom. No backend, no network.
import test from "node:test";
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { JSDOM } from "jsdom";

const dom = new JSDOM("<!doctype html><html><body></body></html>", { url: "http://localhost:5173/", pretendToBeVisual: true });
const w = dom.window;
for (const k of ["window", "document", "localStorage", "sessionStorage", "HTMLElement", "Element", "Node", "MutationObserver", "getComputedStyle", "requestAnimationFrame", "cancelAnimationFrame", "CustomEvent", "Event"]) {
  Object.defineProperty(globalThis, k, { value: k === "window" ? w : w[k], configurable: true, writable: true });
}
Object.defineProperty(globalThis, "navigator", { value: w.navigator, configurable: true });
globalThis.IS_REACT_ACT_ENVIRONMENT = true;

const React = (await import("react")).default;
const { createRoot } = await import("react-dom/client");
const { act } = await import("react");
const { createServer } = await import("vite");
const vite = await createServer({ server: { middlewareMode: true }, appType: "custom", logLevel: "error", optimizeDeps: { noDiscovery: true },
  ssr: { noExternal: ["react-router", "react-router-dom"], resolve: { conditions: ["module-sync", "import", "module", "node", "default"] } },
});
const { default: OnlineClasses } = await vite.ssrLoadModule("/src/online/OnlineClasses.jsx");
const { default: AgentComingSoon } = await vite.ssrLoadModule("/src/agent/AgentComingSoon.jsx");
const { MemoryRouter } = await vite.ssrLoadModule("react-router-dom");
let mounted = null;
const unmount = async () => {
  if (mounted) await act(async () => mounted.unmount());
  mounted = null;
};
// The countdown ticks every second: an unmounted tree would keep the test process alive for ever.
test.after(async () => {
  await unmount();
  await vite.close();
});

async function mount(element) {
  await unmount();
  w.document.body.innerHTML = "<div id='root'></div>";
  const root = (mounted = createRoot(w.document.getElementById("root")));
  await act(async () => root.render(element));
  return root;
}
const click = async (el) => {
  assert.ok(el, "element to click exists");
  await act(async () => {
    el.dispatchEvent(new w.MouseEvent("click", { bubbles: true }));
    await new Promise((r) => setTimeout(r, 20));
  });
};
const row = (extra) => ({ id: 7, group: "مجموعة السبت", scheduled_at: "2030-01-05T19:00:00+02:00", can_join: true, ...extra });

test("the lesson link is only asked for on a tap, then offered as a safe external link", async () => {
  const asked = [];
  await mount(React.createElement(OnlineClasses, {
    rows: [row()],
    join: async (id) => (asked.push(id), { url: "https://teams.microsoft.com/l/meetup-join/x" }),
  }));
  assert.equal(w.document.querySelectorAll("a").length, 0, "no link before asking");
  assert.doesNotMatch(w.document.body.textContent, /مجموعة مجموعة/);
  await click(w.document.querySelector("button"));
  assert.deepEqual(asked, [7]);
  const a = w.document.querySelector("a");
  assert.equal(a.getAttribute("href"), "https://teams.microsoft.com/l/meetup-join/x");
  assert.equal(a.getAttribute("rel"), "noopener noreferrer");
  assert.equal(a.getAttribute("target"), "_blank");
});

test("an address that is not a meeting provider is never turned into a link", async () => {
  await mount(React.createElement(OnlineClasses, { rows: [row()], join: async () => ({ url: "javascript:alert(1)" }) }));
  await click(w.document.querySelector("button"));
  assert.equal(w.document.querySelectorAll("a").length, 0);
  assert.match(w.document.body.textContent, /رابط الحصة غير صالح/);
});

test("there is no join button before the window opens", async () => {
  await mount(React.createElement(OnlineClasses, { rows: [row({ can_join: false, id: null })], join: async () => ({}) }));
  assert.equal(w.document.querySelectorAll("button, a").length, 0);
});

for (const [audience, href] of [["student", "/learn/agent/preview"], ["parent", "/parent/agent/preview"]]) {
  test(`the ${audience} sees that the agent is being built, with a link to the sample-data preview`, async () => {
    await mount(React.createElement(MemoryRouter, null, React.createElement(AgentComingSoon, { audience })));
    assert.match(w.document.body.textContent, /قيد التطوير/);
    assert.equal(w.document.querySelector("a").getAttribute("href"), href);
  });
}

test("the service worker only ever opens a path of this site from a notification", () => {
  const source = readFileSync(new URL("../../public/sw.js", import.meta.url), "utf8");
  const safePath = new Function(`return (${source.match(/const safePath = (.*);/)[1]})`)();
  for (const ok of ["/", "/learn/online", "/join-class#abc"]) assert.equal(safePath(ok), ok);
  for (const bad of ["//evil.com", "/\\evil.com", "https://evil.com", "javascript:alert(1)", null, 5]) {
    assert.equal(safePath(bad), "/", String(bad));
  }
});
