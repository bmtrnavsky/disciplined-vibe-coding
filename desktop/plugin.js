// DVC desktop notifier — opt-in plugin that watches waiting consent requests
// via the read-only GET /api/plugins/disciplined-vibe-coding/requests endpoint.
// Never approves, denies, or revokes anything; clicking opens /consents.
import { Button, gatewayActivationEpoch, host, ListRow } from '@hermes/plugin-sdk'
import { jsx } from 'react/jsx-runtime'

const PLUGIN_ID = 'disciplined-vibe-coding'
const STORAGE_KEY = 'notifiedRequestIds'
const POLL_INTERVAL_MS = 10000
const APPROVAL_GUIDANCE_HEADING = 'Approving DVC jobs'
const APPROVAL_GUIDANCE_PRIMARY = 'To approve a job, type /consents in a Hermes chat.'
const APPROVAL_GUIDANCE_TELEGRAM = 'If the chat started in Telegram, approve it in Telegram, or start a new Hermes chat and type /consents there.'
const APPROVAL_GUIDANCE_BULLETS = [
  'DVC asks before it sends your code to the reviewer model, once per project.',
  'Prefer a terminal? Run the command DVC prints in the chat.',
  'To see or undo approvals: type /consents when nothing is waiting. To undo one, type /consents revoke and its ID.',
  'Windows notifications have no buttons. Click one to open the approval prompt.'
]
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
      body: label + reviewer + ' — Click to review, or type /consents in a Hermes chat.'
    }
  }
  const names = items.map(function (item) {
    return shortRepoName(item.repo)
  })
  return {
    title: items.length + ' DVC approvals waiting',
    body: names.join(', ') + ' — Click to review, or type /consents in a Hermes chat.'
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
      message: 'Start a new Hermes chat and type /consents.'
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
        message: 'Couldn’t open approvals in this chat. If it started in Telegram, approve it there, or start a new Hermes chat and type /consents.'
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

function ApprovalsSettingsPage() {
  return jsx('div', {
    children: jsx(ListRow, {
      wide: true,
      title: APPROVAL_GUIDANCE_HEADING,
      description: jsx('div', {
        children: [
          jsx('p', {
            style: { margin: '0.25rem 0 0', fontSize: '1.05rem', fontWeight: 500 },
            children: APPROVAL_GUIDANCE_PRIMARY
          }, 'primary-guidance'),
          jsx('p', {
            style: { margin: '0.25rem 0 0' },
            children: APPROVAL_GUIDANCE_TELEGRAM
          }, 'telegram-guidance')
        ]
      }),
      below: jsx('div', {
        style: { marginTop: '0.5rem' },
        children: [
          jsx(Button, {
            type: 'button',
            onClick: function () { void openConsentsPrompt() },
            children: 'Review waiting approvals'
          }, 'review-button'),
          jsx('ul', {
            style: { margin: '0.75rem 0 0', paddingLeft: '1.25rem', listStyleType: 'disc' },
            children: APPROVAL_GUIDANCE_BULLETS.map(function (line, index) {
              return jsx('li', {
                style: { marginTop: index === 0 ? 0 : '0.25rem' },
                children: line
              }, index)
            })
          }, 'guidance-list')
        ]
      })
    })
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
    ctx.registerSettingsPage?.({
      id: 'settings',
      title: 'Disciplined Vibe Coding',
      render: function () {
        return jsx(ApprovalsSettingsPage, {})
      }
    })
    poll()
  }
}
