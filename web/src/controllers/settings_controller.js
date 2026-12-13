import { Controller } from "@hotwired/stimulus"
import { h, icon } from "../lib/dom.js"
import { appliedMessage } from "../lib/applied.js"
import { iconPreview } from "../lib/icon_preview.js"
import { describeTask, formatTask, httpWizard, moonrakerWizard, parseTask } from "../lib/task_wizard.js"

const TASK_KINDS = [
  { value: "gcode", label: "G-code" },
  { value: "http", label: "HTTP request" },
  { value: "websocket", label: "Moonraker" },
]

// The settings form. Moonraker's component (or scripts/web_dev.py) describes it: groups of fields, their
// values (tokens only say whether one is set) and the presets. Changes save themselves: switches and
// selects at once, text when its field is left (so half a URL or token is never saved). Only changed
// settings are sent; one the server refuses is marked and the others are saved without it.
export default class extends Controller {
  static targets = ["groups", "status", "toast", "problem", "file", "offline"]
  static values = { url: String }

  connect() {
    this.load()
  }

  async load() {
    try {
      const page = await this.request("GET")
      this.render(page)
      this.element.dataset.settingsState = "ready"
      this.dispatch("loaded", { detail: { page } })
    } catch (error) {
      this.element.dataset.settingsState = "error"
      this.groupsTarget.replaceChildren()
      this.problemTarget.textContent = error.message
      this.problemTarget.hidden = false
    }
  }

  async request(method, body) {
    const response = await fetch(this.urlValue, {
      method, cache: "no-store",
      headers: { Accept: "application/json", ...(body ? { "Content-Type": "application/json" } : {}) },
      body: body ? JSON.stringify(body) : undefined,
    })
    if (response.status === 401 || response.status === 403) {
      throw new Error("Moonraker asked for a login, so the settings cannot be shown. Open this page from a trusted client, or log in through your web interface first.")
    }
    if (!response.ok) {
      throw new Error(`Moonraker answered ${response.status}. Is the mooncord_web component loaded? Check [mooncord_web] in moonraker.conf.`)
    }
    const json = await response.json()
    return json.result ?? json
  }

  // -- rendering -------------------------------------------------------------------------------------

  render(page) {
    this.page = page
    this.original = structuredClone(page.values)
    this.originalPresets = JSON.stringify(this.presetsFromPage(page.presets))
    this.saveState("idle")
    this.fileTarget.textContent = page.config_file ? `Saved in ${page.config_file}` : ""
    this.offlineTarget.hidden = page.mooncord?.online !== false
    this.groupsTarget.replaceChildren(...this.columns(page.groups.map((group) => this.group(group))))
    this.applyDepends()
  }

  // Two columns, split once when the page is drawn: a card then stays where it is when an accordion opens (CSS
  // columns would rebalance and make the cards jump). The split keeps the two columns about equally tall.
  columns(cards) {
    const left = h("div.groups__column", {}, cards)
    const right = h("div.groups__column")
    this.groupsTarget.replaceChildren(left, right)
    const heights = cards.map((card) => card.offsetHeight || card.querySelectorAll(".field, .preset").length * 60 + 120)
    const total = heights.reduce((sum, height) => sum + height, 0)
    let split = cards.length, sum = 0, best = Infinity
    for (let index = 0; index <= cards.length; index++) {
      const taller = Math.max(sum, total - sum)
      if (taller < best) { best = taller; split = index }
      sum += heights[index] || 0
    }
    right.append(...cards.slice(split))
    return [left, right]
  }

  group(group) {
    const body = group.presets ? this.presetEditor(this.page.presets)
      : group.buttons ? h("div.buttons-editor", { "data-controller": "buttons", "data-buttons-url-value": "/server/mooncord/buttons",
        "data-buttons-macros-url-value": "/server/mooncord/macros", "data-buttons-buttons-value": JSON.stringify(this.page.buttons || []),
        "data-buttons-cards-value": JSON.stringify(this.page.cards || []) })
      : this.sections(group.fields)
    const controller = group.id === "discord" ? "invite" : group.snapshot ? "snapshot" : null
    return h("section.card.group", { id: group.id, "data-controller": controller,
      "data-invite-url-value": group.id === "discord" ? "/server/mooncord/info" : null,
      "data-snapshot-url-value": group.snapshot ? "/server/mooncord/snapshot" : null },
      h("header.group__head", {}, h("span.group__icon", {}, icon(group.icon)),
        h("div.group__heading", {}, h("h2.card__title", {}, group.title), h("p.card__text", {}, group.description)),
        group.id === "discord" ? this.inviteButton() : null,
        group.snapshot ? h("button.button.button--tonal.group__action", { type: "button", "data-snapshot-target": "button",
          "data-action": "snapshot#take", title: "Take a picture as Mooncord does, with the commands before and after" },
        icon("camera"), "Test") : null),
      group.id === "discord" ? h("p.notice", { "data-invite-target": "notice", role: "status", hidden: true }) : null,
      h("div.group__fields", {}, group.snapshot ? h("div.webcams", { "data-controller": "webcams" }) : null, body,
        group.snapshot ? h("div.snapshot-test", { "data-snapshot-target": "result", hidden: true }) : null))
  }

  // The fields of a card: a heading with fold_section opens an accordion that holds the fields up to the next one
  // (its other headings are dividers inside it); without, a heading is a line with a title.
  sections(fields) {
    const out = []
    let body = null  // the open accordion's body, if any
    for (const field of fields) {
      if (field.fold_section) {
        const fold = this.sectionFold(field)
        out.push(fold)
        body = fold.querySelector(".section-fold__body")
      }
      // An accordion named after its own heading needs no divider for it; one with its own name keeps it inside.
      const divider = field.heading && field.fold_section !== true ? this.divider(field) : null
      for (const part of [divider, this.field(field)]) if (part) body ? body.append(part) : out.push(part)
    }
    return out
  }


  sectionFold(field) {
    const title = field.fold_section === true ? field.heading : field.fold_section
    const help = field.fold_section === true ? field.heading_help : field.fold_help
    const summary = h("span.section-fold__summary-value")
    const element = h("details.section-fold", { dataset: { section: field.id } },
      h("summary.section-fold__head", {},
        h("span.section-fold__title", {}, h("h3.group__subtitle", {}, title), help ? h("p.field__help", {}, help) : null),
        summary, icon("chevron-down", "fold__chevron")),
      h("div.section-fold__body"))
    element.summaryIds = field.fold_summary || []
    element.summaryValue = summary
    return element
  }

  // The short state in an accordion's closed head, like "Pillow" or "Before on · After off".
  summarize() {
    for (const fold of this.groupsTarget.querySelectorAll(".section-fold")) {
      const words = (fold.summaryIds || []).map((id) => {
        const input = this.groupsTarget.querySelector(`[data-input="${CSS.escape(id)}"]`)
        if (!input) return null
        if (input.type === "checkbox") {
          const label = this.groupsTarget.querySelector(`[data-divides="${CSS.escape(id)}"] .group__subtitle`)?.textContent
            || this.groupsTarget.querySelector(`[data-field="${CSS.escape(id)}"] .field__label`)?.textContent
          return `${(label || "").replace(/ the picture$/, "")} ${input.checked ? "on" : "off"}`
        }
        return input.selectedOptions?.[0]?.textContent || input.value
      }).filter(Boolean)
      if (fold.summaryValue) fold.summaryValue.textContent = words.join(" · ")
    }
  }

  // A part of a card with its own heading, below a line: like the commands before and after a snapshot.
  divider(field) {
    return h("div.group__divider", { dataset: { divides: field.id } },
      h("h3.group__subtitle", {}, field.heading), field.heading_help ? h("p.field__help", {}, field.heading_help) : null)
  }

  inviteButton() {
    return h("a.button.button--discord.group__action", { "data-invite-target": "link", href: "#", target: "_blank",
      rel: "noopener", "aria-disabled": "true", title: "Invite Mooncord to a server you manage" },
    icon("discord"), "Add to Discord")
  }

  field(field) {
    const value = this.page.values[field.id]
    const id = `field-${field.id.replace(/\W/g, "-")}`
    const control = this.control(field, value, id)
    const label = h("label.field__label", { for: id }, field.label)
    const help = h("p.field__help", { id: `${id}-help` }, field.help, field.link ? [" ",
      h("a.field__link", { href: field.link.href, target: "_blank", rel: "noopener noreferrer" }, field.link.text)] : null)
    const error = h("p.field__error", { id: `${id}-error`, role: "alert", hidden: true })
    if (field.type === "bool") {
      return h(field.wide ? "div.field.field--switch.field--wide" : "div.field.field--switch", { dataset: { field: field.id } },
        h("div.field__text", {}, label, help), control, error)
    }
    if (field.fold) return this.fold(field, value, control, help, error)
    const wide = field.type === "list" || field.type === "tasks" || field.preview || field.wide
    return h(wide ? "div.field.field--wide" : "div.field", { dataset: { field: field.id } }, label, control, help, error)
  }

  // A list that is rarely changed, folded away: the heading says how many lines it has.
  fold(field, value, control, help, error) {
    const count = h("span.fold__count")
    const recount = () => {
      const lines = control.value.split("\n").filter((line) => line.trim()).length
      count.textContent = lines ? `${lines} ${lines === 1 ? "pattern" : "patterns"}` : "None"
    }
    control.addEventListener("input", recount)
    recount()
    return h("details.field.field--wide.fold", { dataset: { field: field.id } },
      h("summary.fold__summary", {}, h("span.field__label", {}, field.label), count, icon("chevron-down", "fold__chevron")),
      h("div.fold__body", {}, control, help, error))
  }

  control(field, value, id) {
    const common = { id, "aria-describedby": `${id}-help ${id}-error`, "data-input": field.id,
      oninput: () => this.update(), onchange: () => this.schedule() }
    switch (field.type) {
      case "bool":
        return h("label.switch", {},
          h("input", { ...common, type: "checkbox", role: "switch", checked: value }), h("span.switch__track", {}, h("span.switch__thumb")))
      case "select": {
        const select = h("select", common, field.options.map((option) =>
          h("option", { value: option.value, selected: option.value === value }, option.label)))
        const box = h("div.select", {}, select)
        return field.preview === "icons" ? h("div.select-preview", {}, box, iconPreview(field, select)) : box
      }
      case "number":
        return h("div.input.input--unit", {},
          h("input", { ...common, type: "number", inputmode: "decimal", value, min: field.min, max: field.max, step: "any" }),
          field.unit ? h("span.input__unit", {}, field.unit) : null)
      case "tasks":
        return this.tasks(field, value, common)
      case "list":
        return h("textarea.input.input--code", { ...common, rows: Math.max(3, (value || []).length + 1), spellcheck: "false",
          placeholder: "One per line" }, (value || []).join("\n"))
      case "secret": {
        const set = this.page.secrets[field.id]
        const input = h("input", { ...common, type: "password", autocomplete: "off", spellcheck: "false",
          placeholder: set ? "Saved · leave empty to keep it" : "Not set" })
        return h("div.input.input--secret", {}, input,
          h(set ? "span.input__state.is-set" : "span.input__state", {}, set ? "Set" : "Not set"),
          h("button.input__reveal", { type: "button", "aria-label": "Show", title: "Show",
            onclick: (event) => {
              input.type = input.type === "password" ? "text" : "password"
              event.currentTarget.classList.toggle("is-on", input.type === "text")
            } }, icon("eye")))
      }
      default:
        return h("div.input", {}, h("input", { ...common, type: field.type === "url" ? "url" : "text", value,
          placeholder: field.placeholder || "", maxlength: field.max_length, spellcheck: "false" }))
    }
  }

  // -- snapshot commands: G-code, or a web address to open or post to ("gcode: LIGHTS_ON") ----------------

  tasks(field, value, common) {
    const list = h("div.tasks", { id: common.id, "data-input": field.id, "aria-describedby": common["aria-describedby"] })
    const changed = () => {
      this.update()
      this.schedule()
    }
    // Each row keeps its task in data-task, the line mooncord.cfg gets (read() collects them).
    const row = (line = "gcode: ") => {
      let task = parseTask(line)
      const element = h("div.task", { dataset: { task: line } })
      const store = (next) => {
        task = next
        element.dataset.task = formatTask(task)
        draw()
        changed()
      }
      const open = () => (task.kind === "http" ? httpWizard : moonrakerWizard)(task, store)
      const select = h("select", { "aria-label": "Kind", onchange: () => {
        const kind = select.value
        if (kind === "gcode") store({ kind, script: task.kind === "websocket" && task.method === "printer.gcode.script" ? task.params?.script || "" : "" })
        else if (kind === "http") (httpWizard)({ kind, method: "GET", url: "", headers: {}, body: "" }, store)
        else moonrakerWizard({ kind, method: "", params: {} }, store)
        select.value = task.kind  // stays until the dialog gives the new task
      } }, TASK_KINDS.map((option) => h("option", { value: option.value, selected: option.value === task.kind }, option.label)))
      const value = h("div.task__value")
      const draw = () => {
        select.value = task.kind
        if (task.kind === "gcode") {
          const input = h("input.mono", { type: "text", value: task.script, spellcheck: "false", "aria-label": "G-code",
            placeholder: "SET_LED LED=chamber WHITE=1", oninput: (event) => {
              task = { kind: "gcode", script: event.target.value.trim() }
              element.dataset.task = formatTask(task)
              this.update()
            }, onchange: () => this.schedule() })
          value.replaceChildren(h("div.input", {}, input))
          return
        }
        const [main, extra] = describeTask(task)
        value.replaceChildren(h("button.task__summary", { type: "button", onclick: open, title: "Change" },
          h("span.task__main.mono", {}, task.broken ? `Cannot read: ${task.broken}` : main),
          extra ? h("span.task__extra", {}, extra) : null, icon("edit", "task__edit")))
      }
      draw()
      element.append(h("div.select.task__kind", {}, select), value,
        h("button.icon-button", { type: "button", title: "Remove", "aria-label": "Remove command", onclick: () => {
          element.remove()
          changed()
        } }, icon("trash")))
      return element
    }
    list.append(...(value || []).map((task) => row(task)))
    return [list, h("button.link-button.tasks__add", { type: "button", onclick: () => {
      list.append(row())
      list.lastElementChild.querySelector("input")?.focus()
    } }, icon("plus"), "Add a command")]
  }


  // Fields that only count while a switch is on, or while a choice is made ("snapshot.backend=pillow"), are
  // hidden otherwise; so are the fields hanging on those.
  applyDepends() {
    const fields = Object.fromEntries(this.page.groups.flatMap((group) => group.fields).map((field) => [field.id, field]))
    const on = (condition) => {
      const not = condition.includes("!=")
      const [id, wanted] = condition.split(not ? "!=" : "=")
      const field = fields[id]
      const input = this.groupsTarget.querySelector(`[data-input="${CSS.escape(id)}"]`)
      const met = wanted === undefined ? Boolean(input?.checked) : (input?.value === wanted) !== not
      return met && (!field?.depends || on(field.depends))
    }
    for (const field of Object.values(fields)) {
      if (!field.depends) continue
      const element = this.groupsTarget.querySelector(`[data-field="${CSS.escape(field.id)}"]`)
      if (element) element.hidden = !on(field.depends)
      const divider = this.groupsTarget.querySelector(`[data-divides="${CSS.escape(field.id)}"]`)
      if (divider) divider.hidden = !on(field.depends)  // its heading goes with it
    }
    for (const fold of this.groupsTarget.querySelectorAll(".section-fold")) {
      const inside = [...fold.querySelector(".section-fold__body").children].filter((part) => part.dataset.field)
      fold.hidden = inside.length > 0 && inside.every((part) => part.hidden)
    }
    this.summarize()
  }

  // -- presets -----------------------------------------------------------------------------------------

  presetEditor(presets) {
    this.presetList = h("div.presets")
    for (const preset of presets) this.presetList.append(this.preset(preset))
    return [this.presetList, h("button.button.button--outlined.presets__add", { type: "button",
      onclick: () => {
        const card = this.preset({ name: "", builtin: false, temperatures: { extruder: "", heater_bed: "" } })
        this.presetList.append(card)
        card.querySelector("input").focus()
        this.update()  // saved once it has a name and a temperature
      } }, icon("plus"), "Add preset")]
  }

  preset(preset) {
    const heaters = h("div.preset__heaters", {}, Object.entries(preset.temperatures).map(([heater, value]) =>
      this.heater(heater, value, preset.builtin)))
    const name = h("input.preset__name", { type: "text", value: preset.name, placeholder: "Name, like PETG",
      readonly: preset.builtin, "aria-label": "Preset name", maxlength: 32, oninput: () => this.update(),
      onchange: () => this.schedule() })
    return h("div.preset", { dataset: { builtin: preset.builtin ? "true" : "false" } },
      h("div.preset__head", {}, icon("flame", "preset__flame"), name,
        preset.builtin ? h("span.chip", { title: "Comes with Mooncord: it can be changed, not removed" }, "Built-in")
          : h("button.icon-button", { type: "button", "aria-label": "Remove preset", title: "Remove preset",
            onclick: (event) => { event.currentTarget.closest(".preset").remove(); this.schedule() } }, icon("trash"))),
      heaters,
      preset.builtin ? null : h("button.link-button", { type: "button", onclick: (event) => {
        heaters.append(this.heater("", "", false))
        heaters.lastElementChild.querySelector("input").focus()
        this.update()
      } }, icon("plus"), "Heater"))
  }

  heater(name, value, builtin) {
    return h("div.heater", {},
      h("input.heater__name", { type: "text", value: name, placeholder: "heater, like extruder", readonly: builtin,
        "aria-label": "Heater", spellcheck: "false", oninput: () => this.update(), onchange: () => this.schedule() }),
      h("div.input.input--unit.heater__temp", {},
        h("input", { type: "number", inputmode: "decimal", min: 0, max: 500, value, "aria-label": "Temperature",
          oninput: () => this.update(), onchange: () => this.schedule() }), h("span.input__unit", {}, "°C")),
      builtin ? h("span.heater__spacer") : h("button.icon-button", { type: "button", "aria-label": "Remove heater",
        title: "Remove heater", onclick: (event) => { event.currentTarget.closest(".heater").remove(); this.schedule() } },
      icon("trash")))
  }

  presetsFromPage(presets) {
    return presets.map((preset) => ({ name: preset.name, temperatures: preset.temperatures }))
  }

  presetsFromForm() {
    if (!this.presetList) return []
    return [...this.presetList.querySelectorAll(".preset")].map((card) => ({
      name: card.querySelector(".preset__name").value.trim(),
      temperatures: Object.fromEntries([...card.querySelectorAll(".heater")]
        .map((row) => [row.querySelector(".heater__name").value.trim(), row.querySelector(".heater__temp input").value.trim()])
        .filter(([heater]) => heater)),
    }))
  }

  // -- changes -------------------------------------------------------------------------------------------

  read(input) {
    if (input.type === "checkbox") return input.checked
    if (input.classList.contains("tasks")) {
      // A row's line without anything to run after its kind (a new, empty G-code row) is left out.
      return [...input.querySelectorAll(".task")].map((row) => (row.dataset.task || "").trim())
        .filter((line) => line && line.slice(line.indexOf(":") + 1).trim())
    }
    if (input.tagName === "TEXTAREA") return input.value.split("\n").map((line) => line.trim()).filter(Boolean)
    return input.value.trim()
  }

  changes() {
    const values = {}
    for (const input of this.groupsTarget.querySelectorAll("[data-input]")) {
      const id = input.dataset.input
      const value = this.read(input)
      const field = input.closest("[data-field]")
      const secret = input.type === "password" || input.closest(".input--secret")
      const changed = secret ? value !== "" : JSON.stringify(value) !== JSON.stringify(this.original[id])
      field?.classList.toggle("is-changed", changed)
      if (changed) values[id] = value
    }
    const presets = this.presetsFromForm()
    const presetsChanged = this.presetList && JSON.stringify(presets) !== this.originalPresets
    this.presetList?.closest(".group")?.classList.toggle("is-changed", Boolean(presetsChanged))
    // A preset still being typed (no name, or a heater without a temperature) waits.
    const ready = presets.every((preset) => preset.name && Object.keys(preset.temperatures).length
      && Object.values(preset.temperatures).every((value) => value !== ""))
    return { values, presets: presetsChanged && ready ? presets : undefined }
  }

  update() {
    this.changes()
    this.applyDepends()
  }

  // -- autosave -----------------------------------------------------------------------------------------

  schedule() {
    this.update()
    clearTimeout(this.saveTimer)
    this.saveTimer = setTimeout(() => this.autosave(), 250)
  }

  async autosave() {
    if (this.saving) {
      this.again = true
      return
    }
    let { values, presets } = this.changes()
    if (!Object.keys(values).length && !presets) return
    this.saving = true
    this.saveState("saving")
    let refused = false
    try {
      for (;;) {
        for (const id of [...Object.keys(values), ...(presets ? ["presets"] : [])]) this.clearError(id)
        const result = await this.request("POST", { values, presets })
        if (!result.error) {
          this.accept(result, Object.keys(values))
          if (refused) this.saveState("error", "Saved, except the marked setting")
          break
        }
        refused = true
        this.showError(result.field, result.error)
        if (result.field === "presets") presets = undefined
        else delete values[result.field]
        if (!Object.keys(values).length && !presets) {
          this.saveState("error", "Not saved: see the marked setting")
          break
        }
      }
    } catch (error) {
      this.saveState("error", "Not saved")
      this.toast(error.message, "error")
    } finally {
      this.saving = false
      if (this.again) {
        this.again = false
        this.autosave()
      }
    }
  }

  // The saved values become the new starting point; the form stays as it is (no focus is lost).
  accept(result, saved) {
    this.page = { ...this.page, values: result.values, secrets: result.secrets, presets: result.presets, mooncord: result.mooncord }
    this.original = structuredClone(result.values)
    this.originalPresets = JSON.stringify(this.presetsFromPage(result.presets))
    this.offlineTarget.hidden = result.mooncord?.online !== false
    const fields = Object.fromEntries(this.page.groups.flatMap((group) => group.fields).map((field) => [field.id, field]))
    for (const id of saved) {  // a token field shows "Set" now, and is empty again
      if (fields[id]?.type !== "secret") continue
      this.groupsTarget.querySelector(`[data-field="${CSS.escape(id)}"]`)?.replaceWith(this.field(fields[id]))
    }
    this.update()
    const said = appliedMessage("Saved.", result.applied)
    if (said.tone === "error") this.toast(said.text, "error")
    this.saveState(said.restart ? "restart" : "saved", said.restart ? `Saved · restart for ${result.applied.restart.join(", ")}`
      : result.applied?.live ? "Saved and applied" : "Saved")
    if (said.restart) this.dispatch("saved")
  }

  saveState(state, text) {
    clearTimeout(this.stateTimer)
    this.statusTarget.dataset.state = state
    this.statusTarget.textContent = text || { saving: "Saving…", saved: "Saved" }[state] || ""
    if (state === "saved") this.stateTimer = setTimeout(() => this.saveState("idle"), 4000)
  }

  fieldFor(fieldId) {
    return fieldId === "presets" ? this.presetList?.closest(".group")
      : this.groupsTarget.querySelector(`[data-field="${CSS.escape(fieldId)}"]`)
  }

  clearError(fieldId) {
    const field = this.fieldFor(fieldId)
    field?.classList.remove("is-invalid")
    const slot = field?.querySelector(".field__error")
    if (slot) slot.hidden = true
  }

  showError(fieldId, message) {
    const field = this.fieldFor(fieldId)
    const slot = field?.querySelector(".field__error") || (field && field.appendChild(h("p.field__error", { role: "alert" })))
    if (slot) {
      slot.textContent = message
      slot.hidden = false
      field.classList.add("is-invalid")
      field.scrollIntoView({ behavior: "smooth", block: "center" })
    }
    this.toast(message, "error")
  }

  // After the setup wizard: its values, without losing anything typed meanwhile (it was modal).
  async reload() {
    this.render(await this.request("GET"))
  }

  showToast({ detail }) {
    this.toast(detail.message, detail.tone)
  }

  toast(message, tone) {
    this.toastTarget.replaceChildren(icon(tone === "error" ? "alert" : "check"), h("span", {}, message))
    this.toastTarget.dataset.tone = tone
    this.toastTarget.hidden = false
    clearTimeout(this.toastTimer)
    this.toastTimer = setTimeout(() => { this.toastTarget.hidden = true }, tone === "error" ? 6000 : 3500)
  }

  disconnect() {
    clearTimeout(this.toastTimer)
    clearTimeout(this.saveTimer)
    clearTimeout(this.stateTimer)
  }
}
