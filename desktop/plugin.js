// DVC desktop notifier — opt-in plugin that watches waiting consent requests
// via the read-only GET /api/plugins/disciplined-vibe-coding/requests endpoint.
// Never approves, denies, or revokes anything; clicking opens /consents.
import { gatewayActivationEpoch, host } from '@hermes/plugin-sdk'

const PLUGIN_ID = 'disciplined-vibe-coding'
const STORAGE_KEY = 'notifiedRequestIds'
const POLL_INTERVAL_MS = 10000
// 0 = no deadline (client.ts requestDeadline maps <= 0 to Infinity);
// agent.clarify_timeout can be hours or unlimited.
const CONSENTS_TIMEOUT_MS = 0

function isBackgrounded() {
  if (typeof document === 'undefined') return false
  if (document.hidden || document.visibilityState === 'hidden') return true
  return typeof document.hasFocus === 'function' && !document.hasFocus()
}

function readSeenIds(storage) {
  if (!storage || typeof storage.get !== 'function') return new Set()
  const raw = storage.get(STORAGE_KEY, [])
  if (!Array.isArray(raw)) return new Set()
  const ids = raw.filter(function (item) {
    return typeof item === 'string' && item.length > 0
  })
  return new Set(ids)
}

function writeSeenIds(storage, seenIds) {
  if (!storage || typeof storage.set !== 'function') return
  storage.set(STORAGE_KEY, Array.from(seenIds))
}

function shortRepoName(repoPath) {
  const cleaned = String(repoPath || '').replace(/[\\/]+$/, '')
  if (!cleaned) return 'repository'
  const parts = cleaned.split(/[\\/]/)
  return parts[parts.length - 1] || cleaned
}

function formatSummary(items) {
  if (items.length === 1) {
    const item = items[0]
    const label = shortRepoName(item.repo)
    const reviewer = item.reviewer ? ' (' + item.reviewer + ')' : ''
    return {
      title: 'DVC approval waiting',
      body: label + reviewer + ' — click to open /consents'
    }
  }
  const names = items.map(function (item) {
    return shortRepoName(item.repo)
  })
  return {
    title: items.length + ' DVC approvals waiting',
    body: names.join(', ') + ' — click to open /consents'
  }
}

/** Run /consents in the focused chat with no deadline and notify the returned text. */
function openConsentsPrompt() {
  const sessionId =
    host.state && host.state.focusedSessionId
      ? host.state.focusedSessionId.get()
      : null
  if (!sessionId) {
    host.notify({
      kind: 'info',
      title: 'DVC approvals waiting',
      message: 'Open a chat and run /consents to review waiting approvals.'
    })
    return Promise.resolve(false)
  }
  return host.request('slash.exec', {
    session_id: sessionId,
    command: '/consents'
  }, CONSENTS_TIMEOUT_MS).then(
    function (result) {
      const output = result && typeof result.output === 'string'
        ? result.output.trim()
        : (typeof result === 'string' ? result.trim() : '')
      if (output) {
        host.notify({
          kind: 'info',
          title: 'DVC /consents',
          message: output
        })
      }
      return true
    },
    function () {
      host.notify({
        kind: 'warning',
        title: 'Could not open /consents',
        message: 'Run /consents in the chat or use the terminal command printed by DVC.'
      })
      return false
    }
  )
}

function notifyWaiting(ctx, items) {
  const summary = formatSummary(items)
  if (isBackgrounded()) {
    // Body click opens /consents; no action buttons (Windows notifications have none).
    ctx.os.notify({
      title: summary.title,
      body: summary.body,
      onActivate: function () { void openConsentsPrompt() }
    })
    return
  }
  host.notify({
    kind: 'warning',
    title: summary.title,
    message: summary.body,
    action: {
      label: 'Open /consents',
      onClick: function () { void openConsentsPrompt() }
    }
  })
}

export default {
  id: PLUGIN_ID,
  name: 'Disciplined Vibe Coding',
  defaultEnabled: false,
  register(ctx) {
    let disposed = false
    let inFlight = false
    let seenIds = readSeenIds(ctx.storage)

    function handleResponse(data) {
      const list = data && Array.isArray(data.requests) ? data.requests : null
      if (!list) return
      const valid = list.filter(function (item) {
        return item && typeof item.id === 'string' && item.id.length > 0
      })
      const currentIds = new Set(valid.map(function (item) { return item.id }))
      const freshItems = valid.filter(function (item) { return !seenIds.has(item.id) })

      // Prune resolved requests so seen storage stays bounded.
      const nextSeen = new Set()
      for (const id of currentIds) {
        nextSeen.add(id)
      }
      seenIds = nextSeen
      writeSeenIds(ctx.storage, seenIds)

      if (freshItems.length > 0) {
        notifyWaiting(ctx, freshItems)
      }
    }

    function poll() {
      if (disposed || inFlight) return
      const epoch =
        typeof gatewayActivationEpoch === 'function' ? gatewayActivationEpoch() : 0
      inFlight = true
      Promise.resolve(ctx.rest('/requests'))
        .then(function (data) {
          if (disposed) return
          if (typeof gatewayActivationEpoch === 'function' && gatewayActivationEpoch() !== epoch) {
            return
          }
          handleResponse(data)
        })
        .catch(function () {
          // Backend may be off or restarting; stay quiet and keep seen IDs.
        })
        .finally(function () {
          inFlight = false
        })
    }

    const stopPolling = ctx.setInterval(poll, POLL_INTERVAL_MS)
    if (typeof ctx.onDispose === 'function') {
      ctx.onDispose(function () {
        disposed = true
        if (typeof stopPolling === 'function') stopPolling()
      })
    }
    poll()
  }
}
