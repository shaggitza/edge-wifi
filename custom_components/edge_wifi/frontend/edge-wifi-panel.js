import { qrMatrix, qrSvg, qrToCanvas, wifiText } from "./qr.js?v=1";

const SETTINGS_URL = "/config/integrations/integration/edge_wifi";
const POLL_DELAY = 5_000;
const CREDENTIAL_LIFETIME = 60_000;
const PRINT_TIMEOUT = 5_000;
const NAME_MAX_BYTES = 120;
const CONNECTION_LOST = "Connection to Home Assistant lost. Waiting to reconnect.";
const WS_CONNECTION_LOST = 3;
const DEFAULT_NETWORK = { id: "default", name: "Default network", vid: 0 };
const textEncoder = new TextEncoder();
const errorMessages = {
  auth_failed: "The router rejected its saved credentials. Reconfigure the router.",
  client_not_found: "That client no longer exists. Refresh the client list.",
  expired_reveal: "This passphrase request expired. Request a fresh reveal.",
  invalid_name: "Enter a client name of up to 120 UTF-8 bytes without control characters.",
  legacy_conflict: "Disable the legacy Edge Rules integration before making changes.",
  legacy_writer_active: "Disable the legacy Edge Rules integration before making changes.",
  malformed_response: "The router returned an unexpected response.",
  not_configured: "Configure the router in Settings, Devices & services, Edge Wi-Fi.",
  not_found: "The requested item is no longer available.",
  not_ready: "Edge Wi-Fi is temporarily unavailable. Try again shortly.",
  permission_denied: "Permission was denied.",
  reveal_expired: "This passphrase request expired. Request a fresh reveal.",
  invalid_reveal: "This passphrase request is no longer valid. Request a fresh reveal.",
  router_error: "The router could not complete the request.",
  save_failed: "The router could not save the change.",
  timeout: "The router took too long to respond.",
  tls_fingerprint_mismatch: "The router certificate does not match the saved fingerprint.",
  too_many_clients: "The router has reached its client limit.",
  unauthorized: "Administrator access is required.",
  unknown_client: "That client no longer exists. Refresh the client list.",
  unknown_network: "That network is unavailable. Refresh and choose another network.",
  unreachable: "The router could not be reached.",
};

const styles = `
  :host {
    display: block;
    color: var(--primary-text-color, CanvasText);
    background: var(--primary-background-color, Canvas);
    font: 15px var(--paper-font-body1_-_font-family, system-ui);
    min-height: 100%;
  }
  main { box-sizing: border-box; max-width: 1080px; margin: auto; padding: 24px clamp(12px, 3vw, 28px); }
  [hidden] { display: none !important; }
  header, .actions, form.new-client, .heading, .badges {
    display: flex; flex-wrap: wrap; align-items: center; gap: 10px;
  }
  header { justify-content: space-between; gap: 16px; }
  .heading { flex-wrap: nowrap; }
  h1, h2, h3 { margin: 0; line-height: 1.2; }
  h1 { font-size: 1.75rem; }
  h2 { font-size: 1.2rem; }
  h3 { font-size: 1rem; }
  section, article, .banner {
    border: 1px solid var(--divider-color, #8888);
    background: var(--card-background-color, Canvas);
    border-radius: 12px;
    padding: 16px;
  }
  section, .banner { margin: 16px 0 0; }
  article { margin-top: 12px; }
  .banner, p, dd, td, .badge { overflow-wrap: anywhere; }
  p { line-height: 1.5; margin: 10px 0; }
  .badge {
    display: inline-block; padding: 4px 9px; border-radius: 12px;
    border: 1px solid var(--divider-color, #8888); line-height: 1.2;
  }
  .muted, small, dt { color: var(--secondary-text-color, inherit); }
  small { display: block; margin-top: 4px; }
  .warning, .success, .error, .credential-status {
    color: var(--primary-text-color, CanvasText);
    border-inline-start: 4px solid var(--status-accent, #007fa6);
  }
  .warning { --status-accent: #ae6200; }
  .success { --status-accent: #258347; }
  .error { --status-accent: #cc4444; }
  .field .error, .credential-status { padding-inline-start: 8px; }
  .credential-status:empty { margin: 0; border: 0; padding: 0; }
  a { color: var(--link-text-color, var(--primary-color, LinkText)); }
  button, input, select, .button-link {
    box-sizing: border-box;
    font: inherit; color: inherit; background: var(--card-background-color, Canvas);
    border: 1px solid var(--divider-color, #8888); border-radius: 8px;
    padding: 7px 10px; min-height: 36px;
  }
  .button-link { text-decoration: none; }
  .button-link[aria-disabled="true"] { opacity: .58; }
  button { cursor: pointer; }
  button.primary { color: #ffffff; background: #0d5c75; }
  button:disabled, button[aria-disabled="true"] { opacity: .58; cursor: default; }
  :focus-visible { outline: 2px solid var(--primary-color, Highlight); outline-offset: 3px; }
  form.new-client { align-items: start; margin-top: 14px; }
  form.new-client .primary { margin-top: 24px; }
  .field { display: grid; gap: 5px; min-width: 0; }
  .field input, .field select { width: 100%; }
  .field p { margin: 0; }
  .narrow header, .narrow form.new-client { flex-direction: column; align-items: stretch; }
  .narrow form.new-client .primary { margin-top: 0; align-self: flex-start; }
  .table-wrap { overflow: auto; }
  table { width: 100%; border-collapse: collapse; }
  th, td { padding: 8px; text-align: left; vertical-align: top; border-bottom: 1px solid var(--divider-color, #8888); }
  dl { display: grid; grid-template-columns: minmax(0, auto) minmax(0, 1fr); gap: 6px 12px; margin: 10px 0; }
  dd { margin: 0; }
  ul { padding-inline-start: 20px; }
  dialog {
    box-sizing: border-box; width: min(500px, calc(100vw - 24px)); max-height: calc(100dvh - 24px);
    padding: 20px; border-radius: 12px; border: 1px solid var(--divider-color, #8888);
    color: inherit; background: var(--card-background-color, Canvas); overflow: auto;
  }
  dialog::backdrop { background: rgb(0 0 0 / 55%); }
  dialog form { display: grid; gap: 12px; }
  .dialog-footer { margin-top: 16px; }
  .passphrase { display: block; font: 1rem ui-monospace, monospace; overflow-wrap: anywhere; }
  .qr-image svg { display: block; max-width: 100%; height: auto; }
  .qr-image { margin: 12px 0; }
  .print-frame { position: absolute; width: 1px; height: 1px; opacity: 0; pointer-events: none; border: 0; }
`;

function element(tag, props = {}, ...children) {
  const node = Object.assign(document.createElement(tag), props);
  for (const child of children) {
    if (child != null) node.append(typeof child === "string" ? document.createTextNode(child) : child);
  }
  return node;
}

function button(label, listener, props = {}) {
  const node = element("button", { type: "button", ...props }, label);
  if (listener) node.addEventListener("click", listener);
  return node;
}

function badge(text, modifier = "") {
  return element("span", { className: `badge ${modifier}` }, text);
}

function messageFor(error, fallback) {
  const code = error?.code;
  return typeof code === "string" && Object.hasOwn(errorMessages, code) ? errorMessages[code] : fallback;
}

function string(value) {
  return typeof value === "string" ? value : "";
}

function number(value) {
  return Number.isFinite(value) ? value : null;
}

function records(value) {
  return Array.isArray(value) ? value.filter(record => record && typeof record === "object") : [];
}

function deviceView(device) {
  return {
    device: string(device.device),
    hostname: string(device.hostname),
    mac: string(device.mac),
    ip: string(device.ip),
    signal: number(device.signal),
    connected_time: number(device.connected_time),
  };
}

function routerView(data) {
  if (typeof data?.configured !== "boolean") throw { code: "malformed_response" };
  const networks = records(data.networks).map(network => ({
    id: string(network.id), name: string(network.name), vid: number(network.vid),
    default: network.default === true,
  })).filter(network => network.id);
  return {
    configured: data.configured,
    reachable: data.reachable !== false,
    ssid: string(data.ssid),
    legacy_conflict: data.legacy_conflict === true,
    networks: Array.isArray(data.networks) ? networks : [DEFAULT_NETWORK],
    clients: records(data.clients).map(client => ({
      ...deviceView(client),
      id: string(client.id),
      name: string(client.name),
      network: string(client.network),
      network_missing: client.network_missing === true,
      pinned: Boolean(client.pinned),
      online: client.online === true,
    })).filter(client => client.id),
    unknown: records(data.unknown).map(deviceView),
  };
}

function duration(seconds) {
  if (seconds < 60) return `${Math.floor(seconds)} s`;
  if (seconds < 3600) return `${Math.floor(seconds / 60)} min`;
  if (seconds < 86400) return `${Math.floor(seconds / 3600)} h`;
  return `${Math.floor(seconds / 86400)} d`;
}

function metrics(device) {
  return [
    device.signal !== null ? `${device.signal} dBm` : "",
    device.connected_time !== null && device.connected_time >= 0 ? `Connected for ${duration(device.connected_time)}` : "",
  ].filter(Boolean).join(" · ");
}

function deviceDetails(device) {
  return element("div", {},
    device.device || device.hostname || "—",
    device.hostname && device.hostname !== device.device && device.device ? element("small", {}, device.hostname) : null,
    device.mac ? element("small", {}, `MAC ${device.mac}`) : null,
    device.ip ? element("small", {}, `IP ${device.ip}`) : null);
}

function nameField(id, value = "") {
  const input = element("input", { id, type: "text", value, placeholder: "e.g. Sensor 01", autocomplete: "off" });
  const feedback = element("p", { id: `${id}-feedback`, className: "error", hidden: true });
  feedback.setAttribute("aria-live", "polite");
  input.setAttribute("aria-invalid", "false");
  input.setAttribute("aria-describedby", feedback.id);
  const evaluate = () => {
    const name = input.value.trim();
    let error = "";
    if (/\p{Cc}/u.test(input.value)) error = "Remove control characters from the client name.";
    else if (!name) error = "Enter a client name.";
    else if (textEncoder.encode(name).length > NAME_MAX_BYTES) error = `Use no more than ${NAME_MAX_BYTES} UTF-8 bytes.`;
    input.setAttribute("aria-invalid", String(Boolean(error)));
    feedback.textContent = error;
    feedback.hidden = !error;
    return error ? null : name;
  };
  const reset = () => {
    input.setAttribute("aria-invalid", "false");
    feedback.textContent = "";
    feedback.hidden = true;
  };
  input.addEventListener("input", () => {
    if (input.getAttribute("aria-invalid") === "true") evaluate();
  });
  return { input, evaluate, reset, node: element("div", { className: "field" },
    element("label", { htmlFor: id }, "Client name"), input, feedback) };
}

function networkLabel(network) {
  return `${network.name || network.id}${network.vid > 0 ? ` (VLAN ${network.vid})` : ""}`;
}

function networkField(id, label) {
  const select = element("select", { id });
  const feedback = element("p", { id: `${id}-feedback`, className: "error", hidden: true });
  const options = new Map();
  select.setAttribute("aria-describedby", feedback.id);
  feedback.setAttribute("aria-live", "polite");
  const validate = () => {
    const option = options.get(select.value);
    const valid = Boolean(option && !option.disabled);
    select.setAttribute("aria-invalid", String(!valid));
    const message = valid ? "" : "That network is unavailable. Choose an available network.";
    if (feedback.textContent !== message) feedback.textContent = message;
    feedback.hidden = valid;
    return valid;
  };
  const update = (networks, defaultId) => {
    const selected = select.value || defaultId;
    const available = new Set(networks.map(network => network.id));
    for (const [id, option] of options) {
      if (id === selected || available.has(id)) continue;
      option.remove();
      options.delete(id);
    }
    const updateOption = (id, label, disabled) => {
      let option = options.get(id);
      if (!option) {
        option = element("option", { value: id });
        options.set(id, option);
        select.append(option);
      }
      if (option.textContent !== label) option.textContent = label;
      option.disabled = disabled;
    };
    for (const network of networks) updateOption(network.id, networkLabel(network), false);
    if (selected && !available.has(selected)) updateOption(selected, `${selected} (unavailable)`, true);
    if (select.value !== selected) select.value = selected;
    validate();
  };
  const reset = () => {
    options.clear();
    select.replaceChildren();
    select.value = "";
    feedback.hidden = true;
    feedback.textContent = "";
    select.removeAttribute("aria-invalid");
  };
  return { select, update, validate, reset, node: element("div", { className: "field" },
    element("label", { htmlFor: id }, label), select, feedback) };
}

class EdgeWifiPanel extends HTMLElement {
  constructor() {
    super();
    this.attachShadow({ mode: "open" });
    this.listenVisibility = () => this.visibilityChanged();
    this.dialogState = null;
    this.rowFocus = new WeakMap();
    this.rowButtons = new Map();
    this.build();
  }

  set hass(value) {
    const user = value?.user?.id ?? value?.user;
    const admin = Boolean(value?.user?.is_admin);
    const sessionChanged = this.user !== user || this.admin !== admin;
    const connected = value?.connected ?? (sessionChanged ? undefined : this.hassConnected);
    const transportChanged = this.connection !== value?.connection || this.hassConnected !== connected;
    const wasDisconnected = this.hassConnected === false;
    this._hass = value;
    this.user = user;
    this.admin = admin;
    this.connection = value?.connection;
    this.hassConnected = connected;
    this.menu.hass = value;
    if (sessionChanged) {
      this.resetSession();
    } else if (transportChanged) {
      this.pause();
      this.refreshRequired = Boolean(this.view || wasDisconnected);
      this.render();
    }
    if ((sessionChanged || transportChanged) && this.active) void this.refresh();
  }

  set narrow(value) {
    this._narrow = Boolean(value);
    this.main.classList.toggle("narrow", this._narrow);
    this.menu.narrow = this._narrow;
    this.render();
  }

  get narrow() {
    return this._narrow;
  }

  connectedCallback() {
    document.addEventListener("visibilitychange", this.listenVisibility);
    void customElements.whenDefined("ha-menu-button").then(() => this.upgradeMenu());
    this.render();
    if (this.active) void this.refresh();
  }

  disconnectedCallback() {
    document.removeEventListener("visibilitychange", this.listenVisibility);
    this.menuObserver?.disconnect();
    this.menuObserver = null;
    this.resetSession();
  }

  get active() {
    return this.isConnected && !document.hidden && this.admin && this.hassConnected !== false;
  }

  build() {
    this.menu = element("ha-menu-button", { hidden: true });
    this.fallbackMenu = button("Open sidebar", () => {
      this.dispatchEvent(new CustomEvent("hass-toggle-menu", { bubbles: true, composed: true }));
    });
    this.status = badge("Status may be out of date", "warning");
    this.status.setAttribute("role", "status");
    this.ssidBadge = badge("");
    this.refreshButton = button("Refresh", () => void this.refresh());
    const settings = () => element("a", { href: SETTINGS_URL }, "Reconfigure router");
    this.tools = element("div", { className: "actions", hidden: true },
      this.status, this.ssidBadge, this.refreshButton, settings());

    this.connectionBanner = element("p", { className: "banner warning", hidden: true });
    this.connectionBanner.setAttribute("role", "status");
    this.actionBanner = element("p", { className: "banner error", hidden: true });
    this.actionBanner.setAttribute("role", "alert");
    this.conflictBanner = element("p", { className: "banner warning", hidden: true },
      "Disable the legacy Edge Rules integration before making changes here.");
    this.conflictBanner.setAttribute("role", "alert");
    this.denied = element("p", { className: "banner" }, "Administrator access is required.");
    this.pendingView = element("section", {}, element("p", {}, "Loading router status…"));
    this.pendingView.setAttribute("role", "status");
    this.setup = element("section", { hidden: true }, element("h2", {}, "Not configured"),
      element("p", {}, "Set up the router in Settings, Devices & services, Edge Wi-Fi."), settings());

    this.newName = nameField("client-name");
    this.newNetwork = networkField("client-network", "Network");
    this.generateButton = button("Generate passphrase", null, { type: "submit", className: "primary" });
    const form = element("form", { className: "new-client" },
      this.newName.node, this.newNetwork.node, this.generateButton);
    form.addEventListener("submit", event => {
      event.preventDefault();
      if (!this.canAct()) return;
      if (!this.newNetwork.validate()) {
        this.newNetwork.select.focus();
        return;
      }
      const name = this.newName.evaluate();
      if (name) void this.addClient(name, this.newNetwork.select.value);
      else this.newName.input.focus();
    });
    this.newNetwork.select.addEventListener("change", () => {
      this.renderNetworks();
      this.updateControls();
    });
    this.addSection = element("section", {}, element("h2", {}, "New client"), form);
    this.recoveryBanner = element("div", { className: "banner warning", hidden: true });
    this.recoveryBanner.setAttribute("role", "status");
    this.recoveryText = element("p");
    this.retryReveal = button("Request a fresh reveal", () => {
      if (this.recovery) void this.reveal(this.recovery, this.retryReveal);
    });
    this.recoveryBanner.append(this.recoveryText, this.retryReveal);
    this.clientsBody = element("div");
    this.clientsSection = element("section", {}, element("h2", {}, "Clients"), this.clientsBody);
    this.unknownBody = element("ul");
    this.unknownSection = element("section", {},
      element("h2", {}, "Devices connected without a client passphrase"), this.unknownBody);
    this.adminContent = element("div", { hidden: true }, this.connectionBanner, this.actionBanner,
      this.conflictBanner, this.pendingView, this.setup, this.addSection,
      this.recoveryBanner, this.clientsSection, this.unknownSection);
    this.main = element("main", {},
      element("header", {}, element("div", { className: "heading" },
        this.menu, this.fallbackMenu, element("h1", {}, "Edge Wi-Fi")), this.tools),
      this.denied, this.adminContent);
    this.shadowRoot.append(element("style", {}, styles), this.main);
  }

  async upgradeMenu() {
    if (!this.isConnected) return;
    const observer = this.menuObserver ??= new MutationObserver(() => void this.upgradeMenu());
    try {
      let host = this.menu;
      while (host) {
        await host.updateComplete;
        if (this.menuObserver !== observer || !host.isConnected) return;
        const root = host.shadowRoot;
        if (!root) break;
        observer.observe(root, { childList: true, subtree: true });
        const control = root.querySelector("button");
        if (control && !control.disabled) {
          this.menu.hidden = false;
          if (this.shadowRoot.activeElement === this.fallbackMenu) {
            control.focus({ preventScroll: true });
            if (root.activeElement !== control) {
              this.menu.hidden = true;
              return;
            }
          }
          this.fallbackMenu.hidden = true;
          return;
        }
        host = root.querySelector("ha-icon-button") || root.querySelector("ha-button") ||
          root.querySelector("mwc-icon-button");
      }
    } catch {
      // The fallback stays available if the Home Assistant control cannot render.
    }
    if (this.menuObserver !== observer) return;
    const focused = this.shadowRoot.activeElement === this.menu;
    this.fallbackMenu.hidden = false;
    if (focused) this.fallbackMenu.focus({ preventScroll: true });
    this.menu.hidden = true;
  }

  resetSession() {
    this.pause();
    this.session = {};
    this.refreshRequired = false;
    this.view = null;
    this.viewSignature = null;
    this.connectionError = "";
    this.actionError = "";
    this.recovery = null;
    this.newName.input.value = "";
    this.newName.reset();
    this.newNetwork.reset();
    this.clientsBody.replaceChildren();
    this.unknownBody.replaceChildren();
    this.rowButtons.clear();
    this.clientsView = null;
    this.clientLayout = null;
    this.ssidBadge.textContent = "";
    this.recoveryText.textContent = "";
    this.render();
  }

  pause() {
    clearTimeout(this.pollTimer);
    this.pendingList = null;
    this.activity = {};
    if (this.writeRequest) this.refreshRequired = true;
    const pending = this.revealRequest;
    this.revealRequest = null;
    pending?.abort();
    this.closeDialog(false);
  }

  visibilityChanged() {
    if (document.hidden) {
      this.pause();
      this.render();
    } else if (this.active) {
      void this.refresh();
    }
  }

  schedulePoll() {
    clearTimeout(this.pollTimer);
    if (this.active) this.pollTimer = setTimeout(() => void this.refresh(), POLL_DELAY);
  }

  async refresh() {
    if (!this.active || this.pendingList || this.writeRequest || this.revealRequest) return;
    clearTimeout(this.pollTimer);
    const request = {};
    this.pendingList = request;
    this.updateControls();
    try {
      const data = await this._hass.callWS({ type: "edge_wifi/list" });
      if (this.active && this.pendingList === request) {
        this.acceptView(data);
        const { configured, reachable, ssid } = this.view;
        if (!configured || reachable) this.refreshRequired = false;
        this.setCredentialSsid(reachable ? ssid : "");
      }
    } catch (error) {
      if (this.active && this.pendingList === request) {
        this.connectionError = messageFor(error, "Could not refresh the router status.");
        this.setCredentialSsid("");
      }
    } finally {
      if (this.pendingList === request) {
        this.pendingList = null;
        this.render();
        this.schedulePoll();
      }
    }
  }

  acceptView(data) {
    const view = routerView(data);
    const signature = JSON.stringify(view);
    if (signature !== this.viewSignature) {
      this.view = view;
      this.viewSignature = signature;
      if (!view.configured) {
        this.recovery = null;
        this.closeDialog();
      } else if (view.legacy_conflict && this.dialogState?.write) {
        this.closeDialog();
      }
    }
    this.connectionError = view.configured && !view.reachable ? errorMessages.unreachable : "";
  }

  canAct(write = true) {
    return this.active && Boolean(this.view?.configured) && !this.writeRequest && !this.revealRequest &&
      (!write || (!this.refreshRequired && !this.view.legacy_conflict));
  }

  updateControls() {
    const writingBlocked = !this.canAct();
    const revealingBlocked = !this.canAct(false);
    this.refreshButton.setAttribute("aria-disabled", String(
      !this.active || Boolean(this.pendingList || this.writeRequest || this.revealRequest)));
    this.generateButton.setAttribute("aria-disabled", String(
      writingBlocked || this.newNetwork.select.getAttribute("aria-invalid") === "true"));
    this.retryReveal.setAttribute("aria-disabled", String(revealingBlocked));
    for (const entry of this.rowButtons.values()) {
      entry.button.setAttribute("aria-disabled", String(entry.write ? writingBlocked : revealingBlocked));
    }
  }

  async runWrite(type, fields, fallback) {
    if (!this.canAct()) return;
    clearTimeout(this.pollTimer);
    this.pendingList = null;
    this.writeRequest = true;
    const session = this.session;
    this.actionError = "";
    this.render();
    try {
      const data = await this._hass.callWS({ type: `edge_wifi/${type}`, ...fields });
      if (this.session !== session) return;
      if (type !== "add" && !this.refreshRequired) this.acceptView(data);
      return data;
    } catch (error) {
      if (this.session === session) {
        this.actionError = messageFor(error, fallback);
        const code = error?.error?.code ?? error?.code ?? error;
        if (code === "timeout" || error?.name === "TimeoutError" || code === WS_CONNECTION_LOST) {
          this.refreshRequired = true;
        }
        if (error?.code === "legacy_writer_active" || error?.code === "legacy_conflict") {
          this.view = { ...this.view, legacy_conflict: true };
          this.viewSignature = JSON.stringify(this.view);
          if (this.dialogState?.write) this.closeDialog();
        }
      }
    } finally {
      this.writeRequest = false;
      this.render();
      if (this.refreshRequired || !this.view) void this.refresh();
      else this.schedulePoll();
    }
  }

  updateClient(type, client, fields = {}) {
    return this.runWrite(type, { client, ...fields }, "Could not update the client.");
  }

  async addClient(name, network) {
    const draft = this.newName.input.value;
    const opener = this.shadowRoot.activeElement || this.generateButton;
    const { session, activity } = this;
    const result = await this.runWrite("add", { name, network }, "Could not create the client.");
    if (!result || this.session !== session) return;
    const client = {
      id: string(result.client) || string(result.id),
      name: string(result.name) || name,
      network: string(result.network) || network,
    };
    this.recovery = client.id ? client : null;
    if (this.active && this.activity === activity) {
      if (this.newName.input.value === draft) {
        this.newName.input.value = "";
        this.newName.reset();
      }
      if (client.id) {
        await this.reveal(client, opener, result);
        return;
      }
      this.actionError = "Client created. Refresh the list and choose Show passphrase.";
    }
    this.render();
    void this.refresh();
  }

  async reveal(client, opener, authorization) {
    if (!this.canAct(false)) return;
    clearTimeout(this.pollTimer);
    this.pendingList = null;
    const request = new AbortController();
    this.revealRequest = request;
    this.actionError = "";
    const current = () => this.active && this.revealRequest === request;
    this.render();
    try {
      const result = authorization ?? await this._hass.callWS({ type: "edge_wifi/reveal", client: client.id });
      if (!current()) return;
      if (!authorization && result?.client !== client.id) throw { code: "invalid_reveal" };
      const key = await this.fetchPassphrase(client.id, result.reveal_id, current, request.signal);
      if (!current()) return;
      if (this.recovery?.id === client.id) this.recovery = null;
      this.openCredential(client, key, opener);
    } catch (error) {
      if (current() && !authorization) {
        this.actionError = messageFor(error, "Could not show the passphrase. Request a fresh reveal.");
      }
    } finally {
      if (this.revealRequest === request) {
        this.revealRequest = null;
        this.render();
        if (authorization || this.dialogState?.credential || this.refreshRequired) void this.refresh();
        else this.schedulePoll();
      }
    }
  }

  async fetchPassphrase(client, revealId, current, signal) {
    if (!current() || !client || typeof revealId !== "string" || !revealId) {
      throw { code: "invalid_reveal" };
    }
    const response = await this._hass.fetchWithAuth("/api/edge_wifi/reveal", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ client, reveal_id: revealId }),
      signal,
    });
    if (!current()) return;
    const data = await response.json().catch(() => null);
    if (!current()) return;
    if (!response.ok) {
      const code = data?.error;
      if (typeof code === "string" && Object.hasOwn(errorMessages, code)) throw { code };
      if (response.status === 401 || response.status === 403) throw { code: "permission_denied" };
      if ([409, 410].includes(response.status)) throw { code: "reveal_expired" };
      throw { code: "invalid_reveal" };
    }
    const ids = [data?.client, data?.id].filter(id => id !== undefined);
    if (!ids.length || ids.some(id => id !== client) || typeof data?.key !== "string" || !data.key) {
      throw { code: "invalid_reveal" };
    }
    return data.key;
  }

  defaultNetwork() {
    const networks = this.view.networks;
    return (networks.find(network => network.default) || networks.find(network => network.id === "default") ||
      networks[0])?.id || "";
  }

  networkName(id) {
    const network = this.view.networks.find(item => item.id === (id || this.defaultNetwork()));
    return network ? networkLabel(network) : id;
  }

  render() {
    const view = this.view;
    const configured = view?.configured === true;
    this.denied.hidden = Boolean(this.admin);
    this.tools.hidden = !this.admin;
    this.adminContent.hidden = !this.admin;
    if (!this.admin) return;

    const connectionError = this.hassConnected === false ? CONNECTION_LOST : this.connectionError;
    const stale = Boolean(connectionError || this.refreshRequired) || !view;
    const status = stale ? "Status may be out of date" : configured ? "Reachable" : "Not configured";
    if (this.status.textContent !== status) this.status.textContent = status;
    this.status.className = `badge ${stale ? "warning" : configured ? "success" : ""}`;
    this.ssidBadge.hidden = !configured;
    this.ssidBadge.textContent = configured ? view.ssid || "SSID unavailable" : "";
    this.setBanner(this.connectionBanner, connectionError);
    this.setBanner(this.actionBanner, this.actionError);
    this.conflictBanner.hidden = !view?.legacy_conflict;
    this.pendingView.hidden = Boolean(view || connectionError);
    this.setup.hidden = !view || configured;
    this.addSection.hidden = !configured;
    this.clientsSection.hidden = !configured;
    this.unknownSection.hidden = !configured || !view.unknown.length;
    this.recoveryBanner.hidden = !configured || !this.recovery;
    const recoveryText = this.recovery
      ? `${this.recovery.name} was created, but its passphrase could not be retrieved.`
      : "";
    if (this.recoveryText.textContent !== recoveryText) this.recoveryText.textContent = recoveryText;

    if (configured) {
      this.renderNetworks();
      if (this.clientsView !== view || this.clientLayout !== this.narrow) {
        this.renderClients();
        this.clientsView = view;
        this.clientLayout = this.narrow;
      }
    }
    this.updateControls();
  }

  setBanner(banner, content) {
    if (banner.textContent !== content) banner.textContent = content;
    banner.hidden = !content;
  }

  renderNetworks() {
    this.newNetwork.update(this.view.networks, this.defaultNetwork());
    const move = this.dialogState?.move;
    if (move) {
      const client = this.view.clients.find(client => client.id === move.clientId);
      const networks = client ? this.moveNetworks(client) : [];
      move.field.update(networks, networks[0]?.id || "");
    }
  }

  clientActions(client) {
    const group = element("div", { className: "actions" });
    const add = (label, listener, write = true) => {
      const control = button(label, () => {
        if (this.canAct(write)) listener(control);
      });
      const focus = JSON.stringify([client.id, label]);
      this.rowFocus.set(control, focus);
      this.rowButtons.set(focus, { button: control, write });
      group.append(control);
    };
    add("Rename", opener => this.renameDialog(client, opener));
    add("Show passphrase", opener => void this.reveal(client, opener), false);
    if (this.moveNetworks(client).length) add("Move to network", opener => this.moveDialog(client, opener));
    if (client.pinned) {
      add("Forget device", opener => this.confirmClient("Forget device", "unpin", client, opener,
        "The device will disconnect. The next device that connects with this passphrase will be linked to it."));
    }
    add("Delete passphrase", opener => this.confirmClient("Delete passphrase", "remove", client, opener,
      "The device will disconnect and cannot reconnect with this passphrase."));
    return group;
  }

  renderClients() {
    const focus = this.rowFocus.get(this.shadowRoot.activeElement);
    this.rowButtons.clear();
    const clients = this.view.clients;
    const labels = ["Client", "Network", "Status", "Device", "Actions"];
    const body = element("tbody");
    const table = element("table", {}, element("thead", {}, element("tr", {},
      ...labels.map(label => element("th", { scope: "col" }, label)))), body);
    const list = element("div");
    for (const client of clients) {
      const title = element("div", {}, element("strong", {}, client.name || "Unnamed client"),
        element("small", {}, client.id));
      const network = element("div", {}, this.networkName(client.network),
        client.network_missing ? element("div", {}, badge("Network missing", "warning")) : null);
      const status = element("div", {},
        client.online ? badge("Online", "success") : badge(client.pinned ? "Offline" : "Not used yet"),
        client.online && metrics(client) ? element("small", {}, metrics(client)) : null);
      const device = deviceDetails(client);
      const actions = this.clientActions(client);
      if (this.narrow) {
        const details = element("dl");
        for (const [label, value] of [["Client ID", client.id], ["Network", network], ["Status", status], ["Device", device]]) {
          details.append(element("dt", {}, label), element("dd", {}, value));
        }
        list.append(element("article", {}, element("h3", {}, client.name || "Unnamed client"), details, actions));
      } else {
        body.append(element("tr", {}, ...[title, network, status, device, actions].map(cell => element("td", {}, cell))));
      }
    }
    this.clientsBody.replaceChildren(clients.length
      ? this.narrow ? list : element("div", { className: "table-wrap" }, table)
      : element("p", {}, "No clients yet."));
    this.unknownBody.replaceChildren(...this.view.unknown.map(device => element("li", {},
      deviceDetails(device), metrics(device) ? element("small", {}, metrics(device)) : null)));
    if (focus) (this.rowButtons.get(focus)?.button || this.refreshButton).focus({ preventScroll: true });
  }

  moveNetworks(client) {
    const current = client.network || this.defaultNetwork();
    return this.view.networks.filter(network => network.id !== current);
  }

  openDialog(title, opener, options = {}) {
    this.closeDialog(false);
    const dialog = element("dialog");
    dialog.setAttribute("role", "dialog");
    dialog.setAttribute("aria-modal", "true");
    dialog.setAttribute("aria-labelledby", "dialog-title");
    const state = { dialog, opener, ...options };
    this.dialogState = state;
    const dismiss = event => {
      event.preventDefault();
      if (this.dialogState === state) this.closeDialog();
    };
    dialog.addEventListener("cancel", dismiss);
    dialog.addEventListener("keydown", event => {
      if (event.key === "Escape") dismiss(event);
    });
    dialog.addEventListener("close", () => {
      if (this.dialogState === state) this.closeDialog();
    });
    dialog.append(element("h2", { id: "dialog-title" }, title));
    return state;
  }

  showDialog(state) {
    this.shadowRoot.append(state.dialog);
    state.dialog.showModal();
  }

  closeDialog(restoreFocus = true) {
    const state = this.dialogState;
    if (!state) return;
    this.dialogState = null;
    const { dialog, opener } = state;
    if (state.credential) {
      clearTimeout(state.timer);
      state.key = "";
      state.mask.textContent = "";
      this.clearQr(state);
    }
    if (dialog.open) dialog.close();
    dialog.replaceChildren();
    dialog.remove();
    if (restoreFocus && this.active) {
      const row = this.rowButtons.get(this.rowFocus.get(opener))?.button;
      const target = row || (opener?.isConnected && !opener.closest("[hidden]") ? opener : this.refreshButton);
      target.focus({ preventScroll: true });
    }
  }

  clientDialog(title, client, opener, submitLabel, fields, onSubmit, move) {
    const state = this.openDialog(title, opener, { write: true, move });
    const cancel = button("Cancel", () => this.closeDialog());
    const submit = button(submitLabel, null, { type: "submit", className: "primary" });
    const form = element("form", {}, ...fields, element("div", { className: "actions" }, cancel, submit));
    form.addEventListener("submit", event => {
      event.preventDefault();
      if (this.dialogState !== state || !this.canAct()) return;
      const data = onSubmit();
      if (data === null) return;
      this.closeDialog();
      if (data.type) void this.updateClient(data.type, client.id, data.fields);
    });
    state.dialog.append(element("p", {}, client.name || client.id), form);
    this.showDialog(state);
  }

  renameDialog(client, opener) {
    const name = nameField("rename-client-name", client.name);
    name.input.autofocus = true;
    this.clientDialog("Rename client", client, opener, "Save name", [name.node], () => {
      const value = name.evaluate();
      if (!value) {
        name.input.focus();
        return null;
      }
      return value === client.name ? {} : { type: "rename", fields: { name: value } };
    });
  }

  moveDialog(client, opener) {
    const field = networkField("move-client-network", "New network");
    const networks = this.moveNetworks(client);
    field.update(networks, networks[0]?.id || "");
    field.select.addEventListener("change", () => this.renderNetworks());
    const explanation = element("p", {},
      "Moving networks disconnects the device. It must reconnect on the new network and may lose access to services.");
    this.clientDialog("Move to network", client, opener, "Move to network", [explanation, field.node], () => {
      if (field.validate()) return { type: "move", fields: { network: field.select.value } };
      field.select.focus();
      return null;
    }, { clientId: client.id, field });
  }

  confirmClient(title, type, client, opener, explanation) {
    this.clientDialog(title, client, opener, title, [element("p", {}, explanation)], () => ({ type }));
  }

  openCredential(client, key, opener) {
    const state = this.openDialog("Passphrase and QR code", opener, { credential: true, key, ssid: null });
    state.mask = element("span", { className: "passphrase" }, "••••••••");
    state.ssidText = document.createTextNode("Checking SSID…");
    state.message = element("p", { className: "credential-status" });
    state.message.setAttribute("role", "status");
    state.message.setAttribute("aria-live", "polite");
    state.qrImage = element("div", { className: "qr-image", hidden: true });
    state.download = element("a", { className: "button-link", download: "edge-wifi-qr.png" }, "Download PNG");
    state.download.setAttribute("aria-disabled", "true");
    state.printButton = button("Print QR code", () => void this.printQr(state), { disabled: true });
    state.qrActions = element("div", { className: "actions", hidden: true },
      button("Copy QR image", () => void this.copyQr(state)), state.download, state.printButton);
    const togglePassword = button("Show password", () => {
      if (this.dialogState !== state || !this.active) return;
      state.showPassword = !state.showPassword;
      state.mask.textContent = state.showPassword ? state.key : "••••••••";
      togglePassword.textContent = state.showPassword ? "Hide password" : "Show password";
      this.credentialMessage(state, state.showPassword ? "Passphrase shown." : "Passphrase hidden.");
    });
    state.qrToggle = button("Show QR code", () => this.toggleQr(state), { disabled: true });
    const details = element("dl");
    for (const [label, value] of [
      ["Client", client.name || client.id], ["SSID", state.ssidText],
      ["Network", this.networkName(client.network)], ["Passphrase", state.mask],
    ]) {
      details.append(element("dt", {}, label), element("dd", {}, value));
    }
    state.dialog.append(details,
      element("div", { className: "actions" }, togglePassword,
        button("Copy passphrase", () => void this.copyPassphrase(state)), state.qrToggle),
      state.qrImage, state.qrActions,
      element("p", {}, "Anyone with this QR code can use the passphrase."),
      state.message,
      element("div", { className: "dialog-footer" }, button("Close", () => this.closeDialog(), { autofocus: true })));
    this.showDialog(state);
    state.timer = setTimeout(() => {
      if (this.dialogState === state) this.closeDialog();
    }, CREDENTIAL_LIFETIME);
  }

  setCredentialSsid(ssid) {
    const state = this.dialogState;
    if (!state?.credential || state.ssid === ssid) return;
    this.clearQr(state);
    state.ssid = ssid;
    state.ssidText.textContent = ssid || "Unavailable";
    state.qrToggle.disabled = !ssid;
    if (!ssid) {
      state.qrImage.append(element("p", { className: "warning" }, "QR code unavailable"));
      state.qrImage.hidden = false;
    }
  }

  async copyPassphrase(state) {
    if (this.dialogState !== state || !this.active) return;
    try {
      await navigator.clipboard.writeText(state.key);
      this.credentialMessage(state, "Passphrase copied.");
    } catch {
      this.credentialMessage(state, "Could not copy the passphrase. Use Show password to copy it manually.");
    }
  }

  toggleQr(state) {
    if (this.dialogState !== state || !this.active || !state.ssid) return;
    if (!state.qrImage.hidden) {
      this.clearQr(state);
      return;
    }
    const payload = wifiText(state.ssid, state.key);
    const svg = qrSvg(payload);
    if (svg) {
      svg.setAttribute("role", "img");
      svg.setAttribute("aria-label", "Wi-Fi connection QR code");
    }
    state.qrImage.append(svg || element("p", { className: "warning" }, "QR code unavailable"));
    state.qrImage.hidden = false;
    state.qrActions.hidden = !svg;
    state.qrToggle.textContent = "Hide QR code";
    if (svg) void this.prepareQrDownload(state, payload);
  }

  clearQr(state) {
    state.qrImage.querySelector("path")?.removeAttribute("d");
    state.qrImage.replaceChildren();
    state.qrImage.hidden = true;
    state.qrActions.hidden = true;
    state.qrToggle.textContent = "Show QR code";
    if (state.canvas) state.canvas.width = state.canvas.height = 0;
    state.canvas = null;
    state.png = null;
    state.printCleanup?.();
    state.printButton.disabled = true;
    state.download.removeAttribute("href");
    state.download.setAttribute("aria-disabled", "true");
    if (state.pngUrl) URL.revokeObjectURL(state.pngUrl);
    state.pngUrl = null;
  }

  credentialMessage(state, text) {
    if (this.dialogState === state && this.active) state.message.textContent = text;
  }

  async qrPng(state, payload) {
    const canvas = element("canvas");
    state.canvas = canvas;
    try {
      if (!qrToCanvas(qrMatrix(payload), canvas)) throw new Error("QR canvas is unavailable");
      return await new Promise((resolve, reject) => {
        canvas.toBlob(blob => {
          if (blob) resolve(blob);
          else reject(new Error("QR image is unavailable"));
        }, "image/png");
      });
    } finally {
      canvas.width = canvas.height = 0;
      if (state.canvas === canvas) state.canvas = null;
    }
  }

  async prepareQrDownload(state, payload) {
    const png = this.qrPng(state, payload);
    state.png = png;
    try {
      const blob = await png;
      if (state.png !== png || !this.active) return;
      state.pngUrl = URL.createObjectURL(blob);
      state.download.setAttribute("href", state.pngUrl);
      state.download.removeAttribute("aria-disabled");
      state.printButton.disabled = false;
    } catch {
      if (state.png === png) this.credentialMessage(state, "Could not prepare the QR image for download or printing.");
    }
  }

  async copyQr(state) {
    const png = state.png;
    if (this.dialogState !== state || !this.active || !png) return;
    const data = png.then(blob => {
      if (state.png !== png) throw new Error("QR image was closed");
      return blob;
    });
    // The browser may reject the clipboard item before consuming its data.
    void data.catch(() => {});
    try {
      await navigator.clipboard.write([new ClipboardItem({ "image/png": data })]);
      if (state.png === png) this.credentialMessage(state, "QR image copied.");
    } catch {
      if (state.png === png) this.credentialMessage(state, state.pngUrl
        ? "Could not copy the QR image. Use Download PNG instead."
        : "Could not copy the QR image.");
    }
  }

  async printQr(state) {
    if (this.dialogState !== state || !this.active || !state.pngUrl || state.printCleanup) return;
    const frame = element("iframe", { className: "print-frame", tabIndex: -1, title: "Print Wi-Fi QR code" });
    frame.setAttribute("aria-hidden", "true");
    let printWindow;
    let image;
    const cleanup = () => {
      clearTimeout(timer);
      printWindow?.removeEventListener("afterprint", cleanup);
      if (image) image.removeAttribute("src");
      frame.remove();
      state.printCleanup = null;
      state.printButton.disabled = false;
    };
    state.printCleanup = cleanup;
    state.printButton.disabled = true;
    const timer = setTimeout(() => {
      if (state.printCleanup !== cleanup) return;
      cleanup();
      this.credentialMessage(state, "The browser did not confirm printing. Try again or use Download PNG.");
    }, PRINT_TIMEOUT);
    try {
      state.dialog.append(frame);
      const printDocument = frame.contentDocument;
      printWindow = frame.contentWindow;
      printDocument.title = "Wi-Fi QR code";
      const heading = printDocument.createElement("h1");
      heading.append(printDocument.createTextNode(state.ssid));
      image = printDocument.createElement("img");
      image.alt = "Wi-Fi connection QR code";
      image.setAttribute("src", state.pngUrl);
      printDocument.body.replaceChildren(heading, image);
      await image.decode();
      if (state.printCleanup !== cleanup) return;
      if (!this.active) {
        cleanup();
        return;
      }
      printWindow.addEventListener("afterprint", cleanup, { once: true });
      printWindow.print();
    } catch {
      if (state.printCleanup === cleanup) {
        cleanup();
        this.credentialMessage(state, "Could not print the QR image. Use Download PNG instead.");
      }
    }
  }
}

if (!customElements.get("edge-wifi-panel")) {
  customElements.define("edge-wifi-panel", EdgeWifiPanel);
}
