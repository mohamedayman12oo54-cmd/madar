/* Holds Kashier's payment page inside Madar. It decides NOTHING about money: success is whatever our server says
 * after the bank confirms, so every path out of here just goes back to the subscription page to ask it. */
(function () {
  "use strict";
  var BILLING = "/app/billing";

  function kashierUrl(value) {
    try {
      var u = new URL(value);
      var host = u.hostname.toLowerCase();
      var ok = u.protocol === "https:" && !u.username && !u.password && !u.port && (host === "kashier.io" || host.slice(-11) === ".kashier.io");
      return ok ? u : null;
    } catch (e) {
      return null;
    }
  }

  var saved = null;
  try {
    saved = JSON.parse(window.sessionStorage.getItem("madar.checkout") || "null");
  } catch (e) {
    saved = null;
  }
  var pay = saved && kashierUrl(saved.url);
  if (!pay) {
    window.location.replace(BILLING);
    return;
  }

  var attempt = /^\d{1,12}$/.test(String(saved.attempt_id)) ? String(saved.attempt_id) : "";
  var statusUrl = attempt ? BILLING + "?attempt_id=" + attempt : BILLING;
  var $ = function (id) { return window.document.getElementById(id); };
  ["plan", "amount", "period"].forEach(function (key) {
    if (saved[key]) $(key).textContent = String(saved[key]); // text only, never markup
  });
  $("status-link").href = statusUrl;
  $("full-link").href = pay.href;

  var frame = $("frame");
  var state = $("state");
  var finish = function () { window.location.replace(statusUrl); };

  frame.addEventListener("load", function () { state.hidden = true; });
  window.addEventListener("message", function (event) {
    // Only Kashier's own page, in OUR frame, is listened to.
    if (event.origin !== pay.origin || event.source !== frame.contentWindow) return;
    var data = event.data;
    if (typeof data === "string") {
      try { data = JSON.parse(data); } catch (e) { return; }
    }
    if (!data || typeof data.message !== "string") return;
    var info = data.params || data.data || data;
    var target = info && typeof info.redirectUrl === "string" ? info.redirectUrl : "";

    if (data.message === "urlRedirection" || data.message === "merchantStoreRedirect") {
      if (!target) return finish();
      var next;
      try { next = new URL(target, window.location.origin); } catch (e) { return finish(); }
      // Our own return address (whatever domain it is configured with) always ends on the status page.
      if (next.origin === window.location.origin || next.searchParams.has("attempt_id")) return finish();
      if (next.protocol === "https:") window.location.assign(next.href);
      return;
    }
    if (data.message === "paymentSuccess" || data.message === "success") {
      state.textContent = "تم استلام الدفع، بنتأكد منه…";
      state.hidden = false;
      window.setTimeout(finish, 1500);
      return;
    }
    if (data.message === "closeIframe") window.location.replace(BILLING);
  });
  frame.src = pay.href;
})();
