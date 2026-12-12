import { Controller } from "@hotwired/stimulus"
import { h, icon } from "../lib/dom.js"

// The controllers: Discord users who may do everything with Mooncord. Kept in Mooncord's data (Moonraker's
// database), not in mooncord.cfg; every change is saved right away.
export const USER_ID_HELP = "Discord → Settings → Advanced → Developer Mode on; then right-click a user → Copy User ID."

export default class extends Controller {
  static values = { url: { type: String, default: "/server/mooncord/controllers" } }

  connect() {
    this.load()
  }

  async load() {
    this.element.replaceChildren(h("p.empty", {}, "Loading…"))
    try {
      this.render(await controllersRequest(this.urlValue))
    } catch (error) {
      this.element.replaceChildren(h("p.field__error", {}, error.message))
    }
  }

  render(result) {
    const list = result.controllers || []
    const input = h("input.mono", { type: "text", inputmode: "numeric", placeholder: "Discord user ID, like 123456789012345678",
      "aria-label": "Discord user ID", spellcheck: "false", onkeydown: (event) => {
        if (event.key === "Enter") {
          event.preventDefault()
          this.change({ add: input.value.trim() })
        }
      } })
    this.error = h("p.field__error", { role: "alert", hidden: true })
    this.element.replaceChildren(
      list.length ? h("div.people", {}, list.map((user) => h("div.person", {},
        h("span.person__avatar", {}, (user.name || "#").slice(0, 1).toUpperCase()),
        h("span.person__text", {}, h("strong", {}, user.name || "Unknown user"), h("span.mono", {}, user.id)),
        h("button.icon-button.icon-button--danger", { type: "button", title: "Remove", "aria-label": `Remove ${user.name || user.id}`,
          onclick: () => this.remove(user, list.length) }, icon("trash")))))
        : h("p.notice.notice--empty", {}, "No controller yet: nobody can use Mooncord's admin commands. Add yourself below."),
      h("div.macro-add", {}, h("div.input", {}, input),
        h("button.button.button--tonal", { type: "button", onclick: () => this.change({ add: input.value.trim() }) }, icon("plus"), "Add")),
      this.error,
      h("p.field__help", {}, USER_ID_HELP))
  }

  remove(user, count) {
    const last = count === 1 ? " It is the last one: nobody could use the admin commands." : ""
    if (confirm(`Remove ${user.name || user.id} as controller?${last}`)) this.change({ remove: user.id })
  }

  async change(params) {
    try {
      const result = await controllersRequest(this.urlValue, params)
      if (result.error) {
        this.error.textContent = result.error
        this.error.hidden = false
        return
      }
      this.render(result)
      this.dispatch("toast", { detail: { message: params.add ? "Controller added." : "Controller removed.", tone: "ok" } })
    } catch (error) {
      this.dispatch("toast", { detail: { message: error.message, tone: "error" } })
    }
  }
}

export async function controllersRequest(url, body) {
  const response = await fetch(url, { method: body ? "POST" : "GET", cache: "no-store",
    headers: { Accept: "application/json", ...(body ? { "Content-Type": "application/json" } : {}) },
    body: body ? JSON.stringify(body) : undefined })
  if (!response.ok) throw new Error(`Moonraker answered ${response.status}.`)
  const json = await response.json()
  return json.result ?? json
}
