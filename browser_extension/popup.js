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

document.getElementById('connect').addEventListener('click', async () => {
  const status = document.getElementById('status');
  const button = document.getElementById('connect');
  button.disabled = true;
  status.textContent = 'Connecting…';
  try {
    const reply = await chrome.runtime.sendMessage({ v: 1, kind: 'goal-start' });
    if (reply && reply.ok) {
      status.textContent = 'Connected — VYUK can see this browser.';
    } else {
      status.textContent = 'VYUK did not answer — is VYUK running on this PC?';
      button.disabled = false;
    }
  } catch (err) {
    status.textContent = 'VYUK did not answer — is VYUK running on this PC?';
    button.disabled = false;
  }
});
