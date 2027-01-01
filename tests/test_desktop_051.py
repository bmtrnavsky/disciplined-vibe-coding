#!/usr/bin/env python3
"""Tests for the opt-in DVC desktop plugin and its read-only waiting-request route."""

import importlib.util
import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
SCRIPTS = ROOT / "scripts"
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))
if str(SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCRIPTS))

import dvc_consent  # noqa: E402


NODE_HARNESS = r"""
import fs from 'node:fs'
import vm from 'node:vm'

const scenario = JSON.parse(process.argv[1])
const pluginPath = process.argv[2]
const rawSource = fs.readFileSync(pluginPath, 'utf8')

// Strip ESM import lines and replace export default with module capture so the
// plain ESM file executes directly inside an isolated Node vm context.
const imports = []
const stripped = rawSource
  .replace(/^\s*import\s+[\s\S]*?from\s+['"]([^'"]+)['"]\s*;?\s*$/gm, (_, spec) => {
    imports.push(spec)
    return ''
  })
  .replace(/\bexport\s+default\s+/, 'globalThis.__PLUGIN__ = ')

const osCalls = []
const hostCalls = []
const restCalls = []
const rpcCalls = []
const rpcTimeouts = []
const pendingRpcs = []
const paletteItems = []
const settingsPages = []
let settingsPagesRegistered = 0
const intervals = []
const disposers = []
const store = Object.assign({}, scenario.initialStorage || {})

function collectText(node) {
  if (node === null || node === undefined || typeof node === 'boolean') return ''
  if (typeof node === 'string' || typeof node === 'number') return String(node)
  if (Array.isArray(node)) return node.map(collectText).join('')
  if (typeof node === 'object') {
    if (typeof node._fn === 'function' && node._fn !== mockButton && node._fn !== mockListRow) {
      return collectText(node._fn(node.props || {}))
    }
    if (node.props) return collectText(node.props.children)
  }
  return ''
}

function createElement(type, props, key) {
  return {
    type: typeof type === 'function' ? (type.displayName || type.name || 'Component') : type,
    _fn: typeof type === 'function' ? type : null,
    props: props || {},
    key: key === undefined ? null : key,
  }
}

const mockButton = function Button() {}
mockButton.displayName = 'Button'
const mockListRow = function ListRow() {}
mockListRow.displayName = 'ListRow'

function serializeNode(node) {
  if (node === null || node === undefined || typeof node === 'boolean') return null
  if (typeof node === 'string' || typeof node === 'number') return String(node)
  if (Array.isArray(node)) return node.map(serializeNode)
  if (typeof node === 'object') {
    if (typeof node._fn === 'function' && node._fn !== mockButton && node._fn !== mockListRow) {
      return serializeNode(node._fn(node.props || {}))
    }
    const props = {}
    for (const [k, v] of Object.entries(node.props || {})) {
      if (k === 'onClick') {
        props.hasOnClick = typeof v === 'function'
      } else if (k === 'children' || k === 'title' || k === 'description' || k === 'below' || k === 'action' || k === 'hint') {
        props[k] = serializeNode(v)
      } else {
        props[k] = v
      }
    }
    return { type: node.type, props }
  }
  return String(node)
}

function findButton(node, label) {
  if (!node || typeof node !== 'object') return null
  if (Array.isArray(node)) {
    for (const item of node) {
      const hit = findButton(item, label)
      if (hit) return hit
    }
    return null
  }
  if (node._fn === mockButton) {
    const text = collectText(node.props && node.props.children).trim()
    if (!label || text === label) return node
  }
  if (typeof node._fn === 'function' && node._fn !== mockButton && node._fn !== mockListRow) {
    return findButton(node._fn(node.props || {}), label)
  }
  const props = node.props || {}
  for (const k of ['children', 'title', 'description', 'below', 'action', 'hint']) {
    const hit = findButton(props[k], label)
    if (hit) return hit
  }
  return null
}

let docState = Object.assign(
  { hidden: false, visibilityState: 'visible', focused: true },
  scenario.initialDoc || {}
)
let focusedSessionId = Object.prototype.hasOwnProperty.call(scenario, 'focusedSessionId')
  ? scenario.focusedSessionId
  : 'sess-123'
let currentEpoch = scenario.initialEpoch ?? 1
let pollQueue = Array.isArray(scenario.pollResponses) ? scenario.pollResponses.slice() : []
let pollIndex = 0

function nextPollResponse() {
  if (pollQueue.length === 0) return { requests: [] }
  const idx = Math.min(pollIndex, pollQueue.length - 1)
  pollIndex += 1
  return pollQueue[idx]
}

const mockHost = {
  state: {
    focusedSessionId: { get: () => focusedSessionId },
    gateway: { get: () => scenario.gatewayState || 'open' },
  },
  notify: (payload) => { hostCalls.push(payload) },
  request: (method, params, timeoutMs) => {
    rpcCalls.push({ method, params })
    rpcTimeouts.push(timeoutMs === undefined ? null : timeoutMs)
    if (scenario.rpcReject) {
      return Promise.reject(new Error('rpc failed'))
    }
    const output = Array.isArray(scenario.rpcOutputs) && scenario.rpcOutputs.length > 0
      ? scenario.rpcOutputs[Math.min(rpcCalls.length - 1, scenario.rpcOutputs.length - 1)]
      : (Object.prototype.hasOwnProperty.call(scenario, 'rpcOutput') ? scenario.rpcOutput : 'ok')
    const delayMs = Number(scenario.rpcDelayMs || 0)
    const resultPromise = delayMs > 0
      ? new Promise((resolve) => setTimeout(() => resolve({ output }), delayMs))
      : Promise.resolve({ output })
    pendingRpcs.push(resultPromise)
    return resultPromise
  },
}

const mockCtx = {
  source: 'plugin:disciplined-vibe-coding',
  os: {
    notify: (payload) => { osCalls.push(payload) },
  },
  storage: {
    get: (key, fallback) => (Object.prototype.hasOwnProperty.call(store, key) ? store[key] : fallback),
    set: (key, value) => { store[key] = value },
    remove: (key) => { delete store[key] },
  },
  rest: (path, opts) => {
    restCalls.push({ path, opts: opts || null })
    const item = nextPollResponse()
    if (item && item.__error) {
      return Promise.reject(new Error(item.__error))
    }
    if (item && item.__advanceEpoch) {
      currentEpoch += 1
      return Promise.resolve(item.data)
    }
    return Promise.resolve(item)
  },
  setInterval: (fn, ms) => {
    const entry = { fn, ms, cleared: false }
    intervals.push(entry)
    return () => { entry.cleared = true }
  },
  register: (contrib) => {
    paletteItems.push(contrib)
    return () => {}
  },
  registerSettingsPage: (page) => {
    const entry = {
      id: page.id,
      title: page.title,
      icon: page.icon ?? null,
      order: page.order ?? null,
      render: page.render,
    }
    settingsPages.push(entry)
    settingsPagesRegistered += 1
    const dispose = () => {
      const idx = settingsPages.indexOf(entry)
      if (idx !== -1) settingsPages.splice(idx, 1)
    }
    disposers.push(dispose)
    return dispose
  },
  onDispose: (fn) => { disposers.push(fn) },
}

const sandbox = {
  globalThis: null,
  host: mockHost,
  gatewayActivationEpoch: () => currentEpoch,
  Button: mockButton,
  ListRow: mockListRow,
  jsx: createElement,
  jsxs: createElement,
  document: {
    get hidden() { return Boolean(docState.hidden) },
    get visibilityState() { return docState.visibilityState || 'visible' },
    hasFocus: () => Boolean(docState.focused),
  },
  Promise,
  Set,
  Map,
  Array,
  Object,
  String,
  Number,
  Boolean,
  JSON,
  Error,
  console,
}
sandbox.globalThis = sandbox

vm.runInNewContext(stripped, sandbox, { filename: pluginPath })

const plugin = sandbox.__PLUGIN__
const flush = () => new Promise((resolve) => setTimeout(resolve, 15))

async function run() {
  plugin.register(mockCtx)
  await flush()

  if (scenario.steps) {
    for (const step of scenario.steps) {
      if (step.type === 'doc') {
        docState = Object.assign({}, docState, step.value)
      } else if (step.type === 'session') {
        focusedSessionId = step.value
      } else if (step.type === 'poll') {
        for (const interval of intervals) {
          if (!interval.cleared) interval.fn()
        }
        await flush()
      } else if (step.type === 'clickOs') {
        const target = osCalls[step.index ?? osCalls.length - 1]
        if (target && typeof target.onActivate === 'function') {
          await target.onActivate()
        }
        await Promise.allSettled(pendingRpcs)
        await flush()
      } else if (step.type === 'clickToast') {
        const target = hostCalls[step.index ?? hostCalls.length - 1]
        if (target && target.action && typeof target.action.onClick === 'function') {
          await target.action.onClick()
        }
        await Promise.allSettled(pendingRpcs)
        await flush()
      } else if (step.type === 'clickSettingsButton') {
        const page = step.pageId
          ? settingsPages.find((p) => p.id === step.pageId)
          : settingsPages[0]
        if (!page || typeof page.render !== 'function') {
          throw new Error('Settings page not registered: ' + (step.pageId || '<first>'))
        }
        const tree = page.render()
        const btn = findButton(tree, step.label)
        if (!btn || !btn.props || typeof btn.props.onClick !== 'function') {
          throw new Error('Settings button not found: ' + (step.label || '<any>'))
        }
        await btn.props.onClick()
        await Promise.allSettled(pendingRpcs)
        await flush()
      } else if (step.type === 'dispose') {
        for (const fn of disposers) fn()
      }
    }
  }

  const out = {
    imports,
    id: plugin.id,
    name: plugin.name,
    defaultEnabled: plugin.defaultEnabled,
    osCalls: osCalls.map((c) => ({
      title: c.title,
      body: c.body,
      hasOnActivate: typeof c.onActivate === 'function',
      actionsCount: Array.isArray(c.actions) ? c.actions.length : 0,
    })),
    hostCalls: hostCalls.map((c) => ({
      kind: c.kind,
      title: c.title,
      message: c.message,
      hasAction: Boolean(c.action && typeof c.action.onClick === 'function'),
      actionLabel: c.action ? c.action.label : null,
    })),
    restCalls,
    rpcCalls,
    rpcTimeouts,
    intervalsCount: intervals.length,
    intervalsCleared: intervals.every((e) => e.cleared),
    storage: store,
    paletteCount: paletteItems.length,
    settingsPagesRegistered,
    settingsPages: settingsPages.map((p) => ({
      id: p.id,
      title: p.title,
      icon: p.icon,
      order: p.order,
      tree: typeof p.render === 'function' ? serializeNode(p.render()) : null,
    })),
  }
  process.stdout.write(JSON.stringify(out))
}

run().catch((err) => {
  process.stderr.write(String(err && err.stack || err))
  process.exit(1)
})
"""


def _run_plugin(scenario):
    """Execute desktop/plugin.js under Node with a mocked @hermes/plugin-sdk host."""
    plugin_js = ROOT / "desktop" / "plugin.js"
    result = subprocess.run(
        ["node", "--input-type=module", "-e", NODE_HARNESS,
         json.dumps(scenario), str(plugin_js)],
        capture_output=True, text=True, timeout=15,
    )
    if result.returncode != 0:
        raise AssertionError(
            f"Node harness failed (exit {result.returncode}):\n{result.stderr}\n{result.stdout}"
        )
    return json.loads(result.stdout)


def _sample_request(request_id, repo="C:/repos/demo", reviewer="openai/gpt-5",
                    allow=None, created=1700000000):
    """Build a valid pending consent request file dict for isolated tests."""
    return {
        "format": dvc_consent.REQUEST_FORMAT,
        "id": request_id,
        "created": created,
        "repo": repo,
        "workdir": repo,
        "cfg": {"hermes_profile": "C:/fake/profile"},
        "owner": "hermes:c:/fake/profile",
        "destination": {
            "route": "hermes",
            "profile": "C:/fake/profile",
            "reviewer": reviewer,
            "fallback_chain": [],
        },
        "fingerprint": "a" * 64,
        "allow": list(allow or ["src/**/*.py"]),
        "terms": "Full terms text with internal details",
        "requested_by": "test-agent",
    }


def _load_plugin_api_module():
    """Load dashboard/plugin_api.py the same standalone way Hermes does."""
    api_path = ROOT / "dashboard" / "plugin_api.py"
    spec = importlib.util.spec_from_file_location("dvc_dashboard_plugin_api_test", api_path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class DesktopRouteTests(unittest.TestCase):
    """Verify the backend route module and dashboard manifest are strictly read-only."""

    def setUp(self):
        """Point consent storage at an isolated temporary home directory."""
        self._tmp = tempfile.TemporaryDirectory()
        self.fake_home = Path(self._tmp.name) / "home"
        self.fake_hermes = Path(self._tmp.name) / "hermes"
        self.fake_home.mkdir(parents=True)
        self.fake_hermes.mkdir(parents=True)
        self._env = mock.patch.dict(os.environ, {
            "HERMES_REAL_HOME": str(self.fake_home),
            "HERMES_HOME": str(self.fake_hermes),
        })
        self._env.start()

    def tearDown(self):
        """Restore environment variables and remove the temporary directory."""
        self._env.stop()
        self._tmp.cleanup()

    def test_manifest_and_api_file_exist_and_match_plugin_id(self):
        manifest_path = ROOT / "dashboard" / "manifest.json"
        api_path = ROOT / "dashboard" / "plugin_api.py"
        self.assertTrue(manifest_path.is_file(), "dashboard/manifest.json missing")
        self.assertTrue(api_path.is_file(), "dashboard/plugin_api.py missing")
        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
        self.assertEqual(manifest.get("name"), "disciplined-vibe-coding")
        self.assertEqual(manifest.get("api"), "plugin_api.py")

    def test_router_exposes_only_read_only_get_routes(self):
        module = _load_plugin_api_module()
        router = module.router
        self.assertGreaterEqual(len(router.routes), 1)
        for route in router.routes:
            methods = set(getattr(route, "methods", set()))
            self.assertTrue(methods, f"Route {route.path} has no methods")
            self.assertTrue(
                methods.issubset({"GET", "HEAD"}),
                f"Non-read-only route detected: {route.path} {methods}",
            )
            lower_path = route.path.lower()
            for forbidden in ("approve", "deny", "revoke", "grant"):
                self.assertNotIn(
                    forbidden, lower_path,
                    f"Mutation-named route detected: {route.path}",
                )

    def test_get_requests_lists_safe_metadata_and_empty_when_none_wait(self):
        from fastapi import FastAPI
        from fastapi.testclient import TestClient

        module = _load_plugin_api_module()
        app = FastAPI()
        app.include_router(module.router, prefix="/api/plugins/disciplined-vibe-coding")
        client = TestClient(app)

        empty = client.get("/api/plugins/disciplined-vibe-coding/requests")
        self.assertEqual(empty.status_code, 200)
        self.assertEqual(empty.json(), {"requests": []})

        req_one = _sample_request("1111111111111111", repo="C:/repos/alpha",
                                  reviewer="openai/gpt-5", created=100)
        req_two = _sample_request("2222222222222222", repo="C:/repos/beta",
                                  reviewer=dvc_consent.UNSET, created=200)
        req_two["destination"]["main"] = "anthropic/claude-4"
        dvc_consent._atomic_json(dvc_consent.pending_dir() / f"{req_one['id']}.json", req_one)
        dvc_consent._atomic_json(dvc_consent.pending_dir() / f"{req_two['id']}.json", req_two)

        resp = client.get("/api/plugins/disciplined-vibe-coding/requests")
        self.assertEqual(resp.status_code, 200)
        items = resp.json()["requests"]
        self.assertEqual([item["id"] for item in items], [req_one["id"], req_two["id"]])
        self.assertEqual(items[0]["repo"], "C:/repos/alpha")
        self.assertEqual(items[0]["reviewer"], "openai/gpt-5")
        self.assertEqual(items[0]["allow"], ["src/**/*.py"])
        self.assertEqual(items[1]["reviewer"], "anthropic/claude-4")
        for item in items:
            for hidden_key in ("cfg", "fingerprint", "terms", "requested_by", "workdir"):
                self.assertNotIn(hidden_key, item)

    def test_mutation_methods_and_action_paths_cannot_approve_deny_or_revoke(self):
        from fastapi import FastAPI
        from fastapi.testclient import TestClient

        module = _load_plugin_api_module()
        app = FastAPI()
        app.include_router(module.router, prefix="/api/plugins/disciplined-vibe-coding")
        client = TestClient(app)

        req = _sample_request("3333333333333333")
        dvc_consent._atomic_json(dvc_consent.pending_dir() / f"{req['id']}.json", req)

        base = "/api/plugins/disciplined-vibe-coding"
        for method in ("POST", "PUT", "PATCH", "DELETE"):
            for path in (
                f"{base}/requests",
                f"{base}/requests/{req['id']}",
                f"{base}/approve",
                f"{base}/deny",
                f"{base}/revoke",
                f"{base}/grant",
            ):
                resp = client.request(method, path, json={"id": req["id"]})
                self.assertIn(resp.status_code, (404, 405), f"{method} {path} returned {resp.status_code}")

        # Pending request untouched and zero grants written.
        self.assertEqual([item["id"] for item in dvc_consent.open_requests()], [req["id"]])
        self.assertEqual(list(dvc_consent.consent_dir().glob("*.json")), [])


class DesktopPluginJsTests(unittest.TestCase):
    """Verify desktop/plugin.js notification, dedupe, focus routing, and click behavior."""

    def test_plugin_metadata_and_sdk_only_imports(self):
        out = _run_plugin({"pollResponses": [{"requests": []}]})
        self.assertEqual(out["id"], "disciplined-vibe-coding")
        self.assertIs(out["defaultEnabled"], False)
        for spec in out["imports"]:
            self.assertTrue(
                spec == "@hermes/plugin-sdk" or spec.startswith("@hermes/plugin-sdk/")
                or spec == "react" or spec.startswith("react/"),
                f"Disallowed import in desktop/plugin.js: {spec}",
            )

    def test_quiet_when_no_requests_wait(self):
        out = _run_plugin({
            "initialDoc": {"hidden": True, "visibilityState": "hidden", "focused": False},
            "pollResponses": [{"requests": []}, {"requests": []}],
            "steps": [{"type": "poll"}],
        })
        self.assertEqual(out["osCalls"], [])
        self.assertEqual(out["hostCalls"], [])
        self.assertTrue(all(call["opts"] is None or call["opts"].get("method", "GET") == "GET"
                            for call in out["restCalls"]))

    def test_background_uses_os_notify_once_and_no_repeat(self):
        req_a = {"id": "aaaaaaaaaaaaaaaa", "repo": "C:/repos/alpha", "reviewer": "openai/gpt-5"}
        req_b = {"id": "bbbbbbbbbbbbbbbb", "repo": "C:/repos/beta", "reviewer": "anthropic/claude-4"}
        out = _run_plugin({
            "initialDoc": {"hidden": False, "visibilityState": "visible", "focused": False},
            "pollResponses": [
                {"requests": [req_a]},
                {"requests": [req_a]},
                {"requests": [req_a, req_b]},
            ],
            "steps": [{"type": "poll"}, {"type": "poll"}],
        })
        self.assertEqual(out["hostCalls"], [])
        self.assertEqual(len(out["osCalls"]), 2)
        self.assertIn("alpha", out["osCalls"][0]["body"])
        self.assertIn("Click to review, or type /consents in a Hermes chat.", out["osCalls"][0]["body"])
        self.assertTrue(out["osCalls"][0]["hasOnActivate"])
        self.assertEqual(out["osCalls"][0]["actionsCount"], 0)
        self.assertIn("beta", out["osCalls"][1]["body"])
        self.assertIn("Click to review, or type /consents in a Hermes chat.", out["osCalls"][1]["body"])
        self.assertNotIn("alpha", out["osCalls"][1]["body"])

    def test_foreground_uses_host_notify_once_and_no_repeat(self):
        req_a = {"id": "cccccccccccccccc", "repo": "C:/repos/gamma", "reviewer": "openai/gpt-5"}
        out = _run_plugin({
            "initialDoc": {"hidden": False, "visibilityState": "visible", "focused": True},
            "pollResponses": [
                {"requests": [req_a]},
                {"requests": [req_a]},
            ],
            "steps": [{"type": "poll"}],
        })
        self.assertEqual(out["osCalls"], [])
        self.assertEqual(len(out["hostCalls"]), 1)
        self.assertIn("gamma", out["hostCalls"][0]["message"])
        self.assertIn("Click to review, or type /consents in a Hermes chat.", out["hostCalls"][0]["message"])
        self.assertTrue(out["hostCalls"][0]["hasAction"])

    def test_clicking_notifications_invokes_consents_without_args(self):
        req_a = {"id": "dddddddddddddddd", "repo": "C:/repos/delta", "reviewer": "openai/gpt-5"}
        req_b = {"id": "eeeeeeeeeeeeeeee", "repo": "C:/repos/epsilon", "reviewer": "openai/gpt-5"}
        out = _run_plugin({
            "initialDoc": {"hidden": True, "visibilityState": "hidden", "focused": False},
            "focusedSessionId": "sess-xyz",
            "pollResponses": [
                {"requests": [req_a]},
                {"requests": [req_a, req_b]},
            ],
            "steps": [
                {"type": "clickOs", "index": 0},
                {"type": "doc", "value": {"hidden": False, "visibilityState": "visible", "focused": True}},
                {"type": "poll"},
                {"type": "clickToast", "index": 1},
            ],
        })
        self.assertEqual(out["rpcCalls"], [
            {"method": "slash.exec", "params": {"session_id": "sess-xyz", "command": "/consents"}},
            {"method": "slash.exec", "params": {"session_id": "sess-xyz", "command": "/consents"}},
        ])
        self.assertEqual(out["rpcTimeouts"], [0, 0])

    def test_click_without_session_shows_guidance_toast(self):
        req_a = {"id": "ffffffffffffffff", "repo": "C:/repos/zeta", "reviewer": "openai/gpt-5"}
        out = _run_plugin({
            "initialDoc": {"hidden": True, "visibilityState": "hidden", "focused": False},
            "focusedSessionId": None,
            "pollResponses": [{"requests": [req_a]}],
            "steps": [{"type": "clickOs", "index": 0}],
        })
        self.assertEqual(out["rpcCalls"], [])
        self.assertEqual(len(out["hostCalls"]), 1)
        self.assertEqual(
            out["hostCalls"][0]["message"],
            "Start a new Hermes chat and type /consents.",
        )

    def test_click_rpc_reject_shows_warning_toast(self):
        req_a = {"id": "1313131313131313", "repo": "C:/repos/reject", "reviewer": "openai/gpt-5"}
        out = _run_plugin({
            "initialDoc": {"hidden": True, "visibilityState": "hidden", "focused": False},
            "focusedSessionId": "sess-reject",
            "rpcReject": True,
            "pollResponses": [{"requests": [req_a]}],
            "steps": [{"type": "clickOs", "index": 0}],
        })
        self.assertEqual(out["rpcCalls"], [
            {"method": "slash.exec", "params": {"session_id": "sess-reject", "command": "/consents"}},
        ])
        self.assertEqual(out["rpcTimeouts"], [0])
        self.assertEqual(len(out["hostCalls"]), 1)
        self.assertEqual(out["hostCalls"][0]["kind"], "warning")
        self.assertEqual(out["hostCalls"][0]["title"], "Could not open /consents")
        self.assertEqual(
            out["hostCalls"][0]["message"],
            "Couldn\u2019t open approvals in this chat. If it started in Telegram, "
            "approve it there, or start a new Hermes chat and type /consents.",
        )
        self.assertFalse(out["hostCalls"][0]["hasAction"])
        self.assertEqual(len(out["osCalls"]), 1)
        self.assertTrue(all(
            call["opts"] is None or call["opts"].get("method", "GET") == "GET"
            for call in out["restCalls"]
        ))

    def test_multiple_new_requests_in_single_poll_notify_once_together(self):
        req_a = {"id": "1212121212121212", "repo": "C:/repos/one", "reviewer": "openai/gpt-5"}
        req_b = {"id": "3434343434343434", "repo": "C:/repos/two", "reviewer": "openai/gpt-5"}
        out = _run_plugin({
            "initialDoc": {"hidden": True, "visibilityState": "hidden", "focused": False},
            "pollResponses": [
                {"requests": [req_a, req_b]},
                {"requests": [req_a, req_b]},
            ],
            "steps": [{"type": "poll"}],
        })
        self.assertEqual(len(out["osCalls"]), 1)
        self.assertIn("one", out["osCalls"][0]["body"])
        self.assertIn("two", out["osCalls"][0]["body"])
        self.assertIn("Click to review, or type /consents in a Hermes chat.", out["osCalls"][0]["body"])

    def test_backend_error_is_silent_and_keeps_seen_ids(self):
        req_a = {"id": "5656565656565656", "repo": "C:/repos/eta", "reviewer": "openai/gpt-5"}
        out = _run_plugin({
            "initialDoc": {"hidden": False, "visibilityState": "visible", "focused": True},
            "pollResponses": [
                {"requests": [req_a]},
                {"__error": "404 Not Found"},
                {"requests": [req_a]},
            ],
            "steps": [{"type": "poll"}, {"type": "poll"}],
        })
        self.assertEqual(len(out["hostCalls"]), 1)
        self.assertEqual(out["osCalls"], [])

    def test_stale_epoch_response_is_ignored(self):
        req_a = {"id": "7878787878787878", "repo": "C:/repos/theta", "reviewer": "openai/gpt-5"}
        out = _run_plugin({
            "initialDoc": {"hidden": False, "visibilityState": "visible", "focused": True},
            "pollResponses": [
                {"__advanceEpoch": True, "data": {"requests": [req_a]}},
            ],
        })
        self.assertEqual(out["hostCalls"], [])
        self.assertEqual(out["osCalls"], [])

    def test_disposed_plugin_clears_interval(self):
        out = _run_plugin({
            "pollResponses": [{"requests": []}],
            "steps": [{"type": "dispose"}],
        })
        self.assertGreaterEqual(out["intervalsCount"], 1)
        self.assertTrue(out["intervalsCleared"])

    def test_consents_rpc_passes_no_deadline_timeout(self):
        """Ensure /consents RPC passes timeoutMs 0 (no deadline) and handles slow replies."""
        req_a = {"id": "9090909090909090", "repo": "C:/repos/slow", "reviewer": "openai/gpt-5"}
        out = _run_plugin({
            "initialDoc": {"hidden": True, "visibilityState": "hidden", "focused": False},
            "focusedSessionId": "sess-slow",
            "rpcDelayMs": 80,
            "rpcOutput": "Approved C:/repos/slow",
            "pollResponses": [{"requests": [req_a]}],
            "steps": [{"type": "clickOs", "index": 0}],
        })
        self.assertEqual(len(out["rpcCalls"]), 1)
        self.assertEqual(len(out["rpcTimeouts"]), 1)
        self.assertIsInstance(out["rpcTimeouts"][0], int)
        # client.ts requestDeadline maps timeoutMs <= 0 to Infinity (no deadline),
        # because agent.clarify_timeout can be hours or unlimited.
        self.assertEqual(out["rpcTimeouts"][0], 0)
        self.assertEqual(len(out["hostCalls"]), 1)
        self.assertEqual(out["hostCalls"][0]["message"], "Approved C:/repos/slow")

    def test_consents_rpc_notifies_each_returned_result_string(self):
        """Ensure host.notify displays each /consents outcome string returned by slash.exec."""
        req_a = {"id": "9191919191919191", "repo": "C:/repos/result", "reviewer": "openai/gpt-5"}
        results = [
            "Approved C:/repos/result",
            "Denied C:/repos/result",
            "Left waiting: C:/repos/result",
            'Waiting for approval: C:/repos/result\nRun this yourself in a terminal: python "dvc_consent.py" grant --workdir "C:/repos/result"',
        ]
        for expected in results:
            with self.subTest(expected=expected):
                out = _run_plugin({
                    "initialDoc": {"hidden": True, "visibilityState": "hidden", "focused": False},
                    "focusedSessionId": "sess-res",
                    "rpcOutput": expected,
                    "pollResponses": [{"requests": [req_a]}],
                    "steps": [{"type": "clickOs", "index": 0}],
                })
                self.assertEqual(out["rpcTimeouts"][0], 0)
                self.assertEqual(len(out["hostCalls"]), 1)
                self.assertEqual(out["hostCalls"][0]["message"], expected)

    def test_settings_page_registers_and_renders_exact_guidance(self):
        # Long because: it walks the whole serialized settings page tree and checks heading, larger line, button order, bullets, and no className in one place.
        expected_heading = "Approving DVC jobs"
        expected_primary = "To approve a job, type /consents in a Hermes chat."
        expected_telegram = (
            "If the chat started in Telegram, approve it in Telegram, "
            "or start a new Hermes chat and type /consents there."
        )
        removed_bullet = "To approve: type /consents in any Hermes chat, or click the button below."
        removed_telegram_bullet = "Telegram connected? Tap Approve on the card."
        expected_bullets = [
            "DVC asks before it sends your code to the reviewer model, once per project.",
            "Prefer a terminal? Run the command DVC prints in the chat.",
            "To see or undo approvals: type /consents when nothing is waiting. To undo one, type /consents revoke and its ID.",
            "Windows notifications have no buttons. Click one to open the approval prompt.",
        ]
        expected_button = "Review waiting approvals"

        def walk(node):
            if isinstance(node, list):
                for item in node:
                    yield from walk(item)
            elif isinstance(node, dict):
                yield node
                props = node.get("props", {})
                for key in ("title", "description", "below", "action", "hint", "children"):
                    if key in props:
                        yield from walk(props[key])

        def text_of(node):
            if isinstance(node, str):
                return node
            if isinstance(node, list):
                return "".join(text_of(item) for item in node)
            if isinstance(node, dict):
                return text_of(node.get("props", {}).get("children"))
            return ""

        out = _run_plugin({"pollResponses": [{"requests": []}]})
        self.assertEqual(len(out["settingsPages"]), 1)
        page = out["settingsPages"][0]
        self.assertEqual(page["id"], "settings")
        self.assertEqual(page["title"], "Disciplined Vibe Coding")

        nodes = list(walk(page["tree"]))
        list_rows = [n for n in nodes if n.get("type") == "ListRow"]
        buttons = [n for n in nodes if n.get("type") == "Button"]
        list_items = [n for n in nodes if n.get("type") == "li"]

        self.assertGreaterEqual(len(list_rows), 1)
        matching_rows = [r for r in list_rows if text_of(r["props"].get("title")) == expected_heading]
        self.assertEqual(len(matching_rows), 1)
        row = matching_rows[0]

        desc = row["props"].get("description")
        self.assertIsInstance(desc, dict)
        self.assertEqual(desc.get("type"), "div")
        desc_children = desc.get("props", {}).get("children")
        self.assertIsInstance(desc_children, list)
        self.assertEqual(len(desc_children), 2)
        primary_p, telegram_p = desc_children
        self.assertEqual(primary_p.get("type"), "p")
        self.assertEqual(text_of(primary_p), expected_primary)
        font_size = str((primary_p.get("props", {}).get("style") or {}).get("fontSize", ""))
        self.assertTrue(font_size, "Primary approval line must set a larger inline fontSize")
        if font_size.endswith(("rem", "em")):
            unit_len = 3 if font_size.endswith("rem") else 2
            self.assertGreater(float(font_size[:-unit_len]), 1.0)
        elif font_size.endswith("px"):
            self.assertGreater(float(font_size[:-2]), 16.0)
        else:
            self.fail(f"Unexpected fontSize unit on primary approval line: {font_size!r}")

        self.assertEqual(telegram_p.get("type"), "p")
        self.assertEqual(text_of(telegram_p), expected_telegram)
        telegram_style = telegram_p.get("props", {}).get("style") or {}
        telegram_font_size = str(telegram_style.get("fontSize", ""))
        if telegram_font_size:
            if telegram_font_size.endswith(("rem", "em")):
                unit_len = 3 if telegram_font_size.endswith("rem") else 2
                self.assertLessEqual(float(telegram_font_size[:-unit_len]), 1.0)
            elif telegram_font_size.endswith("px"):
                self.assertLessEqual(float(telegram_font_size[:-2]), 16.0)
            else:
                self.fail(f"Unexpected fontSize unit on Telegram guidance line: {telegram_font_size!r}")
        self.assertNotIn("fontWeight", telegram_style)

        below_nodes = list(walk(row["props"].get("below")))
        below_types = [n.get("type") for n in below_nodes]
        self.assertIn("Button", below_types)
        self.assertIn("ul", below_types)
        self.assertLess(below_types.index("Button"), below_types.index("ul"))

        bullet_texts = [text_of(li) for li in list_items]
        self.assertEqual(bullet_texts, expected_bullets)
        self.assertNotIn(removed_bullet, bullet_texts)
        self.assertNotIn(removed_telegram_bullet, bullet_texts)
        self.assertNotIn(expected_primary, bullet_texts)
        self.assertNotIn(expected_telegram, bullet_texts)
        self.assertEqual(len(buttons), 1)
        self.assertEqual(text_of(buttons[0]), expected_button)
        self.assertTrue(buttons[0]["props"].get("hasOnClick"))
        for node in nodes:
            self.assertNotIn("className", node.get("props", {}))

    def test_settings_button_opens_consents_once_and_does_nothing_else(self):
        out = _run_plugin({
            "focusedSessionId": "sess-settings",
            "pollResponses": [{"requests": []}],
            "steps": [{
                "type": "clickSettingsButton",
                "pageId": "settings",
                "label": "Review waiting approvals",
            }],
        })
        self.assertEqual(out["rpcCalls"], [
            {"method": "slash.exec", "params": {"session_id": "sess-settings", "command": "/consents"}},
        ])
        self.assertEqual(out["rpcTimeouts"], [0])
        self.assertTrue(all(
            call["opts"] is None or call["opts"].get("method", "GET") == "GET"
            for call in out["restCalls"]
        ))
        for call in out["restCalls"]:
            lower_path = call["path"].lower()
            for forbidden in ("approve", "deny", "revoke", "grant"):
                self.assertNotIn(forbidden, lower_path)

    def test_settings_page_removed_on_dispose(self):
        out = _run_plugin({
            "pollResponses": [{"requests": []}],
            "steps": [{"type": "dispose"}],
        })
        self.assertEqual(out["settingsPagesRegistered"], 1)
        self.assertEqual(out["settingsPages"], [])
        self.assertTrue(out["intervalsCleared"])


if __name__ == "__main__":
    unittest.main()
