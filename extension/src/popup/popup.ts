async function queryBridgeStatus() {
  return new Promise<any>((resolve) => {
    chrome.runtime.sendMessage({ type: 'get_status' }, (res) => {
      if (chrome.runtime.lastError) resolve(null);
      else resolve(res);
    });
  });
}

function renderStatus(
  status: any,
  bridgePort: number,
  statusPill: HTMLElement,
  statusLabel: HTMLElement,
  bridgeUrl: HTMLElement,
) {
  bridgeUrl.textContent = status?.url || `ws://127.0.0.5:${bridgePort}/`;
  if (status?.connected) {
    statusLabel.textContent = 'Connected';
    statusPill.className = 'status-pill connected';
  } else if (status?.lastError && String(status.lastError).toLowerCase().includes('token')) {
    statusLabel.textContent = 'Token mismatch';
    statusPill.className = 'status-pill disconnected';
  } else {
    statusLabel.textContent = 'Disconnected';
    statusPill.className = 'status-pill disconnected';
  }
}

async function initPopup() {
  const statusPill = document.getElementById('status-pill')!;
  const statusLabel = document.getElementById('status-label')!;
  const bridgeUrl = document.getElementById('bridge-url')!;
  const sessionInfo = document.getElementById('session-info')!;
  const pauseBtn = document.getElementById('pause-btn')!;
  const reconnectBtn = document.getElementById('reconnect-btn')!;
  const optionsBtn = document.getElementById('options-btn')!;
  const tabsList = document.getElementById('tabs-list')!;

  const settings = await chrome.storage.local.get({ bridgePort: 7100 });
  const status = await queryBridgeStatus();
  renderStatus(status, settings.bridgePort, statusPill, statusLabel, bridgeUrl);

  const session = await chrome.storage.session.get({
    activeSessionId: null,
    paused: false,
    controlledTabIds: [],
  });

  sessionInfo.textContent = session.activeSessionId
    ? session.activeSessionId.slice(0, 10) + '…'
    : 'None';

  if (session.paused) {
    pauseBtn.textContent = 'Resume';
    pauseBtn.className = 'btn resume';
  } else {
    pauseBtn.textContent = 'Pause';
    pauseBtn.className = 'btn quince';
  }

  pauseBtn.onclick = async () => {
    await new Promise<void>((resolve) => {
      chrome.runtime.sendMessage({ type: 'set_paused', paused: !session.paused }, () => resolve());
    });
    window.close();
  };

  reconnectBtn.onclick = async () => {
    statusLabel.textContent = 'Connecting…';
    statusPill.className = 'status-pill';
    await new Promise<void>((resolve) => {
      chrome.runtime.sendMessage({ type: 'reconnect_bridge' }, () => resolve());
    });
    setTimeout(async () => {
      const nextStatus = await queryBridgeStatus();
      renderStatus(nextStatus, settings.bridgePort, statusPill, statusLabel, bridgeUrl);
    }, 600);
  };

  optionsBtn.onclick = () => {
    chrome.runtime.openOptionsPage();
  };

  if (session.controlledTabIds && session.controlledTabIds.length > 0) {
    tabsList.innerHTML = '';
    for (const tid of session.controlledTabIds) {
      const tab = await chrome.tabs.get(tid).catch(() => null);
      const row = document.createElement('div');
      row.className = 'tab-row';

      const title = document.createElement('span');
      title.className = 'tab-title';
      title.textContent = tab?.title ? tab.title : `Tab ${tid}`;

      const releaseBtn = document.createElement('button');
      releaseBtn.type = 'button';
      releaseBtn.textContent = 'Release';
      releaseBtn.className = 'btn secondary release-btn';

      releaseBtn.onclick = async () => {
        const remaining = session.controlledTabIds.filter((id: number) => id !== tid);
        await chrome.storage.session.set({ controlledTabIds: remaining });
        try {
          await chrome.tabs.ungroup(tid);
        } catch {}
        row.remove();
        if (tabsList.children.length === 0) {
          tabsList.innerHTML = '<div class="empty">No active tabs</div>';
        }
      };

      row.appendChild(title);
      row.appendChild(releaseBtn);
      tabsList.appendChild(row);
    }
  }
}

document.addEventListener('DOMContentLoaded', initPopup);
