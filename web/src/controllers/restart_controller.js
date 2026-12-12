import { Controller } from "@hotwired/stimulus"
import { h, icon } from "../lib/dom.js"

// Restarts Mooncord's service through Moonraker (it must be listed in moonraker.asvc), so saved
// settings take effect. After a save the button glows until it is pressed.
export default class extends Controller {
  static targets = ["button", "label", "toast"]
  static values = { url: String, service: { type: String, default: "MoonCord" } }

  configure(event) {
    if (event.detail?.service) this.serviceValue = event.detail.service
  }

  suggest() {
    this.buttonTarget.classList.add("is-suggested")
  }

  async restart() {
    this.buttonTarget.disabled = true
    this.buttonTarget.classList.add("is-busy")
    this.labelTarget.textContent = "Restarting…"
    try {
      const response = await fetch(`${this.urlValue}?service=${encodeURIComponent(this.serviceValue)}`, { method: "POST" })
      if (!response.ok) {
        const body = await response.json().catch(() => ({}))
        throw new Error(body.error?.message || `Moonraker answered ${response.status}`)
      }
      this.buttonTarget.classList.remove("is-suggested")
      this.say(`${this.serviceValue} is restarting.`, "ok")
    } catch (error) {
      this.say(`Could not restart ${this.serviceValue}: ${error.message}. Is it listed in moonraker.asvc?`, "error")
    } finally {
      this.buttonTarget.disabled = false
      this.buttonTarget.classList.remove("is-busy")
      this.labelTarget.textContent = "Restart Mooncord"
    }
  }

  say(message, tone) {
    const toast = this.toastTarget
    toast.replaceChildren(icon(tone === "error" ? "alert" : "check"), h("span", {}, message))
    toast.dataset.tone = tone
    toast.hidden = false
    clearTimeout(this.timer)
    this.timer = setTimeout(() => { toast.hidden = true }, tone === "error" ? 7000 : 3500)
  }

  disconnect() {
    clearTimeout(this.timer)
  }
}
