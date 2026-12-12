// What the page says after a save: did the running Mooncord take it, or does it need a restart?
// `applied` comes from mooncord/web_api.py: {live, restart: [setting names], error?}.
export function appliedMessage(saved, applied) {
  if (!applied?.live) {
    if (applied?.error) return { text: `${saved} Mooncord could not use it and keeps the old settings: ${applied.error}`, tone: "error", restart: false }
    return { text: `${saved} Mooncord is not running: it uses the new settings when it starts.`, tone: "ok", restart: false }
  }
  if (applied.restart?.length) {
    return { text: `${saved} Restart Mooncord for: ${applied.restart.join(", ")}.`, tone: "ok", restart: true }
  }
  return { text: `${saved} Mooncord uses it now.`, tone: "ok", restart: false }
}
