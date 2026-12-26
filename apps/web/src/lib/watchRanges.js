// Collects the stretches of a video that actually PLAYED (seeking over a part does not count).
const MAX_PER_REPORT = 50; // the server's limit
const MAX_QUEUED = 200;

export function createWatchRanges() {
  let done = [];
  let open = null; // [start, end] of the stretch playing now

  const close = () => {
    if (open && open[1] > open[0]) done.push(open);
    open = null;
  };

  return {
    close,
    /** Call on every `timeupdate` while playing. A jump bigger than playback allows starts a new stretch. */
    tick(time, rate = 1) {
      if (open && time >= open[1] && time - open[1] <= 2 * Math.max(rate, 1)) open[1] = time;
      else {
        close();
        open = [time, time];
      }
    },
    /** Removes and returns what is ready to send; playback continues from the same point. */
    take() {
      const at = open?.[1];
      close();
      if (at !== undefined) open = [at, at];
      return done.splice(0, MAX_PER_REPORT);
    },
    /** A report failed: keep its stretches for the next one. */
    putBack(ranges) {
      done = [...ranges, ...done].slice(0, MAX_QUEUED);
    },
  };
}

export function newSessionId() {
  if (globalThis.crypto?.randomUUID) return globalThis.crypto.randomUUID();
  // Older browsers and plain-http dev hosts: an id, not a secret.
  return "xxxxxxxx-xxxx-4xxx-8xxx-xxxxxxxxxxxx".replace(/x/g, () => ((Math.random() * 16) | 0).toString(16));
}
