// ==UserScript==
// @name         Gramglean companion
// @namespace    gramglean
// @version      1.0
// @description  Send the Instagram stories you're viewing to your Gramglean server.
// @match        https://www.instagram.com/*
// @run-at       document-start
// @grant        GM_xmlhttpRequest
// @grant        unsafeWindow
// @connect      __HOST__
// @noframes
// ==/UserScript==

// Served by Gramglean with its address and token filled in. Reinstall it from
// Gramglean's Settings page if the server address changes.
(function () {
  "use strict";

  const SERVER = "__SERVER__";
  const TOKEN = "__TOKEN__";
  const page = typeof unsafeWindow !== "undefined" ? unsafeWindow : window;

  // ---- 1. Passive capture --------------------------------------------------
  // Remember story items from responses Instagram's own app already received,
  // so sending them costs no extra request to Instagram at all.
  const reels = new Map(); // reel id ("highlight:<id>" or user id) -> Map(pk -> item)
  const byUser = new Map(); // username -> Map(pk -> item)

  const isMedia = (o) =>
    o && typeof o === "object" && o.pk != null && o.taken_at &&
    (o.image_versions2 || o.video_versions);

  const isReel = (o) =>
    Array.isArray(o.items) && o.items.some(isMedia) &&
    (o.reel_type || o.expiring_at || o.latest_reel_media ||
      String(o.id || "").startsWith("highlight:") ||
      o.items.some((i) => i && i.product_type === "story"));

  // Instagram names the account `user` in some responses and `owner` in others.
  const nameOf = (o) =>
    (o && ((o.user && o.user.username) || (o.owner && o.owner.username))) || null;

  function remember(item, reelId, reelUser) {
    const pk = String(item.pk);
    const name = nameOf(item) || reelUser;
    const user = String(name || "").toLowerCase();
    if (name && !(item.user && item.user.username)) {
      item = Object.assign({}, item, { user: { username: name } });
    }
    if (reelId) {
      if (!reels.has(reelId)) reels.set(reelId, new Map());
      reels.get(reelId).set(pk, item);
    }
    if (user) {
      if (!byUser.has(user)) byUser.set(user, new Map());
      byUser.get(user).set(pk, item);
    }
  }

  function scan(node, depth) {
    if (!node || typeof node !== "object" || depth > 60) return;
    if (Array.isArray(node)) {
      for (const child of node) scan(child, depth + 1);
      return;
    }
    if (isReel(node)) {
      const reelId = node.id != null ? String(node.id) : null;
      const reelUser = nameOf(node);
      for (const item of node.items) if (isMedia(item)) remember(item, reelId, reelUser);
    }
    for (const key in node) {
      const value = node[key];
      if (value && typeof value === "object") scan(value, depth + 1);
    }
  }

  function inspect(url, text) {
    if (!/\/(api\/v1|graphql)\//.test(url) || !text) return;
    const body = text.replace(/^for \(;;\);/, "");
    try {
      scan(JSON.parse(body), 0);
    } catch (e) {
      // Some GraphQL responses stream several JSON documents, one per line.
      for (const line of body.split("\n")) {
        try { scan(JSON.parse(line), 0); } catch (ignored) { /* not JSON */ }
      }
    }
  }

  const origFetch = page.fetch;
  page.fetch = function (input) {
    const result = origFetch.apply(page, arguments);
    result.then((res) => {
      try {
        const url = typeof input === "string" ? input : (input && input.url) || "";
        if (/\/(api\/v1|graphql)\//.test(url)) {
          res.clone().text().then((t) => inspect(url, t), () => {});
        }
      } catch (e) { /* never break Instagram */ }
    }, () => {});
    return result;
  };

  const xhr = page.XMLHttpRequest.prototype;
  const origOpen = xhr.open;
  const origSend = xhr.send;
  xhr.open = function (method, url) {
    this.__gramgleanUrl = String(url);
    return origOpen.apply(this, arguments);
  };
  xhr.send = function () {
    this.addEventListener("load", function () {
      try {
        if (this.responseType === "" || this.responseType === "text") {
          inspect(this.__gramgleanUrl || "", this.responseText);
        }
      } catch (e) { /* never break Instagram */ }
    });
    return origSend.apply(this, arguments);
  };

  function scanEmbedded() {
    // Stories opened directly arrive server-rendered inside the page.
    for (const el of document.querySelectorAll('script[type="application/json"]')) {
      const text = el.textContent || "";
      if (text.includes("image_versions2")) {
        try { scan(JSON.parse(text), 0); } catch (e) { /* ignore */ }
      }
    }
  }

  // ---- 2. What's on screen -------------------------------------------------
  function target() {
    const m = location.pathname.match(/^\/stories\/(highlights\/)?([^/]+)/);
    if (!m) return null;
    return m[1] ? { kind: "highlight", id: m[2] } : { kind: "user", user: m[2].toLowerCase() };
  }

  function captured(t) {
    const map = t.kind === "highlight" ? reels.get("highlight:" + t.id) : byUser.get(t.user);
    return map ? Array.from(map.values()) : [];
  }

  // ---- 3. Active fallback ---------------------------------------------------
  // Nothing captured (e.g. a page loaded before the script ran): ask Instagram
  // from this tab, exactly as its web app does: your session, your browser.
  async function fetchActive(t) {
    const headers = {
      "X-IG-App-ID": "936619743392459",
      "X-ASBD-ID": "129477",
      "X-Requested-With": "XMLHttpRequest",
    };
    const csrf = (document.cookie.match(/(?:^|; )csrftoken=([^;]+)/) || [])[1];
    if (csrf) headers["X-CSRFToken"] = csrf;
    const get = async (path) => {
      const res = await origFetch.call(page, path, { headers, credentials: "include" });
      if (res.status === 429) throw new Error("Instagram is rate-limiting you (HTTP 429) — wait a while");
      if (!res.ok) throw new Error("Instagram answered HTTP " + res.status);
      return res.json();
    };
    let reelId;
    if (t.kind === "highlight") {
      reelId = "highlight:" + t.id;
    } else {
      const found = await get("/web/search/topsearch/?query=" + encodeURIComponent(t.user));
      const hit = (found.users || []).find(
        (u) => u.user && String(u.user.username).toLowerCase() === t.user);
      if (!hit) throw new Error("Couldn't find @" + t.user);
      reelId = String(hit.user.pk || hit.user.pk_id || hit.user.id);
    }
    scan(await get("/api/v1/feed/reels_media/?reel_ids=" + encodeURIComponent(reelId)), 0);
    return captured(t);
  }

  // ---- 4. Send to Gramglean --------------------------------------------------
  // Only the fields Gramglean needs leave the browser.
  function slim(item) {
    return {
      pk: item.pk,
      id: item.id,
      taken_at: item.taken_at,
      media_type: item.media_type,
      product_type: item.product_type,
      image_versions2: item.image_versions2,
      video_versions: item.video_versions,
      original_width: item.original_width,
      original_height: item.original_height,
      user: item.user ? { username: item.user.username } : undefined,
    };
  }

  function send(items) {
    return new Promise((resolve, reject) => {
      GM_xmlhttpRequest({
        method: "POST",
        url: SERVER + "/api/companion/ingest",
        headers: { "Content-Type": "application/json", "X-Gramglean-Token": TOKEN },
        data: JSON.stringify({ page_url: location.origin + location.pathname, items }),
        timeout: 30000,
        onload: (r) => {
          let body = {};
          try { body = JSON.parse(r.responseText); } catch (e) { /* not JSON */ }
          if (r.status >= 200 && r.status < 300) resolve(body);
          else reject(new Error(body.detail || "Gramglean answered HTTP " + r.status));
        },
        onerror: () => reject(new Error("Couldn't reach Gramglean at " + SERVER)),
        ontimeout: () => reject(new Error("Gramglean didn't answer in time")),
      });
    });
  }

  // ---- 5. Button -----------------------------------------------------------------
  const IDLE = "⬇ Gramglean";
  let button = null;
  let busy = false;

  function setLabel(text) {
    if (button) button.textContent = text;
  }

  async function onClick(event) {
    event.preventDefault();
    event.stopPropagation();
    const t = target();
    if (!t || busy) return;
    busy = true;
    try {
      setLabel("Collecting…");
      scanEmbedded();
      let items = captured(t);
      if (!items.length) {
        setLabel("Asking Instagram…");
        items = await fetchActive(t);
      }
      if (!items.length) throw new Error("No active stories found");
      setLabel("Sending " + items.length + "…");
      const result = await send(items.map(slim));
      setLabel("✓ Sent " + result.items + " → job #" + result.job_id);
    } catch (err) {
      setLabel("✕ " + ((err && err.message) || err));
    } finally {
      busy = false;
      setTimeout(() => { if (!busy) setLabel(IDLE); }, 6000);
    }
  }

  function syncButton() {
    if (!document.body) return;
    if (!target()) {
      if (button) button.remove();
      button = null;
      return;
    }
    if (button && document.body.contains(button)) return;
    button = document.createElement("button");
    button.type = "button";
    button.textContent = IDLE;
    button.title = "Send the stories on this page to Gramglean";
    Object.assign(button.style, {
      position: "fixed", right: "16px", bottom: "16px", zIndex: "2147483647",
      padding: "10px 14px", borderRadius: "12px", border: "1px solid #84596B",
      background: "#191716", color: "#BEB2C8", font: "600 13px system-ui, sans-serif",
      cursor: "pointer", boxShadow: "0 4px 20px rgba(0,0,0,.45)",
    });
    button.addEventListener("click", onClick, true);
    document.body.appendChild(button);
  }

  // Instagram is a single-page app: follow navigation by polling the path.
  setInterval(syncButton, 1000);
})();
