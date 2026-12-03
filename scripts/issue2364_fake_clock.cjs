'use strict';

// An explicitly advanced clock for the future isolated DOM driver.
function createClock(start = 0) {
  let now = start, nextId = 1;
  const pending = new Map();
  return {
    now: () => now,
    setTimeout(callback, delay = 0) {
      const id = nextId++;
      pending.set(id, { callback, due: now + Math.max(0, Number(delay) || 0) });
      return id;
    },
    clearTimeout(id) { pending.delete(id); },
    async advance(ms) {
      if (!Number.isFinite(ms) || ms < 0) throw new Error('invalid clock advance');
      const end = now + ms;
      for (let steps = 0; ; steps++) {
        if (steps > 10000) throw new Error('timer limit exceeded');
        const first = [...pending.entries()].filter(([, timer]) => timer.due <= end)
          .sort((a, b) => a[1].due - b[1].due || a[0] - b[0])[0];
        if (!first) break;
        now = first[1].due;
        pending.delete(first[0]);
        first[1].callback();
        await Promise.resolve();
      }
      now = end;
      await Promise.resolve();
    },
    pending: () => pending.size,
  };
}

module.exports = { createClock };
