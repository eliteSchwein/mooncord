import { Controller } from "@hotwired/stimulus"
import { h, icon } from "../lib/dom.js"
import { USER_ID_HELP, controllersRequest } from "./access_controller.js"
import { iconPreview } from "../lib/icon_preview.js"

// The setup wizard: bot token → printer → language → start and invite → you as controller → done.
// Each step saves what was changed in it (the same API as the settings), so closing halfway keeps that.
const STEPS = ["Bot", "Printer", "Look", "Invite", "You", "Done"]
const PORTAL = "https://discord.com/developers/applications"

export default class extends Controller {
  static values = { settingsUrl: String, infoUrl: String, controllersUrl: String, restartUrl: String }

  // From the settings controller once the page is loaded: a Mooncord without a token is not set up yet.
  check({ detail }) {
    if (detail.page && !detail.page.secrets?.["connection.bot_token"] && !sessionStorage.getItem("mooncord-setup-seen")) {
      this.open()
    }
  }

  async open() {
    sessionStorage.setItem("mooncord-setup-seen", "1")
    this.dialog?.remove()
    this.dialog = h("dialog.wizard.wizard--setup", { "aria-labelledby": "setup-title", onclose: () => this.closed() })
    document.body.append(this.dialog)
    this.dialog.showModal?.()
    this.step = 0
    this.draft = {}
    this.dialog.replaceChildren(h("p.wizard__intro.wizard__loading", {}, "Loading…"))
    try {
      this.page = await this.json(this.settingsUrlValue)
      this.info = await this.json(this.infoUrlValue)
    } catch (error) {
      this.dialog.replaceChildren(h("p.field__error.wizard__loading", {}, error.message))
      return
    }
    this.render()
  }

  closed() {
    clearTimeout(this.pollTimer)
    this.dialog?.remove()
    this.dialog = null
    if (this.changed) this.dispatch("finished")  // the settings page loads the new values
  }

  // -- the dialog ------------------------------------------------------------------------------------------

  render() {
    const last = this.step === STEPS.length - 1
    this.dialog.replaceChildren(h("form.wizard__form", { method: "dialog", onsubmit: (event) => {
      event.preventDefault()
      last ? this.dialog.close() : this.next()
    } },
    h("header.wizard__head", {},
      h("h2.wizard__title", { id: "setup-title" }, "Set up Mooncord"),
      h("button.icon-button", { type: "button", "aria-label": "Close", onclick: () => this.dialog.close() }, icon("close"))),
    h("ol.stepper", {}, STEPS.map((title, index) => h(
      index === this.step ? "li.stepper__step.is-current" : index < this.step ? "li.stepper__step.is-done" : "li.stepper__step", {},
      h("button", { type: "button", onclick: () => this.go(index) },
        h("span.stepper__dot", {}, index < this.step ? icon("check") : String(index + 1)), h("span.stepper__label", {}, title))))),
    h("div.wizard__body", {}, [this.botStep, this.printerStep, this.languageStep, this.inviteStep, this.youStep, this.doneStep][this.step].call(this)),
    h("p.wizard__error", { role: "alert", hidden: true }),
    h("footer.wizard__foot", {},
      h("span.wizard__preview", {}),
      this.step > 0 && !last ? h("button.button.button--text", { type: "button", onclick: () => this.go(this.step - 1) }, "Back") : null,
      h("button.button.button--filled", { type: "submit" }, last ? "Close" : this.step === 4 || this.step === 3 ? "Next" : "Save and next"))))
    this.dialog.querySelector(".wizard__body input")?.focus({ preventScroll: true })
  }

  go(step) {
    clearTimeout(this.pollTimer)
    this.step = Math.max(0, Math.min(STEPS.length - 1, step))
    this.render()
  }

  async next() {
    const values = Object.fromEntries(Object.entries(this.draft).filter(([id, value]) =>
      value !== "" && JSON.stringify(value) !== JSON.stringify(this.page.values[id])))
    if (Object.keys(values).length) {
      const button = this.dialog.querySelector("button[type=submit]")
      button.disabled = true
      try {
        const result = await this.json(this.settingsUrlValue, { values })
        if (result.error) return this.fail(result.error)
        if ("connection.bot_token" in values) this.tokenChanged = true
        this.page = result
        this.draft = {}
        this.changed = true
      } catch (error) {
        return this.fail(error.message)
      } finally {
        button.disabled = false
      }
    }
    this.go(this.step + 1)
  }

  fail(message) {
    const slot = this.dialog.querySelector(".wizard__error")
    slot.textContent = message
    slot.hidden = false
  }

  // A field of the settings form, by its id: its label and options come from the page's schema.
  field(id, extra = {}) {
    const field = this.page.groups.flatMap((group) => group.fields).find((item) => item.id === id)
    const value = this.draft[id] ?? this.page.values[id]
    const set = (event) => { this.draft[id] = event.target.value.trim() }
    let control
    if (field.type === "select") {
      const select = h("select", { onchange: set }, field.options.map((option) =>
        h("option", { value: option.value, selected: option.value === value }, option.label)))
      control = h("div.select", {}, select)
      if (field.preview === "icons") control = h("div.select-preview", {}, control, iconPreview(field, select))
    } else if (field.type === "secret") {
      const isSet = this.page.secrets[id]
      control = h("div.input.input--secret", {}, h("input", { type: "password", autocomplete: "off", spellcheck: "false",
        placeholder: isSet ? "Saved · leave empty to keep it" : extra.placeholder || "", oninput: set }),
      h(isSet ? "span.input__state.is-set" : "span.input__state", {}, isSet ? "Set" : "Not set"))
    } else {
      control = h("div.input", {}, h("input", { type: "text", value, spellcheck: "false", placeholder: field.placeholder || "", oninput: set }))
    }
    return h("div.wizard-field", {}, h("span.field__label", {}, extra.label || field.label), control,
      h("p.field__help", {}, extra.help || field.help))
  }

  // -- the steps -------------------------------------------------------------------------------------------

  botStep() {
    return [
      h("p.wizard__intro", {}, "Mooncord talks to Discord as a bot of your own. Make it once:"),
      h("ol.steps", {},
        h("li", {}, "Open the ", h("a", { href: PORTAL, target: "_blank", rel: "noopener" }, "Discord Developer Portal"),
          " and press ", h("strong", {}, "New Application"), "; give it a name, like your printer's."),
        h("li", {}, "Under ", h("strong", {}, "Bot"), ", press ", h("strong", {}, "Reset Token"), " and copy the token."),
        h("li", {}, "Paste it here. It stays on the printer: this page never shows it again.")),
      this.field("connection.bot_token", { label: "Bot token", placeholder: "Paste the token", help: "Keep it secret: with it, anyone can be your bot." }),
    ]
  }

  printerStep() {
    return [
      h("p.wizard__intro", {}, "Where Mooncord finds Moonraker. On the printer itself the defaults are right."),
      this.field("connection.moonraker_url"),
      this.field("connection.moonraker_token"),
    ]
  }

  languageStep() {
    return [this.field("language.messages"), this.field("language.commands"), this.field("message.asset")]
  }

  inviteStep() {
    const status = h("div.setup-status")
    const online = this.info?.mooncord?.online
    const needsStart = this.tokenChanged || !online
    const show = () => {
      const info = this.info || {}
      if (info.mooncord?.online && info.invite_url && !this.restarting && !this.tokenChanged) {
        status.replaceChildren(
          h("p.setup-ok", {}, icon("check"), info.mooncord.user ? `Mooncord is online as ${info.mooncord.user}.` : "Mooncord is online."),
          h("a.button.button--discord", { href: info.invite_url, target: "_blank", rel: "noopener" }, icon("discord"), "Add to Discord"),
          h("p.field__help", {}, "Pick your server; Discord asks to confirm the permissions. Then come back for the last step."))
      } else if (this.restarting) {
        status.replaceChildren(h("p.setup-wait", {}, h("span.spinner"), "Starting Mooncord…"))
      } else {
        status.replaceChildren(
          h("p.wizard__intro", {}, this.tokenChanged ? "Mooncord needs a restart to log in with the new token."
            : "Mooncord is not running yet."),
          h("button.button.button--filled", { type: "button", onclick: () => this.start(show) },
            this.tokenChanged && info.mooncord?.online ? "Restart Mooncord" : "Start Mooncord"))
      }
    }
    show()
    if (!needsStart) this.poll(show, 1)
    return [h("p.wizard__intro", {}, "Now invite the bot to your Discord server."), status]
  }

  async start(show) {
    this.restarting = true
    this.tokenChanged = false
    show()
    try {
      const service = this.info?.service || "MoonCord"
      const response = await fetch(`${this.restartUrlValue}?service=${encodeURIComponent(service)}`, { method: "POST" })
      if (!response.ok) throw new Error(`Moonraker could not start ${service} (${response.status}). Is it in moonraker.asvc?`)
    } catch (error) {
      this.restarting = false
      show()
      return this.fail(error.message)
    }
    await new Promise((resolve) => { this.pollTimer = setTimeout(resolve, 3000) })  // the old one stops first
    this.restarting = false
    this.poll(show, 20)
  }

  // Ask until Mooncord is online with its invite, every 3 s.
  async poll(show, tries) {
    try {
      this.info = await this.json(this.infoUrlValue)
    } catch {
      // Moonraker restarts things too: just ask again
    }
    if (!this.dialog || this.step !== 3) return
    const ready = this.info?.mooncord?.online && this.info?.invite_url
    if (!ready && tries > 1) {
      this.waiting = true
      this.pollTimer = setTimeout(() => this.poll(show, tries - 1), 3000)
    } else if (!ready && this.waiting) {
      this.fail("Mooncord did not come online. Is the token right? Its log says why: mooncord.log.")
    }
    show()
  }

  youStep() {
    const holder = h("div.setup-people")
    const render = (result) => {
      const input = h("input.mono", { type: "text", inputmode: "numeric", placeholder: "Your Discord user ID", spellcheck: "false" })
      holder.replaceChildren(
        result.controllers?.length ? h("div.people", {}, result.controllers.map((user) => h("div.person", {},
          h("span.person__avatar", {}, (user.name || "#").slice(0, 1).toUpperCase()),
          h("span.person__text", {}, h("strong", {}, user.name || "Unknown user"), h("span.mono", {}, user.id)))))
          : null,
        h("div.macro-add", {}, h("div.input", {}, input), h("button.button.button--tonal", { type: "button", onclick: async () => {
          const answer = await controllersRequest(this.controllersUrlValue, { add: input.value.trim() }).catch((error) => ({ error: error.message }))
          if (answer.error) return this.fail(answer.error)
          render(answer)
        } }, icon("plus"), "Add")),
        h("p.field__help", {}, USER_ID_HELP))
    }
    controllersRequest(this.controllersUrlValue).then(render, (error) => this.fail(error.message))
    return [h("p.wizard__intro", {}, "Controllers may do everything with Mooncord, on every server. Add yourself."), holder]
  }

  doneStep() {
    return [h("div.setup-done", {}, h("span.setup-done__icon", {}, icon("check")),
      h("h3", {}, "Mooncord is set up"),
      h("p", {}, "Try ", h("code", {}, "/status"), " in Discord. Everything else, like notifications, presets and your own buttons, is on this page."))]
  }

  async json(url, body) {
    const response = await fetch(url, { method: body ? "POST" : "GET", cache: "no-store",
      headers: { Accept: "application/json", ...(body ? { "Content-Type": "application/json" } : {}) },
      body: body ? JSON.stringify(body) : undefined })
    if (!response.ok) throw new Error(`Moonraker answered ${response.status}.`)
    const json = await response.json()
    return json.result ?? json
  }

  disconnect() {
    clearTimeout(this.pollTimer)
    this.dialog?.remove()
  }
}
