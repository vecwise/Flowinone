// Resolve dimensions before the first gallery measurement.
(() => {
  const body = document.body;
  const page = body.dataset.shell;
  const key = 'flowinone:sidebar:';
  const read = name => {
    try { return localStorage.getItem(key + name); } catch { return null; }
  };
  const write = (name, value) => {
    try { localStorage.setItem(key + name, value); } catch { /* Storage is optional. */ }
  };
  const width = Math.min(360, Math.max(200, Number(read('width')) || 240));
  body.style.setProperty('--side-width', width + 'px');
  const pinned = (read(page + ':pinned') ?? String(page !== 'viewer')) === 'true';
  body.dataset.pinned = String(pinned);
  body.dataset.sideOpen = String(pinned && (read(page + ':open') ?? String(['manage','source'].includes(page))) === 'true');
  window.FlowinoneSidebar = {read, write};
})();
