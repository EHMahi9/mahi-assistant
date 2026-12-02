# WhatsApp Baileys Bridge (Read-Only Mode)

This guide explains how to run [`remotehumans/whatsapp-baileys-bridge`](https://github.com/remotehumans/whatsapp-baileys-bridge) locally on **Zorin OS** (Ubuntu-based) as an isolated, **read-only** sidecar that forwards selected WhatsApp chats to Mahi Personal Assistant (`POST /api/inbox/webhooks/whatsapp`).

> [!IMPORTANT]
> Keep this bridge strictly **read-only**. Do not enable or invoke outbound messaging endpoints, and always restrict forwarding with `ALLOWED_CHATS` so personal noise and unrelated groups never enter your inbox.

---

## 1. Prerequisites (Zorin OS)

- **Node.js 20+** and **npm**
- **Mahi Assistant FastAPI backend** running on `http://localhost:8000`
- A strong random webhook secret configured in your repo's `.env`:

```bash
# In /path/to/mahi-assistant/.env
WHATSAPP_WEBHOOK_SECRET=replace-with-a-long-random-secret
```

---

## 2. Clone & Install the Sidecar Bridge

Keep the Node.js sidecar outside the Python backend source tree (for example under `~/.local/share/whatsapp-baileys-bridge` or inside `bridges/whatsapp-baileys/bridge/`):

```bash
git clone https://github.com/remotehumans/whatsapp-baileys-bridge.git
cd whatsapp-baileys-bridge
npm install
```

---

## 3. Configure Read-Only Forwarding

Create the bridge `.env` file with **strictly read-only** settings, chat allowlisting, and the shared webhook secret:

```env
PORT=3010
READ_ONLY=true
ENABLE_SEND_API=false

# Forward webhooks to the local FastAPI inbox endpoint
WEBHOOK_URL=http://localhost:8000/api/inbox/webhooks/whatsapp
WEBHOOK_SECRET=replace-with-a-long-random-secret

# Allowlist only specific DIU / academic / job / family chat JIDs
# (Run the bridge once to inspect JIDs in logs, then lock this list down)
ALLOWED_CHATS=120363000000000000@g.us,8801XXXXXXXXX@s.whatsapp.net
```

> [!TIP]
> Ensure the bridge sends the `X-Webhook-Secret` header matching `WHATSAPP_WEBHOOK_SECRET` on every `POST` request to `http://localhost:8000/api/inbox/webhooks/whatsapp`. If `WHATSAPP_WEBHOOK_SECRET` is set on the backend, requests missing or mismatching `X-Webhook-Secret` are rejected with `401 Unauthorized`.

---

## 4. Pair & Run Locally

1. Start the FastAPI backend:
   ```bash
   ./venv/bin/uvicorn backend.app.main:app --host 127.0.0.1 --port 8000
   ```
2. Start the Baileys bridge and scan the QR code from **WhatsApp → Linked Devices**:
   ```bash
   npm start
   ```
3. Verify forwarded messages appear in the **Priority Unified Inbox** (`http://localhost:3000/inbox`) and trigger Telegram alerts when `urgency_score >= URGENCY_NOTIFY_THRESHOLD`.

---

## 5. Expected Webhook Payload Contract

`POST /api/inbox/webhooks/whatsapp` expects JSON matching:

```json
{
  "messageId": "3EB0C767D097B7C7C030",
  "chatId": "120363000000000000@g.us",
  "chatName": "DIU SWE 43-K Official",
  "fromName": "CR",
  "fromNumber": "8801700000000",
  "isGroup": true,
  "text": "Tomorrow's SE311 quiz has been moved to Room AB4-502.",
  "timestamp": 1733180400
}
```

- Deduplication key: `external_id = "{chatId}:{messageId}"` (safe against retries and cross-chat stanza ID collisions).
- Empty or media-only payloads (`text` is `null` or whitespace) return `200 OK` with `{"ignored": true, "reason": "empty_or_non_text"}` without creating database rows.
