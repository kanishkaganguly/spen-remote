(() => {
  "use strict";

  // Binary pen frame constants (must match spen_remote/server.py)
  const FRAME_SIZE = 16;
  const MSG_PEN_SAMPLE = 1;
  const MSG_PEN_LEAVE = 2;
  const FLAG_CONTACT = 0x01;
  const FLAG_ERASER = 0x02;
  const FLAG_BTN1 = 0x04;
  const FLAG_BTN2 = 0x08;

  const MAX_COORD = 65535;
  const MAX_PRESSURE = 4095;
  const HOVER_DISTANCE = 40;

  // Persistent client settings
  const STORAGE_KEY = "spen-remote-settings-v1";
  const defaultSettings = {
    aspectLock: true,
    grid: true,
    allowTouch: false,
    hud: true,
    visual: "ink", // "ink" | "dot" | "black"
    pressureGamma: 1.0,
    sideBtn: "right", // "right" | "eraser" | "middle"
    handed: "right", // "right" | "left"
  };

  function loadSettings() {
    try {
      const raw = localStorage.getItem(STORAGE_KEY);
      return raw ? { ...defaultSettings, ...JSON.parse(raw) } : { ...defaultSettings };
    } catch {
      return { ...defaultSettings };
    }
  }

  function saveSettings() {
    try {
      localStorage.setItem(STORAGE_KEY, JSON.stringify(settings));
    } catch {
      // Ignore storage errors
    }
  }

  const settings = loadSettings();

  // DOM references
  const rail = document.getElementById("rail");
  const btnStatus = document.getElementById("btnStatus");
  const statusDot = document.getElementById("statusDot");
  const revealDot = document.getElementById("revealDot");
  const statusRtt = document.getElementById("statusRtt");
  const btnFullscreen = document.getElementById("btnFullscreen");
  const btnSettings = document.getElementById("btnSettings");
  const btnEraser = document.getElementById("btnEraser");
  const btnMonitorCycle = document.getElementById("btnMonitorCycle");
  const monitorShort = document.getElementById("monitorShort");
  const btnZen = document.getElementById("btnZen");
  const btnRevealRail = document.getElementById("btnRevealRail");

  const padStage = document.getElementById("padStage");
  const padSurface = document.getElementById("padSurface");
  const inkCanvas = document.getElementById("inkCanvas");
  const ctx = inkCanvas.getContext("2d");
  const padHud = document.getElementById("padHud");
  const hudMode = document.getElementById("hudMode");
  const hudMonitor = document.getElementById("hudMonitor");
  const hudPressure = document.getElementById("hudPressure");

  const settingsBackdrop = document.getElementById("settingsBackdrop");
  const btnCloseSettings = document.getElementById("btnCloseSettings");
  const btnRefreshMonitors = document.getElementById("btnRefreshMonitors");
  const monitorList = document.getElementById("monitorList");
  const scaleLabel = document.getElementById("scaleLabel");
  const scaleChips = document.getElementById("scaleChips");
  const btnCenterZone = document.getElementById("btnCenterZone");
  const zonePreview = document.getElementById("zonePreview");
  const zoneBox = document.getElementById("zoneBox");

  const chkAspectLock = document.getElementById("chkAspectLock");
  const chkGrid = document.getElementById("chkGrid");
  const chkAllowTouch = document.getElementById("chkAllowTouch");
  const chkHud = document.getElementById("chkHud");
  const visualChips = document.getElementById("visualChips");
  const pressureChips = document.getElementById("pressureChips");
  const sideBtnChips = document.getElementById("sideBtnChips");
  const handedChips = document.getElementById("handedChips");

  // Runtime state
  let ws = null;
  let reconnectDelay = 500;
  let pingTimer = null;
  let wakeLock = null;

  let displayInfo = {
    has_x11: false,
    monitors: [],
    mapping: {
      monitor: "all",
      scale: 1.0,
      center_x: 0.5,
      center_y: 0.5,
      target_width: 1920,
      target_height: 1080,
      aspect: 16 / 9,
    },
  };

  let eraserToggled = false;
  let activePointerId = null;
  let padRect = { left: 0, top: 0, width: 1, height: 1 };
  let penInProximity = false;
  let hoverPos = null; // { x, y, pressure, contact, eraser }
  let lastInkPoint = null;
  const inkSegments = []; // { x1, y1, x2, y2, w, color, t }
  let animRunning = false;

  // Helpers
  const clamp = (v, lo, hi) => (v < lo ? lo : v > hi ? hi : v);

  function setStatus(state, label) {
    statusDot.className = "dot " + state;
    revealDot.className = "dot " + state;
    if (label !== undefined) statusRtt.textContent = label;
  }

  // Wake Lock to prevent S26 Ultra screen sleep while drawing
  async function requestWakeLock() {
    if (!("wakeLock" in navigator) || wakeLock) return;
    try {
      wakeLock = await navigator.wakeLock.request("screen");
      wakeLock.addEventListener("release", () => {
        wakeLock = null;
      });
    } catch {
      // May require HTTPS or gesture; ignore cleanly
    }
  }

  document.addEventListener("visibilitychange", () => {
    if (document.visibilityState === "hidden") {
      sendPenLeave();
    } else {
      requestWakeLock();
    }
  });

  window.addEventListener("blur", () => sendPenLeave());

  // WebSocket connection
  function buildWsUrl() {
    const proto = location.protocol === "https:" ? "wss:" : "ws:";
    const params = new URLSearchParams(location.search);
    const token = params.get("token");
    const qs = token ? `?token=${encodeURIComponent(token)}` : "";
    return `${proto}//${location.host}/ws${qs}`;
  }

  function connect() {
    if (ws && (ws.readyState === WebSocket.OPEN || ws.readyState === WebSocket.CONNECTING)) {
      return;
    }
    setStatus("connecting", "...");

    const socket = new WebSocket(buildWsUrl());
    socket.binaryType = "arraybuffer";
    ws = socket;

    socket.onopen = () => {
      reconnectDelay = 500;
      setStatus("connected", "OK");
      startPingLoop();
    };

    socket.onmessage = (ev) => {
      if (typeof ev.data !== "string") return;
      let msg;
      try {
        msg = JSON.parse(ev.data);
      } catch {
        return;
      }
      if (msg.type === "pong") {
        const rtt = Math.max(0, Math.round(performance.now() - msg.t));
        setStatus("connected", `${rtt}ms`);
      } else if (msg.type === "state" && msg.display) {
        displayInfo = msg.display;
        updateDisplayUi();
        layoutPad();
      }
    };

    socket.onclose = () => {
      stopPingLoop();
      setStatus("disconnected", "Off");
      if (ws === socket) {
        ws = null;
        setTimeout(connect, reconnectDelay);
        reconnectDelay = Math.min(4000, Math.round(reconnectDelay * 1.5));
      }
    };

    socket.onerror = () => {
      try {
        socket.close();
      } catch {
        // ignore
      }
    };
  }

  function startPingLoop() {
    stopPingLoop();
    const sendPing = () => {
      if (ws && ws.readyState === WebSocket.OPEN) {
        ws.send(JSON.stringify({ type: "ping", t: performance.now() }));
      }
    };
    sendPing();
    pingTimer = setInterval(sendPing, 2000);
  }

  function stopPingLoop() {
    if (pingTimer) {
      clearInterval(pingTimer);
      pingTimer = null;
    }
  }

  function sendJson(obj) {
    if (ws && ws.readyState === WebSocket.OPEN) {
      ws.send(JSON.stringify(obj));
    }
  }

  function sendPenLeave() {
    if (!penInProximity) return;
    penInProximity = false;
    activePointerId = null;
    hoverPos = null;
    lastInkPoint = null;
    padSurface.classList.remove("pen-active");
    hudPressure.textContent = "0%";

    if (ws && ws.readyState === WebSocket.OPEN) {
      const buf = new ArrayBuffer(FRAME_SIZE);
      const view = new DataView(buf);
      view.setUint8(0, MSG_PEN_LEAVE);
      ws.send(buf);
    }
    ensureAnimLoop();
  }

  // Layout active pad surface to match monitor aspect ratio
  function layoutPad() {
    const stageRect = padStage.getBoundingClientRect();
    const availW = Math.max(60, stageRect.width - 16);
    const availH = Math.max(60, stageRect.height - 16);

    let w = availW;
    let h = availH;

    if (settings.aspectLock) {
      const aspect = (displayInfo.mapping && displayInfo.mapping.aspect) || 16 / 9;
      if (availW / availH > aspect) {
        h = availH;
        w = Math.round(h * aspect);
      } else {
        w = availW;
        h = Math.round(w / aspect);
      }
    }

    padSurface.style.width = `${Math.floor(w)}px`;
    padSurface.style.height = `${Math.floor(h)}px`;

    const dpr = Math.min(window.devicePixelRatio || 1, 2);
    inkCanvas.width = Math.max(1, Math.floor(w * dpr));
    inkCanvas.height = Math.max(1, Math.floor(h * dpr));
    ctx.setTransform(dpr, 0, 0, dpr, 0, 0);

    padRect = padSurface.getBoundingClientRect();
  }

  window.addEventListener("resize", () => layoutPad());
  window.addEventListener("orientationchange", () => setTimeout(layoutPad, 120));

  // Encode & send one or more coalesced PointerEvents as a single binary WS frame
  function sendPointerSamples(events, forceContact = null) {
    if (!ws || ws.readyState !== WebSocket.OPEN) return;

    const count = events.length;
    const buf = new ArrayBuffer(FRAME_SIZE * count);
    const view = new DataView(buf);
    const now = performance.now();

    let lastContact = false;
    let lastPressurePct = 0;
    let lastEraser = eraserToggled;

    for (let i = 0; i < count; i++) {
      const ev = events[i];
      const lx = ev.clientX - padRect.left;
      const ly = ev.clientY - padRect.top;
      const nx = clamp(lx / padRect.width, 0, 1);
      const ny = clamp(ly / padRect.height, 0, 1);

      const ux = Math.round(nx * MAX_COORD);
      const uy = Math.round(ny * MAX_COORD);

      // Determine contact state
      const isPen = ev.pointerType === "pen";
      const inContact =
        forceContact !== null
          ? forceContact
          : Boolean((ev.buttons & 1) || (isPen && ev.pressure > 0.001));

      // S-Pen barrel button: Chrome/Samsung Internet report bit 2 (2) or bit 5 (32)
      const sidePressed = Boolean((ev.buttons & 2) || (ev.buttons & 32));
      const useEraser =
        eraserToggled || (settings.sideBtn === "eraser" && sidePressed);
      const btn1 = settings.sideBtn === "right" && sidePressed;
      const btn2 = settings.sideBtn === "middle" && sidePressed;

      let rawP = ev.pressure || 0;
      if (inContact && rawP <= 0) {
        rawP = isPen ? 0.02 : 0.5;
      }
      const curvedP = inContact ? Math.pow(clamp(rawP, 0, 1), settings.pressureGamma) : 0;
      const up = inContact ? Math.max(1, Math.round(curvedP * MAX_PRESSURE)) : 0;
      const dist = inContact ? 0 : HOVER_DISTANCE;

      const tiltX = clamp(Math.round(ev.tiltX || 0), -90, 90);
      const tiltY = clamp(Math.round(ev.tiltY || 0), -90, 90);

      let flags = 0;
      if (inContact) flags |= FLAG_CONTACT;
      if (useEraser) flags |= FLAG_ERASER;
      if (btn1) flags |= FLAG_BTN1;
      if (btn2) flags |= FLAG_BTN2;

      const off = i * FRAME_SIZE;
      view.setUint8(off, MSG_PEN_SAMPLE);
      view.setUint8(off + 1, flags);
      view.setUint16(off + 2, ux, true);
      view.setUint16(off + 4, uy, true);
      view.setUint16(off + 6, up, true);
      view.setUint16(off + 8, dist, true);
      view.setInt16(off + 10, tiltX, true);
      view.setInt16(off + 12, tiltY, true);
      view.setUint16(off + 14, 0, true);

      lastContact = inContact;
      lastPressurePct = Math.round(curvedP * 100);
      lastEraser = useEraser;

      // Local visual ink trail
      if (settings.visual === "ink") {
        if (inContact) {
          if (lastInkPoint) {
            inkSegments.push({
              x1: lastInkPoint.x,
              y1: lastInkPoint.y,
              x2: lx,
              y2: ly,
              w: 1.5 + curvedP * 5.5,
              color: useEraser ? "244, 114, 182" : "45, 212, 191",
              t: now,
            });
          }
          lastInkPoint = { x: lx, y: ly };
        } else {
          lastInkPoint = null;
        }
      }

      hoverPos = { x: lx, y: ly, pressure: curvedP, contact: inContact, eraser: useEraser };
    }

    ws.send(buf);
    penInProximity = true;
    padSurface.classList.toggle("pen-active", lastContact);
    hudPressure.textContent = lastContact ? `${lastPressurePct}%` : "HOVER";
    hudMode.textContent = lastEraser ? "ERASER" : "PEN";

    if (settings.visual !== "black") {
      ensureAnimLoop();
    }
  }

  function isAllowedPointer(ev) {
    if (ev.pointerType === "pen") return true;
    if (settings.allowTouch && (ev.pointerType === "touch" || ev.pointerType === "mouse")) {
      return true;
    }
    return false;
  }

  padSurface.addEventListener("pointerdown", (ev) => {
    if (!isAllowedPointer(ev)) return;
    ev.preventDefault();
    requestWakeLock();
    padRect = padSurface.getBoundingClientRect();
    activePointerId = ev.pointerId;
    lastInkPoint = null;
    try {
      padSurface.setPointerCapture(ev.pointerId);
    } catch {
      // ignore
    }
    sendPointerSamples([ev], true);
  });

  padSurface.addEventListener("pointermove", (ev) => {
    if (!isAllowedPointer(ev)) return;
    if (activePointerId !== null && ev.pointerId !== activePointerId) return;
    ev.preventDefault();
    const coalesced =
      typeof ev.getCoalescedEvents === "function" ? ev.getCoalescedEvents() : null;
    const list = coalesced && coalesced.length > 0 ? coalesced : [ev];
    sendPointerSamples(list, null);
  });

  padSurface.addEventListener("pointerup", (ev) => {
    if (!isAllowedPointer(ev)) return;
    if (activePointerId !== null && ev.pointerId !== activePointerId) return;
    ev.preventDefault();
    activePointerId = null;
    lastInkPoint = null;
    try {
      if (padSurface.hasPointerCapture(ev.pointerId)) {
        padSurface.releasePointerCapture(ev.pointerId);
      }
    } catch {
      // ignore
    }
    // Keep hover proximity active for pen; leave proximity for touch
    if (ev.pointerType === "pen") {
      sendPointerSamples([ev], false);
    } else {
      sendPenLeave();
    }
  });

  padSurface.addEventListener("pointercancel", (ev) => {
    if (activePointerId === ev.pointerId || ev.pointerType === "pen") {
      sendPenLeave();
    }
  });

  padSurface.addEventListener("pointerleave", (ev) => {
    if (activePointerId === null && isAllowedPointer(ev)) {
      sendPenLeave();
    }
  });

  // Prevent browser context menu on long press / barrel button
  padSurface.addEventListener("contextmenu", (ev) => ev.preventDefault());

  // Local canvas render loop (only runs while fading ink or hover dot is active)
  const INK_LIFETIME_MS = 1100;

  function ensureAnimLoop() {
    if (!animRunning) {
      animRunning = true;
      requestAnimationFrame(renderCanvas);
    }
  }

  function renderCanvas(now) {
    ctx.clearRect(0, 0, padRect.width, padRect.height);

    if (settings.visual === "ink" && inkSegments.length > 0) {
      ctx.lineCap = "round";
      let writeIdx = 0;
      for (let i = 0; i < inkSegments.length; i++) {
        const seg = inkSegments[i];
        const age = now - seg.t;
        if (age >= INK_LIFETIME_MS) continue;
        const alpha = (1 - age / INK_LIFETIME_MS) * 0.65;
        ctx.strokeStyle = `rgba(${seg.color}, ${alpha.toFixed(3)})`;
        ctx.lineWidth = seg.w;
        ctx.beginPath();
        ctx.moveTo(seg.x1, seg.y1);
        ctx.lineTo(seg.x2, seg.y2);
        ctx.stroke();
        inkSegments[writeIdx++] = seg;
      }
      inkSegments.length = writeIdx;
    } else if (settings.visual !== "ink") {
      inkSegments.length = 0;
    }

    if (hoverPos && settings.visual !== "black") {
      const r = hoverPos.contact ? 4 + hoverPos.pressure * 6 : 5;
      ctx.beginPath();
      ctx.arc(hoverPos.x, hoverPos.y, r, 0, Math.PI * 2);
      ctx.strokeStyle = hoverPos.eraser
        ? "rgba(244, 114, 182, 0.85)"
        : "rgba(45, 212, 191, 0.85)";
      ctx.lineWidth = 1.5;
      ctx.stroke();
    }

    if (inkSegments.length > 0 || (hoverPos && settings.visual !== "black")) {
      requestAnimationFrame(renderCanvas);
    } else {
      animRunning = false;
    }
  }

  // Express Keys & Rail Controls
  btnEraser.addEventListener("click", () => {
    eraserToggled = !eraserToggled;
    btnEraser.classList.toggle("eraser-active", eraserToggled);
    padSurface.classList.toggle("eraser-mode", eraserToggled);
    hudMode.textContent = eraserToggled ? "ERASER" : "PEN";
  });

  document.querySelectorAll(".shortcut-btn").forEach((btn) => {
    btn.addEventListener("click", () => {
      const action = btn.dataset.action;
      if (action) sendJson({ type: "shortcut", action });
    });
  });

  document.querySelectorAll(".hold-btn").forEach((btn) => {
    const key = btn.dataset.hold;
    const setHeld = (pressed) => {
      btn.classList.toggle("pressed", pressed);
      sendJson({ type: "hold_key", key, pressed });
    };
    btn.addEventListener("pointerdown", (ev) => {
      ev.preventDefault();
      try {
        btn.setPointerCapture(ev.pointerId);
      } catch {
        // ignore
      }
      setHeld(true);
    });
    btn.addEventListener("pointerup", () => setHeld(false));
    btn.addEventListener("pointercancel", () => setHeld(false));
  });

  btnFullscreen.addEventListener("click", async () => {
    requestWakeLock();
    try {
      if (!document.fullscreenElement) {
        await document.documentElement.requestFullscreen();
      } else {
        await document.exitFullscreen();
      }
    } catch {
      // ignore if unsupported
    }
    setTimeout(layoutPad, 150);
  });

  btnZen.addEventListener("click", () => {
    rail.classList.add("collapsed");
    btnRevealRail.classList.remove("hidden");
    layoutPad();
  });

  btnRevealRail.addEventListener("click", () => {
    rail.classList.remove("collapsed");
    btnRevealRail.classList.add("hidden");
    layoutPad();
  });

  function cycleMonitor() {
    const mons = displayInfo.monitors || [];
    if (mons.length === 0) return;
    const options = mons.map((m) => m.name);
    if (mons.length > 1) options.push("all");
    const cur = (displayInfo.mapping && displayInfo.mapping.monitor) || options[0];
    const next = options[(options.indexOf(cur) + 1) % options.length];
    sendJson({ type: "set_mapping", monitor: next });
  }

  btnMonitorCycle.addEventListener("click", cycleMonitor);

  // Settings Drawer
  function openSettings() {
    settingsBackdrop.classList.remove("hidden");
    updateDisplayUi();
  }

  function closeSettings() {
    settingsBackdrop.classList.add("hidden");
  }

  btnSettings.addEventListener("click", openSettings);
  btnStatus.addEventListener("click", openSettings);
  btnCloseSettings.addEventListener("click", closeSettings);
  settingsBackdrop.addEventListener("click", (ev) => {
    if (ev.target === settingsBackdrop) closeSettings();
  });

  btnRefreshMonitors.addEventListener("click", () => {
    sendJson({ type: "refresh_monitors" });
  });

  // Update monitor & writing zone UI from server state
  function updateDisplayUi() {
    const mapping = displayInfo.mapping || {};
    const mons = displayInfo.monitors || [];

    const curMon = mapping.monitor || "all";
    const scalePct = Math.round((mapping.scale || 1) * 100);
    monitorShort.textContent = curMon === "all" ? "All" : curMon;
    hudMonitor.textContent =
      scalePct < 100 ? `${curMon} · ${scalePct}%` : curMon;
    scaleLabel.textContent = `${scalePct}% (${mapping.target_width || 0}×${mapping.target_height || 0})`;

    // Monitor buttons
    monitorList.innerHTML = "";
    const choices = mons.map((m) => ({
      id: m.name,
      label: `${m.name}${m.primary ? " ★" : ""} (${m.width}×${m.height})`,
    }));
    if (mons.length > 1 || choices.length === 0) {
      choices.push({
        id: "all",
        label: `All Displays (${displayInfo.total_width || 0}×${displayInfo.total_height || 0})`,
      });
    }

    for (const ch of choices) {
      const b = document.createElement("button");
      b.className = "chip-btn" + (curMon === ch.id ? " active" : "");
      b.textContent = ch.label;
      b.addEventListener("click", () => {
        sendJson({ type: "set_mapping", monitor: ch.id });
      });
      monitorList.appendChild(b);
    }

    // Scale chips
    scaleChips.querySelectorAll(".chip-btn").forEach((b) => {
      const s = parseFloat(b.dataset.scale);
      b.classList.toggle("active", Math.abs(s - (mapping.scale || 1)) < 0.02);
    });

    // Zone preview box
    const sc = mapping.scale || 1;
    if (sc < 0.99) {
      zonePreview.classList.remove("hidden");
      const cx = mapping.center_x ?? 0.5;
      const cy = mapping.center_y ?? 0.5;
      const wPct = sc * 100;
      const hPct = sc * 100;
      const leftPct = clamp(cx * 100 - wPct / 2, 0, 100 - wPct);
      const topPct = clamp(cy * 100 - hPct / 2, 0, 100 - hPct);
      zoneBox.style.width = `${wPct}%`;
      zoneBox.style.height = `${hPct}%`;
      zoneBox.style.left = `${leftPct}%`;
      zoneBox.style.top = `${topPct}%`;
    } else {
      zonePreview.classList.add("hidden");
    }
  }

  scaleChips.querySelectorAll(".chip-btn").forEach((b) => {
    b.addEventListener("click", () => {
      const scale = parseFloat(b.dataset.scale);
      sendJson({ type: "set_mapping", scale });
    });
  });

  btnCenterZone.addEventListener("click", () => {
    sendJson({ type: "set_mapping", center_x: 0.5, center_y: 0.5 });
  });

  // Dragging writing zone inside mini-map
  let draggingZone = false;
  function updateZoneFromPointer(ev) {
    const rect = zonePreview.getBoundingClientRect();
    const cx = clamp((ev.clientX - rect.left) / rect.width, 0, 1);
    const cy = clamp((ev.clientY - rect.top) / rect.height, 0, 1);
    sendJson({ type: "set_mapping", center_x: cx, center_y: cy });
  }

  zonePreview.addEventListener("pointerdown", (ev) => {
    draggingZone = true;
    zonePreview.setPointerCapture(ev.pointerId);
    updateZoneFromPointer(ev);
  });
  zonePreview.addEventListener("pointermove", (ev) => {
    if (!draggingZone) return;
    updateZoneFromPointer(ev);
  });
  zonePreview.addEventListener("pointerup", () => {
    draggingZone = false;
  });

  // Apply client settings to DOM
  function applyClientSettings() {
    chkAspectLock.checked = settings.aspectLock;
    chkGrid.checked = settings.grid;
    chkAllowTouch.checked = settings.allowTouch;
    chkHud.checked = settings.hud;

    padSurface.classList.toggle("grid-on", settings.grid);
    padHud.classList.toggle("hidden", !settings.hud);

    document.body.classList.toggle("handed-left", settings.handed === "left");
    document.body.classList.toggle("handed-right", settings.handed !== "left");

    visualChips.querySelectorAll(".chip-btn").forEach((b) => {
      b.classList.toggle("active", b.dataset.visual === settings.visual);
    });
    pressureChips.querySelectorAll(".chip-btn").forEach((b) => {
      b.classList.toggle("active", Math.abs(parseFloat(b.dataset.gamma) - settings.pressureGamma) < 0.05);
    });
    sideBtnChips.querySelectorAll(".chip-btn").forEach((b) => {
      b.classList.toggle("active", b.dataset.side === settings.sideBtn);
    });
    handedChips.querySelectorAll(".chip-btn").forEach((b) => {
      b.classList.toggle("active", b.dataset.handed === settings.handed);
    });

    layoutPad();
  }

  chkAspectLock.addEventListener("change", () => {
    settings.aspectLock = chkAspectLock.checked;
    saveSettings();
    applyClientSettings();
  });
  chkGrid.addEventListener("change", () => {
    settings.grid = chkGrid.checked;
    saveSettings();
    applyClientSettings();
  });
  chkAllowTouch.addEventListener("change", () => {
    settings.allowTouch = chkAllowTouch.checked;
    saveSettings();
    applyClientSettings();
  });
  chkHud.addEventListener("change", () => {
    settings.hud = chkHud.checked;
    saveSettings();
    applyClientSettings();
  });

  visualChips.querySelectorAll(".chip-btn").forEach((b) => {
    b.addEventListener("click", () => {
      settings.visual = b.dataset.visual;
      saveSettings();
      applyClientSettings();
    });
  });

  pressureChips.querySelectorAll(".chip-btn").forEach((b) => {
    b.addEventListener("click", () => {
      settings.pressureGamma = parseFloat(b.dataset.gamma);
      saveSettings();
      applyClientSettings();
    });
  });

  sideBtnChips.querySelectorAll(".chip-btn").forEach((b) => {
    b.addEventListener("click", () => {
      settings.sideBtn = b.dataset.side;
      saveSettings();
      applyClientSettings();
    });
  });

  handedChips.querySelectorAll(".chip-btn").forEach((b) => {
    b.addEventListener("click", () => {
      settings.handed = b.dataset.handed;
      saveSettings();
      applyClientSettings();
    });
  });

  // Init
  applyClientSettings();
  connect();
})();
