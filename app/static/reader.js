// Student reader: keyboard-only traversal over the published data cells.
//
// Reading text comes straight from each cell's data-read attribute, which the
// server produced at publish time — so it matches the teacher preview exactly.

(function () {
  const cells = Array.from(document.querySelectorAll('td[data-cell]'));

  function announce(cell) {
    // aria-label already makes the screen reader speak this; also offer a
    // live region for browsers/AT that only announce content changes.
    let live = document.getElementById('sr-live');
    if (!live) {
      live = document.createElement('div');
      live.id = 'sr-live';
      live.setAttribute('aria-live', 'polite');
      live.setAttribute('aria-atomic', 'true');
      live.style.cssText = 'position:absolute;width:1px;height:1px;overflow:hidden;clip:rect(0 0 0 0);';
      document.body.appendChild(live);
    }
    live.textContent = cell.dataset.read || '';
  }

  for (const cell of cells) {
    cell.addEventListener('focus', () => announce(cell));
  }

  // Arrow keys move by geometry so a learner can walk row by row; Tab already
  // visits every cell in DOM (= reading) order.
  function cellAt(x, y) {
    let best = null;
    let bestScore = Infinity;
    for (const cell of cells) {
      const box = cell.getBoundingClientRect();
      const cx = box.left + box.width / 2;
      const cy = box.top + box.height / 2;
      const dx = cx - x;
      const dy = cy - y;
      if (dx === 0 && dy === 0) continue;
      const forward = (dx < 0 || dy < 0) ? 1 : 2; // prefer forward cells
      const score = (dx * dx + dy * dy) + (forward === 2 ? 1e7 : 0);
      if (score < bestScore) { bestScore = score; best = cell; }
    }
    return best;
  }

  document.addEventListener('keydown', (event) => {
    const active = document.activeElement;
    if (!cells.includes(active)) return;
    const keys = { ArrowRight: [1, 0], ArrowLeft: [-1, 0], ArrowDown: [0, 1], ArrowUp: [0, -1] };
    if (event.key in keys) {
      event.preventDefault();
      const box = active.getBoundingClientRect();
      const [dx, dy] = keys[event.key];
      const target = cellAt(box.left + box.width / 2 + dx * (box.width + 4),
                            box.top + box.height / 2 + dy * (box.height + 4));
      if (target) target.focus();
      return;
    }
    if (event.key === 'Home') { event.preventDefault(); cells[0]?.focus(); }
    if (event.key === 'End') { event.preventDefault(); cells[cells.length - 1]?.focus(); }
  });
})();
