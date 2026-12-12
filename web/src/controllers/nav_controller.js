import { Controller } from "@hotwired/stimulus"

// The group menu: highlights the group in view, and keeps the active chip visible on phones.
export default class extends Controller {
  static targets = ["link"]

  connect() {
    this.observer = new IntersectionObserver((entries) => this.seen(entries), { rootMargin: "-30% 0px -60% 0px" })
  }

  linkTargetConnected(link) {
    const section = document.querySelector(link.getAttribute("href"))
    if (section) this.observer?.observe(section)
  }

  linkTargetDisconnected(link) {
    const section = globalThis.document?.querySelector(link.getAttribute("href"))
    if (section) this.observer?.unobserve(section)
  }

  seen(entries) {
    const visible = entries.filter((entry) => entry.isIntersecting)
    if (!visible.length) return
    const id = `#${visible[0].target.id}`
    for (const link of this.linkTargets) {
      const active = link.getAttribute("href") === id
      link.classList.toggle("is-active", active)
      if (active) link.scrollIntoView({ block: "nearest", inline: "nearest" })
    }
  }

  disconnect() {
    this.observer?.disconnect()
  }
}
