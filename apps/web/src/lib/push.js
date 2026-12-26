// Web Push (browser notifications while the app is closed). The server holds the VAPID key; this module
// asks the user for permission, subscribes this device and tells the server about it.
import { api } from "./api.js";
import { withTimeout } from "./timeout.js";

const optInKey = (userId) => `madar:push-optin:${userId}`;
const getOptIn = (userId) => {
  try {
    return localStorage.getItem(optInKey(userId)) === "1";
  } catch {
    return false;
  }
};
const setOptIn = (userId, on) => {
  try {
    if (on) localStorage.setItem(optInKey(userId), "1");
    else localStorage.removeItem(optInKey(userId));
  } catch {
    /* storage blocked */
  }
};

export const pushSupported = () =>
  typeof window !== "undefined" && "serviceWorker" in navigator && "PushManager" in window && "Notification" in window;

/** iPhone/iPad only allow Web Push for a site added to the Home Screen. */
export const needsInstallOnIos = () => {
  const ios = /iphone|ipad|ipod/i.test(navigator.userAgent);
  const standalone = window.navigator.standalone === true || window.matchMedia?.("(display-mode: standalone)").matches;
  return ios && !standalone;
};

const keyToBytes = (b64) => {
  const pad = "=".repeat((4 - (b64.length % 4)) % 4);
  const raw = atob((b64 + pad).replace(/-/g, "+").replace(/_/g, "/"));
  return Uint8Array.from(raw, (c) => c.charCodeAt(0));
};

// `serviceWorker.ready` never settles when no service worker is registered (dev server, a blocked or failed
// registration, some private modes). Waiting on it forever froze everything that touched push — sign-out included.
async function registration({ register = false } = {}) {
  // No registration at all (dev server, blocked): answer at once. Registered but still installing: wait, bounded.
  if (!(await withTimeout(navigator.serviceWorker.getRegistration?.(), 1500, null))) {
    // Turning notifications ON is the one moment worth registering here: it also covers a load-time registration
    // that failed, and lets notifications be tried on localhost.
    if (!register) throw new Error("service worker not ready");
    await navigator.serviceWorker.register("/sw.js").catch(() => {});
  }
  const reg = await withTimeout(navigator.serviceWorker.ready, 4000, null);
  if (!reg) throw new Error("service worker not ready");
  return reg;
}
export async function currentSubscription() {
  if (!pushSupported()) return null;
  return (await registration()).pushManager.getSubscription();
}

const sameKey = (sub, bytes) => {
  const current = sub.options?.applicationServerKey;
  if (!current) return true; // the browser does not say: keep the subscription
  const have = new Uint8Array(current);
  return have.length === bytes.length && have.every((b, i) => b === bytes[i]);
};

const fail = (code) => Object.assign(new Error(code), { code });

/** Ask permission (must run from a tap) and return this device's subscription for the server's CURRENT key. */
async function subscribeDevice(publicKey) {
  const perm = await Notification.requestPermission();
  if (perm !== "granted") throw fail("denied");
  const reg = await registration({ register: true });
  const key = keyToBytes(publicKey);
  let sub = await reg.pushManager.getSubscription();
  // A subscription made for an old server key is silently refused by the push service: replace it.
  if (sub && !sameKey(sub, key)) {
    await sub.unsubscribe().catch(() => {});
    sub = null;
  }
  return sub || reg.pushManager.subscribe({ userVisibleOnly: true, applicationServerKey: key });
}

const deviceBody = (sub) => {
  const j = sub.toJSON();
  return { endpoint: j.endpoint, p256dh: j.keys.p256dh, auth: j.keys.auth };
};

async function sendToServer(sub) {
  await api.post("/notifications/push/subscribe/", deviceBody(sub), { auth: true });
}

/** Ask permission, subscribe, register with the server. Throws an Error with .code on a known failure. */
export async function enablePush(userId) {
  if (!pushSupported()) throw fail("unsupported");
  const { enabled, public_key } = await api.get("/notifications/push/public-key/", { auth: true });
  if (!enabled) throw fail("server_off");
  await sendToServer(await subscribeDevice(public_key));
  setOptIn(userId, true);
}

/** Is this device receiving THIS user's notifications? */
export async function isPushOn(userId) {
  if (!pushSupported() || Notification.permission !== "granted" || !getOptIn(userId)) return false;
  return Boolean(await currentSubscription());
}

export async function serverPushEnabled() {
  return Boolean((await api.get("/notifications/push/public-key/", { auth: true })).enabled);
}

/** Ask the server to push a test message to this device. -> {sent, reason} */
export async function testPush() {
  const sub = await currentSubscription();
  if (!sub) return { sent: false, reason: "not_subscribed" };
  return api.post("/notifications/push/test/", { endpoint: sub.endpoint }, { auth: true });
}

export async function disablePush(userId) {
  setOptIn(userId, false);
  const sub = await currentSubscription();
  if (!sub) return;
  await api.post("/notifications/push/unsubscribe/", { endpoint: sub.endpoint }, { auth: true }).catch(() => {});
  if (!getOptIn(GUARDIAN)) await sub.unsubscribe().catch(() => {});
}

/** After sign-in: if THIS user already opted in on this device, attach the device to the account again - making a
 *  new subscription if the browser dropped the old one. */
export async function syncPush(userId) {
  try {
    if (!pushSupported() || !getOptIn(userId) || Notification.permission !== "granted") return;
    const { enabled, public_key } = await api.get("/notifications/push/public-key/", { auth: true });
    if (enabled) await sendToServer(await subscribeDevice(public_key));
  } catch {
    /* best effort */
  }
}

/** Before sign-out: stop this device receiving the signed-out user's notifications (keeps the browser permission). */
export async function detachDevice() {
  try {
    const sub = await currentSubscription();
    if (sub) await withTimeout(api.post("/notifications/push/unsubscribe/", { endpoint: sub.endpoint }, { auth: true }), 4000);
  } catch {
    /* best effort */
  }
}

// ---- guardian (ولي الأمر): no account, so the device is attached to each child of the portal session ----
const GUARDIAN = "guardian";
const asParent = (token) => ({ authorization: `Parent ${token}` });

export const guardianPush = {
  async serverEnabled(token) {
    return Boolean((await api.get("/parent/push/public-key/", asParent(token))).enabled);
  },
  async isOn() {
    if (!pushSupported() || Notification.permission !== "granted" || !getOptIn(GUARDIAN)) return false;
    return Boolean(await currentSubscription());
  },
  async enable(tokens) {
    if (!pushSupported()) throw fail("unsupported");
    const { enabled, public_key } = await api.get("/parent/push/public-key/", asParent(tokens[0]));
    if (!enabled) throw fail("server_off");
    const sub = await subscribeDevice(public_key);
    for (const t of tokens) await api.post("/parent/push/subscribe/", deviceBody(sub), asParent(t));
    setOptIn(GUARDIAN, true);
  },
  /** On every portal visit: keep the server's copy fresh (and add a child that appeared since). */
  async sync(tokens) {
    try {
      if (tokens.length && (await this.isOn())) await this.enable(tokens);
    } catch {
      /* best effort */
    }
  },
  async disable(tokens) {
    setOptIn(GUARDIAN, false);
    try {
      const sub = await currentSubscription();
      if (!sub) return;
      for (const t of tokens) {
        await withTimeout(api.post("/parent/push/unsubscribe/", { endpoint: sub.endpoint }, asParent(t)), 4000);
      }
    } catch {
      /* best effort */
    }
  },
  async test(token) {
    const sub = await currentSubscription();
    if (!sub) return { sent: false, reason: "not_subscribed" };
    return api.post("/parent/push/test/", { endpoint: sub.endpoint }, asParent(token));
  },
};
