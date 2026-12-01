"""Syntax and DOM/logic tests for the standalone frontend panel.

The DOM mock is deliberately small and dependency-free: it implements only the
standard element behaviour the panel uses, and it throws if the panel ever
assigns `innerHTML`.  `hass.callWS` and `hass.fetchWithAuth` are scripted so the
tests can assert every request payload and prove the credential handoff.
"""

import json
import os
import shutil
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
FRONTEND = ROOT / "custom_components/edge_wifi/frontend"
PANEL = FRONTEND / "edge-wifi-panel.js"
QR = FRONTEND / "qr.js"

NODE = shutil.which("node")
needs_node = pytest.mark.skipif(not NODE, reason="node is needed")


def ci_enabled() -> bool:
    return bool(os.environ.get("CI"))


HARNESS = r"""
import { readFileSync } from "node:fs";

class Event {
  constructor(type, init = {}) {
    this.type = type;
    this.bubbles = Boolean(init.bubbles);
    this.composed = Boolean(init.composed);
    this.detail = init.detail;
    this.defaultPrevented = false;
    this.target = null;
    this.currentTarget = null;
  }
  preventDefault() { this.defaultPrevented = true; }
  stopPropagation() { this.stopped = true; }
}

class CustomEvent extends Event {}

class TextNode {
  constructor(ownerDocument, data) {
    this.ownerDocument = ownerDocument;
    this.nodeKind = "text";
    this.parentNode = null;
    this.data = String(data);
  }
  get textContent() { return this.data; }
  set textContent(value) { this.data = String(value); }
  remove() { this.parentNode?.removeChild(this); }
}

function matches(node, selector) {
  if (node.nodeKind !== "element") return false;
  if (selector.startsWith(".")) return node.classList.contains(selector.slice(1));
  if (selector.startsWith("#")) return node.id === selector.slice(1);
  if (selector.startsWith("[")) {
    const body = selector.slice(1, -1);
    const equals = body.indexOf("=");
    if (equals < 0) return node.hasAttribute(body);
    const name = body.slice(0, equals);
    const expected = body.slice(equals + 1).replace(/^["']|["']$/g, "");
    return node.getAttribute(name) === expected;
  }
  return node.tagName === selector.toLowerCase();
}

class Node {
  constructor(ownerDocument, nodeKind) {
    this.ownerDocument = ownerDocument;
    this.nodeKind = nodeKind;
    this.parentNode = null;
    this.children = [];
    this.listeners = new Map();
  }
  appendChild(child) {
    if (child === null || child === undefined) return child;
    if (typeof child === "string") child = this.ownerDocument.createTextNode(child);
    if (child.parentNode) child.parentNode.removeChild(child);
    child.parentNode = this;
    this.children.push(child);
    return child;
  }
  append(...children) { for (const child of children) this.appendChild(child); }
  removeChild(child) {
    const index = this.children.indexOf(child);
    if (index >= 0) {
      this.children.splice(index, 1);
      child.parentNode = null;
    }
    return child;
  }
  replaceChildren(...children) {
    for (const child of [...this.children]) this.removeChild(child);
    this.append(...children);
  }
  remove() { this.parentNode?.removeChild(this); }
  get firstChild() { return this.children[0] ?? null; }
  get textContent() { return this.children.map(child => child.textContent).join(""); }
  set textContent(value) {
    this.replaceChildren();
    if (value !== null && value !== undefined && String(value) !== "") {
      this.appendChild(this.ownerDocument.createTextNode(String(value)));
    }
  }
  addEventListener(type, listener) {
    if (!this.listeners.has(type)) this.listeners.set(type, new Set());
    this.listeners.get(type).add(listener);
  }
  removeEventListener(type, listener) { this.listeners.get(type)?.delete(listener); }
  dispatchEvent(event) {
    event.target = this;
    let node = this;
    while (node) {
      event.currentTarget = node;
      for (const listener of [...(node.listeners.get(event.type) ?? [])]) listener.call(node, event);
      if (!event.bubbles) break;
      node = node.parentNode;
    }
    return !event.defaultPrevented;
  }
  descendants() {
    const out = [];
    for (const child of this.children) {
      if (child.nodeKind === "element") out.push(child);
      if (child.children) out.push(...child.descendants());
    }
    return out;
  }
  querySelectorAll(selector) {
    return this.descendants().filter(node => matches(node, selector));
  }
  querySelector(selector) { return this.querySelectorAll(selector)[0] ?? null; }
  closest(selector) {
    let node = this;
    while (node) {
      if (matches(node, selector)) return node;
      node = node.parentNode;
    }
    return null;
  }
  get isConnected() {
    let node = this;
    while (node) {
      if (node.nodeKind === "document") return true;
      node = node.parentNode;
    }
    return false;
  }
  getRootNode() {
    let node = this;
    while (node.parentNode) node = node.parentNode;
    return node;
  }
}

class Element extends Node {
  constructor(ownerDocument, tagName, namespaceURI = null) {
    super(ownerDocument, "element");
    this.tagName = tagName.toLowerCase();
    this.localName = this.tagName;
    this.namespaceURI = namespaceURI;
    this.attributes = new Map();
    this._value = undefined;
    this.open = false;
  }
  get id() { return this.getAttribute("id") ?? ""; }
  set id(value) { this.setAttribute("id", value); }
  get className() { return this.getAttribute("class") ?? ""; }
  set className(value) { this.setAttribute("class", value); }
  get hidden() { return this.hasAttribute("hidden"); }
  set hidden(value) { if (value) this.setAttribute("hidden", ""); else this.removeAttribute("hidden"); }
  get classList() {
    const owner = this;
    return {
      add(name) {
        const values = new Set(owner.className.split(/\s+/).filter(Boolean));
        values.add(name);
        owner.className = [...values].join(" ");
      },
      remove(name) {
        owner.className = owner.className.split(/\s+/).filter(value => value && value !== name).join(" ");
      },
      contains(name) { return owner.className.split(/\s+/).includes(name); },
      toggle(name, force) {
        const on = force === undefined ? !this.contains(name) : Boolean(force);
        if (on) this.add(name);
        else this.remove(name);
        return on;
      },
    };
  }
  setAttribute(name, value) { this.attributes.set(name, String(value)); }
  getAttribute(name) { return this.attributes.has(name) ? this.attributes.get(name) : null; }
  hasAttribute(name) { return this.attributes.has(name); }
  removeAttribute(name) { this.attributes.delete(name); }
  toggleAttribute(name, force) {
    const on = force === undefined ? !this.hasAttribute(name) : Boolean(force);
    if (on) this.setAttribute(name, "");
    else this.removeAttribute(name);
    return on;
  }
  get value() {
    if (this.tagName === "select") {
      if (this._value !== undefined && this._value !== "") return this._value;
      return this.options[0]?.value ?? "";
    }
    return this._value === undefined ? "" : this._value;
  }
  set value(value) { this._value = String(value); }
  get options() {
    return this.children.filter(child => child.tagName === "option").map(option => ({
      value: option.value,
      text: option.textContent,
    }));
  }
  focus() {
    this.ownerDocument.activeElement = this;
    const root = this.getRootNode();
    if (root.nodeKind === "shadow") root._activeElement = this;
  }
  click() {
    this.dispatchEvent(new Event("click", { bubbles: true, composed: true }));
    if (this.type === "submit" || this.getAttribute("type") === "submit") {
      this.closest("form")?.dispatchEvent(new Event("submit", { bubbles: true, cancelable: true }));
    }
  }
  showModal() { this.open = true; }
  close() {
    this.open = false;
    this.dispatchEvent(new Event("close"));
  }
  getContext() {
    return { fillStyle: "", fillRect() {} };
  }
  toBlob(callback, type = "image/png") {
    callback(new Blob(["qr"], { type }));
  }
  decode() { return Promise.resolve(); }
  get contentDocument() {
    if (!this._contentDocument) this._contentDocument = new Document();
    return this._contentDocument;
  }
  get contentWindow() {
    if (!this._contentWindow) {
      this._contentWindow = { addEventListener() {}, removeEventListener() {}, print() {} };
    }
    return this._contentWindow;
  }
  set innerHTML(_value) { throw new Error("innerHTML is forbidden in the panel"); }
  get innerHTML() { throw new Error("innerHTML is forbidden in the panel"); }
}

class ShadowRoot extends Node {
  constructor(host) {
    super(host.ownerDocument, "shadow");
    this.host = host;
    this._activeElement = null;
  }
  get activeElement() { return this._activeElement; }
}

class Document extends Node {
  constructor() {
    super(null, "document");
    this.ownerDocument = this;
    this.hidden = false;
    this.activeElement = null;
    this.body = new Element(this, "body");
    this.body.parentNode = this;
    this.children.push(this.body);
  }
  createElement(tagName) { return new Element(this, tagName); }
  createElementNS(namespaceURI, tagName) { return new Element(this, tagName, namespaceURI); }
  createTextNode(data) { return new TextNode(this, data); }
}

class HTMLElement extends Element {
  constructor() {
    super(document, "edge-wifi-panel");
    this._shadowRoot = null;
  }
  attachShadow() {
    this._shadowRoot = new ShadowRoot(this);
    return this._shadowRoot;
  }
  get shadowRoot() { return this._shadowRoot; }
}

const document = new Document();
const registry = new Map();
const waiting = new Map();
globalThis.document = document;
globalThis.HTMLElement = HTMLElement;
globalThis.CustomEvent = CustomEvent;
globalThis.Event = Event;
globalThis.customElements = {
  get(name) { return registry.get(name); },
  define(name, constructor) {
    if (registry.has(name)) throw new Error(`already defined: ${name}`);
    registry.set(name, constructor);
    for (const resolve of waiting.get(name) ?? []) resolve(constructor);
    waiting.delete(name);
  },
  whenDefined(name) {
    if (registry.has(name)) return Promise.resolve(registry.get(name));
    return new Promise(resolve => {
      if (!waiting.has(name)) waiting.set(name, []);
      waiting.get(name).push(resolve);
    });
  },
};

const timers = new Map();
let timerId = 0;
globalThis.setTimeout = (callback, delay) => {
  timerId += 1;
  timers.set(timerId, { callback, delay });
  return timerId;
};
globalThis.clearTimeout = id => { timers.delete(id); };
function pendingTimers(delay) {
  return [...timers.values()].filter(timer => timer.delay === delay).length;
}
function runTimer(delay) {
  const due = [...timers.entries()].filter(([, timer]) => timer.delay === delay);
  for (const [id, timer] of due) {
    timers.delete(id);
    timer.callback();
  }
  return due.length;
}
const createdUrls = [];
const revoked = [];
globalThis.URL.createObjectURL = blob => {
  const url = `blob:mock/${createdUrls.length + 1}`;
  createdUrls.push(url);
  return url;
};
globalThis.URL.revokeObjectURL = url => { revoked.push(url); };
globalThis.MutationObserver = class MutationObserver {
  observe() {}
  disconnect() {}
};
const clipboard = { text: "", writes: 0 };
Object.defineProperty(globalThis, "navigator", {
  configurable: true,
  value: { clipboard: { writeText: async text => { clipboard.text = text; clipboard.writes += 1; } } },
});
globalThis.ClipboardItem = class ClipboardItem { constructor(items) { this.items = items; } };

await import("./edge-wifi-panel.js");
const Panel = customElements.get("edge-wifi-panel");

function view(overrides = {}) {
  return {
    configured: true,
    ssid: "Edge Lab",
    legacy_conflict: false,
    networks: [
      { id: "iot", name: "IoT", vid: 20, default: true },
      { id: "guest", name: "Guest", vid: 30, default: false },
    ],
    clients: [
      {
        id: "c1", name: "Sensor 01", network: "iot", pinned: true, online: true,
        network_missing: false, device: "Sensor 01", hostname: "sensor-01",
        mac: "02:00:00:00:00:01", ip: "192.0.2.11", signal: -52, connected_time: 120,
      },
      {
        id: "c2", name: "Lamp 02", network: "guest", pinned: false, online: false,
        network_missing: true, device: "", hostname: "", mac: "02:00:00:00:00:02",
        ip: "", signal: null, connected_time: null,
      },
    ],
    unknown: [
      {
        device: "Phone", hostname: "phone-01", mac: "02:00:00:00:00:09",
        ip: "192.0.2.12", signal: -70, connected_time: 30,
      },
    ],
    ...overrides,
  };
}

function response(status, body) {
  return { ok: status >= 200 && status < 300, status, json: async () => body };
}

const mounted = [];
function teardown() {
  for (const panel of mounted) {
    if (panel.isConnected) panel.remove();
    panel.disconnectedCallback?.();
  }
  mounted.length = 0;
  document.body.replaceChildren();
  document.hidden = false;
  document.listeners.clear();
  timers.clear();
  createdUrls.length = 0;
  revoked.length = 0;
}

function clone(value) { return JSON.parse(JSON.stringify(value)); }

async function settle(rounds = 40) {
  for (let index = 0; index < rounds; index += 1) await Promise.resolve();
}

async function setup(options = {}) {
  teardown();
  const calls = [];
  const fetches = [];
  const scripts = options.scripts ?? {};
  let currentView = clone(options.view ?? view());
  const connection = { id: "connection-1" };
  const hass = {
    user: { id: options.userId ?? "admin-1", is_admin: options.admin ?? true },
    connection,
    connected: options.connected ?? true,
    async callWS(message) {
      calls.push(clone(message));
      if (message.type === "edge_wifi/list") {
        if (options.listError) throw options.listError;
        return clone(currentView);
      }
      const script = scripts[message.type];
      if (script) return clone(script(message, calls, fetches));
      if (message.type === "edge_wifi/add") {
        return {
          client: "c-new", id: "c-new", name: message.name,
          network: message.network, reveal_id: "reveal-add",
        };
      }
      if (message.type === "edge_wifi/reveal") {
        return { client: message.client, reveal_id: "reveal-show" };
      }
      return clone(currentView);
    },
    async fetchWithAuth(url, init) {
      fetches.push({ url, init, body: init?.body ? JSON.parse(init.body) : null });
      if (options.fetch) return options.fetch(url, init, fetches);
      const body = JSON.parse(init.body);
      return response(200, { client: body.client, id: body.client, key: options.key ?? "Test-Key-0123456789" });
    },
  };
  const panel = new Panel();
  document.body.appendChild(panel);
  panel.hass = hass;
  panel.connectedCallback();
  mounted.push(panel);
  await settle();
  return { panel, calls, fetches, hass, setView(next) { currentView = clone(next); } };
}

function buttons(root, label) {
  return root.querySelectorAll("button").filter(node => node.textContent.trim() === label);
}
function button(root, label) {
  const found = buttons(root, label)[0];
  if (!found) throw new Error(`button not found: ${label}`);
  return found;
}
function assert(condition, message) {
  if (!condition) throw new Error(message);
}
function dialog(panel) { return panel.shadowRoot.querySelector("dialog"); }
function section(panel, title) {
  const found = panel.shadowRoot.querySelectorAll("section")
    .find(node => node.querySelector("h2")?.textContent === title);
  if (!found) throw new Error(`section not found: ${title}`);
  return found;
}
function control(panel, id) {
  const found = panel.shadowRoot.querySelector(`#${id}`);
  if (!found) throw new Error(`control not found: ${id}`);
  return found;
}
function submit(panel) {
  panel.shadowRoot.querySelector("form").dispatchEvent(new Event("submit"));
}
function mutations(calls) {
  return calls.filter(message => ["rename", "move", "unpin", "remove", "add"]
    .includes(message.type.split("/")[1]));
}

const scenarios = {};

scenarios.non_admin = async () => {
  const { panel, calls, fetches } = await setup({ admin: false });
  assert(panel.shadowRoot.textContent.includes("Administrator access is required."),
    "non-admin guidance missing");
  assert(calls.length === 0, `non-admin made WS calls: ${JSON.stringify(calls)}`);
  assert(fetches.length === 0, "non-admin made HTTP calls");
};

scenarios.unconfigured = async () => {
  const { panel } = await setup({ view: view({
    configured: false, ssid: null, networks: [], clients: [], unknown: [],
  }) });
  const text = panel.shadowRoot.textContent;
  assert(text.includes("Not configured"), "unconfigured title missing");
  assert(text.includes("Set up the router in Settings"), "setup guidance missing");
  assert(section(panel, "New client").hidden, "unconfigured panel must not offer the add form");
};

scenarios.list_rendering = async () => {
  const { panel } = await setup();
  const text = panel.shadowRoot.textContent;
  for (const expected of [
    "Edge Lab", "IoT", "VLAN 20", "Sensor 01", "Online", "Lamp 02",
    "Network missing", "Not used yet", "Phone", "phone-01",
    "Devices connected without a client passphrase",
  ]) assert(text.includes(expected), `missing rendered value: ${expected}`);
};

scenarios.markup_is_text = async () => {
  const markup = '<img src=x onerror=alert(1)>';
  const { panel } = await setup({ view: view({
    ssid: markup,
    networks: [{ id: "iot", name: "<b>bad</b>", vid: 20, default: true }],
    clients: [{ ...view().clients[0], name: "<b>bad</b>", device: markup, hostname: markup }],
    unknown: [{ ...view().unknown[0], device: markup, hostname: "<b>bad</b>" }],
  }) });
  const text = panel.shadowRoot.textContent;
  assert(text.includes(markup), "markup-like SSID is not shown as text");
  assert(text.includes("<b>bad</b>"), "markup-like client name is not shown as text");
  assert(panel.shadowRoot.querySelectorAll("img").length === 0, "injected img element");
  assert(panel.shadowRoot.querySelectorAll("b").length === 0, "injected b element");
};

scenarios.error_strings_are_text = async () => {
  const markup = '<img src=x onerror=alert(1)>';
  const failedList = await setup({ listError: { code: markup, message: markup } });
  await settle();
  assert(failedList.panel.shadowRoot.textContent.includes("Could not refresh the router status."),
    "list failure fallback missing");
  assert(failedList.panel.shadowRoot.querySelectorAll("img").length === 0,
    "injected element from a list error");
  teardown();
  const failedReveal = await setup({
    scripts: {
      "edge_wifi/reveal": () => { throw { code: markup, message: markup }; },
    },
  });
  button(failedReveal.panel.shadowRoot, "Show passphrase").click();
  await settle();
  assert(failedReveal.panel.shadowRoot.textContent.includes("Could not show the passphrase."),
    "reveal failure fallback missing");
  assert(failedReveal.panel.shadowRoot.querySelectorAll("img").length === 0,
    "injected element from an action error");
  assert(failedReveal.panel.shadowRoot.querySelectorAll("b").length === 0,
    "injected element from an action error");
};

scenarios.add_and_http_reveal = async () => {
  const { panel, calls, fetches } = await setup();
  control(panel, "client-name").value = "Sensor 01";
  control(panel, "client-network").value = "iot";
  submit(panel);
  await settle();
  const add = calls.find(message => message.type === "edge_wifi/add");
  assert(add, "add command not sent");
  assert(!Object.hasOwn(add, "key"), "add payload leaked a key");
  assert(fetches.length === 1, `expected one reveal fetch, got ${fetches.length}`);
  const fetchCall = fetches[0];
  assert(fetchCall.url === "/api/edge_wifi/reveal", `wrong reveal URL ${fetchCall.url}`);
  assert(fetchCall.init.method === "POST", "reveal fetch is not a POST");
  assert(fetchCall.body.client === "c-new" && fetchCall.body.reveal_id === "reveal-add",
    `wrong reveal body ${JSON.stringify(fetchCall.body)}`);
  const open = dialog(panel);
  assert(open, "credential dialog did not open");
  assert(open.textContent.includes("••••••••"), "passphrase is not masked by default");
  assert(!open.textContent.includes("Test-Key-0123456789"), "passphrase leaked while masked");
  button(open, "Show password").click();
  assert(open.textContent.includes("Test-Key-0123456789"), "Show password did not reveal");
  button(open, "Hide password").click();
  assert(!open.textContent.includes("Test-Key-0123456789"), "Hide password did not mask");
  button(open, "Show QR code").click();
  assert(!open.querySelector(".qr-image").hidden, "QR image is still hidden");
  const svg = open.querySelector("svg");
  assert(svg && svg.querySelector("rect") && svg.querySelector("path"), "QR SVG structure missing");
  button(open, "Close").click();
  await settle();
  assert(dialog(panel) === null, "dialog was not removed on close");
  assert(!panel.shadowRoot.textContent.includes("Test-Key-0123456789"),
    "passphrase survived closing the dialog");
};

scenarios.add_expired_reveal = async () => {
  const { panel } = await setup({
    fetch: async () => response(403, { error: "expired_reveal" }),
  });
  control(panel, "client-name").value = "Sensor 01";
  control(panel, "client-network").value = "iot";
  submit(panel);
  await settle();
  const text = panel.shadowRoot.textContent;
  assert(text.includes("Request a fresh reveal"), "no recovery action for an expired reveal");
  assert(!dialog(panel), "expired reveal still opened the dialog");
};

scenarios.reveal_flow_and_errors = async () => {
  let fail = false;
  const { panel, calls, fetches } = await setup({
    fetch: async () => fail
      ? response(403, { error: "expired_reveal" })
      : response(200, { client: "c1", id: "c1", key: "Revealed-Key-9876" }),
  });
  button(panel.shadowRoot, "Show passphrase").click();
  await settle();
  const reveal = calls.find(message => message.type === "edge_wifi/reveal");
  assert(reveal && reveal.client === "c1", "reveal command missing or wrong client");
  assert(!Object.hasOwn(reveal, "key"), "reveal payload leaked a key");
  assert(fetches.length === 1 && fetches[0].body.reveal_id === "reveal-show",
    "reveal HTTP body is wrong");
  assert(dialog(panel)?.textContent.includes("••••••••"), "revealed key is not masked");
  assert(!dialog(panel)?.textContent.includes("Revealed-Key-9876"), "revealed key visible by default");
  button(dialog(panel), "Show password").click();
  assert(dialog(panel)?.textContent.includes("Revealed-Key-9876"), "revealed key missing");
  button(dialog(panel), "Close").click();
  await settle();
  fail = true;
  button(panel.shadowRoot, "Show passphrase").click();
  await settle();
  assert(panel.shadowRoot.textContent.includes("This passphrase request expired"),
    "expired reveal message missing");
  assert(!dialog(panel), "expired reveal opened a dialog");
};

scenarios.credential_cleanup = async () => {
  const { panel } = await setup();
  button(panel.shadowRoot, "Show passphrase").click();
  await settle();
  assert(dialog(panel), "reveal dialog did not open");
  document.hidden = true;
  document.dispatchEvent(new Event("visibilitychange"));
  await settle();
  assert(!dialog(panel), "dialog survived hiding the page");
  assert(!panel.shadowRoot.textContent.includes("Test-Key-0123456789"),
    "passphrase survived hiding the page");
  document.hidden = false;
  button(panel.shadowRoot, "Show passphrase").click();
  await settle();
  assert(dialog(panel), "reveal dialog did not reopen");
  panel.remove();
  panel.disconnectedCallback();
  assert(!dialog(panel), "dialog survived disconnection");
  assert(!panel.shadowRoot.textContent.includes("Test-Key-0123456789"),
    "passphrase survived disconnection");
};

scenarios.confirmations = async () => {
  const { panel, calls } = await setup();
  const count = () => mutations(calls).length;
  const begin = count();
  button(panel.shadowRoot, "Move to network").click();
  assert(dialog(panel)?.textContent.includes("disconnects the device"),
    "move confirmation explanation missing");
  button(dialog(panel), "Cancel").click();
  await settle();
  assert(count() === begin, "cancelling move still sent a mutation");
  button(panel.shadowRoot, "Move to network").click();
  dialog(panel).querySelector("select").value = "guest";
  button(dialog(panel), "Move to network").click();
  await settle();
  assert(calls.some(message => message.type === "edge_wifi/move" && message.network === "guest"),
    "confirming move did not send the command");

  const afterMove = count();
  button(panel.shadowRoot, "Forget device").click();
  assert(dialog(panel)?.textContent.includes("next device"),
    "unpin confirmation explanation missing");
  button(dialog(panel), "Cancel").click();
  await settle();
  assert(count() === afterMove, "cancelling unpin still sent a mutation");
  button(panel.shadowRoot, "Forget device").click();
  button(dialog(panel), "Forget device").click();
  await settle();
  assert(calls.some(message => message.type === "edge_wifi/unpin"), "unpin command missing");

  const afterUnpin = count();
  button(panel.shadowRoot, "Delete passphrase").click();
  assert(dialog(panel)?.textContent.includes("cannot reconnect"),
    "remove confirmation explanation missing");
  button(dialog(panel), "Cancel").click();
  await settle();
  assert(count() === afterUnpin, "cancelling remove still sent a mutation");
  button(panel.shadowRoot, "Delete passphrase").click();
  button(dialog(panel), "Delete passphrase").click();
  await settle();
  assert(calls.some(message => message.type === "edge_wifi/remove"), "remove command missing");
};

scenarios.legacy_conflict = async () => {
  const { panel, calls } = await setup({ view: view({ legacy_conflict: true }) });
  assert(panel.shadowRoot.textContent.includes("Disable the legacy Edge Rules integration"),
    "legacy conflict banner missing");
  assert(button(panel.shadowRoot, "Generate passphrase").getAttribute("aria-disabled") === "true",
    "add button is not disabled during a legacy conflict");
  assert(buttons(panel.shadowRoot, "Rename")[0]?.getAttribute("aria-disabled") === "true",
    "a mutation button is not disabled during a legacy conflict");
  assert(buttons(panel.shadowRoot, "Show passphrase")[0]?.getAttribute("aria-disabled") === "false",
    "reveal should remain available during a legacy conflict");
  const before = mutations(calls).length;
  control(panel, "client-name").value = "Sensor 01";
  submit(panel);
  await settle();
  assert(mutations(calls).length === before, "legacy conflict did not block add");
};

scenarios.narrow_and_sidebar = async () => {
  const { panel } = await setup();
  panel.narrow = true;
  assert(panel.shadowRoot.querySelector("main").classList.contains("narrow"), "narrow class missing");
  let event = null;
  panel.addEventListener("hass-toggle-menu", received => { event = received; });
  button(panel.shadowRoot, "Open sidebar").click();
  assert(event, "fallback sidebar button did not dispatch hass-toggle-menu");
  assert(event.bubbles && event.composed, "sidebar event is not bubbling and composed");
  panel.narrow = false;
  assert(!panel.shadowRoot.querySelector("main").classList.contains("narrow"), "narrow class was not removed");
};

scenarios.hass_disconnected = async () => {
  let hang = false;
  const { panel, calls, fetches, hass } = await setup({
    fetch: (url, init) => {
      if (hang) {
        return new Promise((resolve, reject) => {
          init.signal?.addEventListener("abort", () => {
            const error = new Error("aborted");
            error.name = "AbortError";
            reject(error);
          });
        });
      }
      const body = JSON.parse(init.body);
      return response(200, { client: body.client, id: body.client, key: "Test-Key-0123456789" });
    },
  });
  button(panel.shadowRoot, "Show passphrase").click();
  await settle();
  assert(dialog(panel), "reveal dialog did not open");
  button(dialog(panel), "Show QR code").click();
  await settle();
  assert(!dialog(panel).querySelector(".qr-image").hidden, "QR image is hidden");
  const qrUrl = createdUrls.at(-1);
  assert(qrUrl, "QR image did not prepare a Blob URL");
  const listsBefore = calls.filter(message => message.type === "edge_wifi/list").length;

  // The same connection object only loses `connected`; polling must stop and
  // the open credential material must be discarded immediately.
  hass.connected = false;
  panel.hass = hass;
  await settle();
  assert(!panel.active, "panel stayed active while hass.connected was false");
  assert(!dialog(panel), "disconnect did not clear the credential dialog");
  assert(panel.dialogState === null, "disconnect kept the credential state");
  assert(!panel.shadowRoot.textContent.includes("Test-Key-0123456789"),
    "disconnect kept the revealed passphrase");
  assert(revoked.includes(qrUrl), "disconnect did not revoke the QR Blob URL");
  assert(pendingTimers(5000) === 0, "polling timer survived disconnect");
  runTimer(5000);
  await settle();
  assert(calls.filter(message => message.type === "edge_wifi/list").length === listsBefore,
    "polling continued while hass.connected was false");

  // Reconnect and disconnect again while the reveal fetch is still pending.
  hass.connected = true;
  panel.hass = hass;
  await settle();
  hang = true;
  button(panel.shadowRoot, "Show passphrase").click();
  await settle();
  assert(fetches.length, "reveal fetch did not start");
  const signal = fetches.at(-1).init.signal;
  assert(signal && !signal.aborted, "reveal signal was aborted before disconnect");
  hass.connected = false;
  panel.hass = hass;
  await settle();
  assert(signal.aborted, "disconnect did not abort the pending reveal fetch");
  assert(!panel.shadowRoot.textContent.includes("Test-Key-0123456789"),
    "aborted reveal still exposed the passphrase");
};

scenarios.selected_network_disappears = async () => {
  const { panel, calls, setView } = await setup();
  const select = control(panel, "client-network");
  select.value = "guest";
  select.dispatchEvent(new Event("change"));
  setView(view({ networks: [{ id: "iot", name: "IoT", vid: 20, default: true }] }));
  button(panel.shadowRoot, "Refresh").click();
  await settle();
  assert(select.value === "guest", "the unavailable selection was silently dropped");
  const unavailable = select.children.find(option => option.value === "guest");
  assert(unavailable, "the unavailable option disappeared");
  assert(unavailable.disabled === true, "the unavailable option is still selectable");
  assert(unavailable.textContent.includes("unavailable"), "the unavailable option is not labelled");
  assert(select.getAttribute("aria-invalid") === "true", "the select is not marked invalid");
  assert(button(panel.shadowRoot, "Generate passphrase").getAttribute("aria-disabled") === "true",
    "the add button is not blocked for an unavailable network");
  control(panel, "client-name").value = "Sensor 01";
  const before = calls.filter(message => message.type === "edge_wifi/add").length;
  submit(panel);
  await settle();
  assert(calls.filter(message => message.type === "edge_wifi/add").length === before,
    "the form submitted with an unavailable network");
  select.value = "iot";
  select.dispatchEvent(new Event("change"));
  submit(panel);
  await settle();
  const adds = calls.filter(message => message.type === "edge_wifi/add");
  assert(adds.length === before + 1, "the form did not submit after choosing an available network");
  assert(adds.at(-1).network === "iot", "the wrong network was submitted");
};

scenarios.credential_dialog_announcements = async () => {
  const { panel } = await setup();
  button(panel.shadowRoot, "Show passphrase").click();
  await settle();
  const open = dialog(panel);
  assert(open, "credential dialog did not open");
  assert(!open.hasAttribute("aria-live"), "the credential dialog itself announces every change");
  const status = open.querySelector('[role="status"]');
  assert(status, "no dedicated status region in the credential dialog");
  assert(status !== open, "the dialog itself is the status region");
  button(open, "Show password").click();
  assert(open.textContent.includes("Test-Key-0123456789"), "Show password did not reveal the key");
  assert(!status.textContent.includes("Test-Key-0123456789"),
    "the plaintext key entered the live region");
  assert(!open.hasAttribute("aria-live"), "revealing the key added aria-live to the dialog");
};

scenarios.credential_timer = async () => {
  const { panel } = await setup();
  button(panel.shadowRoot, "Show passphrase").click();
  await settle();
  const open = dialog(panel);
  assert(open, "credential dialog did not open");
  button(open, "Show QR code").click();
  await settle();
  assert(!open.querySelector(".qr-image").hidden, "QR image is hidden");
  const qrUrl = createdUrls.at(-1);
  assert(qrUrl, "QR image did not prepare a Blob URL");
  assert(pendingTimers(60000) === 1, "the 60 s credential timer is not armed");
  assert(runTimer(60000) === 1, "the 60 s credential timer did not fire");
  await settle();
  assert(!dialog(panel), "the credential dialog survived its timer");
  assert(!panel.shadowRoot.textContent.includes("Test-Key-0123456789"),
    "the passphrase survived its timer");
  assert(!panel.shadowRoot.querySelector(".qr-image"), "the QR code survived its timer");
  assert(revoked.includes(qrUrl), "the timer did not revoke the QR Blob URL");
  assert(pendingTimers(60000) === 0, "the fired timer is still pending");

  button(panel.shadowRoot, "Show passphrase").click();
  await settle();
  assert(dialog(panel), "the credential dialog did not reopen");
  assert(pendingTimers(60000) === 1, "the reopened credential timer is not armed");
  panel.disconnectedCallback();
  assert(pendingTimers(60000) === 0, "disconnection did not cancel the credential timer");
  assert(!dialog(panel), "disconnection did not clear the credential dialog");
  assert(!panel.shadowRoot.textContent.includes("Test-Key-0123456789"),
    "disconnection kept the passphrase");
};

scenarios.blob_url_revocation = async () => {
  const { panel } = await setup();
  button(panel.shadowRoot, "Show passphrase").click();
  await settle();
  let open = dialog(panel);
  assert(open, "credential dialog did not open");
  button(open, "Show QR code").click();
  await settle();
  assert(createdUrls.length === 1, "the QR download URL was not created");
  const downloadUrl = createdUrls.at(-1);
  const download = open.querySelectorAll("a")
    .find(node => node.textContent.trim() === "Download PNG");
  assert(download, "the download link is missing");
  assert(download.getAttribute("href") === downloadUrl,
    "the download link is not wired to the Blob URL");
  assert(download.getAttribute("aria-disabled") !== "true", "the download link stayed disabled");
  button(open, "Print QR code").click();
  await settle();
  assert(open.querySelector("iframe"), "the print frame did not open");
  document.hidden = true;
  document.dispatchEvent(new Event("visibilitychange"));
  await settle();
  assert(!dialog(panel), "hiding the page did not close the dialog");
  assert(revoked.includes(downloadUrl), "hiding the page did not revoke the download Blob URL");

  document.hidden = false;
  button(panel.shadowRoot, "Show passphrase").click();
  await settle();
  open = dialog(panel);
  button(open, "Show QR code").click();
  await settle();
  assert(createdUrls.length === 2, "the second QR download URL was not created");
  const closeUrl = createdUrls.at(-1);
  button(open, "Close").click();
  await settle();
  assert(!dialog(panel), "closing the dialog did not remove it");
  assert(revoked.includes(closeUrl), "closing the dialog did not revoke the download Blob URL");
};

const results = {};
for (const [name, scenario] of Object.entries(scenarios)) {
  try {
    await scenario();
    results[name] = true;
  } catch (error) {
    results[name] = String(error?.stack ?? error);
  } finally {
    teardown();
  }
}
console.log(JSON.stringify(results));
"""


def test_node_available_in_ci():
    """Fail CI when Node is missing instead of skipping the panel coverage."""
    if not ci_enabled():
        return
    assert NODE, "CI requires node so the frontend panel tests never silently skip"


@pytest.fixture(scope="module")
def panel_results(tmp_path_factory):
    if not NODE:
        pytest.skip("node is needed")
    directory = tmp_path_factory.mktemp("panel")
    shutil.copyfile(QR, directory / "qr.js")
    shutil.copyfile(PANEL, directory / "edge-wifi-panel.js")
    (directory / "package.json").write_text(json.dumps({"type": "module"}))
    (directory / "harness.mjs").write_text(HARNESS)
    completed = subprocess.run(
        ["node", "harness.mjs"],
        cwd=directory,
        check=False,
        capture_output=True,
        text=True,
        timeout=120,
    )
    assert completed.returncode == 0, completed.stderr
    return json.loads(completed.stdout)


@needs_node
def test_panel_syntax():
    completed = subprocess.run(
        ["node", "--check", str(PANEL)], check=False, capture_output=True, text=True
    )
    assert completed.returncode == 0, completed.stderr


@needs_node
def test_qr_syntax():
    completed = subprocess.run(
        ["node", "--check", str(QR)], check=False, capture_output=True, text=True
    )
    assert completed.returncode == 0, completed.stderr


def test_panel_uses_no_inner_html():
    source = PANEL.read_text()
    assert "innerHTML" not in source
    assert "insertAdjacentHTML" not in source
    assert "document.write" not in source


@needs_node
def test_panel_dom_contract(panel_results):
    failures = {name: detail for name, detail in panel_results.items() if detail is not True}
    assert not failures, json.dumps(failures, indent=2)
    assert len(panel_results) == 17
