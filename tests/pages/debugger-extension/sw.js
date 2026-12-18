// Attaches chrome.debugger to the tab whose URL contains `part` and clicks at (x, y).
self.attachAndClick = async (part, x, y, domains) => {
  const tab = (await chrome.tabs.query({})).find(t => (t.url || '').includes(part));
  const target = { tabId: tab.id };
  await chrome.debugger.attach(target, '1.3');
  for (const d of domains) await chrome.debugger.sendCommand(target, d + '.enable');
  for (const type of ['mousePressed', 'mouseReleased'])
    await chrome.debugger.sendCommand(target, 'Input.dispatchMouseEvent', { type, x, y, button: 'left', clickCount: 1 });
  return 'ok';
};
