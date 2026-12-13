import { Controller } from "@hotwired/stimulus"

// Two pages in one: Settings (#settings) and Servers & users (#servers). Any other address, like #discord, is a
// card of the settings.
export default class extends Controller {
  static targets = ["settings", "servers", "link"]

  connect() {
    this.route = () => this.show()
    window.addEventListener("hashchange", this.route)
    this.show()
  }

  disconnect() {
    window.removeEventListener("hashchange", this.route)
  }

  show() {
    const servers = location.hash === "#servers" || location.hash.startsWith("#community-")
    this.settingsTarget.hidden = servers
    this.serversTarget.hidden = !servers
    for (const link of this.linkTargets) link.classList.toggle("is-active", link.dataset.page === (servers ? "servers" : "settings"))
    this.element.dataset.view = servers ? "servers" : "settings"
    if (servers) {
      this.dispatch("servers")
      window.scrollTo({ top: 0 })
    } else if (location.hash === "#settings") {
      window.scrollTo({ top: 0 })
    } else if (location.hash) {
      document.querySelector(location.hash)?.scrollIntoView()
    }
  }
}
