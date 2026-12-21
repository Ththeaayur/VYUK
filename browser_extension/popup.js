// VYUK Browser Bridge — popup (commercial Phase 3, extension-first).
//
// Own code — nothing adopted.
//
// One visible user act: "Connect to VYUK". It tells the service
// worker to start a goal (which creates the wake alarm and opens
// the native-messaging port to VYUK) and reports whether VYUK
// answered. No pairing code: native messaging already proves
// same-machine, same-user, and the host manifest admits only
// VYUK's published extension id.

'use strict';

const statusEl = document.getElementById('status');
const connectBtn = document.getElementById('connect');
const disconnectBtn = document.getElementById('disconnect');

function setConnected(connected) {
  connectBtn.disabled = connected;
  disconnectBtn.disabled = !connected;
}

connectBtn.addEventListener('click', async () => {
  connectBtn.disabled = true;
  statusEl.textContent = 'Connecting…';
  try {
    // Tier 5 C-M16: the worker replies only after the hello
    // handshake round-trips — but a dead host never replies,
    // so the POPUP bounds the wait (a popup document may use
    // setTimeout; the service worker may not). After 10 s the
    // failure shows instead of a stuck "Connecting…".
    const reply = await Promise.race([
      chrome.runtime.sendMessage({ v: 1, kind: 'goal-start' }),
      new Promise((resolve) => setTimeout(() => resolve({
        ok: false,
        error: 'the browser host did not answer the handshake — is VYUK running?',
      }), 10000)),
    ]);
    if (reply && reply.ok) {
      statusEl.textContent = 'Connected — VYUK can see this browser.';
      setConnected(true);
    } else {
      // Tier 5 C-M16: the worker now says WHY the handshake
      // failed — show that instead of the generic "did not
      // answer" (the background reply carries reply.error).
      statusEl.textContent = (reply && reply.error)
        || 'VYUK did not answer — is VYUK running on this PC?';
      connectBtn.disabled = false;
    }
  } catch (err) {
    statusEl.textContent = 'VYUK did not answer — is VYUK running on this PC?';
    connectBtn.disabled = false;
  }
});

// Tier 5 C-L14: the popup had no Disconnect — once connected
// there was no way to end the goal from the browser side, so
// the wake alarm kept the worker alive until VYUK ended the
// goal (or the 30-minute orphaned-alarm clearer fired).
// Disconnect sends goal-end to the worker, which clears the
// alarm and the port, and re-enables Connect.
disconnectBtn.addEventListener('click', async () => {
  disconnectBtn.disabled = true;
  statusEl.textContent = 'Disconnecting…';
  try {
    await chrome.runtime.sendMessage({ v: 1, kind: 'goal-end' });
  } catch (err) {
    // The worker is gone already — the goal is over either way.
  }
  statusEl.textContent = 'Disconnected.';
  setConnected(false);
});

chrome.runtime.sendMessage({ v: 1, kind: 'status' }).then((reply) => {
  if (reply && reply.connected === true) {
    statusEl.textContent = 'Connected — VYUK can see this browser.';
    setConnected(true);
  }
}).catch(() => {});
