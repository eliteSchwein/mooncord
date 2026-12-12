import { Controller } from "@hotwired/stimulus"
import { h, icon } from "../lib/dom.js"
import { appliedMessage } from "../lib/applied.js"

// The user's own buttons on the status cards, and a wizard that makes or changes one:
// look → what it does → which cards → who may press it. Each one is saved right away
// (POST /server/mooncord/buttons), apart from the other settings and their save bar.
const STEPS = [
  { title: "Look", fields: ["name", "label", "emoji", "style"] },
  { title: "Action", fields: ["macros", "message"] },
  { title: "Cards", fields: ["cards"] },
  { title: "Access", fields: ["users", "roles"] },
]
const STYLES = [
  { value: "PRIMARY", label: "Blurple" },
  { value: "SECONDARY", label: "Grey" },
  { value: "SUCCESS", label: "Green" },
  { value: "DANGER", label: "Red" },
]
const EMOJI = ["💡", "🌓", "🔦", "🌀", "🧹", "🔥", "❄️", "🏠", "📷", "🔄", "⚙️", "🛑", "🎨", "🧵"]
const EMPTY = {
  name: "", label: "", emoji: "", style: "SECONDARY", macros: [], message: "", refresh: true, report: false,
  everyone: false, bot_admin: true, guild_admin: false, users: [], roles: [], cards: ["ready"],
}

export default class extends Controller {
  static values = { url: String, macrosUrl: String, buttons: Array, cards: Array }

  connect() {
    this.renderList()
  }

  // -- the list --------------------------------------------------------------------------------------

  renderList() {
    const cards = Object.fromEntries(this.cardsValue.map((card) => [card.id, card.label]))
    const rows = this.buttonsValue.map((button) => h("div.custom-button", {},
      this.preview(button),
      h("div.custom-button__text", {},
        h("div.custom-button__does", {},
          button.macros.map((macro) => h("span.tile-chip.mono", {}, macro)),
          button.refresh ? h("span.tile-chip", {}, "Refresh") : null,
          button.message ? h("span.tile-chip", {}, "Answer") : null),
        h("span.custom-button__cards", {}, button.cards.length
          ? `On ${button.cards.map((card) => cards[card] || card).join(", ")}` : "On no card yet")),
      h("button.icon-button", { type: "button", title: "Change", "aria-label": `Change ${button.name}`,
        onclick: () => this.open(button) }, icon("edit")),
      h("button.icon-button.icon-button--danger", { type: "button", title: "Remove", "aria-label": `Remove ${button.name}`,
        onclick: () => this.remove(button) }, icon("trash"))))
    this.element.replaceChildren(
      rows.length ? h("div.custom-buttons", {}, rows)
        : h("p.empty", {}, "None yet. A button can run macros, like the chamber light, right from a status card."),
      h("button.button.button--outlined", { type: "button", onclick: () => this.open() }, icon("plus"), "New button"))
  }

  // A button as Discord shows it.
  preview(button) {
    const style = (button.style || "SECONDARY").toLowerCase()
    return h(`span.discord-button.discord-button--${style}`, {},
      button.emoji ? h("span.discord-button__emoji", {}, button.emoji.startsWith("<") ? "🙂" : button.emoji) : null,
      button.label || (button.emoji ? null : button.name || "Button"))
  }

  async remove(button) {
    if (!confirm(`Remove the button ${button.label || button.emoji || button.name}? It goes off every card.`)) return
    await this.send({ delete: button.name }, `Removed ${button.name}.`)
  }

  // -- the wizard ------------------------------------------------------------------------------------------

  open(button) {
    this.original = button?.name || null
    this.draft = structuredClone(button || EMPTY)
    this.nameTouched = Boolean(button)
    this.step = 0
    this.dialog?.remove()
    this.dialog = h("dialog.wizard", { "aria-labelledby": "wizard-title", onclose: () => this.dialog?.remove(),
      onclick: (event) => { if (event.target === this.dialog) this.dialog.close() } })
    document.body.append(this.dialog)
    this.renderStep()
    this.dialog.showModal?.()
    this.loadMacros()
  }

  renderStep() {
    const last = this.step === STEPS.length - 1
    const stepper = h("ol.stepper", {}, STEPS.map((step, index) => h(
      index === this.step ? "li.stepper__step.is-current" : index < this.step ? "li.stepper__step.is-done" : "li.stepper__step", {},
      h("button", { type: "button", onclick: () => this.go(index) },
        h("span.stepper__dot", {}, index < this.step ? icon("check") : String(index + 1)), h("span.stepper__label", {}, step.title)))))
    const body = [this.lookStep, this.actionStep, this.cardsStep, this.accessStep][this.step].call(this)
    this.dialog.replaceChildren(h("form.wizard__form", { method: "dialog", onsubmit: (event) => {
      event.preventDefault()
      last ? this.finish() : this.go(this.step + 1)
    } },
    h("header.wizard__head", {},
      h("h2.wizard__title", { id: "wizard-title" }, this.original ? `Change ${this.original}` : "New button"),
      h("button.icon-button", { type: "button", "aria-label": "Close", onclick: () => this.dialog.close() }, icon("close"))),
    stepper,
    h("div.wizard__body", {}, body),
    h("p.wizard__error", { role: "alert", hidden: true }),
    h("footer.wizard__foot", {},
      h("div.wizard__preview", {}, h("span.wizard__preview-label", {}, "Preview"), this.preview(this.draft)),
      this.step > 0 ? h("button.button.button--text", { type: "button", onclick: () => this.go(this.step - 1) }, "Back") : null,
      h("button.button.button--filled", { type: "submit" }, last ? (this.original ? "Save button" : "Add button") : "Next"))))
    this.dialog.querySelector(".wizard__body input, .wizard__body textarea")?.focus({ preventScroll: true })
  }

  go(step) {
    if (step > this.step && !this.check()) return
    this.step = Math.max(0, Math.min(STEPS.length - 1, step))
    this.renderStep()
  }

  // What each step needs before the next one; the server checks everything again.
  check() {
    const draft = this.draft
    if (this.step === 0 && !draft.label.trim() && !draft.emoji.trim()) return this.fail("Give the button a label, an emoji or both.")
    if (this.step === 0 && !/^[a-z0-9_]{1,40}$/.test(draft.name)) return this.fail("The ID takes lower case letters, numbers and _.")
    if (this.step === 1 && !draft.macros.length && !draft.message.trim() && !draft.refresh) return this.fail("The button does nothing yet: add a macro.")
    return true
  }

  fail(message) {
    const slot = this.dialog.querySelector(".wizard__error")
    slot.textContent = message
    slot.hidden = false
    return false
  }

  set(key, value, refresh = false) {
    this.draft[key] = value
    if ((key === "label" || key === "emoji") && !this.nameTouched) {
      this.draft.name = slug(this.draft.label) || this.draft.name
      const name = this.dialog.querySelector("[data-key=name]")
      if (name) name.value = this.draft.name
    }
    const preview = this.dialog.querySelector(".wizard__preview .discord-button")
    preview?.replaceWith(this.preview(this.draft))
    if (refresh) this.renderStep()
  }

  // -- the steps -------------------------------------------------------------------------------------------

  lookStep() {
    const draft = this.draft
    return [
      field("Label", "What the button says. Empty: only the emoji.",
        h("div.input", {}, h("input", { type: "text", value: draft.label, maxlength: 80, placeholder: "Light",
          "data-key": "label", oninput: (event) => this.set("label", event.target.value) }))),
      field("Emoji", "Pick one or type any emoji; a server emoji looks like <:name:id>.",
        h("div.emoji-picker", {},
          h("div.input.input--emoji", {}, h("input", { type: "text", value: draft.emoji, maxlength: 64, placeholder: "🌓",
            "data-key": "emoji", oninput: (event) => this.set("emoji", event.target.value.trim()) })),
          h("div.emoji-picker__list", {}, EMOJI.map((emoji) => h(
            draft.emoji === emoji ? "button.emoji-picker__item.is-on" : "button.emoji-picker__item",
            { type: "button", "aria-label": emoji, onclick: () => this.set("emoji", draft.emoji === emoji ? "" : emoji, true) }, emoji))))),
      field("Colour", null, h("div.segmented", { role: "radiogroup" }, STYLES.map((style) => h(
        draft.style === style.value ? "button.segmented__item.is-on" : "button.segmented__item",
        { type: "button", role: "radio", "aria-checked": String(draft.style === style.value),
          onclick: () => this.set("style", style.value, true) },
        h(`span.segmented__swatch.discord-button--${style.value.toLowerCase()}`), style.label)))),
      field("ID", "Its name in mooncord.cfg, as [button …]. Made from the label.",
        h("div.input", {}, h("input.mono", { type: "text", value: draft.name, maxlength: 40, placeholder: "toggle_light",
          "data-key": "name", spellcheck: "false", oninput: (event) => {
            this.nameTouched = true
            this.set("name", event.target.value.trim())
          } }))),
    ]
  }

  actionStep() {
    const draft = this.draft
    const list = h("div.macro-list", {}, draft.macros.map((macro, index) => h("span.input-chip", {}, h("span.mono", {}, macro),
      h("button", { type: "button", "aria-label": `Remove ${macro}`, onclick: () => {
        draft.macros.splice(index, 1)
        this.renderStep()
      } }, icon("close")))))
    const input = h("input.mono", { type: "text", list: "wizard-macros", placeholder: draft.macros.length ? "Another macro" : "CHAMBER_LED_TOGGLE",
      spellcheck: "false", autocapitalize: "characters", onkeydown: (event) => {
        if (event.key === "Enter" && input.value.trim()) {
          event.preventDefault()
          add()
        }
      } })
    const add = () => {
      draft.macros.push(input.value.trim())
      this.renderStep()
      this.dialog.querySelector(".macro-add input")?.focus()
    }
    return [
      field("Macros", "Run in this order, like typed in the console. Enter adds one.",
        h("div", {}, list,
          h("div.macro-add", {}, h("div.input", {}, input),
            h("button.button.button--tonal", { type: "button", onclick: () => input.value.trim() && add() }, icon("plus"), "Add")),
          h("datalist", { id: "wizard-macros" }, (this.macros || []).map((macro) => h("option", { value: macro }))),
          this.macros?.length ? h("div.suggestions", {}, h("span", {}, "On the printer:"),
            this.macros.filter((macro) => !draft.macros.includes(macro)).slice(0, 12).map((macro) =>
              h("button.suggestion.mono", { type: "button", onclick: () => {
                draft.macros.push(macro)
                this.renderStep()
              } }, macro))) : null)),
      toggle("Refresh the card", "Draw the status card again afterwards, like your light switching on.",
        draft.refresh, (value) => this.set("refresh", value)),
      toggle("Say whether it worked", "Answer in the channel when the macros are done or failed.",
        draft.report, (value) => this.set("report", value)),
      field("Answer", "Optional: shown in place of the card (turn off “Refresh the card” to keep it). ${username} is who pressed it.",
        h("div.input", {}, h("input", { type: "text", value: draft.message, maxlength: 1800, placeholder: "Light toggled by ${username}",
          oninput: (event) => this.set("message", event.target.value) }))),
    ]
  }

  cardsStep() {
    const draft = this.draft
    return [h("p.wizard__intro", {}, "The button goes under these status cards, next to Mooncord's own."),
      h("div.choice-list", {}, this.cardsValue.map((card) => h("label.choice", {},
        h("input", { type: "checkbox", checked: draft.cards.includes(card.id), onchange: (event) => {
          draft.cards = event.target.checked ? [...draft.cards, card.id] : draft.cards.filter((id) => id !== card.id)
        } }),
        h("span.choice__text", {}, h("strong", {}, card.label), card.help ? h("span", {}, card.help) : null))))]
  }

  accessStep() {
    const draft = this.draft
    const ids = (key, label, help) => field(label, help, h("textarea.input.mono", { rows: 2, spellcheck: "false",
      placeholder: "One ID per line", oninput: (event) => {
        draft[key] = event.target.value.split(/[\s,]+/).filter(Boolean)
      } }, draft[key].join("\n")))
    return [
      h("p.wizard__intro", {}, "Mooncord's controllers may always press it. Who else may:"),
      toggle("Everyone", "Anyone in the channel.", draft.everyone, (value) => this.set("everyone", value, true)),
      draft.everyone ? null : [
        toggle("Mooncord admins", "The users and roles set with /admin.", draft.bot_admin, (value) => this.set("bot_admin", value)),
        toggle("Server admins", "Members with the Administrator permission.", draft.guild_admin, (value) => this.set("guild_admin", value)),
        h("div.field-pair", {}, ids("users", "Users", "Right-click a user → Copy User ID."),
          ids("roles", "Roles", "Server settings → Roles → Copy Role ID.")),
      ],
    ]
  }

  // -- saving ----------------------------------------------------------------------------------------------

  async finish() {
    if (!this.check()) return
    const name = this.draft.label || this.draft.emoji || this.draft.name
    const done = await this.send({ button: this.draft, original: this.original },
      this.original ? `Saved ${name}.` : `Added ${name}.`)
    if (done) this.dialog.close()
  }

  async send(body, message) {
    try {
      const response = await fetch(this.urlValue, { method: "POST", cache: "no-store",
        headers: { Accept: "application/json", "Content-Type": "application/json" }, body: JSON.stringify(body) })
      if (!response.ok) throw new Error(`Moonraker answered ${response.status}.`)
      const json = await response.json()
      const result = json.result ?? json
      if (result.error) {
        if (this.dialog?.open) {
          const step = STEPS.findIndex((step) => step.fields.includes(String(result.field).replace("button.", "")))
          if (step >= 0 && step !== this.step) {
            this.step = step
            this.renderStep()
          }
          this.fail(result.error)
        }
        this.dispatch("toast", { detail: { message: result.error, tone: "error" } })
        return false
      }
      this.buttonsValue = result.buttons
      this.renderList()
      const said = appliedMessage(message, result.applied)
      this.dispatch("toast", { detail: { message: said.text, tone: said.tone } })
      if (said.restart) this.dispatch("saved")
      return true
    } catch (error) {
      if (this.dialog?.open) this.fail(error.message)
      this.dispatch("toast", { detail: { message: error.message, tone: "error" } })
      return false
    }
  }

  async loadMacros() {
    if (this.macros) return
    try {
      const response = await fetch(this.macrosUrlValue, { headers: { Accept: "application/json" } })
      const json = await response.json()
      this.macros = (json.result ?? json).macros || []
      if (this.dialog?.open && this.step === 1) this.renderStep()
    } catch {
      this.macros = []  // Klipper is not there: no suggestions, typing still works
    }
  }

  disconnect() {
    this.dialog?.remove()
  }
}

function field(label, help, control) {
  return h("div.wizard-field", {}, h("span.field__label", {}, label), control, help ? h("p.field__help", {}, help) : null)
}

function toggle(label, help, checked, change) {
  return h("label.wizard-toggle", {},
    h("span.field__text", {}, h("span.field__label", {}, label), help ? h("span.field__help", {}, help) : null),
    h("span.switch", {}, h("input", { type: "checkbox", role: "switch", checked, onchange: (event) => change(event.target.checked) }),
      h("span.switch__track", {}, h("span.switch__thumb"))))
}

function slug(text) {
  return text.normalize("NFKD").toLowerCase().replace(/[^a-z0-9]+/g, "_").replace(/^_+|_+$/g, "").slice(0, 40)
}
