function updateLiveBadge(status: any, pill: HTMLElement, label: HTMLElement) {
  if (status?.connected) {
    label.textContent = 'Connected';
    pill.className = 'status-pill connected';
  } else if (status?.lastError && String(status.lastError).toLowerCase().includes('token')) {
    label.textContent = 'Token mismatch';
    pill.className = 'status-pill disconnected';
  } else {
    label.textContent = 'Disconnected';
    pill.className = 'status-pill disconnected';
  }
}

document.addEventListener('DOMContentLoaded', async () => {
  const form = document.getElementById('settings-form') as HTMLFormElement;
  const portInput = document.getElementById('bridge-port') as HTMLInputElement;
  const tokenInput = document.getElementById('bridge-token') as HTMLInputElement;
  const toggleTokenBtn = document.getElementById('toggle-token-btn') as HTMLButtonElement;
  const riskGateInput = document.getElementById('risk-gate') as HTMLInputElement;
  const blockedHostsInput = document.getElementById('blocked-hosts') as HTMLTextAreaElement;
  const sensitiveHostsInput = document.getElementById('sensitive-hosts') as HTMLTextAreaElement;
  const testBtn = document.getElementById('test-btn') as HTMLButtonElement;
  const statusMsg = document.getElementById('status-msg') as HTMLDivElement;
  const livePill = document.getElementById('live-pill') as HTMLDivElement;
  const liveLabel = document.getElementById('live-label') as HTMLSpanElement;

  const refreshLiveStatus = () => {
    chrome.runtime.sendMessage({ type: 'get_status' }, (res) => {
      if (chrome.runtime.lastError) updateLiveBadge(null, livePill, liveLabel);
      else updateLiveBadge(res, livePill, liveLabel);
    });
  };
  refreshLiveStatus();

  const current = await chrome.storage.local.get({
    bridgePort: 7100,
    bridgeToken: '',
    riskGateEnabled: true,
    blockedHosts: ['chromewebstore.google.com'],
    sensitiveHosts: [],
  });

  portInput.value = String(current.bridgePort);
  tokenInput.value = current.bridgeToken || '';
  riskGateInput.checked = current.riskGateEnabled;
  blockedHostsInput.value = (current.blockedHosts || []).join('\n');
  sensitiveHostsInput.value = (current.sensitiveHosts || []).join('\n');

  toggleTokenBtn.onclick = () => {
    const hidden = tokenInput.type === 'password';
    tokenInput.type = hidden ? 'text' : 'password';
    toggleTokenBtn.setAttribute('aria-label', hidden ? 'Hide token' : 'Show token');
  };

  form.onsubmit = async (e) => {
    e.preventDefault();
    const port = parseInt(portInput.value, 10) || 7100;
    const token = tokenInput.value.trim();
    const riskGate = riskGateInput.checked;
    const blocked = blockedHostsInput.value
      .split('\n')
      .map((s) => s.trim())
      .filter(Boolean);
    const sensitive = sensitiveHostsInput.value
      .split('\n')
      .map((s) => s.trim())
      .filter(Boolean);

    await chrome.storage.local.set({
      bridgePort: port,
      bridgeToken: token,
      riskGateEnabled: riskGate,
      blockedHosts: blocked,
      sensitiveHosts: sensitive,
    });

    chrome.runtime.sendMessage({ type: 'reconnect_bridge' }, () => {
      setTimeout(refreshLiveStatus, 600);
    });

    statusMsg.className = 'status-msg success';
    statusMsg.textContent = 'Saved';
    setTimeout(() => {
      statusMsg.textContent = '';
    }, 3000);
  };

  testBtn.onclick = () => {
    statusMsg.className = 'status-msg';
    statusMsg.textContent = 'Testing…';

    const port = parseInt(portInput.value, 10) || 7100;
    const token = tokenInput.value.trim();
    const hosts = ['127.0.0.5', '127.0.0.1'];
    let hostIdx = 0;

    const tryHost = () => {
      const host = hosts[hostIdx];
      const url = `ws://${host}:${port}/`;
      const ws = new WebSocket(url);

      const timeout = setTimeout(() => {
        ws.close();
        if (hostIdx + 1 < hosts.length) {
          hostIdx++;
          tryHost();
          return;
        }
        statusMsg.className = 'status-msg error';
        statusMsg.textContent = 'Timed out — Quince MCP unreachable';
      }, 2500);

      let handshakeCompleted = false;

      ws.onopen = () => {
        ws.send(
          JSON.stringify({
            v: 1,
            type: 'hello',
            client: 'quince-extension',
            version: '0.1.0',
            token,
            browser: 'Chrome',
            capabilities: ['snapshot', 'actions'],
          }),
        );
      };

      ws.onmessage = (event) => {
        clearTimeout(timeout);
        try {
          const msg = JSON.parse(event.data);
          if (msg.type === 'hello_ack') {
            handshakeCompleted = true;
            statusMsg.className = 'status-msg success';
            statusMsg.textContent = `Connected on ${url}`;
            setTimeout(refreshLiveStatus, 300);
          } else if (msg.type === 'error' || msg.error) {
            handshakeCompleted = true;
            statusMsg.className = 'status-msg error';
            statusMsg.textContent = `Rejected: ${msg.error?.message || 'Auth error'}`;
          }
        } catch {
          handshakeCompleted = true;
          statusMsg.className = 'status-msg success';
          statusMsg.textContent = 'Connected';
        }
        ws.close();
      };

      ws.onclose = (event) => {
        clearTimeout(timeout);
        if (handshakeCompleted) return;
        if (event.code !== 4401 && event.code !== 4426 && hostIdx + 1 < hosts.length) {
          hostIdx++;
          tryHost();
          return;
        }
        statusMsg.className = 'status-msg error';
        if (event.code === 4401) {
          statusMsg.textContent = 'Token mismatch (4401)';
        } else if (event.code === 4426) {
          statusMsg.textContent = `Version error (${event.code})`;
        } else {
          statusMsg.textContent = 'Bridge not reachable';
        }
      };

      ws.onerror = () => {};
    };

    tryHost();
  };
});
