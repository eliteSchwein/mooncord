import { Controller } from "@hotwired/stimulus"

// "Add to Discord" in the Discord card: the invite from the running Mooncord, else the one it stored,
// or why there is none.
export default class extends Controller {
  static targets = ["link", "notice"]
  static values = { url: String }

  connect() {
    this.load()
  }

  async load() {
    try {
      const response = await fetch(this.urlValue, { headers: { Accept: "application/json" }, cache: "no-store" })
      if (!response.ok) return this.show(`Moonraker answered ${response.status}, so there is no invite yet.`)
      const body = await response.json()
      const info = body.result || body
      this.dispatch("loaded", { detail: { service: info.service } })
      if (!info.invite_url) return this.show("Start Mooncord once with its bot token: then it can be invited here.")
      this.linkTarget.href = info.invite_url
      this.linkTarget.removeAttribute("aria-disabled")
      this.show("")
    } catch {
      this.show("Moonraker cannot be reached right now.")
    }
  }

  show(notice) {
    this.noticeTarget.textContent = notice
    this.noticeTarget.hidden = !notice
  }
}
