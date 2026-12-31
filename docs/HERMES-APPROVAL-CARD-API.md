# Hermes approval-card API — upstream request

**Status: not filed. This file is a request only; no Hermes issue or PR was opened.**

DVC's phone approval is a small, isolated adapter (`dvc_consent_cards.py`) that
uses the Hermes gateway's own Telegram bot. It exists because no documented
plugin API covers an approval card with allowlist-checked buttons that survives
a gateway restart. This asks Hermes for that small surface so the adapter can
go away.

## What Hermes has today, and the gaps

Checked against Hermes source on this machine (Hermes 1.0.6):

- **`ctx.post_card` is display-only.** For messaging platforms "core sends
  nothing … the plugin sends its own native card"
  (`gateway/plugin_cards.py`; plugin docs `plugins.md`). A plugin that needs
  buttons must reach for the platform SDK itself.
- **`ctx.register_approval_transport` is for Hermes's own tool-approval decision
  UI**, not plugin consent (`hermes_cli/plugins_context.py:534`). It takes a
  redacted `ApprovalRequest` and returns a correlated decision; it is not a way
  to post a plugin's own card or receive plugin button taps.
- **`ctx.platform_actions` v1 only has `add_reaction` and `set_thread_title`**
  (`hermes_cli/platform_actions.py`). Raw SDK handle access is explicitly not
  shipped there.
- **`ctx.register_platform_handler("telegram", factory)` hands the plugin the
  raw PTB `Application` and the adapter** (`gateway/platforms/ADDING_A_PLATFORM.md`).
  That is an unstable internal. It is also how the plugin currently gets
  `native.bot` and `adapter.config.home_channel` to send and edit cards.
- **`ctx.register_sdk_button(prefix, press)` exists in code**
  (`hermes_cli/plugins_context.py:979`, `gateway/platforms/plugin.py::TelegramButtons`).
  It delivers taps on `<prefix>:<payload>` after the gateway's own allowlist
  gate (`adapter._is_callback_user_authorized`), and answers with `press`'s
  text. But it has no documented contract for sending the buttons, owning the
  home channel/thread routing, persisting action state, or re-sending a pending
  card after a gateway restart. Plugins still hand-roll all of that, and a
  `register_platform_handler` factory is the only way to learn the live bot.

## Requested first-class API (proposed, one small surface)

- **`ctx.send_approval_card({platform | home, text, buttons: [{id, label}], key})`**
  → `{ok, message_id}`. The host owns the bot/token, the home channel and thread
  routing, flood control, retries, and idempotency by `key` (the same key never
  posts twice across a retry or restart).
- **`ctx.register_card_action(prefix, handler)`** (or per-card actions). The
  handler receives a verified
  `{platform, chat_id, user_id, action, card_ref, message_id}` after the same
  allowlist gate Hermes uses for its own buttons. The host stores opaque action
  ids (not user-controlled callback data), persists them across a gateway
  restart, and re-binds registered handlers when the gateway starts.
- **`ctx.edit_approval_card(message_id, text, buttons)`** — edit a card the
  plugin sent, including after a restart, with the same retry/error semantics.
- **`ctx.list_pending_actions()`** — cards that were posted but not answered,
  so a plugin can re-send or clean them up deliberately.
- **Capability id `conversation.approval_cards`** (declare and consent), with
  the plain disclosure "acts as the gateway bot in allowed chats". No raw
  native handles in the plugin.

## Why DVC needs it

DVC needs a phone card with no bot token stored in the pack, an allowed-user
check on every tap, buttons that still work after a gateway restart, a pending
card re-sent once after a restart, and a revoke command. Today
`dvc_consent_cards.py` reaches for `native.bot`, `adapter.config.home_channel`,
`register_sdk_button` and `register_platform_handler`, and fails loudly (logs
an ERROR, writes `adapter-status.json`, leaves terminal `grant` as the
fallback) when those internals are missing. For in-chat decisions, `/consents`
already uses Hermes's `ctx.ask_choice` picker (one repo at a time, full terms,
no typed approve argument). On Hermes Desktop, `desktop/plugin.js` ships off by
default (`defaultEnabled: false`, enabled by the user under **Hermes Market →
Plugins** / **Capabilities → Plugins**), polls only the read-only
`GET /api/plugins/disciplined-vibe-coding/requests` route, and uses
`ctx.os.notify` (background, body click only because Windows notifications have
no action buttons) / `host.notify` (focused) to open `/consents`. That Telegram
adapter is explicitly a temporary bridge; a supported approval-card API
replaces it.
