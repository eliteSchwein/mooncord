// The commands before and after a webcam picture: G-code is typed in its row; an HTTP request and a Moonraker
// command are set up in a dialog. They are stored as mooncord/tasks.py reads them, one line each.
import { h, icon } from "./dom.js"

export const HTTP_METHODS = ["GET", "POST", "PUT", "PATCH", "DELETE"]
const DEFAULT_TIMEOUT = 5
const BODY_TYPES = [
  ["application/json", "JSON"],
  ["application/x-www-form-urlencoded", "Form"],
  ["text/plain", "Text"],
]
// Moonraker methods people use around a picture, with params to start from.
const MOONRAKER_METHODS = [
  ["machine.device_power.post_device", { device: "light", action: "on" }, "Switch a power device (on, off or toggle)"],
  ["printer.gcode.script", { script: "SET_LED LED=chamber WHITE=1" }, "Run G-code"],
  ["machine.services.restart", { service: "crowsnest" }, "Restart a service"],
  ["server.webcams.post_item", { name: "printer-cam", enabled: true }, "Change a webcam"],
]

// A stored line as what the row and the dialogs work with.
export function parseTask(line) {
  const at = line.indexOf(":")
  const kind = (at < 0 ? "gcode" : line.slice(0, at)).trim().toLowerCase()
  const value = (at < 0 ? line : line.slice(at + 1)).trim()
  if (kind === "website" || kind === "website_post") {
    return { kind: "http", method: kind === "website" ? "GET" : "POST", url: value, headers: {}, body: "", timeout: DEFAULT_TIMEOUT }
  }
  if (kind === "http") {
    try {
      const data = JSON.parse(value)
      return { kind, method: String(data.method || "GET").toUpperCase(), url: data.url || "", headers: data.headers || {},
        body: data.body || "", timeout: Number(data.timeout) || DEFAULT_TIMEOUT }
    } catch {
      return { kind, method: "GET", url: "", headers: {}, body: "", timeout: DEFAULT_TIMEOUT, broken: value }
    }
  }
  if (kind === "websocket") {
    if (!value.startsWith("{")) return { kind, method: value, params: {} }
    try {
      const data = JSON.parse(value)
      return { kind, method: data.method || "", params: data.params || {} }
    } catch {
      return { kind, method: "", params: {}, broken: value }
    }
  }
  return { kind: "gcode", script: value }
}

// The line to store: a plain GET or POST stays in Mooncord 1's form, so older configs read the same.
export function formatTask(task) {
  if (task.kind === "gcode") return task.script ? `gcode: ${task.script}` : ""
  if (task.kind === "websocket") {
    if (!task.method) return ""
    return Object.keys(task.params || {}).length
      ? `websocket: ${JSON.stringify({ method: task.method, params: task.params })}` : `websocket: ${task.method}`
  }
  if (!task.url) return ""
  const plain = !Object.keys(task.headers || {}).length && !task.body && Number(task.timeout) === DEFAULT_TIMEOUT
  if (plain && task.method === "GET") return `website: ${task.url}`
  if (plain && task.method === "POST") return `website_post: ${task.url}`
  const data = { method: task.method, url: task.url }
  if (Object.keys(task.headers || {}).length) data.headers = task.headers
  if (task.body) data.body = task.body
  if (Number(task.timeout) !== DEFAULT_TIMEOUT) data.timeout = Number(task.timeout)
  return `http: ${JSON.stringify(data)}`
}

// What a row shows for a request or a command.
export function describeTask(task) {
  if (task.kind === "websocket") {
    const params = Object.entries(task.params || {}).map(([key, value]) => `${key}=${typeof value === "string" ? value : JSON.stringify(value)}`)
    return [task.method || "No method yet", params.join(" ")]
  }
  const extras = [Object.keys(task.headers || {}).length ? `${Object.keys(task.headers).length} header${Object.keys(task.headers).length === 1 ? "" : "s"}` : "",
    task.body ? "body" : ""].filter(Boolean).join(" · ")
  return [`${task.method} ${task.url || "No address yet"}`, extras]
}

const HASH_PROBLEM = "mooncord.cfg cannot store “#”: a # starts a comment there."

function dialogShell(title, body, onSave) {
  const dialog = h("dialog.wizard.wizard--task", { "aria-label": title, onclose: () => dialog.remove(),
    onclick: (event) => { if (event.target === dialog) dialog.close() } })
  const error = h("p.wizard__error", { role: "alert", hidden: true })
  dialog.append(h("form.wizard__form", { method: "dialog", onsubmit: (event) => {
    event.preventDefault()
    const problem = onSave()
    if (problem) {
      error.textContent = problem
      error.hidden = false
      return
    }
    dialog.close()
  } },
    h("header.wizard__head", {}, h("h2.wizard__title", {}, title),
      h("button.icon-button", { type: "button", "aria-label": "Close", onclick: () => dialog.close() }, icon("close"))),
    h("div.wizard__body", {}, body), error,
    h("footer.wizard__foot", {},
      h("button.button.button--text", { type: "button", onclick: () => dialog.close() }, "Cancel"),
      h("button.button.button--filled", { type: "submit" }, icon("check"), "Done"))))
  document.body.append(dialog)
  dialog.showModal?.()
  dialog.querySelector("input, textarea")?.focus({ preventScroll: true })
  return dialog
}

function segmented(label, values, current, onPick) {
  const group = h("div.segmented", { role: "radiogroup", "aria-label": label }, values.map(([value, text]) =>
    h(value === current ? "button.segmented__item.is-on" : "button.segmented__item", {
      type: "button", role: "radio", "aria-checked": String(value === current), onclick: (event) => {
        for (const item of group.children) {
          item.classList.toggle("is-on", item === event.currentTarget)
          item.setAttribute("aria-checked", String(item === event.currentTarget))
        }
        onPick(value)
      } }, text)))
  return group
}

const field = (label, control, help) => h("label.wizard-field", {}, h("span.field__label", {}, label), control,
  help ? h("span.field__help", {}, help) : null)

// The HTTP request dialog: method, address, headers, body and how long to wait. onDone gets the task.
export function httpWizard(task, onDone) {
  const draft = { method: task.method || "GET", url: task.url || "", timeout: task.timeout || DEFAULT_TIMEOUT, body: task.body || "" }
  const headers = Object.entries(task.headers || {}).filter(([name]) => name.toLowerCase() !== "content-type")
  let bodyType = Object.entries(task.headers || {}).find(([name]) => name.toLowerCase() === "content-type")?.[1] || "application/json"

  const url = h("input.mono", { type: "url", required: true, value: draft.url, placeholder: "http://192.168.1.20/relay/0?turn=on",
    spellcheck: "false", oninput: (event) => { draft.url = event.target.value.trim() } })
  const headerRows = h("div.header-rows")
  const headerRow = (name = "", value = "") => h("div.header-row",
    {}, h("div.input", {}, h("input.mono", { type: "text", value: name, placeholder: "Authorization", "aria-label": "Header name", spellcheck: "false" })),
    h("div.input", {}, h("input.mono", { type: "text", value, placeholder: "Bearer …", "aria-label": "Header value", spellcheck: "false" })),
    h("button.icon-button", { type: "button", "aria-label": "Remove header", onclick: (event) => event.currentTarget.parentElement.remove() }, icon("trash")))
  headerRows.append(...headers.map(([name, value]) => headerRow(name, value)))
  const typeSelect = h("select", { onchange: (event) => { bodyType = event.target.value } },
    [...BODY_TYPES, ...(BODY_TYPES.some(([value]) => value === bodyType) ? [] : [[bodyType, bodyType]])]
      .map(([value, label]) => h("option", { value, selected: value === bodyType }, label)))
  const body = h("textarea.input", { rows: 5, spellcheck: "false", value: draft.body,
    placeholder: '{"entity_id": "light.printer"}', oninput: (event) => { draft.body = event.target.value } })
  body.value = draft.body
  const bodyPart = h("div.task-wizard__body", { hidden: draft.method === "GET" },
    h("div.field-pair", {}, field("Body", h("div.select", {}, typeSelect), "Sent as the Content-Type header.")),
    body)

  const content = [
    // A div, not a label: a label would press the first method when its text is clicked.
    h("div.wizard-field", {}, h("span.field__label", {}, "Method"),
      segmented("Method", HTTP_METHODS.map((method) => [method, method]), draft.method, (method) => {
        draft.method = method
        bodyPart.hidden = method === "GET"
      })),
    field("Address", h("div.input", {}, url), "The whole address, with http:// or https://."),
    h("div.wizard-field", {}, h("span.field__label", {}, "Headers"), headerRows,
      h("button.link-button", { type: "button", onclick: () => {
        headerRows.append(headerRow())
        headerRows.lastElementChild.querySelector("input").focus()
      } }, icon("plus"), "Add a header"),
      h("span.field__help", {}, "Like Authorization for Home Assistant: Bearer and a long-lived token.")),
    bodyPart,
    field("Wait at most", h("div.input.input--unit", {}, h("input", { type: "number", min: 1, max: 60, value: draft.timeout,
      oninput: (event) => { draft.timeout = Number(event.target.value) || DEFAULT_TIMEOUT } }), h("span.input__unit", {}, "s")),
      "A device that does not answer in time does not hold up the picture longer."),
  ]
  dialogShell(task.url ? "Change the HTTP request" : "New HTTP request", content, () => {
    if (!/^https?:\/\/\S+$/.test(draft.url)) return "The address must start with http:// or https://."
    const result = { kind: "http", method: draft.method, url: draft.url, headers: {}, body: "", timeout: draft.timeout }
    for (const row of headerRows.children) {
      const [name, value] = [...row.querySelectorAll("input")].map((input) => input.value.trim())
      if (!name && !value) continue
      if (!/^[!#$%&'*+.^_`|~0-9A-Za-z-]+$/.test(name)) return `“${name}” is not a header name.`
      result.headers[name] = value
    }
    if (draft.method !== "GET" && draft.body.trim()) {
      result.body = draft.body.trim()
      if (bodyType === "application/json") {
        try { JSON.parse(result.body) } catch (error) { return `The body is not valid JSON: ${error.message}` }
      }
      result.headers["Content-Type"] = bodyType
    }
    if (formatTask(result).includes("#")) return HASH_PROBLEM
    onDone(result)
    return null
  })
}

// The Moonraker command dialog: a method and its params, as a websocket call.
export function moonrakerWizard(task, onDone) {
  const draft = { method: task.method || "", params: JSON.stringify(task.params || {}, null, 2) }
  const params = h("textarea.input", { rows: 6, spellcheck: "false", oninput: (event) => { draft.params = event.target.value } })
  params.value = draft.params === "{}" ? "" : draft.params
  draft.params = params.value
  const method = h("input.mono", { type: "text", required: true, value: draft.method, list: "moonraker-methods", spellcheck: "false",
    placeholder: "machine.device_power.post_device", oninput: (event) => { draft.method = event.target.value.trim() } })
  const examples = h("div.task-examples", {}, MOONRAKER_METHODS.map(([name, example, label]) => h("button.task-example", { type: "button", title: name,
    onclick: () => {
      method.value = draft.method = name
      params.value = draft.params = JSON.stringify(example, null, 2)
    } }, label)))
  const content = [
    h("div.wizard-field", {}, h("span.field__label", {}, "Start from"), examples),
    field("Method", h("div.input", {}, method, h("datalist", { id: "moonraker-methods" },
      MOONRAKER_METHODS.map(([name]) => h("option", { value: name })))),
      "A method of Moonraker's API, sent over the websocket Mooncord already has."),
    field("Params", params, "A JSON object; empty for none."),
  ]
  dialogShell(task.method ? "Change the Moonraker command" : "New Moonraker command", content, () => {
    if (!/^[a-z_][a-z0-9_]*(\.[a-z_][a-z0-9_]*)+$/.test(draft.method)) return "The method looks like machine.device_power.post_device."
    let parsed = {}
    if (draft.params.trim()) {
      try { parsed = JSON.parse(draft.params) } catch (error) { return `The params are not valid JSON: ${error.message}` }
      if (!parsed || typeof parsed !== "object" || Array.isArray(parsed)) return "The params must be a JSON object, like {\"device\": \"light\"}."
    }
    const result = { kind: "websocket", method: draft.method, params: parsed }
    if (formatTask(result).includes("#")) return HASH_PROBLEM
    onDone(result)
    return null
  })
}
